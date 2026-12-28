"""Offline unit tests for keys, encryption archive format, manifest and guarded file extraction."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import shutil
import stat
from pathlib import Path

import pytest

from tools.recovery import archive, keys, manifest
from tools.recovery.archive import (
    ArchiveLimits,
    ArchiveWriter,
    extract_archive,
    extract_verified,
    scan_archive,
    verify_archive,
    verify_file_hashes,
)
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
from tools.recovery.manifest import require_complete_archive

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
    allow_partial: bool = True,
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
            allow_partial=allow_partial,
        )
    return archive_path, m


def _parse_archive_header(path: Path) -> tuple[dict, bytes, bytes]:
    raw = path.read_bytes()
    magic, version, header_len = archive.HEADER_PREFIX.unpack_from(raw, 0)
    assert magic == archive.MAGIC
    header_bytes = raw[archive.HEADER_PREFIX.size : archive.HEADER_PREFIX.size + header_len]
    header = json.loads(header_bytes.decode("utf-8"))
    body = raw[archive.HEADER_PREFIX.size + header_len :]
    return header, header_bytes, body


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
    # tamper header version byte to an unknown version
    with pytest.raises(ArchiveError):
        scan_archive(_copy_with(data[:9] + b"\x03" + data[10:], "badversion.fxr"), source)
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
    assert m["completeness"] == "partial"
    assert m["scope"]["mode"] == "drill_subset"
    assert m["scope"]["explicit"] is True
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


def test_v2_per_archive_salt_hkdf_distinct_and_salt_tamper(tmp_path: Path) -> None:
    out = _private_dir(tmp_path, "out")
    _key_path, source = _key_source(out)
    payload = b"identical payload " * 100
    a_path, _ = _write_archive(out, source, [("spool/same.bin", "spool", payload)], chunk_size=64)
    b_path, _ = _write_archive(out, source, [("spool/same.bin", "spool", payload)], chunk_size=64)
    h1, _hb1, body1 = _parse_archive_header(a_path)
    h2, _hb2, body2 = _parse_archive_header(b_path)
    magic, version, _ = archive.HEADER_PREFIX.unpack_from(a_path.read_bytes(), 0)
    assert magic == archive.MAGIC and version == 2
    assert h1["archive_version"] == 2 and h2["archive_version"] == 2
    salt1 = base64.b64decode(h1["archive_salt"], validate=True)
    salt2 = base64.b64decode(h2["archive_salt"], validate=True)
    assert len(salt1) == 32 and len(salt2) == 32
    assert salt1 != salt2
    key1 = keys.derive_archive_key(source, h1["kdf"], salt1)
    key2 = keys.derive_archive_key(source, h2["kdf"], salt2)
    assert len(key1) == 32 and len(key2) == 32
    assert key1 != key2
    # Same master key + same payload still produce different ciphertexts because per-archive key differs.
    assert body1 != body2
    assert a_path.read_bytes() != b_path.read_bytes()
    with verify_archive(a_path, source) as va:
        assert b"".join(va.iter_file("spool/same.bin")) == payload
    # Salt tamper: change the authenticated header salt and rewrite header; reader derives wrong key / AAD fails.
    h1_bad = copy.deepcopy(h1)
    h1_bad["archive_salt"] = base64.b64encode(os.urandom(32)).decode("ascii")
    bad_header = manifest.canonical_json_bytes(h1_bad)
    tampered = out / "salt-tampered.fxr"
    tampered.write_bytes(archive.HEADER_PREFIX.pack(archive.MAGIC, 2, len(bad_header)) + bad_header + body1)
    os.chmod(tampered, 0o600)
    with pytest.raises((TamperError, ArchiveError)):
        verify_archive(tampered, source)
    # Missing or malformed salt rejected by header validation.
    h1_missing = copy.deepcopy(h1)
    h1_missing.pop("archive_salt")
    missing_header = manifest.canonical_json_bytes(h1_missing)
    missing = out / "salt-missing.fxr"
    missing.write_bytes(archive.HEADER_PREFIX.pack(archive.MAGIC, 2, len(missing_header)) + missing_header + body1)
    os.chmod(missing, 0o600)
    with pytest.raises(ArchiveError):
        verify_archive(missing, source)
    h1_short = copy.deepcopy(h1)
    h1_short["archive_salt"] = base64.b64encode(os.urandom(16)).decode("ascii")
    short_header = manifest.canonical_json_bytes(h1_short)
    short = out / "salt-short.fxr"
    short.write_bytes(archive.HEADER_PREFIX.pack(archive.MAGIC, 2, len(short_header)) + short_header + body1)
    os.chmod(short, 0o600)
    with pytest.raises(ArchiveError):
        verify_archive(short, source)


def test_v1_rejected_and_unknown_versions_rejected(tmp_path: Path) -> None:
    out = _private_dir(tmp_path, "out")
    _key_path, source = _key_source(out)

    def _binary(version: int, header_obj: dict) -> Path:
        hb = manifest.canonical_json_bytes(header_obj)
        p = out / f"v{version}.fxr"
        p.write_bytes(archive.HEADER_PREFIX.pack(archive.MAGIC, version, len(hb)) + hb)
        os.chmod(p, 0o600)
        return p

    v1_header = {
        "format": "factorix-recovery-archive",
        "archive_version": 1,
        "cipher": "aes-256-gcm",
        "chunk_size": 64,
        "kdf": {"name": "none"},
        "key_id": "0" * 16,
        "backup_id": "abcdef0123456789",
        "manifest_location": "trailer",
    }
    with pytest.raises(ArchiveError) as exc_v1:
        scan_archive(_binary(1, v1_header), source)
    msg = str(exc_v1.value).lower()
    assert "version 1" in msg and "reject" in msg
    for bad_version in (0, 3, 255):
        h = dict(v1_header)
        h["archive_version"] = bad_version
        with pytest.raises(ArchiveError):
            scan_archive(_binary(bad_version, h), source)


def test_repeated_nonce_is_rejected(tmp_path: Path) -> None:
    out = _private_dir(tmp_path, "out")
    _key_path, source = _key_source(out)
    archive_path, _ = _write_archive(
        out, source, [("spool/multi.bin", "spool", os.urandom(400))], chunk_size=64
    )
    raw = bytearray(archive_path.read_bytes())
    _magic, _version, header_len = archive.HEADER_PREFIX.unpack_from(raw, 0)
    offset = archive.HEADER_PREFIX.size + header_len
    kind, _final, cipher_len = archive.RECORD_PREFIX.unpack_from(raw, offset)
    assert kind == archive.KIND_DATA
    first_nonce = bytes(raw[offset + archive.RECORD_PREFIX.size : offset + archive.RECORD_PREFIX.size + 12])
    second_offset = offset + archive.RECORD_PREFIX.size + 12 + cipher_len
    raw[second_offset + archive.RECORD_PREFIX.size : second_offset + archive.RECORD_PREFIX.size + 12] = first_nonce
    dup = out / "dup-nonce.fxr"
    dup.write_bytes(bytes(raw))
    os.chmod(dup, 0o600)
    with pytest.raises(TamperError) as exc:
        verify_archive(dup, source)
    assert "duplicate nonce" in str(exc.value).lower()


def test_completeness_scope_partial_gate_and_complete_manifest(tmp_path: Path) -> None:
    out = _private_dir(tmp_path, "out")
    _key_path, source = _key_source(out)
    # Partial archive requires explicit allow_partial; otherwise fails closed and leaves no file.
    blocked = out / "blocked.fxr"
    with ArchiveWriter(blocked, key_source=source) as writer:
        writer.add_file_stream("spool/x", [b"x"], component="spool")
        with pytest.raises(ManifestError):
            writer.finish(components={"spool": {"status": "BACKED_UP", "reason": None, "files": ["spool/x"]}})
    assert not blocked.exists()
    assert not list(out.glob(".*.tmp.*"))
    # Partial archive marked partial with explicit drill scope.
    partial_path, _ = _write_archive(out, source, [("spool/x", "spool", b"x")])
    with verify_archive(partial_path, source) as verified:
        m = verified.manifest
        assert m["completeness"] == "partial"
        assert m["scope"]["mode"] == "drill_subset"
        assert m["scope"]["explicit"] is True
        assert sorted(m["scope"]["excluded_components"]) == ["config_identity", "postgres", "rmq", "tdengine"]
        with pytest.raises(ManifestError) as exc:
            require_complete_archive(m)
        assert "partial" in str(exc.value).lower() and "production" in str(exc.value).lower()
        require_complete_archive(m, allow_partial_drill=True)
        # Forged complete/partial inconsistencies rejected.
        forged_complete = copy.deepcopy(m)
        forged_complete["completeness"] = "complete"
        with pytest.raises(ManifestError):
            manifest.validate_manifest(forged_complete)
        forged_scope = copy.deepcopy(m)
        forged_scope["scope"]["explicit"] = False
        with pytest.raises(ManifestError):
            manifest.validate_manifest(forged_scope)
    # Complete manifest requires all five components BACKED_UP with no staged placeholders.
    complete_path = out / "complete.fxr"
    complete_entries: dict[str, dict] = {}
    with ArchiveWriter(complete_path, key_source=source, chunk_size=64) as writer:
        for key in manifest.COMPONENT_KEYS:
            rel = f"{key}/file.bin"
            writer.add_file_stream(rel, [f"data-{key}".encode()], component=key)
            complete_entries[key] = {"status": "BACKED_UP", "reason": None, "files": [rel]}
        complete_manifest = writer.finish(components=complete_entries)
    assert complete_manifest["completeness"] == "complete"
    assert complete_manifest["scope"]["mode"] == "full"
    assert complete_manifest["scope"]["excluded_components"] == {}
    require_complete_archive(complete_manifest)
    with verify_archive(complete_path, source) as verified_complete:
        assert verified_complete.manifest["completeness"] == "complete"
    forged = copy.deepcopy(complete_manifest)
    forged["completeness"] = "partial"
    with pytest.raises(ManifestError):
        manifest.validate_manifest(forged)


def test_toctou_verified_descriptor_and_in_place_tamper(tmp_path: Path) -> None:
    out = _private_dir(tmp_path, "out")
    _key_path, source = _key_source(out)
    payload_a = b"A" * 300
    payload_b = b"B" * 300
    path_a, _ = _write_archive(out, source, [("spool/a.bin", "spool", payload_a)], chunk_size=64)
    path_b, _ = _write_archive(out, source, [("spool/a.bin", "spool", payload_b)], chunk_size=64)
    verified = verify_archive(path_a, source)
    try:
        # Swap the path to a different valid archive (new inode): verified descriptor still authenticates A.
        os.replace(path_b, path_a)
        extracted = tmp_path / "toctou-swap-restore"
        extract_verified(verified, extracted, components={"spool"})
        assert (extracted / "spool" / "a.bin").read_bytes() == payload_a
        assert b"".join(verified.iter_file("spool/a.bin")) == payload_a
    finally:
        verified.close()
    # In-place modification of the same inode after verification fails re-authentication before restore.
    path_c, _ = _write_archive(out, source, [("spool/c.bin", "spool", payload_a)], chunk_size=64)
    verified_c = verify_archive(path_c, source)
    try:
        raw = bytearray(path_c.read_bytes())
        raw[len(raw) // 2] ^= 0x01
        with open(path_c, "r+b") as fh:
            fh.seek(0)
            fh.write(bytes(raw))
        with pytest.raises((TamperError, ArchiveError)):
            verify_file_hashes(verified_c)
        with pytest.raises((TamperError, ArchiveError)):
            list(verified_c.iter_file("spool/c.bin"))
        dest = tmp_path / "toctou-inplace-restore"
        with pytest.raises((TamperError, ArchiveError)):
            extract_verified(verified_c, dest, components={"spool"})
        assert not dest.exists()
    finally:
        verified_c.close()


def test_staged_payload_is_included_but_cannot_authorize_full_recovery(tmp_path: Path) -> None:
    out = _private_dir(tmp_path, "staged")
    _, source = _key_source(out)
    for partial in (False, True):
        archive = out / f"sample-{partial}.fxr"
        with ArchiveWriter(archive, key_source=source) as writer:
            entries = {}
            for key in manifest.COMPONENT_KEYS:
                rel = f"{key}/data"
                writer.add_file_stream(rel, [key.encode()], component=key)
                entries[key] = {"status": "BACKED_UP", "files": [rel], "reason": None}
            entries["rmq"]["details"] = {"staged": True}
            if not partial:
                with pytest.raises(ManifestError):
                    writer.finish(components=entries)
                continue
            writer.finish(components=entries, allow_partial=True)
        with verify_archive(archive, source) as verified:
            m = verified.manifest
            assert m["scope"]["included_components"] == sorted(manifest.COMPONENT_KEYS)
            assert m["scope"]["excluded_components"] == {}
            assert b"".join(verified.iter_file("rmq/data")) == b"rmq"
            with pytest.raises(ManifestError, match="staged: rmq"):
                require_complete_archive(m)
            require_complete_archive(m, allow_partial_drill=True)
