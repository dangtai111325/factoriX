"""Owner-only local static TUF repository storage.

The on-disk layout for one channel is:

    <repository>/<channel>/metadata/
        root.json
        1.root.json, 2.root.json, ...
        timestamp.json
        1.snapshot.json, 2.snapshot.json, ...
        1.targets.json, 2.targets.json, ...
    <repository>/<channel>/targets/
        <target logical parent>/<sha256>.<basename>

Only staging and internal are writable in this beta slice; stable is read-only
at most (writes are denied by the store as defense in depth). Directories are
owner-only (0700), files are owner-only (0600), symlinks are rejected, and
immutable target writes are no-clobber with streaming hash verification.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from typing import Iterable, Mapping

WRITABLE_CHANNELS = ("staging", "internal")
READABLE_CHANNELS = ("staging", "internal", "stable")
MAX_METADATA_FILE_BYTES = 512 * 1024
MAX_IMMUTABLE_METADATA_BYTES = 1024 * 1024
MAX_RELATIVE_SMALL_BYTES = 1024 * 1024
CHUNK_SIZE = 4 * 1024 * 1024

_PART_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_ROLES = ("root", "targets", "snapshot", "timestamp")


class StoreError(RuntimeError):
    """Repository storage, ownership or permission failure."""


class ImmutableConflict(StoreError):
    """An immutable object already exists with different content."""


class CasConflict(StoreError):
    """The expected previous metadata state changed before commit."""


def validate_channel(channel: str, *, writable: bool = False) -> str:
    allowed = WRITABLE_CHANNELS if writable else READABLE_CHANNELS
    if not isinstance(channel, str) or channel not in allowed:
        if channel == "stable" and writable:
            raise StoreError("Stable channel writes are not allowed in this beta plan")
        raise StoreError(f"Unsupported channel: {channel!r}")
    return channel


def split_safe_relpath(value: str | Iterable[str], *, max_parts: int = 16) -> tuple[str, ...]:
    if isinstance(value, str):
        if not (1 <= len(value) <= 512) or "\\" in value or "\x00" in value or value.startswith("/"):
            raise StoreError("Unsafe repository relative path")
        parts = tuple(value.split("/"))
    else:
        parts = tuple(value)
    if not (1 <= len(parts) <= max_parts):
        raise StoreError("Unsafe repository relative path")
    for part in parts:
        if part in {".", ".."} or not _PART_RE.fullmatch(part):
            raise StoreError("Unsafe repository relative path")
    return parts


def target_storage_relpath(logical_target_path: str, sha256: str) -> str:
    """Return the TUF consistent-snapshot target storage path relative to <channel>/."""
    if not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256):
        raise StoreError("Target content hash must be a SHA-256 hex digest")
    parts = split_safe_relpath(logical_target_path)
    if len(parts) == 1:
        return f"targets/{sha256}.{parts[0]}"
    return "targets/" + "/".join(parts[:-1]) + f"/{sha256}.{parts[-1]}"


class StaticRepositoryStore:
    """Local owner-only static TUF repository store rooted at <repository>."""

    def __new__(cls, *args, **kwargs):
        if cls is StaticRepositoryStore and os.name == "nt" and sys.platform == "win32":
            from .windows_channel_store import WindowsStaticRepositoryStore

            return object.__new__(WindowsStaticRepositoryStore)
        return object.__new__(cls)

    def __init__(self, root: Path):
        self.root = Path(root)

    # ------------------------------------------------------------------ roots/dirs
    def _root_path(self, *, create: bool) -> Path | None:
        root = self.root
        if root.is_symlink():
            raise StoreError("Repository root must not be a symlink")
        if not root.exists():
            if not create:
                return None
            root.mkdir(parents=True, mode=0o700, exist_ok=True)
            os.chmod(root, 0o700)
        if not root.is_dir():
            raise StoreError("Repository root is not a directory")
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise StoreError("Repository root is not a directory")
        if info.st_mode & 0o077:
            raise StoreError("Repository root must be owner-only (0700)")
        return root

    def _channel_path(self, channel: str, *, create: bool, writable_for_create: bool = False) -> Path | None:
        validate_channel(channel, writable=writable_for_create)
        root = self._root_path(create=create)
        if root is None:
            return None
        current = root / channel
        if current.is_symlink():
            raise StoreError("Channel path must not be a symlink")
        if not current.exists():
            if not create:
                return None
            validate_channel(channel, writable=True)
            current.mkdir(mode=0o700)
            os.chmod(current, 0o700)
        info = current.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise StoreError("Channel path is not a directory")
        if info.st_mode & 0o077:
            raise StoreError("Channel directory must be owner-only (0700)")
        return current

    def _secure_dir(self, channel: str, parts: Iterable[str], *, create: bool) -> Path | None:
        safe_parts = split_safe_relpath(tuple(parts)) if tuple(parts) else ()
        current = self._channel_path(channel, create=create, writable_for_create=create)
        if current is None:
            return None
        for part in safe_parts:
            current = current / part
            if current.is_symlink():
                raise StoreError("Repository path must not contain symlinks")
            if not current.exists():
                if not create:
                    return None
                current.mkdir(mode=0o700)
                os.chmod(current, 0o700)
            info = current.lstat()
            if not stat.S_ISDIR(info.st_mode):
                raise StoreError("Repository path component is not a directory")
            if info.st_mode & 0o077:
                raise StoreError("Repository directories must be owner-only (0700)")
        return current

    def channel_exists(self, channel: str) -> bool:
        validate_channel(channel)
        path = self._channel_path(channel, create=False)
        return path is not None and (path / "metadata" / "root.json").exists()

    # ------------------------------------------------------------------ safe reads
    def _read_regular(self, path: Path, max_bytes: int) -> bytes:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(path, flags)
        except OSError as exc:
            raise StoreError(f"Unable to open repository file safely: {path.name}") from exc
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise StoreError("Repository object is not a regular file")
            if info.st_mode & 0o077:
                raise StoreError("Repository files must be owner-only (0600)")
            if info.st_size <= 0 or info.st_size > max_bytes:
                raise StoreError("Repository file is empty or exceeds its size bound")
            with os.fdopen(fd, "rb") as stream:
                fd = -1
                data = stream.read(max_bytes + 1)
            if not data or len(data) > max_bytes:
                raise StoreError("Repository file is empty or exceeds its size bound")
            return data
        finally:
            if fd >= 0:
                os.close(fd)

    def _file_sha256(self, path: Path, *, max_bytes: int = MAX_METADATA_FILE_BYTES) -> str | None:
        if path.is_symlink():
            raise StoreError("Repository file must not be a symlink")
        if not path.exists():
            return None
        if not path.is_file():
            raise StoreError("Repository path is not a regular file")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(path, flags)
        except OSError as exc:
            raise StoreError("Unable to open repository file safely") from exc
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise StoreError("Repository object is not a regular file")
            if info.st_mode & 0o077:
                raise StoreError("Repository files must be owner-only (0600)")
            if info.st_size <= 0 or info.st_size > max_bytes:
                raise StoreError("Repository file is empty or exceeds its size bound")
            digest = hashlib.sha256()
            with os.fdopen(fd, "rb") as stream:
                fd = -1
                while chunk := stream.read(CHUNK_SIZE):
                    digest.update(chunk)
            return digest.hexdigest()
        finally:
            if fd >= 0:
                os.close(fd)

    def read_file(self, channel: str, rel_key: str | Iterable[str], *, max_bytes: int = MAX_RELATIVE_SMALL_BYTES) -> bytes | None:
        validate_channel(channel)
        parts = split_safe_relpath(rel_key)
        parent = self._secure_dir(channel, parts[:-1], create=False)
        if parent is None:
            return None
        target = parent / parts[-1]
        if target.is_symlink():
            raise StoreError("Repository object must not be a symlink")
        if not target.exists():
            return None
        if not target.is_file():
            raise StoreError("Repository object is not a regular file")
        return self._read_regular(target, max_bytes)

    def open_channel_file(self, channel: str, rel_key: str | Iterable[str]) -> int:
        """Open an existing regular owner-only file, returning an fd (caller closes)."""
        validate_channel(channel)
        parts = split_safe_relpath(rel_key)
        parent = self._secure_dir(channel, parts[:-1], create=False)
        if parent is None:
            raise FileNotFoundError(str(rel_key))
        target = parent / parts[-1]
        if target.is_symlink():
            raise StoreError("Repository object must not be a symlink")
        if not target.exists():
            raise FileNotFoundError(str(rel_key))
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(target, flags)
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise StoreError("Unable to open repository object safely") from exc
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            os.close(fd)
            raise StoreError("Repository object is not a regular file")
        if info.st_mode & 0o077:
            os.close(fd)
            raise StoreError("Repository files must be owner-only (0600)")
        return fd

    # ------------------------------------------------------------------ metadata
    def read_metadata(self, channel: str, role: str, *, max_bytes: int = MAX_METADATA_FILE_BYTES) -> bytes | None:
        if role not in _ROLES:
            raise StoreError(f"Unsupported TUF metadata role: {role!r}")
        return self.read_file(channel, ("metadata", f"{role}.json"), max_bytes=max_bytes)

    def read_versioned_metadata(self, channel: str, role: str, version: int, *, max_bytes: int = MAX_METADATA_FILE_BYTES) -> bytes | None:
        if role not in _ROLES or role == "timestamp":
            raise StoreError(f"Unsupported versioned TUF metadata role: {role!r}")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise StoreError("Invalid TUF metadata version")
        return self.read_file(channel, ("metadata", f"{version}.{role}.json"), max_bytes=max_bytes)

    def read_metadata_sha256(self, channel: str, role: str) -> str | None:
        if role not in _ROLES:
            raise StoreError(f"Unsupported TUF metadata role: {role!r}")
        path = self._channel_path(channel, create=False)
        if path is None:
            return None
        meta_dir = path / "metadata"
        if meta_dir.is_symlink():
            raise StoreError("Metadata directory must not be a symlink")
        if not meta_dir.exists():
            return None
        if not meta_dir.is_dir() or (meta_dir.lstat().st_mode & 0o077):
            raise StoreError("Metadata directory must be owner-only (0700)")
        return self._file_sha256(meta_dir / f"{role}.json")

    # ------------------------------------------------------------------ atomic writes
    def _fsync_dir(self, path: Path) -> None:
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        except OSError:
            return
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _atomic_replace(self, path: Path, data: bytes) -> None:
        parent = path.parent
        fd, temp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(parent))
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temp_path, 0o600)
            os.replace(temp_path, path)
            self._fsync_dir(parent)
        finally:
            temp_path.unlink(missing_ok=True)

    def _atomic_create(self, path: Path, data: bytes) -> bool:
        parent = path.parent
        fd, temp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(parent))
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temp_path, 0o600)
            created = False
            try:
                os.link(temp_path, path)
                created = True
            except FileExistsError:
                created = False
            if path.is_symlink():
                raise StoreError("Repository metadata file must not be a symlink")
            if created:
                self._fsync_dir(parent)
            return created
        finally:
            temp_path.unlink(missing_ok=True)

    def put_immutable_bytes(self, channel: str, rel_key: str | Iterable[str], data: bytes) -> str:
        validate_channel(channel, writable=True)
        if not isinstance(data, (bytes, bytearray)):
            raise StoreError("Immutable object data must be bytes")
        payload = bytes(data)
        if not payload or len(payload) > MAX_IMMUTABLE_METADATA_BYTES:
            raise StoreError("Immutable object is empty or exceeds its size bound")
        parts = split_safe_relpath(rel_key)
        parent = self._secure_dir(channel, parts[:-1], create=True)
        assert parent is not None
        target = parent / parts[-1]
        if target.is_symlink():
            raise StoreError("Immutable target must not be a symlink")
        if target.exists():
            if not target.is_file():
                raise StoreError("Immutable target is not a regular file")
            existing = self._read_regular(target, MAX_IMMUTABLE_METADATA_BYTES)
            if existing == payload:
                return "unchanged"
            raise ImmutableConflict(f"Immutable object already exists with different content: {parts[-1]}")
        created = self._atomic_create(target, payload)
        if not created:
            if target.is_symlink() or not target.is_file():
                raise StoreError("Immutable target is not a regular file")
            existing = self._read_regular(target, MAX_IMMUTABLE_METADATA_BYTES)
            if existing != payload:
                raise ImmutableConflict(f"Immutable object already exists with different content: {parts[-1]}")
            return "unchanged"
        return "created"

    def _verify_existing_stream(self, path: Path, *, expected_length: int, expected_sha256: str, max_bytes: int) -> bool:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(path, flags)
        except OSError as exc:
            raise StoreError("Unable to open existing immutable object safely") from exc
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise StoreError("Existing immutable object is not a regular file")
            if info.st_mode & 0o077:
                raise StoreError("Repository files must be owner-only (0600)")
            if info.st_size != expected_length or info.st_size > max_bytes:
                return False
            digest = hashlib.sha256()
            with os.fdopen(fd, "rb") as stream:
                fd = -1
                total = 0
                while chunk := stream.read(CHUNK_SIZE):
                    total += len(chunk)
                    if total > max_bytes:
                        return False
                    digest.update(chunk)
            return total == expected_length and digest.hexdigest() == expected_sha256
        finally:
            if fd >= 0:
                os.close(fd)

    def put_immutable_stream(
        self,
        channel: str,
        rel_key: str | Iterable[str],
        source: Path,
        *,
        expected_length: int,
        expected_sha256: str,
        max_bytes: int,
    ) -> str:
        """Copy source to an immutable path with bounded streaming/hash verification."""
        validate_channel(channel, writable=True)
        if isinstance(expected_length, bool) or not isinstance(expected_length, int) or not (0 < expected_length <= max_bytes):
            raise StoreError("Expected object length is invalid or exceeds its size bound")
        if not isinstance(expected_sha256, str) or not _SHA256_RE.fullmatch(expected_sha256):
            raise StoreError("Expected object hash must be a SHA-256 hex digest")
        parts = split_safe_relpath(rel_key)
        parent = self._secure_dir(channel, parts[:-1], create=True)
        assert parent is not None
        target = parent / parts[-1]
        if target.is_symlink():
            raise StoreError("Immutable target must not be a symlink")
        if target.exists():
            if not target.is_file():
                raise StoreError("Immutable target is not a regular file")
            if self._verify_existing_stream(target, expected_length=expected_length, expected_sha256=expected_sha256, max_bytes=max_bytes):
                return "unchanged"
            raise ImmutableConflict("Immutable object already exists with different content")
        src_path = Path(source)
        if src_path.is_symlink():
            raise StoreError("Immutable source must not be a symlink")
        try:
            src_fd = os.open(src_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except OSError as exc:
            raise StoreError("Unable to open immutable source safely") from exc
        try:
            src_info = os.fstat(src_fd)
            if not stat.S_ISREG(src_info.st_mode):
                raise StoreError("Immutable source is not a regular file")
            # Check on-disk size before reading anything; never trust declared sizes blindly.
            if src_info.st_size <= 0 or src_info.st_size > max_bytes or src_info.st_size != expected_length:
                raise StoreError(
                    f"Source object size {src_info.st_size} does not match expected bounded length {expected_length}"
                )
            fd, temp_name = tempfile.mkstemp(prefix=".immutable-", dir=str(parent))
            temp_path = Path(temp_name)
            try:
                digest = hashlib.sha256()
                total = 0
                with os.fdopen(src_fd, "rb") as src_stream, os.fdopen(fd, "wb") as dst_stream:
                    src_fd = -1
                    while chunk := src_stream.read(CHUNK_SIZE):
                        total += len(chunk)
                        if total > max_bytes:
                            raise StoreError("Source object exceeds its size bound while reading")
                        digest.update(chunk)
                        dst_stream.write(chunk)
                    dst_stream.flush()
                    os.fsync(dst_stream.fileno())
                if total != expected_length or digest.hexdigest() != expected_sha256:
                    raise StoreError("Source object changed or did not match its expected length/SHA-256")
                os.chmod(temp_path, 0o600)
                created = False
                try:
                    os.link(temp_path, target)
                    created = True
                except FileExistsError:
                    created = False
                if target.is_symlink():
                    raise StoreError("Immutable target must not be a symlink")
                if not created:
                    if not target.is_file():
                        raise StoreError("Immutable target is not a regular file")
                    if self._verify_existing_stream(target, expected_length=expected_length, expected_sha256=expected_sha256, max_bytes=max_bytes):
                        return "unchanged"
                    raise ImmutableConflict("Immutable object already exists with different content")
                self._fsync_dir(parent)
                return "created"
            finally:
                temp_path.unlink(missing_ok=True)
        finally:
            if src_fd >= 0:
                os.close(src_fd)

    # ------------------------------------------------------------------ metadata writes
    def write_metadata(
        self,
        channel: str,
        role: str,
        version: int,
        data: bytes,
        *,
        expected_previous_sha256: str | None = None,
    ) -> str:
        validate_channel(channel, writable=True)
        if role not in _ROLES:
            raise StoreError(f"Unsupported TUF metadata role: {role!r}")
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise StoreError("Invalid TUF metadata version")
        if not isinstance(data, (bytes, bytearray)) or not data or len(data) > MAX_METADATA_FILE_BYTES:
            raise StoreError("TUF metadata is empty or exceeds its size bound")
        payload = bytes(data)
        meta_dir = self._secure_dir(channel, ("metadata",), create=True)
        assert meta_dir is not None
        if role in {"timestamp", "root"}:
            latest = meta_dir / f"{role}.json"
            current_sha = self._file_sha256(latest)
            if expected_previous_sha256 is not None and current_sha != expected_previous_sha256:
                raise CasConflict(f"TUF {role} metadata compare-and-swap conflict")
            if role == "root":
                self._atomic_replace(meta_dir / f"{version}.root.json", payload)
            self._atomic_replace(latest, payload)
            return hashlib.sha256(payload).hexdigest()
        self._atomic_replace(meta_dir / f"{version}.{role}.json", payload)
        return hashlib.sha256(payload).hexdigest()

    def initialize_channel_metadata(self, channel: str, files: Mapping[str, bytes]) -> list[str]:
        validate_channel(channel, writable=True)
        meta_dir = self._secure_dir(channel, ("metadata",), create=True)
        assert meta_dir is not None
        existing = sorted(p.name for p in meta_dir.iterdir())
        if existing:
            raise FileExistsError(f"TUF repository channel {channel!r} is already initialized")
        allowed_order = (
            "1.root.json",
            "root.json",
            "1.targets.json",
            "1.snapshot.json",
            "timestamp.json",
        )
        if set(files) != set(allowed_order):
            raise StoreError("Initial repository metadata set is incomplete")
        for name in allowed_order:
            data = files[name]
            if not isinstance(data, (bytes, bytearray)) or not data or len(data) > MAX_METADATA_FILE_BYTES:
                raise StoreError("Initial TUF metadata is invalid")
            if not self._atomic_create(meta_dir / name, bytes(data)):
                raise FileExistsError(f"Initial TUF metadata already exists: {name}")
        return list(allowed_order)

    # ------------------------------------------------------------------ targets
    def put_target_stream(
        self,
        channel: str,
        logical_path: str,
        source: Path,
        *,
        expected_length: int,
        expected_sha256: str,
        max_bytes: int,
    ) -> str:
        rel_key = target_storage_relpath(logical_path, expected_sha256)
        return self.put_immutable_stream(
            channel,
            rel_key,
            source,
            expected_length=expected_length,
            expected_sha256=expected_sha256,
            max_bytes=max_bytes,
        )

    def put_target_bytes(self, channel: str, logical_path: str, data: bytes) -> str:
        payload = bytes(data)
        sha = hashlib.sha256(payload).hexdigest()
        rel_key = target_storage_relpath(logical_path, sha)
        return self.put_immutable_bytes(channel, rel_key, payload)

    def read_target_bytes(self, channel: str, logical_path: str, sha256: str, *, max_bytes: int = MAX_RELATIVE_SMALL_BYTES) -> bytes | None:
        validate_channel(channel)
        rel_key = target_storage_relpath(logical_path, sha256)
        return self.read_file(channel, rel_key, max_bytes=max_bytes)

    def target_file_exists(self, channel: str, logical_path: str, sha256: str, expected_length: int) -> bool:
        validate_channel(channel)
        rel = target_storage_relpath(logical_path, sha256)
        parts = split_safe_relpath(rel)
        parent = self._secure_dir(channel, parts[:-1], create=False)
        if parent is None:
            return False
        target = parent / parts[-1]
        if target.is_symlink() or not target.exists() or not target.is_file():
            return False
        return self._verify_existing_stream(
            target,
            expected_length=expected_length,
            expected_sha256=sha256,
            max_bytes=max(expected_length, 1),
        )

    def existing_target_hashes(self, channel: str, logical_path: str) -> set[str]:
        validate_channel(channel)
        parts = split_safe_relpath(logical_path)
        parent = self._secure_dir(channel, ("targets", *parts[:-1]), create=False)
        if parent is None:
            return set()
        basename = parts[-1]
        pattern = re.compile(r"([0-9a-f]{64})\." + re.escape(basename))
        result: set[str] = set()
        for entry in parent.iterdir():
            if entry.is_symlink():
                raise StoreError("Repository target path must not contain symlinks")
            match = pattern.fullmatch(entry.name)
            if match:
                result.add(match.group(1))
        return result

    # ------------------------------------------------------------------ locking
    @contextmanager
    def lock_channel(self, channel: str):
        import fcntl

        validate_channel(channel, writable=True)
        channel_path = self._channel_path(channel, create=True, writable_for_create=True)
        assert channel_path is not None
        lock_path = channel_path / ".lock"
        try:
            lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        except OSError as exc:
            raise StoreError("Unable to open channel lock safely") from exc
        try:
            os.chmod(lock_path, 0o600)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(lock_fd)
