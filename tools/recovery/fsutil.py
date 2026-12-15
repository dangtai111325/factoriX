"""Small, strict filesystem helpers: owner-only outputs, no follow-symlink, bounded reads."""

from __future__ import annotations

import errno
import os
import re
import secrets
import stat
from pathlib import Path

from .errors import FileSafetyError

MAX_SMALL_FILE_BYTES = 64 * 1024
_REL_PATH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,511}$")


def _lstat(path: str | os.PathLike[str]) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


def reject_symlink(path: str | os.PathLike[str], *, label: str = "path") -> os.stat_result | None:
    """Return lstat result, refusing symlinks and non-regular/non-dir surprises by caller."""
    st = _lstat(path)
    if st is None:
        return None
    if stat.S_ISLNK(st.st_mode):
        raise FileSafetyError(f"{label} must not be a symlink: {os.fspath(path)}")
    return st


def ensure_private_dir(path: str | os.PathLike[str], *, create: bool = True, label: str = "directory") -> Path:
    """Ensure a directory exists, is not a symlink and is owner-only (0700).

    Newly created directories use mode 0700. An existing directory with group/other bits is
    refused rather than silently loosened, so a caller cannot accidentally use a world-readable
    state/output directory.
    """
    p = Path(path)
    st = reject_symlink(p, label=label)
    if st is None:
        if not create:
            raise FileSafetyError(f"{label} does not exist: {p}")
        parent = p.parent
        if not parent.exists():
            raise FileSafetyError(f"{label} parent does not exist: {parent}")
        reject_symlink(parent, label=f"{label} parent")
        try:
            os.mkdir(p, 0o700)
        except FileExistsError:
            pass
        except OSError as exc:
            raise FileSafetyError(f"cannot create {label} {p}: {exc.strerror or type(exc).__name__}") from exc
        st = reject_symlink(p, label=label)
    if st is None or not stat.S_ISDIR(st.st_mode):
        raise FileSafetyError(f"{label} must be a directory: {p}")
    if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
        raise FileSafetyError(f"{label} is not owned by the current user: {p}")
    if stat.S_IMODE(st.st_mode) & 0o077:
        raise FileSafetyError(f"{label} must be owner-only (0700): {p}")
    return p


def open_secure_read_fd(
    path: str | os.PathLike[str],
    *,
    max_bytes: int,
    require_private: bool = False,
    label: str = "file",
) -> int:
    """Open a regular file without following symlinks or blocking on FIFOs."""
    p = os.fspath(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(p, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise FileSafetyError(f"{label} must not be a symlink: {p}") from exc
        raise FileSafetyError(f"{label} is not readable: {p}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise FileSafetyError(f"{label} must be a regular file: {p}")
        if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
            raise FileSafetyError(f"{label} is not owned by the current user: {p}")
        if require_private and stat.S_IMODE(st.st_mode) & 0o077:
            raise FileSafetyError(f"{label} must be owner-only (0600): {p}")
        if st.st_size > max_bytes:
            raise FileSafetyError(f"{label} exceeds the {max_bytes}-byte bound: {p}")
    except Exception:
        os.close(fd)
        raise
    return fd


def read_exact(fd: int, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = os.read(fd, remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_secure_bytes(
    path: str | os.PathLike[str],
    *,
    max_bytes: int = MAX_SMALL_FILE_BYTES,
    require_private: bool = False,
    label: str = "file",
) -> bytes:
    fd = open_secure_read_fd(path, max_bytes=max_bytes, require_private=require_private, label=label)
    try:
        data = read_exact(fd, max_bytes + 1)
    finally:
        os.close(fd)
    if len(data) > max_bytes:
        raise FileSafetyError(f"{label} exceeds the {max_bytes}-byte bound: {os.fspath(path)}")
    return data


def write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise FileSafetyError("short write")
        view = view[written:]


def create_exclusive_private(
    path: str | os.PathLike[str],
    data: bytes | None = None,
    *,
    mode: int = 0o600,
    label: str = "file",
    append: bool = False,
) -> int:
    """Create a new owner-only file with O_EXCL | O_NOFOLLOW; return the open fd."""
    p = Path(path)
    parent = p.parent
    st_parent = reject_symlink(parent, label=f"{label} parent")
    if st_parent is None or not stat.S_ISDIR(st_parent.st_mode):
        raise FileSafetyError(f"{label} parent must be an existing directory: {parent}")
    if stat.S_IMODE(st_parent.st_mode) & 0o077:
        raise FileSafetyError(f"{label} parent must be owner-only (0700): {parent}")
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | (os.O_APPEND if append else 0)
    )
    try:
        fd = os.open(p, flags, mode)
    except FileExistsError as exc:
        raise FileSafetyError(f"{label} already exists (refusing overwrite): {p}") from exc
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise FileSafetyError(f"{label} must not be a symlink: {p}") from exc
        raise FileSafetyError(f"cannot create {label} {p}: {exc.strerror or type(exc).__name__}") from exc
    try:
        os.fchmod(fd, mode)
        if data:
            write_all(fd, data)
    except Exception:
        os.close(fd)
        try:
            os.unlink(p)
        except OSError:
            pass
        raise
    return fd


def write_new_private(
    path: str | os.PathLike[str],
    data: bytes,
    *,
    mode: int = 0o600,
    label: str = "file",
    fsync: bool = True,
) -> None:
    fd = create_exclusive_private(path, None, mode=mode, label=label)
    try:
        write_all(fd, data)
        if fsync:
            os.fsync(fd)
    except Exception:
        os.close(fd)
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    os.close(fd)


def atomic_replace_private(
    path: str | os.PathLike[str],
    data: bytes,
    *,
    mode: int = 0o600,
    label: str = "file",
) -> None:
    """Atomically replace a state file inside an owner-only directory, refusing symlink target."""
    p = Path(path)
    parent = ensure_private_dir(p.parent, create=False, label=f"{label} parent")
    existing = reject_symlink(p, label=label)
    if existing is not None and stat.S_ISDIR(existing.st_mode):
        raise FileSafetyError(f"{label} path is a directory: {p}")
    tmp = parent / f".{p.name}.tmp.{secrets.token_hex(8)}"
    fd = create_exclusive_private(tmp, None, mode=mode, label=f"{label} temp")
    try:
        write_all(fd, data)
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(tmp, p)
    except Exception:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def unlink_private(path: str | os.PathLike[str], *, label: str = "file") -> None:
    p = Path(path)
    st = reject_symlink(p, label=label)
    if st is None:
        return
    if not stat.S_ISREG(st.st_mode):
        raise FileSafetyError(f"{label} must be a regular file: {p}")
    os.unlink(p)


def validate_relative_path(rel: object, *, label: str = "archive path") -> str:
    """Validate an archive-relative POSIX path (no absolute, traversal, backslash or controls)."""
    if not isinstance(rel, str) or not rel:
        raise FileSafetyError(f"{label} must be a non-empty string")
    if "\x00" in rel or "\r" in rel or "\n" in rel or "\\" in rel:
        raise FileSafetyError(f"{label} contains forbidden characters")
    if rel.startswith("/") or not _REL_PATH_RE.match(rel):
        raise FileSafetyError(f"{label} is not a safe relative path")
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise FileSafetyError(f"{label} contains an unsafe path segment")
    if any(len(part) > 255 for part in parts):
        raise FileSafetyError(f"{label} has an overlong path segment")
    return rel


def open_new_file_under_private_root(root: str | os.PathLike[str], rel: str) -> tuple[int, Path]:
    """Create a 0600 file under a fresh/private root, creating 0700 intermediate dirs safely."""
    rel = validate_relative_path(rel)
    root_path = ensure_private_dir(root, create=False, label="restore root")
    parts = rel.split("/")
    current = root_path
    for component in parts[:-1]:
        current = current / component
        st = reject_symlink(current, label="restore directory")
        if st is None:
            try:
                os.mkdir(current, 0o700)
            except FileExistsError:
                pass
            st = reject_symlink(current, label="restore directory")
        if st is None or not stat.S_ISDIR(st.st_mode):
            raise FileSafetyError(f"restore path component is not a directory: {current}")
        if stat.S_IMODE(st.st_mode) & 0o077:
            raise FileSafetyError(f"restore directory must be owner-only: {current}")
    target = current / parts[-1]
    st = reject_symlink(target, label="restore file")
    if st is not None:
        raise FileSafetyError(f"restore target already exists (refusing overwrite): {target}")
    fd = create_exclusive_private(target, None, mode=0o600, label="restore file")
    return fd, target
