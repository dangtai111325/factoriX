"""Offline tests for owner-private TDengine logical staging archives (no Docker/engine restore)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import stat
from pathlib import Path

import pytest

from tools.recovery import cli as recovery_cli
from tools.recovery.adapters import (
    MAX_TD_LOGICAL_STAGING_BYTES,
    MAX_TD_LOGICAL_STAGING_DEPTH,
    TdengineLogicalDumpAdapter,
    extract_tdengine_logical_staging,
)
from tools.recovery.archive import ArchiveWriter, verify_archive
from tools.recovery.errors import FileSafetyError, GuardError, ManifestError, TamperError
from tools.recovery.keys import generate_key_file, load_key_source


DB = "fxrec_src_abc12345"


def _private_dir(base: Path, name: str) -> Path:
    d = base / name
    os.mkdir(d, 0o700)
    os.chmod(d, 0o700)
    return d


def _key(out: Path) -> Path:
    key = out / "key.hex"
    generate_key_file(key)
    return key


def _stage_tree(tmp_path: Path, *, db: str = DB, name: str = "dump") -> tuple[Path, Path]:
    root = _private_dir(tmp_path, name)
    (root / "backup.log").write_bytes(b"VENDOR-LOG-MUST-NOT-BE-ARCHIVED")
    os.chmod(root / "backup.log", 0o600)
    dbdir = _private_dir(root, db)
    files = {
        "backup_complete.flag": b"",
        "db.sql": b"CREATE DATABASE fxrec_src_abc12345;\n",
        "stb.sql": b"CREATE STABLE meters (ts TIMESTAMP, val DOUBLE) TAGS (site VARCHAR(16));\n",
        "meters.csv": b"timestamp,val,site\n1700000000000,12.5,plant-a\n",
        "meters_data0/d1.dat": bytes(range(32)),
        "meters_data0/d2.dat": b"SYNTHETIC-TAIN-PAYLOAD" * 4,
        "tags/meters_data1.dat": b"SYNTHETIC-TAG-PAYLOAD" * 3,
    }
    for rel, data in files.items():
        parts = rel.split("/")
        parent = dbdir
        for part in parts[:-1]:
            candidate = parent / part
            if not candidate.exists():
                _private_dir(parent, part)
            parent = candidate
        target = parent / parts[-1]
        target.write_bytes(data)
        os.chmod(target, 0o600)
    return root, dbdir


def _make_archive(tmp_path: Path, root: Path, db: str = DB) -> tuple[Path, Path, dict]:
    out = _private_dir(tmp_path, "archive-out")
    key_path = _key(out)
    archive = out / "td-logical.fxr"
    source = load_key_source(key_file=key_path)
    adapter = TdengineLogicalDumpAdapter(root, db)
    with ArchiveWriter(archive, key_source=source) as writer:
        component, target = adapter.backup(writer)
        manifest = writer.finish(
            components={"tdengine": component},
            source={"targets": {"tdengine": target}},
            cutoff={"kind": "logical_staging_read"},
            allow_partial=True,
        )
    return archive, key_path, manifest


def test_tdengine_logical_staging_archives_and_extracts_exact_bytes(tmp_path: Path) -> None:
    root, dbdir = _stage_tree(tmp_path)
    archive, key_path, manifest = _make_archive(tmp_path, root)
    assert manifest["completeness"] == "partial"
    assert manifest["scope"]["mode"] == "drill_subset"
    assert manifest["components"]["tdengine"]["status"] == "BACKED_UP"
    assert manifest["components"]["tdengine"]["details"]["type"] == "tdengine-logical-staging"
    assert manifest["components"]["tdengine"]["details"]["engine_restore_supported"] is False
    paths = manifest["components"]["tdengine"]["files"]
    assert all(p.startswith(f"tdengine/{DB}/") for p in paths)
    assert not any("backup.log" in p for p in paths)
    assert f"tdengine/{DB}/backup_complete.flag" in paths
    source = load_key_source(key_file=key_path)
    verified = verify_archive(archive, source)
    try:
        dest = tmp_path / "extract-target"
        result = extract_tdengine_logical_staging(verified, dest)
        assert result["extracted"] is True
        assert result["engine_restored"] is False
        assert result["staged_files"] == len(paths)
        for rel_path in paths:
            src = dbdir / rel_path[len(f"tdengine/{DB}/"):]
            dst = dest / rel_path
            assert dst.read_bytes() == src.read_bytes()
        assert not (dest / "backup.log").exists()
        assert not (dest / f"tdengine/{DB}/backup.log").exists()
        with pytest.raises(ManifestError):
            from tools.recovery.manifest import require_complete_archive

            require_complete_archive(verified.manifest)
    finally:
        verified.close()


def test_tdengine_logical_staging_rejects_incomplete_unsafe_and_oversized_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = _private_dir(tmp_path, "neg-out")
    key_path = _key(out)
    source = load_key_source(key_file=key_path)

    def attempt(root: Path) -> tuple[dict, dict]:
        archive = out / f"neg-{hash(str(root)) & 0xffffffff}.fxr"
        with ArchiveWriter(archive, key_source=source) as writer:
            component, target = TdengineLogicalDumpAdapter(root, DB).backup(writer)
            manifest = writer.finish(
                components={"tdengine": component},
                source={"targets": {"tdengine": target}},
                allow_partial=True,
            )
            return manifest, target

    for case in ("missing_marker", "empty_schema", "symlink", "hardlink", "file_mode", "dir_mode", "size", "count", "depth"):
        root, dbdir = _stage_tree(tmp_path, name=f"bad-{case}")
        if case == "missing_marker":
            os.unlink(dbdir / "backup_complete.flag")
        elif case == "empty_schema":
            (dbdir / "db.sql").write_bytes(b"")
        elif case == "symlink":
            os.symlink("db.sql", dbdir / "link.dat")
        elif case == "hardlink":
            os.link(dbdir / "db.sql", dbdir / "hardlink.dat")
        elif case == "file_mode":
            os.chmod(dbdir / "db.sql", 0o644)
        elif case == "dir_mode":
            os.chmod(dbdir / "meters_data0", 0o755)
        elif case == "size":
            with pytest.raises(FileSafetyError):
                with ArchiveWriter(out / "size.fxr", key_source=source) as writer:
                    TdengineLogicalDumpAdapter(root, DB, max_total_bytes=4).backup(writer)
            continue
        elif case == "count":
            with pytest.raises(FileSafetyError):
                with ArchiveWriter(out / "count.fxr", key_source=source) as writer:
                    TdengineLogicalDumpAdapter(root, DB, max_files=2).backup(writer)
            continue
        elif case == "depth":
            with pytest.raises(FileSafetyError):
                with ArchiveWriter(out / "depth.fxr", key_source=source) as writer:
                    TdengineLogicalDumpAdapter(root, DB, max_depth=1).backup(writer)
            continue
        with pytest.raises(FileSafetyError):
            attempt(root)

    with pytest.raises(GuardError):
        TdengineLogicalDumpAdapter(tmp_path, "../bad")
    with pytest.raises(GuardError):
        TdengineLogicalDumpAdapter(tmp_path, "Upper-Case")

    root, dbdir = _stage_tree(tmp_path, name="tamper-source")
    archive, key_path, _manifest = _make_archive(tmp_path, root)
    tampered = bytearray(archive.read_bytes())
    tampered[-3] ^= 0x01
    bad_archive = tmp_path / "tampered.fxr"
    bad_archive.write_bytes(bytes(tampered))
    os.chmod(bad_archive, 0o600)
    with pytest.raises(TamperError):
        verify_archive(bad_archive, load_key_source(key_file=key_path))

    # Same-size change between staging scan and stream raises before anything is published.
    root, dbdir = _stage_tree(tmp_path, name="size-change")
    original_add = ArchiveWriter.add_file_stream
    changed = {"done": False}

    def mutating_add(self, rel_path, chunks, *, component, hasher=None):
        if not changed["done"] and rel_path.endswith("d1.dat"):
            data = (dbdir / "meters_data0" / "d1.dat").read_bytes()
            mutated = dbdir / "meters_data0" / "d1.dat"
            mutated.write_bytes(bytes([data[0] ^ 0xff]) + data[1:])
            os.chmod(mutated, 0o600)
            st = mutated.stat()
            os.utime(mutated, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
            changed["done"] = True
        return original_add(self, rel_path, chunks, component=component, hasher=hasher)

    monkeypatch.setattr(ArchiveWriter, "add_file_stream", mutating_add)
    with pytest.raises(FileSafetyError):
        attempt(root)


def test_tdengine_logical_cli_partial_archive_and_explicit_extract(tmp_path: Path) -> None:
    root, dbdir = _stage_tree(tmp_path)
    out = _private_dir(tmp_path, "cli-out")
    key_path = _key(out)
    archive = out / "cli.fxr"

    def run(argv: list[str]) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            rc = recovery_cli.main(argv)
        return rc, stdout.getvalue(), stderr.getvalue()

    # Paired flags required and mismatch creates no archive/output.
    rc, stdout, stderr = run([
        "backup", "--archive", str(archive), "--key-file", str(key_path),
        "--tdengine-dump-dir", str(root), "--drill-subset",
    ])
    assert rc != 0 and stdout == "" and not archive.exists()
    assert "supplied together" in stderr
    rc, stdout, stderr = run([
        "backup", "--archive", str(archive), "--key-file", str(key_path),
        "--tdengine-database", DB, "--drill-subset",
    ])
    assert rc != 0 and stdout == "" and not archive.exists()

    rc, stdout, stderr = run([
        "backup", "--archive", str(archive), "--key-file", str(key_path),
        "--tdengine-dump-dir", str(root), "--tdengine-database", DB, "--drill-subset",
    ])
    assert rc == 0, stderr
    parsed = json.loads(stdout)
    assert parsed["status"] == "ok"
    assert parsed["manifest"]["completeness"] == "partial"
    assert archive.exists()

    dest_no_flag = tmp_path / "no-flag-dest"
    rc, stdout, _stderr = run([
        "restore", "--archive", str(archive), "--key-file", str(key_path),
        "--files-target-dir", str(dest_no_flag), "--tdengine-dump-only",
    ])
    assert rc != 0 and not dest_no_flag.exists()
    rc, stdout, _stderr = run([
        "restore", "--archive", str(archive), "--key-file", str(key_path),
        "--files-target-dir", str(dest_no_flag), "--allow-partial-drill",
    ])
    assert rc != 0 and not dest_no_flag.exists()
    rc, stdout, _stderr = run([
        "restore", "--archive", str(archive), "--key-file", str(key_path),
        "--allow-partial-drill", "--tdengine-dump-only",
    ])
    assert rc != 0
    rc, stdout, _stderr = run([
        "verify", "--archive", str(archive), "--key-file", str(key_path), "--require-complete",
    ])
    assert rc != 0

    dest = tmp_path / "cli-extract"
    rc, stdout, stderr = run([
        "restore", "--archive", str(archive), "--key-file", str(key_path),
        "--files-target-dir", str(dest), "--allow-partial-drill", "--tdengine-dump-only",
    ])
    assert rc == 0, stderr
    parsed = json.loads(stdout)
    assert parsed["engine_restored"] is False
    assert parsed["staged_files"] == 7
    assert parsed["restored"]["tdengine_staging"]["engine_restored"] is False
    for rel in ("backup_complete.flag", "db.sql", "stb.sql", "meters_data0/d1.dat", "tags/meters_data1.dat"):
        src = dbdir / rel
        dst = dest / f"tdengine/{DB}/{rel}"
        assert dst.read_bytes() == src.read_bytes()
    assert not (dest / f"tdengine/{DB}/backup.log").exists()
