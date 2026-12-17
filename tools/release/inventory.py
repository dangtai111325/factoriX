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
_REBUILD_PENDING = ".rebuild-pending.json"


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
    pending = root / _REBUILD_PENDING
    if pending.exists() or pending.is_symlink():
        raise ValueError("Release rebuild promotion in progress or interrupted; reconcile its verified ZIPs and index before proceeding")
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



def sha256_key(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("Expected 64 lowercase hexadecimal SHA-256 characters")
    return value


def build_id_key(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise ValueError("Invalid installer build identity")
    return value


def rebuild_original(root: Path, index: dict, version: str, expected: str):
    from .packaging import verify_qualified_zip

    version_key(version)
    sha256_key(expected)
    entry = index["releases"].get(version)
    if not isinstance(entry, dict) or entry.get("state") != "qualified" or entry.get("sha256") != expected:
        raise ValueError("Rebuild requires the current qualified ZIP SHA-256")
    if any(entry.get(key) for key in ("pinned", "distributed", "active_channels", "channel_sequences")):
        raise ValueError("Cannot rebuild a pinned or channel-distributed version")
    if entry.get("platform_qualification", {}).get("linux") != "PASS":
        raise ValueError("Rebuild requires a Linux-qualified original")
    location = root / "qualified" / version
    if location.parent.is_symlink() or location.is_symlink() or not location.is_dir():
        raise ValueError("Unsafe original release directory")
    package = verify_qualified_zip(location / f"FactoriX-{version}-linux-amd64-online.zip", max_bytes=32 * 1024**3)
    meta = package.manifest
    if (package.zip_sha256 != expected or meta.get("version") != version or
            meta.get("source_commit") != entry.get("source_commit") or meta.get("schema_version") != 2 or
            meta.get("capabilities", {}).get("ota") is not False):
        raise ValueError("Original is not the exact online installer-only release")
    return location


def promote_rebuild(root: Path, candidate: Path, version: str, index: dict, entry: dict) -> Path:
    """Caller holds the release lock. Keep the original until the new index write succeeds."""
    from .packaging import digest

    version_key(version)
    build_id = build_id_key(entry["build_id"])
    expected = sha256_key(entry["supersedes_sha256"])
    new_sha = sha256_key(entry["sha256"])
    if new_sha == expected or entry.get("state") != "qualified" or entry.get("platform_qualification", {}).get("linux") != "PASS":
        raise ValueError("Replacement must be a distinct Linux-qualified package")
    original = rebuild_original(root, index, version, expected)
    reports = root / "reports"
    candidates = root / "candidates"
    if (candidate != candidates / f"{version}-r{build_id}" or candidates.is_symlink() or
            candidate.is_symlink() or not candidate.is_dir()):
        raise ValueError("Unsafe rebuild candidate directory")
    zip_path = candidate / f"FactoriX-{version}-linux-amd64-online.zip"
    report_path = candidate / "acceptance-report.json"
    if any(p.is_symlink() or not p.is_file() for p in (zip_path, report_path)):
        raise ValueError("Rebuild qualification evidence missing or unsafe")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if (report.get("status") != "PASS" or report.get("version") != version or
            report.get("source_commit") != entry["source_commit"] or report.get("build_id") != build_id or
            report.get("sha256") != new_sha or report.get("zip_bytes") != zip_path.stat().st_size or digest(zip_path) != new_sha):
        raise ValueError("Rebuild qualification evidence does not match ZIP")
    archive = reports / "superseded"
    for directory in (reports, archive, archive / version):
        if directory.is_symlink():
            raise ValueError("Unsafe superseded release directory")
        directory.mkdir(mode=0o700, exist_ok=True)
    old = archive / version / expected
    if old.exists() or old.is_symlink():
        raise FileExistsError("Superseded release location already exists")
    previous = index["releases"][version]
    pending = root / _REBUILD_PENDING
    with pending.open("x", encoding="utf-8") as stream:
        json.dump({"version": version, "build_id": build_id, "old_sha256": expected, "new_sha256": new_sha}, stream)
        stream.flush()
        os.fsync(stream.fileno())
    moved_old = moved_new = False
    try:
        original.rename(old)
        moved_old = True
        candidate.rename(original)
        moved_new = True
        index["releases"][version] = entry
        write_index(root, index)
    except Exception:
        index["releases"][version] = previous
        if moved_new:
            original.rename(candidate)
        if moved_old:
            old.rename(original)
        pending.unlink()
        raise
    pending.unlink()
    return original
