"""Native Windows owner-only signing-key file verification and creation.

This module never changes ACLs of existing paths, installs services or proves
disk encryption. It verifies that a file and its immediate parent directory
are on a fixed local NTFS drive with protected DACLs granting only the current
Windows account SID. Creation requires an already protected parent, locks its
ancestors without delete sharing, and creates a new exclusive file with a
protected owner-only DACL before writing any bytes. Local administrators and
the kernel are outside this file-DACL threat model.
"""
from __future__ import annotations

from contextlib import contextmanager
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
    if ($env:FACTORIX_KEY_ACL_OUTPUT_SID -eq '1' -and $kind -eq 'directory') {
        Write-Output $sid
    } else {
        Write-Output 'OK'
    }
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


def _check_acl(path: Path, kind: str, return_sid: bool = False) -> str | None:
    if return_sid and kind != "directory":
        raise WindowsKeyPolicyError("Only directory ACL verification can return the current SID")
    encoded = base64.b64encode(_ACL_SCRIPT.encode("utf-16le")).decode("ascii")
    shell = _powershell()
    # A PowerShell 7 parent may put incompatible modules ahead of Windows PowerShell.
    # Resolve the inbox Get-Acl cmdlet only from the selected system shell.
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    env["PSModulePath"] = os.fspath(shell.parent / "Modules")
    env["FACTORIX_KEY_ACL_PATH"] = os.fspath(path)
    env["FACTORIX_KEY_ACL_KIND"] = kind
    if return_sid:
        env["FACTORIX_KEY_ACL_OUTPUT_SID"] = "1"
    else:
        env.pop("FACTORIX_KEY_ACL_OUTPUT_SID", None)
    try:
        result = subprocess.run(
            [os.fspath(shell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise WindowsKeyPolicyError("Windows owner-only ACL verification could not run") from None
    output = result.stdout.strip()
    if result.returncode == 40:
        raise WindowsKeyPolicyError("Windows could not inspect the signing key ACL")
    if result.returncode != 0 or len(result.stdout) > 256:
        raise WindowsKeyPolicyError("Windows signing key path does not have an owner-only protected ACL")
    if not return_sid:
        if output != b"OK" or len(result.stdout) > 16:
            raise WindowsKeyPolicyError("Windows signing key path does not have an owner-only protected ACL")
        return None
    try:
        sid = output.decode("ascii")
    except UnicodeDecodeError:
        raise WindowsKeyPolicyError("Windows account SID returned by ACL verification was invalid") from None
    if not re.fullmatch(r"S-1-[0-9]+(?:-[0-9]+){1,14}", sid):
        raise WindowsKeyPolicyError("Windows account SID returned by ACL verification was invalid")
    return sid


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


_RESERVED_COMPONENT = re.compile(
    r"(?i)^(con|prn|aux|nul|clock\$|conin\$|conout\$|com[1-9¹²³]|lpt[1-9¹²³])(\..*)?$"
)
_INVALID_COMPONENT_CHAR = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _conventional_windows_path(path: Path) -> tuple[str, list[str]]:
    original = os.fspath(path)
    if not isinstance(original, str):
        raise WindowsKeyPolicyError("Windows signing key path must be a conventional text path")
    if len(original) < 4 or len(original) > 32767:
        raise WindowsKeyPolicyError("Windows signing key path must be a conventional absolute local drive path")
    if (
        original[0] not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
        or original[1:3] != ":\\"
    ):
        raise WindowsKeyPolicyError("Windows signing key path must be a conventional absolute local drive path")
    parts = original[3:].split("\\")
    for part in parts:
        if (
            not part
            or part in (".", "..")
            or part.endswith((" ", "."))
            or _INVALID_COMPONENT_CHAR.search(part)
            or _RESERVED_COMPONENT.fullmatch(part)
        ):
            raise WindowsKeyPolicyError("Windows signing key path contains an ambiguous or reserved component")
    return original, parts


def _win32_bindings() -> dict[str, object]:
    import ctypes

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [
            ("nLength", ctypes.c_uint32),
            ("lpSecurityDescriptor", ctypes.c_void_p),
            ("bInheritHandle", ctypes.c_int),
        ]

    class FileTime(ctypes.Structure):
        _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

    class ByHandleFileInformation(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", ctypes.c_uint32),
            ("ftCreationTime", FileTime),
            ("ftLastAccessTime", FileTime),
            ("ftLastWriteTime", FileTime),
            ("dwVolumeSerialNumber", ctypes.c_uint32),
            ("nFileSizeHigh", ctypes.c_uint32),
            ("nFileSizeLow", ctypes.c_uint32),
            ("nNumberOfLinks", ctypes.c_uint32),
            ("nFileIndexHigh", ctypes.c_uint32),
            ("nFileIndexLow", ctypes.c_uint32),
        ]

    class FileDispositionInfo(ctypes.Structure):
        _fields_ = [("DeleteFile", ctypes.c_int)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
    ]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    kernel32.GetFileInformationByHandle.argtypes = [ctypes.c_void_p, ctypes.POINTER(ByHandleFileInformation)]
    kernel32.GetFileInformationByHandle.restype = ctypes.c_int
    kernel32.GetFinalPathNameByHandleW.argtypes = [
        ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
    ]
    kernel32.GetFinalPathNameByHandleW.restype = ctypes.c_uint32
    kernel32.WriteFile.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p,
    ]
    kernel32.WriteFile.restype = ctypes.c_int
    kernel32.FlushFileBuffers.argtypes = [ctypes.c_void_p]
    kernel32.FlushFileBuffers.restype = ctypes.c_int
    kernel32.SetFileInformationByHandle.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32,
    ]
    kernel32.SetFileInformationByHandle.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    kernel32.CreateDirectoryW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p]
    kernel32.CreateDirectoryW.restype = ctypes.c_int
    kernel32.MoveFileExW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
    kernel32.MoveFileExW.restype = ctypes.c_int
    kernel32.DeleteFileW.argtypes = [ctypes.c_wchar_p]
    kernel32.DeleteFileW.restype = ctypes.c_int
    kernel32.RemoveDirectoryW.argtypes = [ctypes.c_wchar_p]
    kernel32.RemoveDirectoryW.restype = ctypes.c_int
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        ctypes.c_wchar_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p,
    ]
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = ctypes.c_int
    return {
        "ctypes": ctypes, "kernel32": kernel32, "advapi32": advapi32,
        "SecurityAttributes": SecurityAttributes, "ByHandleFileInformation": ByHandleFileInformation,
        "FileDispositionInfo": FileDispositionInfo, "invalid_handle": ctypes.c_void_p(-1).value,
    }


def _invalid_handle(api: dict[str, object], handle: object) -> bool:
    return handle is None or handle == api["invalid_handle"]


def _handle_basics(api: dict[str, object], handle: int) -> tuple[int, int]:
    ctypes = api["ctypes"]
    kernel32 = api["kernel32"]
    info = api["ByHandleFileInformation"]()
    if not kernel32.GetFileInformationByHandle(handle, ctypes.byref(info)):
        raise WindowsKeyPolicyError("Windows signing key path handle could not be inspected")
    return info.dwFileAttributes, info.nNumberOfLinks


def _verify_final_path(api: dict[str, object], handle: int, expected: str) -> None:
    ctypes = api["ctypes"]
    kernel32 = api["kernel32"]
    buffer = ctypes.create_unicode_buffer(32768)
    count = kernel32.GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0)
    if count == 0 or count >= len(buffer):
        raise WindowsKeyPolicyError("Windows signing key path handle could not be resolved")
    final = buffer.value
    if not final.startswith("\\\\?\\") or final.startswith("\\\\?\\UNC\\"):
        raise WindowsKeyPolicyError("Windows signing key path must resolve to a conventional local drive path")
    if final[4:].casefold() != expected.casefold():
        raise WindowsKeyPolicyError("Windows signing key path must not use an alias, link or reparse point")


def _open_locked_directory(api: dict[str, object], path: str) -> int:
    ctypes = api["ctypes"]
    kernel32 = api["kernel32"]
    handle = kernel32.CreateFileW(
        path, 0x80, 0x3, None, 3, 0x02200000, None
    )  # FILE_READ_ATTRIBUTES, share read/write, OPEN_EXISTING, backup semantics | open reparse point
    if _invalid_handle(api, handle):
        raise WindowsKeyPolicyError("Windows signing key parent path could not be opened safely")
    try:
        attributes, _links = _handle_basics(api, handle)
        if attributes & 0x10 == 0 or attributes & 0x400:
            raise WindowsKeyPolicyError("Windows signing key parent path must be a real directory")
        _verify_final_path(api, handle, path)
        return handle
    except BaseException:
        kernel32.CloseHandle(handle)
        raise


@contextmanager
def locked_directories(path: Path, api: dict[str, object]):
    """Open every component of an absolute conventional path without delete sharing."""
    raw, parts = _conventional_windows_path(Path(path))
    ancestors = [raw[:3]]
    prefix = raw[:3]
    for part in parts[:-1]:
        prefix = prefix + part if prefix.endswith("\\") else prefix + "\\" + part
        ancestors.append(prefix)
    locked: list[int] = []
    try:
        for directory in ancestors:
            locked.append(_open_locked_directory(api, directory))
        yield raw, ancestors
    finally:
        for handle in reversed(locked):
            api["kernel32"].CloseHandle(handle)


@contextmanager
def owner_only_attributes(api: dict[str, object], sid: str):
    """Yield security attributes with an explicit protected owner-only DACL."""
    if not isinstance(sid, str) or not re.fullmatch(r"S-1-[0-9]+(?:-[0-9]+){1,14}", sid):
        raise WindowsKeyPolicyError("Windows account SID returned by ACL verification was invalid")
    ctypes = api["ctypes"]
    kernel32 = api["kernel32"]
    advapi32 = api["advapi32"]
    descriptor = ctypes.c_void_p(0)
    try:
        sddl = f"O:{sid}D:P(A;;FA;;;{sid})"
        if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, 1, ctypes.byref(descriptor), None
        ) or not descriptor.value:
            raise WindowsKeyPolicyError("Windows owner-only security descriptor could not be created")
        attributes = api["SecurityAttributes"]()
        attributes.nLength = ctypes.sizeof(attributes)
        attributes.lpSecurityDescriptor = descriptor.value
        attributes.bInheritHandle = 0
        yield attributes
    finally:
        if descriptor.value:
            kernel32.LocalFree(descriptor)


def _write_handle(handle: int, data: bytes, kernel32: object, ctypes: object) -> None:
    buffer = ctypes.create_string_buffer(data, len(data))
    offset = 0
    while offset < len(data):
        written = ctypes.c_uint32(0)
        if not kernel32.WriteFile(
            handle,
            ctypes.c_void_p(ctypes.addressof(buffer) + offset),
            len(data) - offset,
            ctypes.byref(written),
            None,
        ) or written.value <= 0:
            raise OSError("Windows signing key write failed")
        if written.value > len(data) - offset:
            raise OSError("Windows signing key write failed")
        offset += written.value


def _flush_handle(handle: int, kernel32: object, _ctypes: object) -> None:
    if not kernel32.FlushFileBuffers(handle):
        raise OSError("Windows signing key flush failed")


def write_owner_only_key(path: Path, data: bytes, maximum: int = 16 * 1024) -> None:
    """Create a new file with a protected owner-only DACL before writing bytes."""
    if sys.platform != "win32" or os.name != "nt":
        raise WindowsKeyPolicyError("Native Windows key creation is available only on Windows")
    if type(maximum) is not int or maximum <= 0 or maximum > 1024 * 1024:
        raise WindowsKeyPolicyError("Invalid signing key size bound")
    if not isinstance(data, bytes) or not data or len(data) > maximum:
        raise WindowsKeyPolicyError("Signing key data is empty or exceeds its size bound")
    api = _win32_bindings()
    ctypes = api["ctypes"]
    kernel32 = api["kernel32"]
    with locked_directories(Path(path), api) as (raw, ancestors):
        parent = ancestors[-1]
        file_handle: int | None = None
        created = False
        try:
            sid = _check_acl(Path(parent), "directory", return_sid=True)
            if sid is None:
                raise WindowsKeyPolicyError("Windows account SID returned by ACL verification was invalid")
            with owner_only_attributes(api, sid) as attributes:
                file_handle = kernel32.CreateFileW(
                    raw, 0x40010080, 0, ctypes.byref(attributes), 1, 0x00200080, None
                )  # GENERIC_WRITE|DELETE|FILE_READ_ATTRIBUTES, exclusive, CREATE_NEW, NORMAL|OPEN_REPARSE_POINT
            if _invalid_handle(api, file_handle):
                error = ctypes.get_last_error()
                file_handle = None
                if error in (80, 183):
                    raise WindowsKeyPolicyError("Signing key already exists; refusing to overwrite")
                raise WindowsKeyPolicyError("Windows signing key could not be created exclusively")
            created = True
            file_attributes, links = _handle_basics(api, file_handle)
            if file_attributes & 0x10 or file_attributes & 0x400:
                raise WindowsKeyPolicyError("New signing key must be a real non-reparse file")
            if links != 1:
                raise WindowsKeyPolicyError("New signing key must have exactly one hard link")
            _verify_final_path(api, file_handle, raw)
            _write_handle(file_handle, data, kernel32, ctypes)
            _flush_handle(file_handle, kernel32, ctypes)
            closing = file_handle
            if not kernel32.CloseHandle(closing):
                file_handle = None
                raise WindowsKeyPolicyError("New Windows signing key could not be finalized safely")
            file_handle = None
        except BaseException as exc:
            cleanup_failed = False
            if file_handle is not None:
                if created:
                    disposition = api["FileDispositionInfo"](1)
                    if not kernel32.SetFileInformationByHandle(
                        file_handle, 4, ctypes.byref(disposition), ctypes.sizeof(disposition)
                    ):
                        cleanup_failed = True
                if not kernel32.CloseHandle(file_handle):
                    cleanup_failed = True
                file_handle = None
                if created:
                    try:
                        os.lstat(raw)
                    except FileNotFoundError:
                        pass
                    except OSError:
                        cleanup_failed = True
                    else:
                        cleanup_failed = True
            if cleanup_failed:
                raise WindowsKeyPolicyError("Newly created Windows signing key could not be removed safely") from None
            if isinstance(exc, WindowsKeyPolicyError):
                raise
            if isinstance(exc, OSError):
                raise WindowsKeyPolicyError("Windows signing key could not be created safely") from None
            raise
