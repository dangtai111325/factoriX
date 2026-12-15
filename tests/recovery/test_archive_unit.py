"""Offline unit tests for keys, encryption archive format, manifest and guarded file extraction."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
from pathlib import Path

import pytest

from tools.recovery import archive, keys, manifest
from tools.recovery.archive import ArchiveLimits, ArchiveWriter, extract_archive, scan_archive, verify_archive
from tools.recovery.errors import (
    ArchiveError,
    FileSafetyError,
    GuardError,
    KeyFileError,
    ManifestError,
    TamperError,
    TruncatedArchiveError,
    WrongKeyError,
)
from tools.recovery.keys import KeySource, generate_key_file, load_key_file, load_key_source, load_passphrase_file

ROOT = Path(__file__).resolve().parents[2]


def _private_dir(base: Path, name: str) -> Path:
    d = base / name
    os.mkdir(d, 0o700)
    return d


def _key_source(dirpath: Path, name: str = "key.hex") -> tuple[Path, KeySource]:
    path = dirpath / name
    generate_key_file(path)
    return path, load_key_source(key_file=path)


def _component_for_files(files: dict[str, bytes], component: str) -> dict:
    return {
        "status": "BACKED_UP",
        "reason": None,
        "files": [f"spool/{name}" for name in files] if component == "spool" else [],
    }


def _write_archive(
    dirpath: Path,
    key_source: KeySource,
    files: list[tuple[str, str, bytes]],
    *,
    chunk_size: int = 64,
    limits: ArchiveLimits = archive.DEFAULT_LIMITS,
    source: dict | None = None,
    restore: dict | None = None,
    cutoff: dict | None = None,
):
    archive_path = dirpath / f"backup-{os.urandom(4).hex()}.fxr"
    components: dict[str, dict] = {}
    with ArchiveWriter(archive_path, key_source=key_source, chunk_size=chunk_size, limits=limits) as writer:
        for rel, component, data in files:
            writer.add_file_stream(rel, [data], component=component)
            entry = components.setdefault(component, {"status": "BACKED_UP", "reason": None, "files": []})
            entry["files"].append(rel)
        m = writer.finish(
            components=components,
            source=source
            or {
                "targets": {
                    "postgres": {"identity_sha256": "a" * 64, "redacted": True},
                }
            },
            restore=restore,
            cutoff=cutoff or {"started_at": "2026-01-01T00:00:00Z", "completed_at": "2026-01-01T00:00:01Z"},
        )
    return archive_path, m


def test_key_generation_load_and_permissions(tmp_path: Path) -> None:
    d = _private_dir(tmp_path, "keys")
    key_path = d / "key.hex"
    generate_key_file(key_path)
    st = os.lstat(key_path)
    assert stat.S_IMODE(st.st_mode) == 0o600
    raw = key_path.read_text(encoding="ascii").strip()
    assert len(raw) == 64
    assert len(bytes.fromhex(raw)) == 32
    assert load_key_file(key_path) == bytes.fromhex(raw)
    source = load_key_source(key_file=key_path)
    assert source.kind == "key"
    assert "secret" not in repr(source).lower() or raw not in repr(source)
    # raw 32-byte key file accepted
    raw_path = d / "raw.key"
    raw_bytes = os.urandom(32)
    fd = os.open(raw_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, raw_bytes)
    os.close(fd)
    assert load_key_file(raw_path) == raw_bytes
    # overwrite refused
    with pytest.raises(FileSafetyError):
        generate_key_file(key_path)


def test_key_file_security_guards(tmp_path: Path) -> None:
    d = _private_dir(tmp_path, "keys")
    target = d / "real.key"
    generate_key_file(target)
    link = d / "link.key"
    os.symlink(target, link)
    with pytest.raises(FileSafetyError):
        load_key_file(link)
    loose = d / "loose.key"
    generate_key_file(loose)
    os.chmod(loose, 0o644)
    with pytest.raises(FileSafetyError):
        load_key_file(loose)
    bad = d / "bad.key"
    bad.write_text("not a key\n", encoding="ascii")
    os.chmod(bad, 0o600)
    with pytest.raises(KeyFileError):
        load_key_file(bad)
    with pytest.raises(KeyFileError):
        load_key_source()
    with pytest.raises(KeyFileError):
        load_key_source(key_file=target, passphrase_file=bad)


def test_archive_roundtrip_streaming_chunks_and_modes(tmp_path: Path) -> None:
    out = _private_dir(tmp_path, "out")
    key_path, source = _key_source(out)
    payload_a = os.urandom(2500)
    payload_b = ("unicode-данные-" * 50).encode("utf-8")
    payload_empty = b""
    archive_path, written_manifest = _write_archive(
        out,
        source,
        [
            ("spool/a.bin", "spool", payload_a),
            ("config_identity/b.txt", "config_identity", payload_b),
            ("config_identity/empty.txt", "config_identity", payload_empty),
        ],
        chunk_size=64,
    )
    assert stat.S_IMODE(os.lstat(archive_path).st_mode) == 0o600
    verified = verify_archive(archive_path, source)
    files = {f["path"]: f for f in verified.manifest["files"]}
    assert files["spool/a.bin"]["size"] == len(payload_a)
    assert files["spool/a.bin"]["sha256"] == hashlib.sha256(payload_a).hexdigest()
    assert files["config_identity/empty.txt"]["size"] == 0
    assert verified.manifest["backup_id"] == written_manifest["backup_id"]
    assert set(verified.manifest["components"]) == set(manifest.COMPONENT_KEYS)
    assert verified.manifest["components"]["tdengine"]["status"] == "NOT_APPLICABLE"
    assert verified.manifest["components"]["rmq"]["reason"]
    # no plaintext leak in archive bytes
    canary = b"FACTORIX-RECOVERY-CANARY-" + b"X" * 16
    archive_canary, _ = _write_archive(out, source, [("spool/c.bin", "spool", canary)], chunk_size=64)
    raw_archive = archive_canary.read_bytes()
    assert canary not in raw_archive
    assert b"config_identity/b.txt" not in raw_archive
    # extraction owner-only and no overwrite
    dest = tmp_path / "restore-dir"
    extract_archive(archive_path, source, dest)
    assert stat.S_IMODE(os.lstat(dest).st_mode) == 0o700
    assert (dest / "spool/a.bin").read_bytes() == payload_a
    assert (dest / "config_identity/b.txt").read_bytes() == payload_b
    assert (dest / "config_identity/empty.txt").read_bytes() == b""
    for p in (dest / "spool/a.bin", dest / "config_identity/b.txt", dest / "config_identity/empty.txt"):
        assert stat.S_IMODE(os.lstat(p).st_mode) == 0o600
    subdir = dest / "spool"
    assert stat.S_IMODE(os.lstat(subdir).st_mode) == 0o700
    with pytest.raises(GuardError):
        extract_archive(archive_path, source, dest)
    # component filter
    dest2 = tmp_path / "restore-only-config"
    extract_archive(archive_path, source, dest2, components={"config_identity"})
    assert (dest2 / "config_identity/b.txt").exists()
    assert not (dest2 / "spool").exists()
    # per-file streaming API
    chunks = list(verified.iter_file("spool/a.bin"))
    assert b"".join(chunks) == payload_a


def test_archive_wrong_key_passphrase_and_kdf(tmp_path: Path) -> None:
    out = _private_dir(tmp_path, "out")
    key_path, source = _key_source(out)
    archive_path, _ = _write_archive(out, source, [("spool/x", "spool", b"secret payload")])
    other_key_path = out / "other.hex"
    generate_key_file(other_key_path)
    other_source = load_key_source(key_file=other_key_path)
    with pytest.raises(WrongKeyError):
        verify_archive(archive_path, other_source)
    with pytest.raises(KeyFileError):
        verify_archive(archive_path, KeySource("passphrase", b"pw"))
    # scrypt passphrase archive
    pass_file = out / "pass.txt"
    fd = os.open(pass_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, b"correct horse battery staple\n")
    os.close(fd)
    pass_source = load_key_source(passphrase_file=pass_file)
    assert len(load_passphrase_file(pass_file)) > 0
    pa_path, _ = _write_archive(out, pass_source, [("spool/y", "spool", b"passphrase payload")])
    verified = verify_archive(pa_path, pass_source)
    assert verified.header["kdf"]["name"] == "scrypt"
    assert verified.header["kdf"]["n"] == keys.SCRYPT_N
    wrong_pass = out / "wrong-pass.txt"
    fd = os.open(wrong_pass, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, b"wrong passphrase\n")
    os.close(fd)
    with pytest.raises(WrongKeyError):
        verify_archive(pa_path, load_key_source(passphrase_file=wrong_pass))
    with pytest.raises(KeyFileError):
        verify_archive(pa_path, source)
    # scrypt parameter bounds
    bad = {"name": "scrypt", "salt": "AAAAAAAAAAAAAAAAAAAAAA==", "n": 2**30, "r": 8, "p": 1}
    with pytest.raises(ArchiveError):
        keys.validate_kdf_config(bad)
    bad2 = {"name": "scrypt", "salt": "AAAA", "n": 2**15, "r": 8, "p": 1}
    with pytest.raises(ArchiveError):
        keys.validate_kdf_config(bad2)


def test_archive_tamper_truncation_trailing(tmp_path: Path) -> None:
    out = _private_dir(tmp_path, "out")
    key_path, source = _key_source(out)
    archive_path, _ = _write_archive(
        out,
        source,
        [("spool/a.bin", "spool", os.urandom(400)), ("spool/b.bin", "spool", os.urandom(300))],
        chunk_size=64,
    )
    data = archive_path.read_bytes()

    def _copy_with(raw: bytes, name: str) -> Path:
        p = out / name
        p.write_bytes(raw)
        os.chmod(p, 0o600)
        return p

    # tamper header magic
    with pytest.raises(ArchiveError):
        scan_archive(_copy_with(b"XXXX" + data[4:], "badmagic.fxr"), source)
    # tamper header JSON (version/cipher/etc)
    with pytest.raises(ArchiveError):
        scan_archive(_copy_with(data[:9] + b"\x02" + data[10:], "badversion.fxr"), source)
    # tamper ciphertext bytes in data and trailer
    mid = len(data) // 2
    tampered = bytearray(data)
    tampered[mid] ^= 0x01
    with pytest.raises(TamperError):
        verify_archive(_copy_with(bytes(tampered), "tamper-mid.fxr"), source)
    tampered_last = bytearray(data)
    tampered_last[-1] ^= 0x01
    with pytest.raises(TamperError):
        verify_archive(_copy_with(bytes(tampered_last), "tamper-last.fxr"), source)
    # truncated at various points
    for cut in (0, 3, 13, 60, len(data) // 2, len(data) - 1):
        p = _copy_with(data[:cut], f"trunc-{cut}.fxr")
        with pytest.raises((TruncatedArchiveError, TamperError, ArchiveError)):
            verify_archive(p, source)
    # trailing bytes
    with pytest.raises(TamperError):
        verify_archive(_copy_with(data + b"\x00", "trailing.fxr"), source)
    # archive permissions enforced
    loose = _copy_with(data, "loose.fxr")
    os.chmod(loose, 0o644)
    with pytest.raises(FileSafetyError):
        verify_archive(loose, source)


def test_archive_size_bounds_and_symlink_refusal(tmp_path: Path) -> None:
    out = _private_dir(tmp_path, "out")
    key_path, source = _key_source(out)
    small = ArchiveLimits(max_total_plaintext_bytes=10, max_manifest_bytes=1024, max_archive_bytes=1024 * 1024)
    with pytest.raises(ManifestError):
        _write_archive(out, source, [("spool/big", "spool", b"0123456789ABCDEF")], limits=small)
    # failed writer leaves no archive behind
    assert not list(out.glob("backup-*.fxr"))
    assert not list(out.glob(".*.tmp.*"))
    # manifest bound
    tight_manifest = ArchiveLimits(max_manifest_bytes=16, max_total_plaintext_bytes=1024 * 1024)
    with pytest.raises(ManifestError):
        _write_archive(out, source, [("spool/x", "spool", b"a")], limits=tight_manifest)
    # reader bound
    ok_path, _ = _write_archive(out, source, [("spool/x", "spool", b"0123456789")])
    with pytest.raises(ArchiveError):
        verify_archive(ok_path, source, limits=ArchiveLimits(max_total_plaintext_bytes=5))
    # symlink output refused
    symlink_out = out / "link.fxr"
    os.symlink(out / "elsewhere.fxr", symlink_out)
    with pytest.raises(FileSafetyError):
        ArchiveWriter(symlink_out, key_source=source)
    # non-private output directory refused
    loose_dir = tmp_path / "loose-dir"
    os.mkdir(loose_dir, 0o755)
    with pytest.raises(FileSafetyError):
        ArchiveWriter(loose_dir / "a.fxr", key_source=source)
    # symlink restore target refused
    target_dir = tmp_path / "target-dir"
    os.mkdir(target_dir, 0o700)
    link_target = tmp_path / "link-restore"
    os.symlink(target_dir, link_target)
    with pytest.raises(FileSafetyError):
        extract_archive(ok_path, source, link_target)


def test_manifest_validation_components_and_redaction(tmp_path: Path) -> None:
    out = _private_dir(tmp_path, "out")
    key_path, source = _key_source(out)
    archive_path, _ = _write_archive(
        out,
        source,
        [("spool/spool.sqlite", "spool", b"sqlite")],
        source={"targets": {"postgres": {"identity_sha256": "b" * 64, "redacted": True}}},
    )
    verified = verify_archive(archive_path, source)
    m = verified.manifest
    assert m["truthful_limitations"]
    joined = " ".join(m["truthful_limitations"]).lower()
    assert "key custody" in joined
    assert "no transparent database encryption" in joined
    assert m["restore"]["compatibility"]["fresh_target_required"] is True
    assert m["restore"]["compatibility"]["clean_supported"] is False
    assert set(m["components"]) == set(manifest.COMPONENT_KEYS)
    # manifest must not contain secret key or raw source path
    assert key_path.read_text().strip() not in str(m)
    assert str(archive_path.parent) not in str(m)
    # missing component / missing reason rejected
    broken = dict(m)
    broken["components"] = {k: v for k, v in m["components"].items() if k != "rmq"}
    with pytest.raises(ManifestError):
        manifest.validate_manifest(broken)
    broken2 = json_clone = __import__("copy").deepcopy(m)
    broken2["components"]["rmq"] = {"status": "NOT_APPLICABLE", "reason": "", "files": []}
    with pytest.raises(ManifestError):
        manifest.validate_manifest(broken2)
    broken3 = __import__("copy").deepcopy(m)
    broken3["files"][0]["path"] = "../escape"
    with pytest.raises(Exception):
        manifest.validate_manifest(broken3)
    broken4 = __import__("copy").deepcopy(m)
    broken4["truthful_limitations"] = ["archive is safe"]
    with pytest.raises(ManifestError):
        manifest.validate_manifest(broken4)


def test_manifest_validation_rejects_traversal_files(tmp_path: Path) -> None:
    out = _private_dir(tmp_path, "out")
    key_path, source = _key_source(out)
    # add_file_stream validates paths before writing
    with ArchiveWriter(out / "x.fxr", key_source=source) as writer:
        with pytest.raises(FileSafetyError):
            writer.add_file_stream("../escape", [b"x"], component="spool")
        with pytest.raises(FileSafetyError):
            writer.add_file_stream("/abs", [b"x"], component="spool")
        with pytest.raises(FileSafetyError):
            writer.add_file_stream("a//b", [b"x"], component="spool")
        with pytest.raises(ManifestError):
            writer.add_file_stream("spool/unknown.txt", [b"x"], component="unknown")
