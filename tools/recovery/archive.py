"""Streaming AES-256-GCM archive format v2 with per-archive HKDF key and manifest trailer bound via AAD.

Wire format (all integers big-endian):

    Header:
      8 bytes  magic  = b"FXRECBAK"
      1 byte   version = 2
      4 bytes  header_len (<= 64 KiB)
      header_len bytes of canonical JSON header (format, cipher, chunk_size, kdf, archive_salt,
                                                    key_id, backup_id, manifest_location="trailer")

    Records (until EOF):
      record prefix: 1 byte kind (1=data, 2=manifest), 1 byte final flag, 4 bytes cipher_len
      if kind == 2: 32 bytes declared SHA-256 of the manifest plaintext
      12 bytes nonce
      cipher_len bytes AES-256-GCM ciphertext (plaintext || 16-byte tag)

Key derivation (format v2):
  The header carries a fresh CSPRNG 32-byte ``archive_salt``. The per-archive AES-256-GCM key is
  ``HKDF-SHA256(master_or_scrypt_root_key, salt=archive_salt, info=b"FactoriX-Recovery-Archive-Key-v2\\0")``.
  This makes the encryption key unique per archive even when one key file is reused, so the random
  nonce prefix + counter cannot collide across archives. Version 1 (master key used directly) is
  explicitly rejected by all readers; there is no fallback.

AES-GCM AAD:
  * data chunk:     domain || "data" || sha256(header_bytes) || u64(chunk_index) || u8(final) || u32(plain_len)
  * manifest trailer: domain || "manifest" || sha256(header_bytes) || data_transcript_sha256 ||
                      manifest_sha256 || u64(data_chunks) || u8(1) || u32(plain_len)

``data_transcript_sha256`` is SHA-256 over every data record's wire bytes in order. The manifest
trailer is therefore bound to the entire data transcript and its own plaintext digest, while each
data chunk is bound to the header digest (including salt) and its position/final flag. Unique
per-archive nonces are formed as a random 4-byte prefix + 8-byte record counter.

The archive is opened once and the same file descriptor is used for scan, per-file verification,
extraction and streaming (no path reopen TOCTOU). There is no plaintext temporary file: callers
stream content directly into ``add_file_stream``; restores write owner-only files under a fresh
private directory or stream directly to pg_restore.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import shutil
import stat
import struct
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .errors import (
    ArchiveError,
    ArchiveFormatError,
    FileSafetyError,
    GuardError,
    KeyFileError,
    ManifestError,
    TamperError,
    TruncatedArchiveError,
    WrongKeyError,
)
from .fsutil import (
    create_exclusive_private,
    ensure_private_dir,
    open_new_file_under_private_root,
    open_secure_read_fd,
    reject_symlink,
    validate_relative_path,
    write_all,
)
from .keys import (
    KEY_BYTES,
    KeySource,
    derive_archive_key_from_master,
    key_id_for_key,
    new_archive_salt,
    resolve_reader_key,
    resolve_writer_key_material,
    validate_archive_salt,
    validate_kdf_config,
)
from .manifest import (
    ARCHIVE_VERSION,
    CIPHER_NAME,
    COMPONENT_KEYS,
    MANIFEST_SCHEMA,
    canonical_json_bytes,
    make_manifest,
    sha256_hex,
    validate_manifest,
)

MAGIC = b"FXRECBAK"
VERSION = ARCHIVE_VERSION
HEADER_PREFIX = struct.Struct(">8sBI")
RECORD_PREFIX = struct.Struct(">BBI")
KIND_DATA = 1
KIND_MANIFEST = 2
NONCE_BYTES = 12
TAG_BYTES = 16
DEFAULT_CHUNK_SIZE = 1024 * 1024
MIN_CHUNK_SIZE = 64
MAX_CHUNK_SIZE = 4 * 1024 * 1024
MAX_HEADER_BYTES = 64 * 1024
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_FILES = 10000
MAX_CHUNKS = 1_000_000
MAX_TOTAL_PLAINTEXT = 1 << 40  # 1 TiB defensive bound
MAX_ARCHIVE_BYTES = 1 << 40
HEADER_DOMAIN = b"FactoriX-Recovery-Archive-v1\x00"


@dataclass(frozen=True)
class ArchiveLimits:
    max_header_bytes: int = MAX_HEADER_BYTES
    max_manifest_bytes: int = MAX_MANIFEST_BYTES
    max_files: int = MAX_FILES
    max_chunks: int = MAX_CHUNKS
    max_total_plaintext_bytes: int = MAX_TOTAL_PLAINTEXT
    max_archive_bytes: int = MAX_ARCHIVE_BYTES


DEFAULT_LIMITS = ArchiveLimits()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _strict_json_loads(raw: bytes, *, error_cls: type[ArchiveError] = ArchiveFormatError) -> Any:
    def _no_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in pairs:
            if key in out:
                raise error_cls(f"duplicate JSON key: {key}")
            out[key] = value
        return out

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicate_pairs)
    except error_cls:
        raise
    except Exception:
        raise error_cls("invalid JSON payload") from None


def _validate_header(header: Any) -> dict[str, Any]:
    if not isinstance(header, dict):
        raise ArchiveFormatError("archive header must be an object")
    expected_keys = {
        "format",
        "archive_version",
        "cipher",
        "chunk_size",
        "kdf",
        "archive_salt",
        "key_id",
        "backup_id",
        "manifest_location",
    }
    if set(header.keys()) != expected_keys:
        raise ArchiveFormatError("archive header has missing or unexpected fields")
    if header["format"] != "factorix-recovery-archive":
        raise ArchiveFormatError("unrecognized archive header format")
    if header["archive_version"] == 1:
        raise ArchiveFormatError(
            "archive format version 1 is rejected (nonce-reuse flaw); format version 2 is required"
        )
    if header["archive_version"] != ARCHIVE_VERSION:
        raise ArchiveFormatError("unsupported archive version")
    if header["cipher"] != CIPHER_NAME:
        raise ArchiveFormatError("unsupported archive cipher")
    chunk_size = header["chunk_size"]
    if not isinstance(chunk_size, int) or isinstance(chunk_size, bool):
        raise ArchiveFormatError("archive chunk_size must be an integer")
    if not (MIN_CHUNK_SIZE <= chunk_size <= MAX_CHUNK_SIZE):
        raise ArchiveFormatError("archive chunk_size is outside the allowed bound")
    validate_kdf_config(header["kdf"])
    validate_archive_salt(header.get("archive_salt"))
    key_id = header["key_id"]
    if not isinstance(key_id, str) or len(key_id) != 16 or any(c not in "0123456789abcdef" for c in key_id):
        raise ArchiveFormatError("archive key_id is malformed")
    backup_id = header["backup_id"]
    if not isinstance(backup_id, str) or not (8 <= len(backup_id) <= 64):
        raise ArchiveFormatError("archive backup_id is malformed")
    if any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-" for c in backup_id):
        raise ArchiveFormatError("archive backup_id contains invalid characters")
    if header["manifest_location"] != "trailer":
        raise ArchiveFormatError("unsupported manifest location")
    return header


def _data_aad(header_digest: bytes, index: int, final: bool, plain_len: int) -> bytes:
    return HEADER_DOMAIN + b"data\x00" + header_digest + struct.pack(">QBI", index, 1 if final else 0, plain_len)


def _manifest_aad(
    header_digest: bytes,
    transcript_digest: bytes,
    manifest_sha256: bytes,
    data_chunks: int,
    plain_len: int,
) -> bytes:
    return (
        HEADER_DOMAIN
        + b"manifest\x00"
        + header_digest
        + transcript_digest
        + manifest_sha256
        + struct.pack(">QBI", data_chunks, 1, plain_len)
    )


class ArchiveWriter:
    """Streaming encrypted archive writer. Never buffers more than one plaintext chunk."""

    def __init__(
        self,
        archive_path: str | os.PathLike[str],
        *,
        key_source: KeySource,
        backup_id: str | None = None,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        limits: ArchiveLimits = DEFAULT_LIMITS,
    ) -> None:
        if not isinstance(key_source, KeySource):
            raise KeyFileError("key_source must be a KeySource")
        if not isinstance(chunk_size, int) or isinstance(chunk_size, bool):
            raise ArchiveFormatError("chunk_size must be an integer")
        if not (MIN_CHUNK_SIZE <= chunk_size <= MAX_CHUNK_SIZE):
            raise ArchiveFormatError("chunk_size is outside the allowed bound")
        self.path = Path(archive_path)
        self.limits = limits
        self.chunk_size = chunk_size
        self.backup_id = backup_id or uuid.uuid4().hex
        if not (8 <= len(self.backup_id) <= 64) or any(
            c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-" for c in self.backup_id
        ):
            raise ArchiveFormatError("backup_id is malformed")
        self.key, self.kdf = resolve_writer_key_material(key_source)
        if len(self.key) != 32:
            raise KeyFileError("key must be exactly 32 bytes")
        self._master_key = self.key
        self._archive_salt = new_archive_salt()
        # Format v2: AES-GCM key is HKDF-SHA256(master/root key, fresh per-archive 32-byte salt).
        self.key = derive_archive_key_from_master(self._master_key, self._archive_salt)
        self._aesgcm = AESGCM(self.key)
        self._header_digest = b""
        self._nonce_prefix = secrets.token_bytes(4)
        self._record_counter = 0
        self._buffer = bytearray()
        self._files: list[dict[str, Any]] = []
        self._seen_paths: set[str] = set()
        self._data_chunk_count = 0
        self._total_plaintext = 0
        self._transcript = hashlib.sha256()
        self._finished = False
        self._aborted = False
        self._fh: Any = None
        self._tmp_path: Path | None = None
        self._created_at = utc_now_iso()

        parent = ensure_private_dir(self.path.parent, create=False, label="archive output directory")
        existing = reject_symlink(self.path, label="archive output")
        if existing is not None:
            raise FileSafetyError(f"archive output already exists (refusing overwrite): {self.path}")
        tmp_path = parent / f".{self.path.name}.tmp.{secrets.token_hex(8)}"
        fd = create_exclusive_private(tmp_path, None, mode=0o600, label="archive temp file")
        try:
            self._fh = os.fdopen(fd, "wb")
        except Exception:
            os.close(fd)
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
        self._tmp_path = tmp_path

        header = {
            "format": "factorix-recovery-archive",
            "archive_version": VERSION,
            "cipher": CIPHER_NAME,
            "chunk_size": chunk_size,
            "kdf": self.kdf,
            "archive_salt": base64.b64encode(self._archive_salt).decode("ascii"),
            "key_id": key_id_for_key(self._master_key),
            "backup_id": self.backup_id,
            "manifest_location": "trailer",
        }
        header_bytes = canonical_json_bytes(header)
        if len(header_bytes) > limits.max_header_bytes:
            self.abort()
            raise ArchiveFormatError("archive header exceeds size bound")
        try:
            self._fh.write(HEADER_PREFIX.pack(MAGIC, VERSION, len(header_bytes)))
            self._fh.write(header_bytes)
        except Exception:
            self.abort()
            raise
        self._header_digest = hashlib.sha256(header_bytes).digest()

    def __enter__(self) -> "ArchiveWriter":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if exc_type is not None or not self._finished:
            self.abort()

    def _next_nonce(self) -> bytes:
        if self._record_counter >= self.limits.max_chunks + 2:
            raise ManifestError("archive record count exceeds bound")
        nonce = self._nonce_prefix + self._record_counter.to_bytes(8, "big")
        self._record_counter += 1
        return nonce

    def _emit_data(self, plaintext: bytes, *, final: bool) -> None:
        if self._fh is None or self._finished:
            raise ArchiveError("archive writer is closed")
        if self._data_chunk_count >= self.limits.max_chunks:
            raise ManifestError("archive chunk count exceeds bound")
        nonce = self._next_nonce()
        aad = _data_aad(self._header_digest, self._data_chunk_count, final, len(plaintext))
        ciphertext = self._aesgcm.encrypt(nonce, plaintext, aad)
        prefix = RECORD_PREFIX.pack(KIND_DATA, 1 if final else 0, len(ciphertext))
        wire = prefix + nonce + ciphertext
        self._fh.write(wire)
        self._transcript.update(wire)
        self._data_chunk_count += 1
        self._total_plaintext += len(plaintext)

    def _feed(self, data: bytes) -> None:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError("file stream must yield bytes")
        raw = bytes(data)
        if not raw:
            return
        if self._total_plaintext + len(self._buffer) + len(raw) > self.limits.max_total_plaintext_bytes:
            raise ManifestError("archive plaintext exceeds configured size bound")
        self._buffer.extend(raw)
        while len(self._buffer) >= self.chunk_size:
            chunk = bytes(self._buffer[: self.chunk_size])
            del self._buffer[: self.chunk_size]
            self._emit_data(chunk, final=False)

    def add_file_stream(
        self,
        rel_path: str,
        chunks: Iterable[bytes],
        *,
        component: str,
        hasher: Callable[[], Any] | None = None,
    ) -> dict[str, Any]:
        """Stream one file into the archive and record its size/SHA-256 in the manifest."""
        if self._finished:
            raise ArchiveError("archive writer is already finished")
        path = validate_relative_path(rel_path, label="archive file path")
        if path in self._seen_paths:
            raise ManifestError(f"duplicate archive file path: {path}")
        if component not in COMPONENT_KEYS:
            raise ManifestError(f"unknown archive component: {component}")
        if len(self._files) >= self.limits.max_files:
            raise ManifestError("archive file count exceeds bound")
        digest = (hasher or hashlib.sha256)()
        size = 0
        for chunk in chunks:
            if not isinstance(chunk, (bytes, bytearray, memoryview)):
                raise TypeError("file stream must yield bytes")
            raw = bytes(chunk)
            if not raw:
                continue
            size += len(raw)
            if size > self.limits.max_total_plaintext_bytes:
                raise ManifestError("file exceeds configured size bound")
            digest.update(raw)
            self._feed(raw)
        entry = {"path": path, "component": component, "size": size, "sha256": digest.hexdigest()}
        self._files.append(entry)
        self._seen_paths.add(path)
        return entry

    def finish(
        self,
        *,
        components: dict[str, Any],
        source: dict[str, Any] | None = None,
        cutoff: dict[str, Any] | None = None,
        restore: dict[str, Any] | None = None,
        created_at: str | None = None,
        truthful_limitations: list[str] | None = None,
        format_info: dict[str, Any] | None = None,
        allow_partial: bool = False,
    ) -> dict[str, Any]:
        if self._finished:
            raise ArchiveError("archive writer is already finished")
        if self._fh is None:
            raise ArchiveError("archive writer is closed")
        try:
            # Always emit one final data chunk (possibly empty) so the trailer boundary is unambiguous.
            self._emit_data(bytes(self._buffer), final=True)
            self._buffer.clear()
            transcript_digest = self._transcript.digest()

            fmt = {
                "archive_version": VERSION,
                "cipher": CIPHER_NAME,
                "chunk_size": self.chunk_size,
                "manifest_location": "trailer",
                "key_custody": "external caller-supplied key/passphrase; never stored in archive",
            }
            if format_info:
                fmt.update(format_info)
            source_doc = {"targets": {}} if source is None else source
            cutoff_doc = {"created_at": created_at or self._created_at} if cutoff is None else cutoff
            restore_doc = {
                "compatibility": {
                    "min_archive_version": VERSION,
                    "postgres_major": None,
                    "fresh_target_required": True,
                    "clean_supported": False,
                }
            }
            if restore:
                restore_doc.update(restore)
            manifest = make_manifest(
                backup_id=self.backup_id,
                created_at=created_at or self._created_at,
                format_info=fmt,
                source=source_doc,
                components=components,
                files=self._files,
                cutoff=cutoff_doc,
                restore=restore_doc,
                truthful_limitations=truthful_limitations,
                allow_partial=allow_partial,
            )
            manifest_bytes = canonical_json_bytes(manifest)
            if len(manifest_bytes) > self.limits.max_manifest_bytes:
                raise ManifestError("manifest exceeds configured size bound")
            manifest_sha = hashlib.sha256(manifest_bytes).digest()
            nonce = self._next_nonce()
            aad = _manifest_aad(self._header_digest, transcript_digest, manifest_sha, self._data_chunk_count, len(manifest_bytes))
            ciphertext = self._aesgcm.encrypt(nonce, manifest_bytes, aad)
            prefix = RECORD_PREFIX.pack(KIND_MANIFEST, 1, len(ciphertext))
            self._fh.write(prefix)
            self._fh.write(manifest_sha)
            self._fh.write(nonce)
            self._fh.write(ciphertext)
            self._fh.flush()
            os.fsync(self._fh.fileno())
            os.fchmod(self._fh.fileno(), 0o600)
            self._fh.close()
            self._fh = None
            assert self._tmp_path is not None
            # os.link refuses to overwrite the final path (including an existing symlink).
            try:
                os.link(self._tmp_path, self.path)
            except FileExistsError:
                raise FileSafetyError(f"archive output already exists (refusing overwrite): {self.path}") from None
            except OSError as exc:
                raise FileSafetyError(f"cannot publish archive output: {exc.strerror or type(exc).__name__}") from exc
            os.unlink(self._tmp_path)
            self._tmp_path = None
            self._finished = True
            return manifest
        except Exception:
            self.abort()
            raise

    def abort(self) -> None:
        if self._aborted:
            return
        self._aborted = True
        if self._fh is not None:
            try:
                self._fh.close()
            except Exception:
                pass
            self._fh = None
        if self._tmp_path is not None:
            try:
                os.unlink(self._tmp_path)
            except OSError:
                pass
            self._tmp_path = None


@dataclass
class VerifiedArchive:
    path: Path
    header: dict[str, Any]
    header_digest: bytes
    key: bytes = field(repr=False)
    manifest: dict[str, Any]
    data_plaintext_bytes: int
    data_chunk_count: int
    limits: ArchiveLimits = field(repr=False)
    fd: int = field(default=-1, repr=False, compare=False)
    manifest_sha256: bytes = field(default=b"", repr=False, compare=False)

    def close(self) -> None:
        fd = getattr(self, "fd", -1)
        if isinstance(fd, int) and fd >= 0:
            self.fd = -1
            try:
                os.close(fd)
            except OSError:
                pass

    def __enter__(self) -> "VerifiedArchive":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    @property
    def backup_id(self) -> str:
        return self.manifest["backup_id"]

    def file_entry(self, rel_path: str) -> dict[str, Any]:
        for item in self.manifest["files"]:
            if item["path"] == rel_path:
                return item
        raise ManifestError(f"archive does not contain file: {rel_path}")

    def iter_file(self, rel_path: str) -> Iterator[bytes]:
        """Stream one file's authenticated plaintext (call verify_archive first)."""
        return _iter_target_file(self, rel_path)


def _read_exact(fh: Any, size: int, *, eof_ok: bool = False) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = fh.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    data = b"".join(chunks)
    if len(data) < size and not eof_ok:
        raise TruncatedArchiveError("archive ended unexpectedly")
    return data


class _FdReader:
    """Sequential reader over a single opened archive fd using positional reads (no path reopen)."""

    def __init__(self, fd: int) -> None:
        self.fd = fd
        self.pos = 0

    def read(self, size: int) -> bytes:
        if size <= 0:
            return b""
        if hasattr(os, "pread"):
            data = os.pread(self.fd, size, self.pos)
        else:  # pragma: no cover - Linux target uses pread
            os.lseek(self.fd, self.pos, os.SEEK_SET)
            data = os.read(self.fd, size)
        self.pos += len(data)
        return data


def _open_archive_fd(path: str | os.PathLike[str], limits: ArchiveLimits) -> int:
    return open_secure_read_fd(path, max_bytes=limits.max_archive_bytes, require_private=True, label="archive file")


def _read_header(fh: Any, limits: ArchiveLimits) -> tuple[dict[str, Any], bytes, int]:
    prefix_raw = _read_exact(fh, HEADER_PREFIX.size)
    magic, version, header_len = HEADER_PREFIX.unpack(prefix_raw)
    if magic != MAGIC:
        raise ArchiveFormatError("unrecognized archive magic")
    if version == 1:
        raise ArchiveFormatError(
            "archive format version 1 is rejected (nonce-reuse flaw); format version 2 is required"
        )
    if version != VERSION:
        raise ArchiveFormatError(f"unsupported archive version: {version}")
    if not (2 <= header_len <= limits.max_header_bytes):
        raise ArchiveFormatError("archive header length is outside the allowed bound")
    header_bytes = _read_exact(fh, header_len)
    header = _strict_json_loads(header_bytes, error_cls=ArchiveFormatError)
    _validate_header(header)
    return header, hashlib.sha256(header_bytes).digest(), HEADER_PREFIX.size + header_len


def _resolve_key(header: dict[str, Any], key_source: KeySource) -> bytes:
    master = resolve_reader_key(key_source, header["kdf"])
    if key_id_for_key(master) != header["key_id"]:
        raise WrongKeyError("supplied key/passphrase does not match this archive")
    salt = validate_archive_salt(header["archive_salt"])
    return derive_archive_key_from_master(master, salt)


def _verify_archive_records(
    reader: _FdReader,
    header: dict[str, Any],
    header_digest: bytes,
    aesgcm: AESGCM,
    limits: ArchiveLimits,
) -> tuple[dict[str, Any], bytes, int, int]:
    chunk_size = header["chunk_size"]
    backup_id = header["backup_id"]
    transcript = hashlib.sha256()
    seen_nonces: set[bytes] = set()
    data_index = 0
    total_plaintext = 0
    final_data_seen = False
    manifest_seen = False
    while True:
        prefix = reader.read(RECORD_PREFIX.size)
        if not prefix:
            raise TruncatedArchiveError("archive ended before its manifest trailer")
        if len(prefix) < RECORD_PREFIX.size:
            raise TruncatedArchiveError("archive record prefix is truncated")
        kind, final_flag, cipher_len = RECORD_PREFIX.unpack(prefix)
        if kind not in (KIND_DATA, KIND_MANIFEST):
            raise ArchiveFormatError("unknown archive record kind")
        if final_flag not in (0, 1):
            raise ArchiveFormatError("invalid archive final flag")
        if cipher_len < TAG_BYTES:
            raise ArchiveFormatError("archive record ciphertext is too short")
        if manifest_seen:
            raise TamperError("unexpected record after manifest trailer")
        if kind == KIND_DATA:
            if final_data_seen:
                raise TamperError("data record after final data chunk")
            if cipher_len > chunk_size + TAG_BYTES:
                raise ArchiveFormatError("data chunk exceeds declared chunk_size")
            plain_len = cipher_len - TAG_BYTES
            nonce = _read_exact(reader, NONCE_BYTES)
            if nonce in seen_nonces:
                raise TamperError("duplicate nonce in archive")
            seen_nonces.add(nonce)
            ciphertext = _read_exact(reader, cipher_len)
            aad = _data_aad(header_digest, data_index, bool(final_flag), plain_len)
            try:
                aesgcm.decrypt(nonce, ciphertext, aad)
            except InvalidTag:
                raise TamperError("archive data chunk failed authentication") from None
            if data_index >= limits.max_chunks:
                raise ManifestError("archive chunk count exceeds bound")
            total_plaintext += plain_len
            if total_plaintext > limits.max_total_plaintext_bytes:
                raise ManifestError("archive plaintext exceeds configured size bound")
            transcript.update(prefix + nonce + ciphertext)
            data_index += 1
            if final_flag == 1:
                final_data_seen = True
            continue
        # Manifest trailer
        if not final_data_seen:
            raise TamperError("manifest trailer before final data chunk")
        if final_flag != 1:
            raise TamperError("manifest trailer must be marked final")
        if cipher_len > limits.max_manifest_bytes + TAG_BYTES:
            raise ManifestError("manifest exceeds configured size bound")
        plain_len = cipher_len - TAG_BYTES
        declared_sha = _read_exact(reader, 32)
        nonce = _read_exact(reader, NONCE_BYTES)
        if nonce in seen_nonces:
            raise TamperError("duplicate nonce in archive")
        seen_nonces.add(nonce)
        ciphertext = _read_exact(reader, cipher_len)
        aad = _manifest_aad(header_digest, transcript.digest(), declared_sha, data_index, plain_len)
        try:
            manifest_plain = aesgcm.decrypt(nonce, ciphertext, aad)
        except InvalidTag:
            raise TamperError("archive manifest trailer failed authentication") from None
        if hashlib.sha256(manifest_plain).digest() != declared_sha:
            raise TamperError("manifest digest does not match its authenticated declared hash")
        manifest_obj = _strict_json_loads(manifest_plain, error_cls=ManifestError)
        validate_manifest(manifest_obj)
        if manifest_obj["backup_id"] != backup_id:
            raise ManifestError("manifest backup_id does not match archive header")
        fmt = manifest_obj["format"]
        if (
            fmt["archive_version"] != header["archive_version"]
            or fmt["cipher"] != header["cipher"]
            or fmt["chunk_size"] != chunk_size
        ):
            raise ManifestError("manifest format does not match archive header")
        files = manifest_obj["files"]
        if len(files) > limits.max_files:
            raise ManifestError("archive file count exceeds bound")
        declared_total = sum(item["size"] for item in files)
        if declared_total != total_plaintext:
            raise ManifestError("manifest file sizes do not match decrypted data length")
        if declared_total > limits.max_total_plaintext_bytes:
            raise ManifestError("manifest declares plaintext beyond bound")
        if reader.read(1):
            raise TamperError("unexpected trailing bytes after manifest trailer")
        return manifest_obj, declared_sha, total_plaintext, data_index


def _rescan_verified(verified: VerifiedArchive) -> None:
    """Re-authenticate the exact archive bytes (data + manifest trailer) on the same open fd."""
    if verified.fd < 0:
        raise ArchiveError("verified archive handle is closed")
    reader = _FdReader(verified.fd)
    header, header_digest, _ = _read_header(reader, verified.limits)
    if header_digest != verified.header_digest:
        raise TamperError("archive header changed after verification")
    manifest, declared_sha, total_plaintext, data_count = _verify_archive_records(
        reader, header, header_digest, AESGCM(verified.key), verified.limits
    )
    if (
        manifest != verified.manifest
        or declared_sha != verified.manifest_sha256
        or total_plaintext != verified.data_plaintext_bytes
        or data_count != verified.data_chunk_count
    ):
        raise TamperError("archive content changed after verification")


def scan_archive(
    path: str | os.PathLike[str],
    key_source: KeySource,
    *,
    limits: ArchiveLimits = DEFAULT_LIMITS,
) -> VerifiedArchive:
    """Authenticate all GCM records, parse the trailer manifest and cross-check structure.

    The archive is opened once and the returned ``VerifiedArchive`` keeps that file descriptor
    open (use it as a context manager or call ``close()``). All later verification/extraction/
    streaming passes use this same descriptor rather than reopening by path.
    """
    fd = _open_archive_fd(path, limits)
    reader = _FdReader(fd)
    verified_fd_owned = True
    try:
        header, header_digest, _ = _read_header(reader, limits)
        key = _resolve_key(header, key_source)
        manifest, manifest_sha, total_plaintext, data_index = _verify_archive_records(
            reader, header, header_digest, AESGCM(key), limits
        )
        verified = VerifiedArchive(
            path=Path(path),
            header=header,
            header_digest=header_digest,
            key=key,
            manifest=manifest,
            data_plaintext_bytes=total_plaintext,
            data_chunk_count=data_index,
            limits=limits,
            fd=fd,
            manifest_sha256=manifest_sha,
        )
        verified_fd_owned = False
        return verified
    except (ArchiveError, FileSafetyError):
        raise
    except OSError as exc:
        raise ArchiveError(f"cannot read archive: {exc.strerror or type(exc).__name__}") from exc
    finally:
        if verified_fd_owned:
            try:
                os.close(fd)
            except OSError:
                pass


def _iter_data_plaintext(verified: VerifiedArchive) -> Iterator[bytes]:
    """Yield verified plaintext data chunks from the same open descriptor used during scan."""
    limits = verified.limits
    if verified.fd < 0:
        raise ArchiveError("verified archive handle is closed")
    fh = _FdReader(verified.fd)
    header, header_digest, _ = _read_header(fh, limits)
    if header_digest != verified.header_digest:
        raise TamperError("archive header changed after verification")
    aesgcm = AESGCM(verified.key)
    chunk_size = header["chunk_size"]
    seen_nonces: set[bytes] = set()
    data_index = 0
    while True:
        prefix = fh.read(RECORD_PREFIX.size)
        if len(prefix) < RECORD_PREFIX.size:
            raise TruncatedArchiveError("archive data stream is truncated")
        kind, final_flag, cipher_len = RECORD_PREFIX.unpack(prefix)
        if kind != KIND_DATA:
            raise TamperError("expected data record")
        if final_flag not in (0, 1):
            raise ArchiveFormatError("invalid archive final flag")
        if cipher_len < TAG_BYTES or cipher_len > chunk_size + TAG_BYTES:
            raise ArchiveFormatError("invalid data record length")
        plain_len = cipher_len - TAG_BYTES
        nonce = _read_exact(fh, NONCE_BYTES)
        if nonce in seen_nonces:
            raise TamperError("duplicate nonce in archive")
        seen_nonces.add(nonce)
        ciphertext = _read_exact(fh, cipher_len)
        aad = _data_aad(header_digest, data_index, bool(final_flag), plain_len)
        try:
            plain = aesgcm.decrypt(nonce, ciphertext, aad)
        except InvalidTag:
            raise TamperError("archive data chunk failed authentication") from None
        yield plain
        if final_flag == 1:
            break
        data_index += 1
        if data_index >= limits.max_chunks:
            raise ManifestError("archive chunk count exceeds bound")


def _demux_files(
    verified: VerifiedArchive,
    *,
    open_file: Callable[[dict[str, Any]], Any],
    write_file: Callable[[Any, bytes], None],
    close_file: Callable[[Any], None],
) -> None:
    files = verified.manifest["files"]
    file_index = 0
    current_handle: Any = None
    current_remaining = 0
    current_hasher: Any = None
    current_entry: dict[str, Any] | None = None
    total_bytes = 0

    def _finalize_current() -> None:
        nonlocal current_handle, current_hasher, current_entry
        assert current_entry is not None
        if current_hasher.hexdigest() != current_entry["sha256"]:
            raise TamperError(f"file checksum mismatch for {current_entry['path']}")
        if current_handle is not None:
            close_file(current_handle)
        current_handle = None
        current_hasher = None
        current_entry = None

    def _open_next() -> None:
        nonlocal file_index, current_handle, current_remaining, current_hasher, current_entry
        while file_index < len(files):
            entry = files[file_index]
            current_entry = entry
            current_hasher = hashlib.sha256()
            current_remaining = entry["size"]
            if current_remaining == 0:
                current_handle = open_file(entry)
                _finalize_current()
                file_index += 1
                continue
            current_handle = open_file(entry)
            return
        current_entry = None

    try:
        _open_next()
        for chunk in _iter_data_plaintext(verified):
            total_bytes += len(chunk)
            if total_bytes > verified.data_plaintext_bytes:
                raise TamperError("archive data stream exceeds declared manifest size")
            view = memoryview(chunk)
            while view:
                if current_entry is None:
                    if not view:
                        break
                    raise TamperError("archive data stream contains bytes beyond declared files")
                take = min(current_remaining, len(view))
                if take:
                    part = bytes(view[:take])
                    current_hasher.update(part)
                    if current_handle is not None:
                        write_file(current_handle, part)
                    view = view[take:]
                    current_remaining -= take
                if current_remaining == 0:
                    _finalize_current()
                    file_index += 1
                    _open_next()
                elif take == 0:
                    break
        while file_index < len(files):
            if current_entry is None:
                _open_next()
            if current_entry is None:
                break
            if current_remaining != 0:
                raise TruncatedArchiveError(f"archive data ended inside file {current_entry['path']}")
        if current_entry is not None and current_remaining != 0:
            raise TruncatedArchiveError("archive data ended before manifest file sizes were satisfied")
        if file_index != len(files):
            raise TruncatedArchiveError("archive data ended before all manifest files were extracted")
        if total_bytes != verified.data_plaintext_bytes:
            raise TamperError("archive data length differs from verified size")
    finally:
        if current_handle is not None:
            try:
                close_file(current_handle)
            except Exception:
                pass


def verify_file_hashes(verified: VerifiedArchive) -> VerifiedArchive:
    """Re-authenticate the whole archive on its open fd and verify per-file sizes/SHA-256."""
    _rescan_verified(verified)

    def _open(entry: dict[str, Any]) -> Any:
        return None

    def _write(handle: Any, data: bytes) -> None:
        return None

    def _close(handle: Any) -> None:
        return None

    _demux_files(verified, open_file=_open, write_file=_write, close_file=_close)
    return verified


def verify_archive(
    path: str | os.PathLike[str],
    key_source: KeySource,
    *,
    limits: ArchiveLimits = DEFAULT_LIMITS,
) -> VerifiedArchive:
    """Fully verify archive: GCM/auth, manifest, structure and per-file SHA-256/size."""
    verified = scan_archive(path, key_source, limits=limits)
    try:
        return verify_file_hashes(verified)
    except Exception:
        verified.close()
        raise


def _safe_rmtree_created(path: Path) -> None:
    # Only ever remove a staging directory we created with our explicit prefix.
    try:
        if path.name.startswith(".fxrec-restore-") and path.parent.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


def extract_verified(
    verified: VerifiedArchive,
    dest_root: str | os.PathLike[str],
    *,
    components: set[str] | None = None,
) -> VerifiedArchive:
    """Extract files (verifying every hash) from an already scanned archive into a fresh dir."""
    dest = Path(dest_root)
    existing = reject_symlink(dest, label="restore target")
    if existing is not None:
        raise GuardError(f"restore target already exists (refusing overwrite): {dest}")
    parent = dest.parent
    parent_st = reject_symlink(parent, label="restore target parent")
    if parent_st is None or not stat.S_ISDIR(parent_st.st_mode):
        raise FileSafetyError(f"restore target parent must be an existing directory: {parent}")
    if components is not None:
        unknown = components - set(COMPONENT_KEYS)
        if unknown:
            raise ManifestError(f"unknown extract components: {sorted(unknown)}")
    # Authenticate the exact archive bytes again (same fd) before creating/committing any output.
    _rescan_verified(verified)
    staging = parent / f".fxrec-restore-{secrets.token_hex(8)}"
    try:
        os.mkdir(staging, 0o700)
    except OSError as exc:
        raise FileSafetyError(f"cannot create restore staging directory: {exc.strerror or type(exc).__name__}") from exc
    staging_ok = False
    try:
        def _open(entry: dict[str, Any]) -> Any:
            if components is not None and entry["component"] not in components:
                return None
            fd, target_path = open_new_file_under_private_root(staging, entry["path"])
            return (fd, target_path)

        def _write(handle: Any, data: bytes) -> None:
            if handle is None:
                return
            write_all(handle[0], data)

        def _close(handle: Any) -> None:
            if handle is None:
                return
            os.fsync(handle[0])
            os.close(handle[0])

        _demux_files(verified, open_file=_open, write_file=_write, close_file=_close)
        if reject_symlink(dest, label="restore target") is not None:
            raise GuardError(f"restore target appeared during restore (refusing overwrite): {dest}")
        os.rename(staging, dest)
        staging_ok = True
        return verified
    finally:
        if not staging_ok:
            _safe_rmtree_created(staging)


def extract_archive(
    path: str | os.PathLike[str],
    key_source: KeySource,
    dest_root: str | os.PathLike[str],
    *,
    components: set[str] | None = None,
    limits: ArchiveLimits = DEFAULT_LIMITS,
) -> VerifiedArchive:
    """Restore files from the archive into a fresh directory (no overwrite, owner-only output)."""
    verified = scan_archive(path, key_source, limits=limits)
    try:
        return extract_verified(verified, dest_root, components=components)
    except Exception:
        verified.close()
        raise


def _iter_target_file(verified: VerifiedArchive, rel_path: str) -> Iterator[bytes]:
    """Yield one file's plaintext from a verified archive, re-checking archive + file SHA-256."""
    # Re-authenticate the exact archive bytes (header/data/manifest trailer) on the same fd
    # before delivering the first byte.
    _rescan_verified(verified)
    entry = verified.file_entry(rel_path)
    files = verified.manifest["files"]
    target_index = next(i for i, f in enumerate(files) if f["path"] == rel_path)
    if entry["size"] == 0:
        if entry["sha256"] != hashlib.sha256(b"").hexdigest():
            raise TamperError(f"file checksum mismatch for {rel_path}")
        return
    file_index = 0
    remaining = files[0]["size"] if files else 0
    hasher = hashlib.sha256() if file_index == target_index else None
    for chunk in _iter_data_plaintext(verified):
        view = memoryview(chunk)
        while view:
            while file_index < len(files) and files[file_index]["size"] == 0:
                file_index += 1
                if file_index < len(files):
                    remaining = files[file_index]["size"]
                    hasher = hashlib.sha256() if file_index == target_index else None
            if file_index >= len(files):
                raise TamperError("archive data stream contains bytes beyond declared files")
            if file_index > target_index:
                return
            take = min(remaining, len(view))
            if file_index == target_index:
                assert hasher is not None
                part = bytes(view[:take])
                hasher.update(part)
                view = view[take:]
                remaining -= take
                if remaining == 0:
                    if hasher.hexdigest() != entry["sha256"]:
                        raise TamperError(f"file checksum mismatch for {rel_path}")
                    if part:
                        yield part
                    return
                if part:
                    yield part
            else:
                view = view[take:]
                remaining -= take
                if remaining == 0:
                    file_index += 1
                    if file_index < len(files):
                        remaining = files[file_index]["size"]
                        hasher = hashlib.sha256() if file_index == target_index else None
    raise TruncatedArchiveError(f"archive data ended before file {rel_path} was complete")
