"""Offline unit tests for component adapters, docker guards and secret handling."""

from __future__ import annotations

import hashlib
import io
import os
import sqlite3
import stat
import subprocess
from pathlib import Path

import pytest

from tools.recovery import docker_ops
from tools.recovery.adapters import (
    ConfigIdentityAdapter,
    PostgresAdapter,
    RabbitMqAdapter,
    SpoolAdapter,
    TdengineAdapter,
    default_staged_adapters,
    snapshot_sqlite_bytes,
)
from tools.recovery.archive import ArchiveWriter, verify_archive
from tools.recovery.docker_ops import (
    PgAdvisoryMutex,
    PgDumpProcess,
    PgEndpoint,
    format_allow_marker,
    pg_restore_stream,
    psql_query,
    read_allow_marker,
    validate_synthetic_container_name,
    validate_synthetic_network_name,
    write_allow_marker,
)
from tools.recovery.errors import (
    BackupError,
    DockerError,
    FileSafetyError,
    GuardError,
    ManifestError,
)
from tools.recovery.keys import generate_key_file, load_key_source


def _private_dir(base: Path, name: str) -> Path:
    d = base / name
    os.mkdir(d, 0o700)
    return d


def _key_source(dirpath: Path):
    path = dirpath / "key.hex"
    generate_key_file(path)
    return load_key_source(key_file=path)


def _make_spool(path: Path):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        "CREATE TABLE spool ("
        "seq INTEGER PRIMARY KEY AUTOINCREMENT, event_uid TEXT NOT NULL UNIQUE, "
        "tenant_id TEXT NOT NULL, data_epoch INTEGER NOT NULL DEFAULT 1, "
        "payload BLOB NOT NULL, state TEXT NOT NULL DEFAULT 'PENDING', "
        "created_at TEXT NOT NULL)"
    )
    rows = [
        (f"uid-{i}", "tenant-1", 1, bytes([i]) * (i + 1) + b"CANARY-SPOOL-PLAINTEXT", "PENDING", f"2026-01-01T00:00:0{i}Z")
        for i in range(1, 6)
    ]
    conn.executemany(
        "INSERT INTO spool(event_uid, tenant_id, data_epoch, payload, state, created_at) VALUES (?,?,?,?,?,?)",
        rows,
    )
    conn.commit()
    return conn


def test_spool_sqlite_snapshot_encrypted_roundtrip(tmp_path: Path) -> None:
    out = _private_dir(tmp_path, "out")
    src_dir = _private_dir(tmp_path, "spool-src")
    spool_path = src_dir / "spool.sqlite"
    conn = _make_spool(spool_path)  # keep open in WAL mode to exercise online backup
    try:
        source = _key_source(out)
        archive_path = out / "spool.fxr"
        adapter = SpoolAdapter(spool_path)
        with ArchiveWriter(archive_path, key_source=source, chunk_size=64) as writer:
            component, target = adapter.backup(writer)
            manifest = writer.finish(
                components={"spool": component},
                source={"targets": {"spool": target}},
                allow_partial=True,
            )
    finally:
        conn.close()
    assert component["status"] == "BACKED_UP"
    assert component["verification"]["sqlite_integrity_check"] == "ok"
    assert component["verification"]["table_count"] == 1
    assert manifest["completeness"] == "partial"
    assert manifest["scope"]["explicit"] is True
    assert manifest["source"]["targets"]["spool"]["redacted"] is True
    assert str(spool_path) not in str(manifest)
    raw_archive = archive_path.read_bytes()
    assert b"CANARY-SPOOL-PLAINTEXT" not in raw_archive
    verified = verify_archive(archive_path, source)
    # Partial drill archive is rejected for production restore without explicit drill override.
    blocked = tmp_path / "blocked-restore"
    with pytest.raises(ManifestError):
        SpoolAdapter().restore(verified, dest_root=blocked)
    assert not blocked.exists()
    dest = tmp_path / "restored"
    report = SpoolAdapter().restore(verified, dest_root=dest, allow_partial_drill=True)
    assert report["restored"] is True
    assert report["sqlite_integrity_check"] == "ok"
    restored_path = dest / "spool" / "spool.sqlite"
    assert stat.S_IMODE(os.lstat(restored_path).st_mode) == 0o600
    assert stat.S_IMODE(os.lstat(dest).st_mode) == 0o700
    rconn = sqlite3.connect(f"file:{restored_path}?mode=ro", uri=True)
    try:
        restored_rows = rconn.execute(
            "SELECT event_uid, tenant_id, data_epoch, payload, state, created_at FROM spool ORDER BY seq"
        ).fetchall()
    finally:
        rconn.close()
    sconn = sqlite3.connect(f"file:{spool_path}?mode=ro", uri=True)
    try:
        source_rows = sconn.execute(
            "SELECT event_uid, tenant_id, data_epoch, payload, state, created_at FROM spool ORDER BY seq"
        ).fetchall()
    finally:
        sconn.close()
    assert restored_rows == source_rows
    # restore refuses overwrite
    with pytest.raises(GuardError):
        SpoolAdapter().restore(verified, dest_root=dest, allow_partial_drill=True)


def test_spool_adapter_guards_and_not_applicable(tmp_path: Path) -> None:
    out = _private_dir(tmp_path, "out")
    source = _key_source(out)
    archive_path = out / "na.fxr"
    with ArchiveWriter(archive_path, key_source=source) as writer:
        comp, target = SpoolAdapter(None).backup(writer)
        writer.finish(components={"spool": comp}, source={"targets": {}}, allow_partial=True)
    assert comp["status"] == "NOT_APPLICABLE"
    assert comp["reason"]
    verified = verify_archive(archive_path, source)
    with pytest.raises(GuardError):
        SpoolAdapter().restore(verified, dest_root=tmp_path / "nope", allow_partial_drill=True)
    # symlink refused
    real = _private_dir(tmp_path, "real-spool") / "spool.sqlite"
    real.write_bytes(b"SQLite format 3\x00")
    link = tmp_path / "link.sqlite"
    os.symlink(real, link)
    with pytest.raises(FileSafetyError):
        snapshot_sqlite_bytes(link)
    # size bound
    src_dir = _private_dir(tmp_path, "bound-src")
    p = src_dir / "spool.sqlite"
    conn = _make_spool(p)
    conn.close()
    with pytest.raises(FileSafetyError):
        snapshot_sqlite_bytes(p, max_bytes=16)


def test_config_identity_adapter_roundtrip_and_guards(tmp_path: Path) -> None:
    out = _private_dir(tmp_path, "out")
    cfg = _private_dir(tmp_path, "config")
    (cfg / "tls").mkdir(mode=0o700)
    (cfg / "identity.json").write_text('{"node":"test"}\n', encoding="utf-8")
    (cfg / "tls" / "cert.pem").write_bytes(b"-----BEGIN CERTIFICATE-----\nfixture\n")
    os.chmod(cfg / "identity.json", 0o600)
    os.chmod(cfg / "tls" / "cert.pem", 0o600)
    source = _key_source(out)
    archive_path = out / "config.fxr"
    adapter = ConfigIdentityAdapter(cfg)
    with ArchiveWriter(archive_path, key_source=source, chunk_size=64) as writer:
        component, target = adapter.backup(writer)
        manifest = writer.finish(
            components={"config_identity": component},
            source={"targets": {"config_identity": target}},
            allow_partial=True,
        )
    assert component["status"] == "BACKED_UP"
    assert component["details"]["file_count"] == 2
    assert str(cfg) not in str(manifest)
    verified = verify_archive(archive_path, source)
    dest = tmp_path / "restored-config"
    with pytest.raises(ManifestError):
        adapter.restore(verified, dest_root=dest)
    assert not dest.exists()
    report = adapter.restore(verified, dest_root=dest, allow_partial_drill=True)
    assert report["files"] == 2
    assert (dest / "config_identity" / "identity.json").read_text() == '{"node":"test"}\n'
    assert (dest / "config_identity" / "tls" / "cert.pem").read_bytes().startswith(b"-----BEGIN")
    assert stat.S_IMODE(os.lstat(dest / "config_identity" / "identity.json").st_mode) == 0o600
    assert stat.S_IMODE(os.lstat(dest / "config_identity" / "tls").st_mode) == 0o700
    # symlink refused
    cfg2 = _private_dir(tmp_path, "config-link")
    os.symlink(dest / "config_identity" / "identity.json", cfg2 / "link.json")
    with ArchiveWriter(out / "cfg2.fxr", key_source=source) as writer:
        with pytest.raises(FileSafetyError):
            ConfigIdentityAdapter(cfg2).backup(writer)
    # empty dir -> explicit NOT_APPLICABLE
    empty = _private_dir(tmp_path, "config-empty")
    with ArchiveWriter(out / "cfg-empty.fxr", key_source=source) as writer:
        comp, _ = ConfigIdentityAdapter(empty).backup(writer)
        writer.finish(components={"config_identity": comp}, source={"targets": {}}, allow_partial=True)
    assert comp["status"] == "NOT_APPLICABLE" and comp["reason"]
    # size bound
    big_dir = _private_dir(tmp_path, "config-big")
    (big_dir / "big.bin").write_bytes(b"x" * 100)
    with ArchiveWriter(out / "cfg-big.fxr", key_source=source) as writer:
        with pytest.raises(FileSafetyError):
            ConfigIdentityAdapter(big_dir, max_file_bytes=10).backup(writer)


def test_staged_tdengine_rabbitmq_are_explicit_not_applicable(tmp_path: Path) -> None:
    out = _private_dir(tmp_path, "out")
    source = _key_source(out)
    archive_path = out / "staged.fxr"
    with ArchiveWriter(archive_path, key_source=source) as writer:
        components = {}
        for adapter in [TdengineAdapter(), RabbitMqAdapter()]:
            entry, target = adapter.backup(writer)
            assert entry["status"] == "NOT_APPLICABLE"
            assert entry["files"] == []
            assert "not implemented" in entry["reason"].lower()
            assert entry["details"]["implemented"] is False
            assert entry["details"]["staged"] is True
            components[adapter.key] = entry
        writer.finish(components=components, source={"targets": {}}, allow_partial=True)
    verified = verify_archive(archive_path, source)
    assert verified.manifest["completeness"] == "partial"
    assert verified.manifest["scope"]["mode"] == "drill_subset"
    assert sorted(verified.manifest["scope"]["excluded_components"]) == [
        "config_identity",
        "postgres",
        "rmq",
        "spool",
        "tdengine",
    ]
    assert set(verified.manifest["components"]) == {"postgres", "tdengine", "rmq", "spool", "config_identity"}
    for key in ("tdengine", "rmq"):
        assert verified.manifest["components"][key]["status"] == "NOT_APPLICABLE"
        assert "not implemented" in verified.manifest["components"][key]["reason"].lower()
    with pytest.raises(GuardError):
        TdengineAdapter().restore(verified)
    with pytest.raises(GuardError):
        RabbitMqAdapter().restore(verified)
    assert [a.key for a in default_staged_adapters()] == ["tdengine", "rmq"]


def test_docker_container_guards_and_password_redaction() -> None:
    assert validate_synthetic_container_name("fxrec-test-abc123") == "fxrec-test-abc123"
    for bad in (
        "dangtai-iiot-platform",
        "dangtai-iiot-postgres",
        "dangtai-iiot-rabbitmq",
        "dangtai-iiot-tdengine",
        "factorix-postgres",
        "fxweb-theora-db",
        "fxrec-test-factorix",
        "postgres",
        "",
    ):
        with pytest.raises(GuardError):
            validate_synthetic_container_name(bad)
    assert validate_synthetic_network_name("fxrec-test-net-abc123") == "fxrec-test-net-abc123"
    for bad in ("dangtai-data-link", "factorix-net", "bridge", "fxrec-test-abc"):
        with pytest.raises(GuardError):
            validate_synthetic_network_name(bad)
    ep = PgEndpoint("fxrec-test-abc123", "fxrec_db_test", "fxrec_user", "S3cret-Passw0rd!")
    assert "S3cret-Passw0rd!" not in repr(ep)
    with pytest.raises(GuardError):
        PgEndpoint("fxrec-test-abc123", "bad;db", "fxrec_user", "pw")
    with pytest.raises(GuardError):
        PgEndpoint("fxrec-test-abc123", "fxrec_db_test", "bad-user", "pw")


def test_psql_and_pg_dump_never_put_password_in_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "S3cret-Passw0rd-Argv!"
    ep = PgEndpoint("fxrec-test-abc123", "fxrec_db_test", "fxrec_user", secret)
    monkeypatch.setattr(docker_ops, "assert_synthetic_container", lambda name, **kw: {"name": name, "id": "x"})

    captured: list[tuple[list[str], dict]] = []

    def fake_run(cmd, **kwargs):
        captured.append((list(cmd), dict(kwargs.get("env") or {})))
        return subprocess.CompletedProcess(cmd, 0, stdout=b"1\n", stderr=b"")

    monkeypatch.setattr(docker_ops.subprocess, "run", fake_run)
    assert psql_query(ep, "SELECT 1;") == "1\n"
    cmd, env = captured[-1]
    assert secret not in " ".join(cmd)
    assert "-e" in cmd and "PGPASSWORD" in cmd
    assert env["PGPASSWORD"] == secret

    captured.clear()

    class FakePopen:
        def __init__(self, cmd, **kwargs):
            captured.append((list(cmd), dict(kwargs.get("env") or {})))
            self.stdout = io.BytesIO(b"PGDUMP")
            self.stderr = io.BytesIO(b"")
            self.stdin = None

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    monkeypatch.setattr(docker_ops.subprocess, "Popen", FakePopen)
    with PgDumpProcess(ep) as dump:
        data = b"".join(dump.chunks())
        dump.wait()
    assert data == b"PGDUMP"
    cmd, env = captured[-1]
    assert secret not in " ".join(cmd)
    assert "pg_dump" in cmd and "-Fc" in cmd
    assert env["PGPASSWORD"] == secret

    captured.clear()

    def fake_restore_popen(cmd, **kwargs):
        captured.append((list(cmd), dict(kwargs.get("env") or {})))
        raise OSError("stop")

    monkeypatch.setattr(docker_ops.subprocess, "Popen", fake_restore_popen)
    with pytest.raises(DockerError):
        pg_restore_stream(ep, [b"x"])
    cmd, env = captured[-1]
    assert secret not in " ".join(cmd)
    assert "--clean" not in cmd
    assert "--single-transaction" in cmd and "--exit-on-error" in cmd
    assert env["PGPASSWORD"] == secret


def test_allow_marker_roundtrip_and_guards(tmp_path: Path) -> None:
    d = _private_dir(tmp_path, "marker")
    marker = d / "allow.txt"
    fp = "a" * 64
    write_allow_marker(marker, fp)
    assert stat.S_IMODE(os.lstat(marker).st_mode) == 0o600
    assert read_allow_marker(marker) == fp
    os.chmod(marker, 0o644)
    with pytest.raises(FileSafetyError):
        read_allow_marker(marker)
    bad = d / "bad.txt"
    bad.write_text("restore-allow v1 nothex\n", encoding="ascii")
    os.chmod(bad, 0o600)
    with pytest.raises(GuardError):
        read_allow_marker(bad)
    with pytest.raises(GuardError):
        format_allow_marker("not-a-fingerprint")

def test_cli_backup_rejects_mid_snapshot_pause_reack_without_publishing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import contextlib
    import io
    import json

    from tools.recovery import cli as recovery_cli
    from tools.recovery.barrier import BarrierParticipant, MaintenanceBarrier

    out = _private_dir(tmp_path, "cli-barrier")
    _key_source(out)
    key_file = out / "key.hex"
    spool_path = _private_dir(out, "spool-src") / "spool.sqlite"
    conn = _make_spool(spool_path)
    conn.close()
    barrier_dir = out / "barrier"
    participant = BarrierParticipant(
        MaintenanceBarrier(barrier_dir), "acquisition-1", role="writer", ttl_seconds=120
    )
    participant.register()
    lease_holder: dict[str, object] = {}
    original_wait = MaintenanceBarrier.wait_for_participants

    def cooperative_wait(self, lease, *args, **kwargs):
        lease_holder["lease"] = lease
        participant.ack_pause(lease)
        return original_wait(self, lease, *args, **kwargs)

    monkeypatch.setattr(MaintenanceBarrier, "wait_for_participants", cooperative_wait)
    original_spool_backup = SpoolAdapter.backup
    reack_mid_backup = {"enabled": True}

    def wrapped_backup(self, writer, **kwargs):
        result = original_spool_backup(self, writer, **kwargs)
        if reack_mid_backup["enabled"]:
            participant.ack_pause(lease_holder["lease"])
        return result

    monkeypatch.setattr(SpoolAdapter, "backup", wrapped_backup)

    def run_backup(archive_path: Path) -> tuple[int, str, str]:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        argv = [
            "backup",
            "--archive", str(archive_path),
            "--key-file", str(key_file),
            "--spool-file", str(spool_path),
            "--barrier-dir", str(barrier_dir),
            "--barrier-holder", "coord-test",
            "--barrier-ttl", "120",
            "--barrier-wait-timeout", "2",
            "--required-participant", "acquisition-1",
            "--drill-subset",
        ]
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            rc = recovery_cli.main(argv)
        return rc, out_buf.getvalue(), err_buf.getvalue()

    bad_archive = out / "bad.fxr"
    rc, stdout, stderr = run_backup(bad_archive)
    assert rc != 0 and stdout == ""
    assert "changed before snapshot" in stderr
    assert not bad_archive.exists()
    assert not any(name == "bad.fxr" or ".bad.fxr.tmp." in name for name in (p.name for p in out.iterdir()))
    assert MaintenanceBarrier(barrier_dir).status()["active"] is False

    reack_mid_backup["enabled"] = False
    good_archive = out / "good.fxr"
    rc, stdout, stderr = run_backup(good_archive)
    assert rc == 0, stderr
    parsed = json.loads(stdout)
    assert parsed["status"] == "ok"
    assert good_archive.exists()
    verified = verify_archive(good_archive, load_key_source(key_file=key_file))
    assert verified.manifest["components"]["spool"]["status"] == "BACKED_UP"
    assert verified.manifest["completeness"] == "partial"
    assert MaintenanceBarrier(barrier_dir).status()["active"] is False
