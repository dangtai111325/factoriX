"""Local release index and atomic candidate promotion."""
from contextlib import contextmanager
from pathlib import Path
import json
import os
import re
import sys
import tempfile

VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?")
_MAX_SEMVER_U64 = 2**64 - 1


def version_key(value: str) -> str:
    if not isinstance(value, str) or not VERSION.fullmatch(value) or len(value) > 80:
        raise ValueError("Use a bounded version such as 0.1.0-demo.1")
    core, sep, prerelease = value.partition("-")
    for part in core.split("."):
        if (len(part) > 1 and part.startswith("0")) or int(part) > _MAX_SEMVER_U64:
            raise ValueError("Version must use strict SemVer numeric core")
    if sep:
        for identifier in prerelease.split("."):
            if identifier.isdigit() and len(identifier) > 1 and identifier.startswith("0"):
                raise ValueError("Numeric prerelease identifiers must not have leading zeroes")
    return value


def read_index(root: Path) -> dict:
    p = root / "release-index.json"
    if p.is_symlink():
        raise ValueError("Release index must not be a symlink")
    data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"schema_version": 1, "releases": {}}
    if data.get("schema_version") != 1 or not isinstance(data.get("releases"), dict):
        raise ValueError("Unrecognized release index")
    for version in data["releases"]:
        version_key(version)
    return data


def write_index(root: Path, data: dict) -> None:
    with tempfile.NamedTemporaryFile(mode="w", prefix=".release-index-", dir=root, encoding="utf-8", delete=False) as temp:
        try:
            json.dump(data, temp, indent=2, sort_keys=True)
            temp.write("\n"); temp.flush(); os.fsync(temp.fileno())
            temp.close()
            os.replace(temp.name, root / "release-index.json")
        finally:
            Path(temp.name).unlink(missing_ok=True)


@contextmanager
def locked(root: Path):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = root / ".release.lock"
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(key, flags, 0o600)
    native_windows = os.name == "nt" and sys.platform == "win32"
    acquired = False
    try:
        if native_windows:
            from .windows_channel_store import lock_file_descriptor

            lock_file_descriptor(fd, blocking=False)
            acquired = True
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        yield
    finally:
        if native_windows and acquired:
            try:
                from .windows_channel_store import unlock_file_descriptor

                unlock_file_descriptor(fd)
            except OSError:
                pass
        os.close(fd)


def promote(root: Path, candidate: Path, version: str) -> Path:
    version_key(version)
    qualified = root / "qualified"
    if qualified.is_symlink() or candidate.is_symlink() or not candidate.is_dir():
        raise ValueError("Invalid promotion directory")
    qualified.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = qualified / version
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"Qualified version {version} already exists; do not replace it")
    candidate.rename(target)
    return target
