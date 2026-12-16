"""Real disposable PostgreSQL 17 container integration test for the G3 recovery slice.

The test only creates uniquely named synthetic containers/networks labelled
``factorix.recovery.test=true`` / ``factorix.recovery.run=<run>``, publishes no host ports, uses
random credentials and cleans up only the resources it created (never global prune). If Docker or
the local postgres:17-alpine image is unavailable the test fails/skips explicitly with the reason.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import secrets
import shutil
import sqlite3
import stat
import subprocess
import threading
import time
from pathlib import Path

import pytest

from tools.recovery import cli
from tools.recovery.archive import ArchiveWriter, verify_archive
from tools.recovery.barrier import (
    RECOVERY_BARRIER_ADVISORY_KEY,
    BarrierParticipant,
    MaintenanceBarrier,
)
from tools.recovery.docker_ops import (
    PgAdvisoryMutex,
    PgEndpoint,
    PsqlSession,
    assert_synthetic_container,
    check_target_fresh,
    collect_pg_verification,
    compare_pg_verification,
    docker_bin,
    psql_query,
    psql_scalar,
    validate_synthetic_container_name,
    validate_synthetic_network_name,
    write_allow_marker,
)
from tools.recovery.errors import (
    ArchiveError,
    BarrierLockUnavailable,
    FencedOut,
    GuardError,
    MaintenanceActive,
    RecoveryError,
    TamperError,
    TruncatedArchiveError,
    WrongKeyError,
)
from tools.recovery.fsutil import write_new_private
from tools.recovery.manifest import ARCHIVE_VERSION
from tools.recovery.keys import load_key_source

PG_IMAGE = "postgres:17-alpine"
SEED_SQL = r"""
CREATE SCHEMA app;
CREATE TABLE public.tenants (
  id uuid PRIMARY KEY,
  name text NOT NULL,
  created_at timestamptz NOT NULL,
  active boolean NOT NULL,
  ratio numeric(12,3)
);
CREATE TABLE app.observations (
  id bigserial PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES public.tenants(id),
  payload jsonb NOT NULL,
  raw bytea,
  note text
);
CREATE INDEX observations_tenant_idx ON app.observations (tenant_id);
CREATE TABLE public.empty_table (id integer PRIMARY KEY, label text);
INSERT INTO public.tenants (id, name, created_at, active, ratio) VALUES
 ('11111111-1111-1111-1111-111111111111', 'Alpha', '2026-01-01T00:00:00Z', true, 1.250),
 ('22222222-2222-2222-2222-222222222222', 'Beta-Δ', '2026-01-02T03:04:05.123456Z', false, NULL);
INSERT INTO app.observations (tenant_id, payload, raw, note) VALUES
 ('11111111-1111-1111-1111-111111111111', '{"v":1,"tags":["a","b"]}'::jsonb, '\xdeadbeef'::bytea, 'first'),
 ('11111111-1111-1111-1111-111111111111', '{"v":2}'::jsonb, NULL, 'second ''quoted'''),
 ('22222222-2222-2222-2222-222222222222', '{"v":3,"nested":{"x":true}}'::jsonb, '\x00ff10'::bytea, 'unicode-đ');
CREATE VIEW public.tenant_names AS SELECT id, name FROM public.tenants;
"""


def _private_dir(base: Path, name: str) -> Path:
    d = base / name
    os.mkdir(d, 0o700)
    return d


def _docker_ready() -> tuple[bool, str]:
    if shutil.which(docker_bin()) is None:
        return False, "docker CLI not available"
    try:
        cp = subprocess.run(
            [docker_bin(), "version", "--format", "{{.Server.Version}}"],
            capture_output=True,
            timeout=15,
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"docker daemon unavailable: {type(exc).__name__}"
    if cp.returncode != 0:
        return False, "docker daemon unavailable (docker version failed)"
    cp = subprocess.run(
        [docker_bin(), "image", "inspect", PG_IMAGE],
        capture_output=True,
        timeout=15,
    )
    if cp.returncode != 0:
        return False, f"{PG_IMAGE} image is not present locally; test refuses to pull"
    return True, ""


@pytest.fixture(scope="module")
def pg_stack():
    ok, reason = _docker_ready()
    if not ok:
        pytest.skip(reason)
    run_id = "fxrecrun" + secrets.token_hex(6)
    tag = secrets.token_hex(5)
    network = f"fxrec-test-net-{tag}"
    validate_synthetic_network_name(network)
    user = "fxrec_" + secrets.token_hex(4)
    db = "fxrec_db_" + secrets.token_hex(3)
    created_containers: list[str] = []
    created_network: str | None = None

    def start_container(name: str, password: str, *, postgres_db: str = db) -> tuple[PgEndpoint, dict]:
        validate_synthetic_container_name(name)
        env = {
            "POSTGRES_USER": user,
            "POSTGRES_PASSWORD": password,
            "POSTGRES_DB": postgres_db,
        }
        cmd = [
            docker_bin(),
            "run",
            "-d",
            "--name",
            name,
            "--network",
            network,
            "--label",
            "factorix.recovery.test=true",
            "--label",
            f"factorix.recovery.run={run_id}",
            "--env",
            "POSTGRES_USER",
            "--env",
            "POSTGRES_PASSWORD",
            "--env",
            "POSTGRES_DB",
            PG_IMAGE,
        ]
        assert password not in " ".join(cmd)
        cp = subprocess.run(cmd, capture_output=True, timeout=60, env={**os.environ, **env})
        if cp.returncode != 0:
            raise RuntimeError(f"docker run failed: {cp.stderr.decode(errors='replace')[:500]}")
        created_containers.append(name)
        endpoint = PgEndpoint(name, postgres_db, user, password)
        deadline = time.monotonic() + 45.0
        last = "not started"
        while time.monotonic() < deadline:
            try:
                if psql_query(endpoint, "SELECT 1;", timeout=5).strip() == "1":
                    info = assert_synthetic_container(name, run_id=run_id)
                    assert info["running"] is True
                    assert info["labels"]["factorix.recovery.test"] == "true"
                    assert info["labels"]["factorix.recovery.run"] == run_id
                    assert network in info["networks"]
                    return endpoint, info
            except RecoveryError as exc:
                last = type(exc).__name__
            time.sleep(0.3)
        raise RuntimeError(f"postgres container did not become ready: {last}")

    try:
        cp = subprocess.run(
            [
                docker_bin(),
                "network",
                "create",
                "--label",
                "factorix.recovery.test=true",
                "--label",
                f"factorix.recovery.run={run_id}",
                network,
            ],
            capture_output=True,
            timeout=30,
        )
        if cp.returncode != 0:
            raise RuntimeError("docker network create failed")
        created_network = network
        source_password = secrets.token_urlsafe(24)
        source_ep, source_info = start_container(f"fxrec-test-src-{tag}", source_password)
        psql_query(source_ep, SEED_SQL)
        yield {
            "run_id": run_id,
            "tag": tag,
            "network": network,
            "source": source_ep,
            "source_info": source_info,
            "user": user,
            "db": db,
            "start_container": start_container,
        }
    finally:
        for name in reversed(created_containers):
            try:
                validate_synthetic_container_name(name)
                subprocess.run([docker_bin(), "rm", "-f", "-v", name], capture_output=True, timeout=30)
            except Exception:
                pass
        if created_network is not None:
            try:
                validate_synthetic_network_name(created_network)
                subprocess.run([docker_bin(), "network", "rm", created_network], capture_output=True, timeout=30)
            except Exception:
                pass


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


def _write_password_file(path: Path, secret: str) -> Path:
    write_new_private(path, (secret + "\n").encode("utf-8"), mode=0o600, label="test password file")
    return path


def _copy_archive(src: Path, dst: Path) -> Path:
    shutil.copyfile(src, dst)
    os.chmod(dst, 0o600)
    return dst


def _create_wal_spool(path: Path):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        "CREATE TABLE spool ("
        "seq INTEGER PRIMARY KEY AUTOINCREMENT, event_uid TEXT NOT NULL UNIQUE, "
        "tenant_id TEXT NOT NULL, data_epoch INTEGER NOT NULL DEFAULT 1, "
        "payload BLOB NOT NULL, state TEXT NOT NULL DEFAULT 'PENDING', created_at TEXT NOT NULL)"
    )
    rows = [
        (f"uid-{i}", "tenant-int", 1, bytes([i]) * (i * 7) + b"INTEGRATION-SPOOL-CANARY", "PENDING", f"2026-01-02T00:00:0{i}Z")
        for i in range(1, 5)
    ]
    conn.executemany(
        "INSERT INTO spool(event_uid, tenant_id, data_epoch, payload, state, created_at) VALUES (?,?,?,?,?,?)",
        rows,
    )
    conn.commit()
    return conn


def test_pg_advisory_lock_barrier_and_fencing(pg_stack, tmp_path: Path) -> None:
    ep = pg_stack["source"]
    state_dir = _private_dir(tmp_path, "barrier-int")
    session_a = PsqlSession(ep)
    session_b = PsqlSession(ep)
    try:
        assert session_a.query_bool(f"SELECT pg_try_advisory_lock({RECOVERY_BARRIER_ADVISORY_KEY}::bigint);") is True
        barrier_b = MaintenanceBarrier(
            state_dir,
            advisory_mutex=PgAdvisoryMutex(session_b, lock_key=RECOVERY_BARRIER_ADVISORY_KEY),
        )
        with pytest.raises(BarrierLockUnavailable):
            barrier_b.acquire(holder="coord-b", ttl_seconds=5, reason="blocked by advisory lock")
        assert not (state_dir / "lease.json").exists()
        assert session_a.query_bool(f"SELECT pg_advisory_unlock({RECOVERY_BARRIER_ADVISORY_KEY}::bigint);") is True
        lease = barrier_b.acquire(
            holder="coord-b",
            ttl_seconds=1,
            reason="advisory ok",
            required_participants=("acquisition-1",),
        )
        assert lease.epoch == 1
        participant = BarrierParticipant(barrier_b, "acquisition-1", role="writer")
        participant.register()
        with pytest.raises(MaintenanceActive):
            participant.check_write()
        participant.ack_pause(lease)
        assert barrier_b.wait_for_participants(lease, timeout=1.0)["acknowledged"] == ["acquisition-1"]
        time.sleep(1.15)
        barrier_plain = MaintenanceBarrier(state_dir)
        lease2 = barrier_plain.acquire(holder="coord-c", ttl_seconds=30, reason="takeover")
        assert lease2.epoch == 2
        with pytest.raises(FencedOut):
            barrier_b.heartbeat(lease)
        with pytest.raises(FencedOut):
            barrier_b.release(lease)
        with pytest.raises(FencedOut):
            participant.ack_pause(lease)
        barrier_plain.release(lease2)
        participant.resume()
        participant.check_write()
    finally:
        session_a.close()
        session_b.close()
        shutil.rmtree(state_dir, ignore_errors=True)


def test_encrypted_pg_spool_config_roundtrip_and_guards(pg_stack, tmp_path: Path) -> None:
    work = _private_dir(tmp_path, "work")
    ep = pg_stack["source"]
    source_pw_file = _write_password_file(work / "source-pass.txt", ep.password)
    key_file = work / "key.hex"
    rc, out, err = _run_cli(["gen-key", "--key-file", str(key_file)])
    assert rc == 0, err
    assert json.loads(out)["status"] == "ok"
    assert ep.password not in out and ep.password not in err
    assert stat.S_IMODE(os.lstat(key_file).st_mode) == 0o600

    # Synthetic WAL spool + config/identity state
    spool_src = _private_dir(work, "spool_src")
    spool_path = spool_src / "spool.sqlite"
    spool_conn = _create_wal_spool(spool_path)
    config_dir = _private_dir(work, "config")
    (config_dir / "tls").mkdir(mode=0o700)
    (config_dir / "identity.json").write_text('{"node_id":"integration-node"}\n', encoding="utf-8")
    (config_dir / "tls" / "cert.pem").write_bytes(b"-----BEGIN CERTIFICATE-----\nfixture\n")
    os.chmod(config_dir / "identity.json", 0o600)
    os.chmod(config_dir / "tls" / "cert.pem", 0o600)
    archive_path = work / "backup.fxr"
    barrier_dir = work / "barrier"
    # Full complete backup is not available while TDengine/RabbitMQ are staged; CLI must require --drill-subset.
    no_drill_archive = work / "no-drill.fxr"
    rc, out, err = _run_cli(
        ["backup", "--archive", str(no_drill_archive), "--key-file", str(key_file), "--spool-file", str(spool_path)]
    )
    assert rc != 0 and out == ""
    assert "--drill-subset" in err
    assert not no_drill_archive.exists()
    # Explicit drill participant thread pauses/acks/renews for the CLI barrier lease.
    stop_event = threading.Event()
    participant_acked = threading.Event()
    participant_errors: list[BaseException] = []

    def _participant_worker() -> None:
        try:
            deadline = time.monotonic() + 15.0
            participant: BarrierParticipant | None = None
            while time.monotonic() < deadline and not stop_event.is_set():
                try:
                    b = MaintenanceBarrier(barrier_dir)
                except RecoveryError:
                    time.sleep(0.02)
                    continue
                if participant is None:
                    participant = BarrierParticipant(b, "acquisition-1", role="writer", ttl_seconds=60)
                    participant.register()
                try:
                    with b._locked():  # test driver inspecting the same owner-only state dir
                        lease = b._read_lease_unlocked()
                except Exception:
                    lease = None
                if lease is not None and "acquisition-1" in lease.required_participants:
                    participant.ack_pause(lease)
                    participant_acked.set()
                    while not stop_event.is_set():
                        try:
                            participant.heartbeat()
                        except Exception:
                            break
                        stop_event.wait(0.05)
                    return
                time.sleep(0.02)
        except BaseException as exc:  # pragma: no cover - surfaced in assertion
            participant_errors.append(exc)
            participant_acked.set()

    participant_thread = threading.Thread(target=_participant_worker, daemon=True)
    participant_thread.start()
    try:
        argv = [
            "backup",
            "--archive",
            str(archive_path),
            "--key-file",
            str(key_file),
            "--pg-container",
            ep.container,
            "--pg-database",
            ep.database,
            "--pg-user",
            ep.user,
            "--pg-password-file",
            str(source_pw_file),
            "--run-id",
            pg_stack["run_id"],
            "--spool-file",
            str(spool_path),
            "--config-dir",
            str(config_dir),
            "--barrier-dir",
            str(barrier_dir),
            "--barrier-holder",
            "integration-test",
            "--barrier-ttl",
            "120",
            "--required-participant",
            "acquisition-1",
            "--drill-subset",
            "--release-version",
            "1.0.0-recovery-test",
            "--source-commit",
            "0123456789abcdef0123456789abcdef01234567",
            "--image-id",
            "postgres=sha256:" + "a" * 64,
            "--chunk-size",
            "1024",
        ]
        rc, out, err = _run_cli(argv)
    finally:
        stop_event.set()
        participant_thread.join(timeout=5.0)
    assert not participant_errors, participant_errors
    assert participant_acked.is_set()
    assert rc == 0, err
    assert ep.password not in out and ep.password not in err
    backup_summary = json.loads(out)
    assert backup_summary["status"] == "ok"
    assert backup_summary["barrier"]["used"] is True
    assert backup_summary["barrier"]["epoch"] == 1
    assert backup_summary["barrier"]["validated_before_snapshot"] is True
    assert backup_summary["manifest"]["completeness"] == "partial"
    assert backup_summary["manifest"]["scope"]["mode"] == "drill_subset"
    assert backup_summary["manifest"]["scope"]["explicit"] is True
    assert backup_summary["manifest"]["production_restore_eligible"] is False
    assert backup_summary["manifest"]["components"]["postgres"]["status"] == "BACKED_UP"
    assert backup_summary["manifest"]["components"]["spool"]["status"] == "BACKED_UP"
    assert backup_summary["manifest"]["components"]["config_identity"]["status"] == "BACKED_UP"
    for key in ("tdengine", "rmq"):
        assert backup_summary["manifest"]["components"][key]["status"] == "NOT_APPLICABLE"
        assert backup_summary["manifest"]["components"][key]["reason"]
    assert stat.S_IMODE(os.lstat(archive_path).st_mode) == 0o600
    assert stat.S_IMODE(os.lstat(barrier_dir).st_mode) == 0o700
    # barrier released after backup
    assert MaintenanceBarrier(barrier_dir).status()["active"] is False
    # barrier validated lease before snapshot and participant ack recorded
    assert backup_summary["barrier"]["snapshot_ready_validated_at"]
    assert backup_summary["barrier"]["acknowledged_participants"] == ["acquisition-1"]
    spool_conn.close()

    source = load_key_source(key_file=key_file)
    # CLI verify (partial archive valid cryptographically but clearly marked partial)
    rc, out, err = _run_cli(["verify", "--archive", str(archive_path), "--key-file", str(key_file)])
    assert rc == 0, err
    verify_summary = json.loads(out)
    assert verify_summary["valid"] is True
    assert verify_summary["manifest"]["completeness"] == "partial"
    assert verify_summary["manifest"]["production_restore_eligible"] is False
    assert ep.password not in out and ep.password not in err
    # OTA/production prerequisite verification rejects partial archive clearly
    rc, out, err = _run_cli(["verify", "--archive", str(archive_path), "--key-file", str(key_file), "--require-complete"])
    assert rc != 0 and out == ""
    assert "partial" in err.lower() and "--allow-partial-drill" in err
    verified = verify_archive(archive_path, source)
    m = verified.manifest
    assert m["schema"] == "factorix.recovery.manifest/2"
    assert m["format"]["archive_version"] == 2
    assert m["completeness"] == "partial"
    assert m["scope"]["mode"] == "drill_subset"
    assert m["scope"]["explicit"] is True
    assert sorted(m["scope"]["included_components"]) == ["config_identity", "postgres", "spool"]
    assert sorted(m["scope"]["excluded_components"]) == ["rmq", "tdengine"]
    assert m["source"]["release"]["version"] == "1.0.0-recovery-test"
    assert m["source"]["release"]["commit"] == "0123456789abcdef0123456789abcdef01234567"
    assert m["source"]["release"]["image_ids"]["postgres"] == "sha256:" + "a" * 64
    assert m["restore"]["compatibility"]["postgres_major"] == 17
    assert m["restore"]["compatibility"]["fresh_target_required"] is True
    assert m["restore"]["compatibility"]["clean_supported"] is False
    assert m["cutoff"]["barrier"]["used"] is True
    assert m["cutoff"]["barrier"]["epoch"] == 1
    assert m["cutoff"]["barrier"]["validated_before_snapshot"] is True
    assert m["cutoff"]["barrier"]["token_sha256"]
    # redaction/limitations/no plaintext leak
    manifest_text = json.dumps(m, sort_keys=True)
    assert ep.password not in manifest_text
    assert ep.container not in manifest_text
    assert m["source"]["targets"]["postgres"]["redacted"] is True
    joined_limits = " ".join(m["truthful_limitations"]).lower()
    assert "key custody" in joined_limits
    assert "no transparent database encryption" in joined_limits
    raw_archive = archive_path.read_bytes()
    assert ep.password.encode() not in raw_archive
    assert b"INTEGRATION-SPOOL-CANARY" not in raw_archive
    assert b"Beta-" not in raw_archive
    # custom format dump in archive (stream verified)
    dump_iter = verified.iter_file("postgres/database.dump")
    first_chunk = next(dump_iter)
    assert first_chunk[:5] == b"PGDMP"
    dump_iter.close()

    # Negative archive checks: wrong key, tamper, truncation, trailing bytes
    other_key = work / "other.hex"
    rc, _, err = _run_cli(["gen-key", "--key-file", str(other_key)])
    assert rc == 0, err
    with pytest.raises(WrongKeyError):
        verify_archive(archive_path, load_key_source(key_file=other_key))
    rc, out, err = _run_cli(["verify", "--archive", str(archive_path), "--key-file", str(other_key)])
    assert rc != 0 and out == ""
    assert ep.password not in err

    raw = archive_path.read_bytes()
    tampered_bytes = bytearray(raw)
    tampered_bytes[len(raw) // 2] ^= 0x5A
    tampered = _copy_archive(archive_path, work / "tampered.fxr")
    tampered.write_bytes(bytes(tampered_bytes))
    os.chmod(tampered, 0o600)
    with pytest.raises(TamperError):
        verify_archive(tampered, source)
    rc, _, _ = _run_cli(["verify", "--archive", str(tampered), "--key-file", str(key_file)])
    assert rc != 0

    truncated = _copy_archive(archive_path, work / "truncated.fxr")
    truncated.write_bytes(raw[: len(raw) // 2])
    os.chmod(truncated, 0o600)
    with pytest.raises(ArchiveError):
        verify_archive(truncated, source)
    trailing = _copy_archive(archive_path, work / "trailing.fxr")
    trailing.write_bytes(raw + b"\x00")
    os.chmod(trailing, 0o600)
    with pytest.raises(TamperError):
        verify_archive(trailing, source)

    # Start fresh target container (same role/db names, different random password, no host port)
    target_password = secrets.token_urlsafe(24)
    target_ep, target_info = pg_stack["start_container"](f"fxrec-test-dst-{pg_stack['tag']}", target_password)
    assert target_info["running"] is True
    target_pw_file = _write_password_file(work / "target-pass.txt", target_ep.password)
    rc, out, err = _run_cli(
        [
            "target-id",
            "--pg-container",
            target_ep.container,
            "--pg-database",
            target_ep.database,
            "--pg-user",
            target_ep.user,
            "--pg-password-file",
            str(target_pw_file),
            "--run-id",
            pg_stack["run_id"],
        ]
    )
    assert rc == 0, err
    target_identity = json.loads(out)
    fingerprint = target_identity["fingerprint"]
    assert len(fingerprint) == 64
    allow_marker = work / "allow.txt"
    write_allow_marker(allow_marker, fingerprint)
    wrong_marker = work / "wrong-allow.txt"
    write_allow_marker(wrong_marker, "0" * 64)

    pg_restore_args = [
        "--pg-container",
        target_ep.container,
        "--pg-database",
        target_ep.database,
        "--pg-user",
        target_ep.user,
        "--pg-password-file",
        str(target_pw_file),
        "--run-id",
        pg_stack["run_id"],
    ]
    # Partial archive rejected for production full restore/OTA without explicit drill override.
    files_partial_blocked = work / "partial-blocked"
    rc, out, err = _run_cli(
        [
            "restore",
            "--archive",
            str(archive_path),
            "--key-file",
            str(key_file),
            "--allow-marker-file",
            str(allow_marker),
            "--files-target-dir",
            str(files_partial_blocked),
            *pg_restore_args,
        ]
    )
    assert rc != 0 and out == ""
    assert "partial" in err.lower() and "--allow-partial-drill" in err
    assert not files_partial_blocked.exists()
    check_target_fresh(target_ep)
    # Guard rejections: missing/wrong marker, tampered/wrong-key archive, --clean unsupported
    rc, _, _ = _run_cli(
        [
            "restore",
            "--archive",
            str(archive_path),
            "--key-file",
            str(key_file),
            "--allow-partial-drill",
            *pg_restore_args,
        ]
    )
    assert rc != 0
    check_target_fresh(target_ep)
    rc, _, _ = _run_cli(
        [
            "restore",
            "--archive",
            str(archive_path),
            "--key-file",
            str(key_file),
            "--allow-partial-drill",
            "--allow-marker-file",
            str(wrong_marker),
            *pg_restore_args,
        ]
    )
    assert rc != 0
    check_target_fresh(target_ep)
    rc, _, _ = _run_cli(
        [
            "restore",
            "--archive",
            str(tampered),
            "--key-file",
            str(key_file),
            "--allow-partial-drill",
            "--allow-marker-file",
            str(allow_marker),
            *pg_restore_args,
        ]
    )
    assert rc != 0
    check_target_fresh(target_ep)
    rc, _, _ = _run_cli(
        [
            "restore",
            "--archive",
            str(archive_path),
            "--key-file",
            str(other_key),
            "--allow-partial-drill",
            "--allow-marker-file",
            str(allow_marker),
            *pg_restore_args,
        ]
    )
    assert rc != 0
    check_target_fresh(target_ep)
    with pytest.raises(SystemExit):
        _run_cli(
            [
                "restore",
                "--archive",
                str(archive_path),
                "--key-file",
                str(key_file),
                "--clean",
                "--allow-partial-drill",
                "--allow-marker-file",
                str(allow_marker),
                *pg_restore_args,
            ]
        )

    # Failed pg_restore (valid encryption/manifest but invalid dump bytes) must roll back target
    invalid_dump_archive = work / "invalid-dump.fxr"
    source_verification = m["components"]["postgres"]["verification"]
    with ArchiveWriter(invalid_dump_archive, key_source=source, chunk_size=64) as writer:
        writer.add_file_stream("postgres/database.dump", [b"NOT A VALID PG_DUMP"], component="postgres")
        writer.finish(
            components={
                "postgres": {
                    "status": "BACKED_UP",
                    "reason": None,
                    "files": ["postgres/database.dump"],
                    "verification": source_verification,
                }
            },
            source={"targets": {}},
            restore={
                "compatibility": {
                    "min_archive_version": ARCHIVE_VERSION,
                    "postgres_major": 17,
                    "fresh_target_required": True,
                    "clean_supported": False,
                }
            },
            allow_partial=True,
        )
    rc, out, err = _run_cli(
        [
            "restore",
            "--archive",
            str(invalid_dump_archive),
            "--key-file",
            str(key_file),
            "--allow-partial-drill",
            "--allow-marker-file",
            str(allow_marker),
            *pg_restore_args,
        ]
    )
    assert rc != 0
    assert out == ""
    check_target_fresh(target_ep)

    # Successful real restore (PostgreSQL streamed directly + file components extracted fresh)
    files_target = work / "restore-files"
    rc, out, err = _run_cli(
        [
            "restore",
            "--archive",
            str(archive_path),
            "--key-file",
            str(key_file),
            "--allow-partial-drill",
            "--allow-marker-file",
            str(allow_marker),
            "--files-target-dir",
            str(files_target),
            *pg_restore_args,
        ]
    )
    assert rc == 0, err
    assert ep.password not in out and ep.password not in err
    assert target_ep.password not in out and target_ep.password not in err
    restore_report = json.loads(out)
    assert restore_report["status"] == "ok"
    assert restore_report["completeness"] == "partial"
    assert restore_report["drill_partial_override"] is True
    assert restore_report["restored"]["postgres"]["verification_matched"] is True
    assert restore_report["restored"]["postgres"]["clean_used"] is False
    assert restore_report["restored"]["files"]["components"] == ["config_identity", "spool"]
    assert restore_report["not_restored"]["tdengine"]["status"] == "NOT_APPLICABLE"
    assert restore_report["not_restored"]["rmq"]["status"] == "NOT_APPLICABLE"

    # Semantic verification: schema/roles/table rows+checksums match manifest exactly
    target_verification = collect_pg_verification(target_ep)
    compare_pg_verification(source_verification, target_verification)
    assert psql_scalar(target_ep, "SELECT count(*)::text FROM app.observations;") == "3"
    assert psql_scalar(target_ep, "SELECT count(*)::text FROM public.tenants;") == "2"
    assert psql_scalar(target_ep, "SELECT name FROM public.tenants ORDER BY name LIMIT 1;") == "Alpha"
    assert psql_scalar(target_ep, "SELECT count(*)::text FROM public.tenant_names;") == "2"

    # File components restored fresh, owner-only, no postgres dump spilled to disk
    assert not (files_target / "postgres").exists()
    assert stat.S_IMODE(os.lstat(files_target).st_mode) == 0o700
    restored_spool = files_target / "spool" / "spool.sqlite"
    assert stat.S_IMODE(os.lstat(restored_spool).st_mode) == 0o600
    rconn = sqlite3.connect(f"file:{restored_spool}?mode=ro", uri=True)
    try:
        rows = rconn.execute("SELECT event_uid, payload, state FROM spool ORDER BY seq").fetchall()
    finally:
        rconn.close()
    assert [r[0] for r in rows] == ["uid-1", "uid-2", "uid-3", "uid-4"]
    assert all(b"INTEGRATION-SPOOL-CANARY" in r[1] for r in rows)
    restored_cfg = files_target / "config_identity" / "identity.json"
    assert stat.S_IMODE(os.lstat(restored_cfg).st_mode) == 0o600
    assert json.loads(restored_cfg.read_text(encoding="utf-8"))["node_id"] == "integration-node"
    assert (files_target / "config_identity" / "tls" / "cert.pem").read_bytes().startswith(b"-----BEGIN CERTIFICATE-----")

    # No overwrite: second restore to non-fresh target rejected; files dir not created
    files_target2 = work / "restore-files-2"
    rc, _, _ = _run_cli(
        [
            "restore",
            "--archive",
            str(archive_path),
            "--key-file",
            str(key_file),
            "--allow-partial-drill",
            "--allow-marker-file",
            str(allow_marker),
            "--files-target-dir",
            str(files_target2),
            *pg_restore_args,
        ]
    )
    assert rc != 0
    assert not files_target2.exists()
    assert psql_scalar(target_ep, "SELECT count(*)::text FROM app.observations;") == "3"
    verified.close()

    # Guard refuses production names without contacting Docker
    with pytest.raises(GuardError):
        assert_synthetic_container("dangtai-iiot-platform")
    with pytest.raises(GuardError):
        assert_synthetic_container("dangtai-iiot-postgres")
