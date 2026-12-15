"""Read-only native Windows owner-only ACL verification for signing keys.

This module does not create keys, change ACLs, install services or prove disk
encryption. It verifies that a key file and its immediate parent directory are
on a fixed local NTFS drive with protected DACLs granting only the current
Windows account SID, then reads the bounded bytes. Local administrators and the
kernel are outside this file-DACL threat model.
"""
from __future__ import annotations

import base64
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


class WindowsKeyPolicyError(RuntimeError):
    """Windows key path or ACL did not satisfy the owner-only policy."""


_ACL_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try {
    $path = $env:FACTORIX_KEY_ACL_PATH
    $kind = $env:FACTORIX_KEY_ACL_KIND
    if ([string]::IsNullOrWhiteSpace($path)) { exit 20 }
    $item = Get-Item -LiteralPath $path -Force -ErrorAction Stop
    $isDir = $item.PSIsContainer
    if (($kind -eq 'directory') -ne $isDir) { exit 21 }
    $root = [System.IO.Path]::GetPathRoot($item.FullName)
    $drive = New-Object System.IO.DriveInfo($root)
    if ($drive.DriveType -ne [System.IO.DriveType]::Fixed -or $drive.DriveFormat -ne 'NTFS') { exit 22 }
    $sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $acl = Get-Acl -LiteralPath $path -ErrorAction Stop
    $raw = New-Object System.Security.AccessControl.RawSecurityDescriptor($acl.GetSecurityDescriptorBinaryForm(), 0)
    if ($null -eq $raw.Owner -or $raw.Owner.Value -ne $sid) { exit 23 }
    $protectedFlag = [int][System.Security.AccessControl.ControlFlags]::DiscretionaryAclProtected
    if (([int]$raw.ControlFlags -band $protectedFlag) -eq 0) { exit 24 }
    $dacl = $raw.DiscretionaryAcl
    if ($null -eq $dacl -or $dacl.Count -lt 1) { exit 25 }
    $canRead = $false
    foreach ($ace in $dacl) {
        if ($ace -isnot [System.Security.AccessControl.CommonAce]) { exit 26 }
        if ($ace.AceQualifier -ne [System.Security.AccessControl.AceQualifier]::AccessAllowed) { exit 27 }
        if ($ace.IsCallback) { exit 28 }
        $blockedFlags = [int][System.Security.AccessControl.AceFlags]::Inherited -bor [int][System.Security.AccessControl.AceFlags]::InheritOnly
        if (([int]$ace.AceFlags -band $blockedFlags) -ne 0) { exit 29 }
        if ($ace.SecurityIdentifier.Value -ne $sid) { exit 30 }
        if (($ace.AccessMask -band 1) -ne 0) { $canRead = $true }
    }
    if (-not $canRead) { exit 31 }
    Write-Output 'OK'
    exit 0
} catch {
    exit 40
}
""".strip()


def _powershell() -> Path:
    system_root = os.environ.get("SystemRoot")
    if not system_root:
        raise WindowsKeyPolicyError("Windows system root is unavailable for ACL verification")
    path = Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if not path.is_file():
        raise WindowsKeyPolicyError("Windows PowerShell is unavailable for ACL verification")
    return path


def _check_acl(path: Path, kind: str) -> None:
    encoded = base64.b64encode(_ACL_SCRIPT.encode("utf-16le")).decode("ascii")
    env = os.environ.copy()
    env["FACTORIX_KEY_ACL_PATH"] = os.fspath(path)
    env["FACTORIX_KEY_ACL_KIND"] = kind
    try:
        result = subprocess.run(
            [os.fspath(_powershell()), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise WindowsKeyPolicyError("Windows owner-only ACL verification could not run") from None
    if result.returncode != 0 or result.stdout.strip() != b"OK" or len(result.stdout) > 16:
        raise WindowsKeyPolicyError("Windows signing key path does not have an owner-only protected ACL")


def _lstat(path: Path) -> os.stat_result:
    try:
        return os.lstat(path)
    except OSError:
        raise WindowsKeyPolicyError("Windows signing key path is unavailable") from None


def _reject_reparse(path: Path, info: os.stat_result) -> None:
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    ):
        raise WindowsKeyPolicyError("Windows signing key path must not contain links or reparse points")


def read_owner_only_key(path: Path, maximum: int) -> bytes:
    """Verify the Windows owner-only ACL and return bounded regular-file bytes."""
    if sys.platform != "win32" or os.name != "nt":
        raise WindowsKeyPolicyError("Native Windows key ACL verification is available only on Windows")
    if type(maximum) is not int or maximum <= 0 or maximum > 1024 * 1024:
        raise WindowsKeyPolicyError("Invalid signing key size bound")
    original = Path(path)
    if ".." in original.parts:
        raise WindowsKeyPolicyError("Windows signing key path must not contain parent traversal")
    candidate = Path(os.path.abspath(os.fspath(original)))
    drive = candidate.drive
    if not re.fullmatch(r"[A-Za-z]:", drive) or not candidate.is_absolute():
        raise WindowsKeyPolicyError("Windows signing key path must be on a fixed local drive")
    if len(os.fspath(candidate)) > 32767:
        raise WindowsKeyPolicyError("Windows signing key path exceeds its size bound")

    for ancestor in (candidate, *candidate.parents):
        info = _lstat(ancestor)
        _reject_reparse(ancestor, info)
        if ancestor != candidate and not stat.S_ISDIR(info.st_mode):
            raise WindowsKeyPolicyError("Windows signing key parent must be a real directory")
    parent = candidate.parent
    file_info = _lstat(candidate)
    if not stat.S_ISREG(file_info.st_mode):
        raise WindowsKeyPolicyError("Windows signing key path must be a regular file")
    if file_info.st_nlink != 1:
        raise WindowsKeyPolicyError("Windows signing key must not have additional hard links")
    if file_info.st_size <= 0 or file_info.st_size > maximum:
        raise WindowsKeyPolicyError("Windows signing key is empty or exceeds its size bound")

    _check_acl(parent, "directory")
    _check_acl(candidate, "file")

    try:
        stream = open(candidate, "rb")
    except OSError:
        raise WindowsKeyPolicyError("Windows signing key could not be opened") from None
    try:
        opened = os.fstat(stream.fileno())
        _reject_reparse(candidate, opened)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_nlink != 1
            or opened.st_dev != file_info.st_dev
            or opened.st_ino != file_info.st_ino
            or opened.st_size != file_info.st_size
        ):
            raise WindowsKeyPolicyError("Windows signing key changed while it was being opened")
        if opened.st_size <= 0 or opened.st_size > maximum:
            raise WindowsKeyPolicyError("Windows signing key is empty or exceeds its size bound")
        data = stream.read(maximum + 1)
        closed_fd = os.fstat(stream.fileno())
    except OSError:
        raise WindowsKeyPolicyError("Windows signing key could not be read") from None
    finally:
        stream.close()
    after = _lstat(candidate)
    _reject_reparse(candidate, after)
    if (
        len(data) != file_info.st_size
        or not 0 < len(data) <= maximum
        or not stat.S_ISREG(after.st_mode)
        or after.st_nlink != 1
        or after.st_dev != opened.st_dev
        or after.st_ino != opened.st_ino
        or after.st_size != opened.st_size
        or closed_fd.st_dev != opened.st_dev
        or closed_fd.st_ino != opened.st_ino
        or closed_fd.st_size != opened.st_size
    ):
        raise WindowsKeyPolicyError("Windows signing key changed while it was being read")
    return data
