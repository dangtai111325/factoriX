"""Owner-local TUF signing-key generation for protected local filesystems.

POSIX uses an existing 0700 directory owned by the effective user and 0600
no-clobber files. Native Windows uses an existing fixed NTFS directory with a
protected owner-only DACL and creates each new file with its own explicit
protected DACL before writing. Neither path writes inside repositories or
claims disk encryption. Existing files are never overwritten or removed.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat
import sys
from typing import Any

from . import channel as ch
from . import windows_key_acl


def _supported() -> bool:
    return (
        sys.platform != "win32"
        and os.name == "posix"
        and hasattr(os, "geteuid")
        and getattr(os, "O_DIRECTORY", None) is not None
        and getattr(os, "O_NOFOLLOW", None) is not None
    )


def _require_supported() -> None:
    if not _supported():
        raise ch.PolicyError(
            "Owner-local key generation is supported only on a protected local POSIX "
            "filesystem or native NTFS Windows with protected owner-only directory ACLs"
        )


def _validated_key_dir(key_dir: Path) -> Path:
    original = Path(key_dir)
    if ".." in original.parts:
        raise ch.PolicyError("Key directory path must not contain parent traversal")
    candidate = Path(original.absolute())
    for component in (candidate, *candidate.parents):
        try:
            if component.is_symlink():
                raise ch.PolicyError("Key directory path must not contain symlinks")
        except OSError:
            raise ch.PolicyError("Key directory path could not be inspected") from None
    return candidate


def _created_file_still_matches(dir_fd: int, filename: str, identity: tuple[int, int]) -> bool:
    try:
        info = os.stat(filename, dir_fd=dir_fd, follow_symlinks=False)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) == identity


def _public_result(role: str, filename: str, signer: Any, storage: str) -> dict[str, Any]:
    return {
        "status": "generated",
        "role": role,
        "filename": filename,
        "key_id": signer.public_key.keyid,
        "storage": storage,
        "disk_encryption_verified": False,
    }


def _generate_windows_role_key(role: str, key_dir: Path) -> dict[str, Any]:
    ch.require_tuf()
    signer: Any = ch.CryptoSigner.generate_ed25519()
    filename = f"{role}.pem"
    try:
        windows_key_acl.write_owner_only_key(
            Path(key_dir) / filename, signer.private_bytes, ch.MAX_KEY_FILE_BYTES
        )
    except windows_key_acl.WindowsKeyPolicyError as exc:
        raise ch.PolicyError(str(exc)) from exc
    return _public_result(role, filename, signer, "owner_only_local_ntfs")


def generate_role_key(role: str, key_dir: Path) -> dict[str, Any]:
    """Create one new owner-only TUF Ed25519 private key without clobbering."""
    if role not in ch.ROLES:
        raise ch.PolicyError(f"Unsupported signing role: {role!r}")
    if sys.platform == "win32" and os.name == "nt":
        return _generate_windows_role_key(role, key_dir)
    _require_supported()
    ch.require_tuf()
    directory = _validated_key_dir(key_dir)
    try:
        existing = os.lstat(directory)
    except OSError:
        raise ch.PolicyError("Key directory must be an existing owner-only (0700) directory") from None
    if not stat.S_ISDIR(existing.st_mode):
        raise ch.PolicyError("Key directory must be a directory")

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        dir_fd = os.open(directory, flags)
    except OSError:
        raise ch.PolicyError("Key directory could not be opened safely") from None
    fd = -1
    created_identity: tuple[int, int] | None = None
    filename = f"{role}.pem"
    try:
        opened_dir = os.fstat(dir_fd)
        path_dir = os.lstat(directory)
        if (
            not stat.S_ISDIR(opened_dir.st_mode)
            or (opened_dir.st_dev, opened_dir.st_ino) != (path_dir.st_dev, path_dir.st_ino)
        ):
            raise ch.PolicyError("Key directory changed while opening")
        if opened_dir.st_uid != os.geteuid():
            raise ch.PolicyError("Key directory must be owned by the effective user")
        if stat.S_IMODE(opened_dir.st_mode) != 0o700:
            raise ch.PolicyError("Key directory must be owner-only (0700)")

        signer: Any = ch.CryptoSigner.generate_ed25519()
        private_bytes = signer.private_bytes
        try:
            fd = os.open(
                filename,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=dir_fd,
            )
        except FileExistsError:
            raise ch.PolicyError(f"Signing key already exists for role {role}; refusing to overwrite") from None
        except OSError:
            raise ch.PolicyError("Signing key could not be created exclusively") from None
        created = os.fstat(fd)
        created_identity = (created.st_dev, created.st_ino)
        if not stat.S_ISREG(created.st_mode) or created.st_uid != os.geteuid():
            raise ch.PolicyError("New signing key file is not owned by the effective user")
        os.fchmod(fd, 0o600)
        written = os.fstat(fd)
        if not stat.S_ISREG(written.st_mode) or stat.S_IMODE(written.st_mode) != 0o600:
            raise ch.PolicyError("Signing key file must be owner-only (0600)")
        view = memoryview(private_bytes)
        while view:
            count = os.write(fd, view)
            if count <= 0:
                raise ch.PolicyError("Signing key write was incomplete")
            view = view[count:]
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.fsync(dir_fd)
        return _public_result(role, filename, signer, "owner_only_local_posix")
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
            fd = -1
        if created_identity is not None and _created_file_still_matches(dir_fd, filename, created_identity):
            try:
                os.unlink(filename, dir_fd=dir_fd)
            except OSError:
                pass
        raise
    finally:
        if fd >= 0:
            os.close(fd)
        os.close(dir_fd)
