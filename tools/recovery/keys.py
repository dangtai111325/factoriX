"""Key/passphrase file handling and scrypt KDF via maintained ``cryptography``."""

from __future__ import annotations

import base64
import hashlib
import os
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .errors import ArchiveFormatError, KeyFileError
from .fsutil import read_secure_bytes, write_new_private

KEY_BYTES = 32
MAX_KEY_FILE_BYTES = 4096
MAX_PASSPHRASE_BYTES = 1024
_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")

ARCHIVE_SALT_BYTES = 32
# Fixed domain separation for the per-archive AES-GCM key derivation (format v2).
ARCHIVE_KEY_INFO = b"FactoriX-Recovery-Archive-Key-v2\x00"

KDF_NONE = "none"
KDF_SCRYPT = "scrypt"
SCRYPT_N = 2**15
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_SALT_BYTES = 16
# Decryption bounds applied to untrusted archive headers before allocating scrypt memory.
_SCRYPT_N_MIN = 2**14
_SCRYPT_N_MAX = 2**18
_SCRYPT_R_MAX = 16
_SCRYPT_P_MAX = 4
_SCRYPT_SALT_MIN = 16
_SCRYPT_SALT_MAX = 32


@dataclass(frozen=True)
class KeySource:
    """Key material loaded from an explicit file.

    ``kind`` is ``"key"`` (raw 32-byte key) or ``"passphrase"`` (used with scrypt from the
    archive header). ``secret`` is hidden from repr so it cannot accidentally be logged.
    """

    kind: str
    secret: bytes = field(repr=False)


def generate_key_file(path: str | os.PathLike[str]) -> None:
    """Write a fresh CSPRNG 32-byte key as 64 hex chars to a new 0600 file."""
    key = secrets.token_bytes(KEY_BYTES)
    write_new_private(path, (key.hex() + "\n").encode("ascii"), mode=0o600, label="key file")


def load_key_file(path: str | os.PathLike[str]) -> bytes:
    """Load a 32-byte key from a strict 0600 regular file (raw 32 bytes or 64 hex chars)."""
    raw = read_secure_bytes(path, max_bytes=MAX_KEY_FILE_BYTES, require_private=True, label="key file")
    if len(raw) == KEY_BYTES:
        return raw
    try:
        text = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        raise KeyFileError("key file must contain 32 raw bytes or 64 hexadecimal characters") from None
    if _HEX64.match(text):
        return bytes.fromhex(text)
    raise KeyFileError("key file must contain 32 raw bytes or 64 hexadecimal characters")


def load_passphrase_file(path: str | os.PathLike[str]) -> bytes:
    """Load passphrase bytes from a strict 0600 regular file."""
    raw = read_secure_bytes(path, max_bytes=MAX_PASSPHRASE_BYTES, require_private=True, label="passphrase file")
    secret = raw.rstrip(b"\r\n")
    if not secret:
        raise KeyFileError("passphrase file is empty")
    if b"\x00" in secret:
        raise KeyFileError("passphrase file contains a NUL byte")
    return secret


def load_key_source(
    *,
    key_file: str | os.PathLike[str] | None = None,
    passphrase_file: str | os.PathLike[str] | None = None,
) -> KeySource:
    """Load exactly one of an explicit key file or an explicit passphrase file."""
    if bool(key_file) == bool(passphrase_file):
        raise KeyFileError("exactly one of --key-file or --passphrase-file is required")
    if key_file:
        key = load_key_file(key_file)
        if len(key) != KEY_BYTES:
            raise KeyFileError("key must be exactly 32 bytes")
        return KeySource("key", key)
    assert passphrase_file is not None
    return KeySource("passphrase", load_passphrase_file(passphrase_file))


def key_id_for_key(key: bytes) -> str:
    """Non-secret stable identifier for a 256-bit root/master key (fail-fast on wrong key)."""
    return hashlib.sha256(b"FactoriX-Recovery-KeyId-v1\x00" + key).hexdigest()[:16]


def new_archive_salt() -> bytes:
    """Fresh CSPRNG 32-byte per-archive HKDF salt."""
    return secrets.token_bytes(ARCHIVE_SALT_BYTES)


def validate_archive_salt(salt_text: object) -> bytes:
    """Validate the base64 `archive_salt` header field (32 bytes, authenticated in header digest)."""
    if not isinstance(salt_text, str):
        raise ArchiveFormatError("archive_salt must be base64 text")
    try:
        salt = base64.b64decode(salt_text.encode("ascii"), validate=True)
    except Exception:
        raise ArchiveFormatError("archive_salt is not valid base64") from None
    if len(salt) != ARCHIVE_SALT_BYTES:
        raise ArchiveFormatError("archive_salt must decode to 32 bytes")
    return salt


def derive_archive_key_from_master(master_key: bytes, archive_salt: bytes) -> bytes:
    """Derive the per-archive AES-256-GCM key via HKDF-SHA256 (format v2).

    The master key is the raw 32-byte key file (kdf=none) or the scrypt output for a passphrase.
    A fresh 32-byte salt stored in the authenticated archive header makes the derived encryption
    key unique per archive, so the same key file used across archives never reuses GCM nonces
    under the same key.
    """
    if not isinstance(master_key, (bytes, bytearray)) or len(master_key) != KEY_BYTES:
        raise KeyFileError("master key must be exactly 32 bytes")
    if not isinstance(archive_salt, (bytes, bytearray)) or len(archive_salt) != ARCHIVE_SALT_BYTES:
        raise ArchiveFormatError("archive_salt must be exactly 32 bytes")
    try:
        return HKDF(
            algorithm=hashes.SHA256(),
            length=KEY_BYTES,
            salt=bytes(archive_salt),
            info=ARCHIVE_KEY_INFO,
        ).derive(bytes(master_key))
    except Exception:
        raise ArchiveFormatError("HKDF archive key derivation failed") from None


def derive_archive_key(source: KeySource, header_kdf: object, archive_salt: bytes | str) -> bytes:
    """Resolve the caller key/passphrase and derive the per-archive AES-GCM key."""
    if isinstance(archive_salt, str):
        salt = validate_archive_salt(archive_salt)
    elif isinstance(archive_salt, (bytes, bytearray)) and len(archive_salt) == ARCHIVE_SALT_BYTES:
        salt = bytes(archive_salt)
    else:
        raise ArchiveFormatError("archive_salt must be 32 bytes or base64 text")
    master = resolve_reader_key(source, header_kdf)
    return derive_archive_key_from_master(master, salt)


def new_scrypt_kdf() -> dict[str, Any]:
    salt = secrets.token_bytes(SCRYPT_SALT_BYTES)
    return {
        "name": KDF_SCRYPT,
        "salt": base64.b64encode(salt).decode("ascii"),
        "n": SCRYPT_N,
        "r": SCRYPT_R,
        "p": SCRYPT_P,
    }


def validate_kdf_config(kdf: object) -> dict[str, Any]:
    """Validate a KDF descriptor from a header; reject DoS-sized scrypt parameters."""
    if not isinstance(kdf, dict):
        raise ArchiveFormatError("archive kdf descriptor must be an object")
    name = kdf.get("name")
    if name == KDF_NONE:
        if set(kdf.keys()) != {"name"}:
            raise ArchiveFormatError("kdf 'none' must not carry extra fields")
        return {"name": KDF_NONE}
    if name != KDF_SCRYPT:
        raise ArchiveFormatError("unsupported archive KDF")
    if set(kdf.keys()) != {"name", "salt", "n", "r", "p"}:
        raise ArchiveFormatError("scrypt kdf descriptor has unexpected fields")
    salt_raw = kdf.get("salt")
    if not isinstance(salt_raw, str):
        raise ArchiveFormatError("scrypt salt must be base64 text")
    try:
        salt = base64.b64decode(salt_raw.encode("ascii"), validate=True)
    except Exception:
        raise ArchiveFormatError("scrypt salt is not valid base64") from None
    if not (_SCRYPT_SALT_MIN <= len(salt) <= _SCRYPT_SALT_MAX):
        raise ArchiveFormatError("scrypt salt length is outside the allowed bound")
    n, r, p = kdf.get("n"), kdf.get("r"), kdf.get("p")
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (n, r, p)):
        raise ArchiveFormatError("scrypt parameters must be integers")
    assert isinstance(n, int) and isinstance(r, int) and isinstance(p, int)
    if n < _SCRYPT_N_MIN or n > _SCRYPT_N_MAX or (n & (n - 1)) != 0:
        raise ArchiveFormatError("scrypt n is outside the allowed bound or not a power of two")
    if r < 1 or r > _SCRYPT_R_MAX:
        raise ArchiveFormatError("scrypt r is outside the allowed bound")
    if p < 1 or p > _SCRYPT_P_MAX:
        raise ArchiveFormatError("scrypt p is outside the allowed bound")
    return {"name": KDF_SCRYPT, "salt": salt_raw, "n": n, "r": r, "p": p}


def derive_scrypt_key(passphrase: bytes, kdf: dict[str, Any]) -> bytes:
    cfg = validate_kdf_config(kdf)
    assert cfg["name"] == KDF_SCRYPT
    salt = base64.b64decode(cfg["salt"].encode("ascii"), validate=True)
    try:
        return Scrypt(salt=salt, length=KEY_BYTES, n=cfg["n"], r=cfg["r"], p=cfg["p"]).derive(passphrase)
    except Exception:
        raise ArchiveFormatError("scrypt key derivation failed") from None


def resolve_writer_key_material(source: KeySource) -> tuple[bytes, dict[str, Any]]:
    """Return (root key, kdf_descriptor) for a new archive; root is HKDF-expanded per archive."""
    if source.kind == "key":
        if len(source.secret) != KEY_BYTES:
            raise KeyFileError("key must be exactly 32 bytes")
        return source.secret, {"name": KDF_NONE}
    if source.kind == "passphrase":
        if not source.secret:
            raise KeyFileError("passphrase must not be empty")
        cfg = new_scrypt_kdf()
        return derive_scrypt_key(source.secret, cfg), cfg
    raise KeyFileError("unknown key source kind")


def resolve_reader_key(source: KeySource, header_kdf: object) -> bytes:
    """Resolve caller key/passphrase into the root key required by the archive header."""
    cfg = validate_kdf_config(header_kdf)
    if cfg["name"] == KDF_NONE:
        if source.kind != "key":
            raise KeyFileError("archive requires a 32-byte key file (kdf none)")
        if len(source.secret) != KEY_BYTES:
            raise KeyFileError("key must be exactly 32 bytes")
        return source.secret
    if source.kind != "passphrase":
        raise KeyFileError("archive was encrypted with a passphrase; supply --passphrase-file")
    return derive_scrypt_key(source.secret, cfg)
