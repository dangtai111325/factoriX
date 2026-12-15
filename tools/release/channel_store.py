"""Owner-only local static channel repository transport with immutable writes and CAS."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import Protocol


class StoreError(RuntimeError):
    """Repository storage or permission failure."""


class ImmutableConflict(StoreError):
    """An immutable object/tag/digest already exists with different content."""


class CasConflict(StoreError):
    """The channel pointer changed since the expected revision was read."""


MAX_POINTER_BYTES = 256 * 1024
CHANNEL_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")
KEY_PART_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


@dataclass(frozen=True)
class PointerState:
    data: bytes
    revision: str


class ChannelTransport(Protocol):
    """Pluggable transport used by publication code; tests can inject fakes/wrappers."""

    def ensure_layout(self) -> None: ...

    def put_immutable(self, key: str, data: bytes) -> str: ...

    def get_immutable(self, key: str) -> bytes | None: ...

    def read_pointer(self, channel: str) -> PointerState | None: ...

    def cas_pointer(self, channel: str, expected_revision: str | None, data: bytes) -> str: ...


def _validate_channel(channel: str) -> str:
    if not isinstance(channel, str) or not CHANNEL_RE.fullmatch(channel):
        raise StoreError("Unsafe channel name")
    return channel


def _validate_key(key: str) -> tuple[str, ...]:
    if not isinstance(key, str) or not (1 <= len(key) <= 240):
        raise StoreError("Unsafe repository key")
    parts = key.split("/")
    if not (1 <= len(parts) <= 8):
        raise StoreError("Unsafe repository key")
    for part in parts:
        if part in {".", ".."} or not KEY_PART_RE.fullmatch(part):
            raise StoreError("Unsafe repository key")
    return tuple(parts)


class LocalFileTransport:
    """Local repository layout rooted in an owner-only directory.

    Layout:
      artifacts/sha256/<sha256>
      oci/manifests/sha256/<digest-hex>.json
      oci/tags/sha256/<sha256(reference)>.json
      releases/by-version/<channel>/<version>/<platform>.json
      releases/metadata/sha256/<sha256>.json
      channels/<channel>/metadata/sha256/<sha256>.json
      channels/<channel>/pointer.json
    """

    def __init__(self, root: Path):
        self.root = Path(root)

    def _root_exists(self, *, create: bool) -> bool:
        root = self.root
        if root.is_symlink():
            raise StoreError("Repository root must not be a symlink")
        if not root.exists():
            if not create:
                return False
            root.mkdir(parents=True, mode=0o700, exist_ok=True)
            os.chmod(root, 0o700)
        if not root.is_dir():
            raise StoreError("Repository root is not a directory")
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or (info.st_mode & 0o077):
            raise StoreError("Repository root must be owner-only (0700)")
        return True

    def ensure_layout(self) -> None:
        self._root_exists(create=True)

    def _secure_dir(self, parts: tuple[str, ...], *, create: bool) -> Path | None:
        current = self.root
        for part in parts:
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

    def _read_regular(self, path: Path) -> bytes:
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
            with os.fdopen(fd, "rb") as stream:
                fd = -1
                return stream.read()
        finally:
            if fd >= 0:
                os.close(fd)

    def _fsync_dir(self, path: Path) -> None:
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        try:
            fd = os.open(path, flags)
        except OSError:
            return
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def put_immutable(self, key: str, data: bytes) -> str:
        parts = _validate_key(key)
        if not isinstance(data, (bytes, bytearray)):
            raise StoreError("Immutable object data must be bytes")
        payload = bytes(data)
        if not payload:
            raise StoreError("Immutable object must not be empty")
        self._root_exists(create=True)
        parent = self._secure_dir(parts[:-1], create=True)
        assert parent is not None
        target = parent / parts[-1]
        if target.is_symlink():
            raise StoreError("Immutable target must not be a symlink")
        if target.exists():
            if not target.is_file():
                raise StoreError("Immutable target is not a regular file")
            existing = self._read_regular(target)
            if existing == payload:
                return "unchanged"
            raise ImmutableConflict(f"Immutable object already exists with different content: {key}")

        fd, temp_name = tempfile.mkstemp(prefix=".immutable-", dir=str(parent))
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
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
                existing = self._read_regular(target)
                if existing != payload:
                    raise ImmutableConflict(f"Immutable object already exists with different content: {key}")
                return "unchanged"
            os.chmod(target, 0o600)
            self._fsync_dir(parent)
            return "created"
        finally:
            temp_path.unlink(missing_ok=True)

    def get_immutable(self, key: str) -> bytes | None:
        parts = _validate_key(key)
        if not self._root_exists(create=False):
            return None
        current = self.root
        for part in parts:
            current = current / part
            if current.is_symlink():
                raise StoreError("Repository path must not contain symlinks")
            if not current.exists():
                return None
        if not current.is_file():
            raise StoreError("Repository object is not a regular file")
        return self._read_regular(current)

    def read_pointer(self, channel: str) -> PointerState | None:
        _validate_channel(channel)
        if not self._root_exists(create=False):
            return None
        current = self.root / "channels" / channel
        if current.is_symlink():
            raise StoreError("Repository path must not contain symlinks")
        if not current.exists():
            return None
        if not current.is_dir() or (current.lstat().st_mode & 0o077):
            raise StoreError("Repository channel directory must be owner-only (0700)")
        pointer = current / "pointer.json"
        if pointer.is_symlink():
            raise StoreError("Channel pointer must not be a symlink")
        if not pointer.exists():
            return None
        if not pointer.is_file():
            raise StoreError("Channel pointer is not a regular file")
        data = self._read_regular(pointer)
        return PointerState(data=data, revision=hashlib.sha256(data).hexdigest())

    def cas_pointer(self, channel: str, expected_revision: str | None, data: bytes) -> str:
        import fcntl

        _validate_channel(channel)
        if not isinstance(data, (bytes, bytearray)) or not (1 <= len(data) <= MAX_POINTER_BYTES):
            raise StoreError("Pointer data is empty or exceeds its size bound")
        payload = bytes(data)
        self._root_exists(create=True)
        parent = self._secure_dir(("channels", channel), create=True)
        assert parent is not None
        lock_path = parent / ".pointer.lock"
        try:
            lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        except OSError as exc:
            raise StoreError("Unable to open pointer lock safely") from exc
        try:
            os.chmod(lock_path, 0o600)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            pointer = parent / "pointer.json"
            if pointer.is_symlink():
                raise StoreError("Channel pointer must not be a symlink")
            current_revision: str | None = None
            if pointer.exists():
                if not pointer.is_file():
                    raise StoreError("Channel pointer is not a regular file")
                current_data = self._read_regular(pointer)
                current_revision = hashlib.sha256(current_data).hexdigest()
            if expected_revision != current_revision:
                raise CasConflict(f"Channel pointer compare-and-swap conflict for {channel}")
            fd, temp_name = tempfile.mkstemp(prefix=".pointer-", dir=str(parent))
            temp_path = Path(temp_name)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.chmod(temp_path, 0o600)
                os.replace(temp_path, pointer)
                self._fsync_dir(parent)
            finally:
                temp_path.unlink(missing_ok=True)
            return hashlib.sha256(payload).hexdigest()
        finally:
            os.close(lock_fd)
