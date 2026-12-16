"""Native Windows owner-only store backend for static TUF repositories.

This module is imported lazily on native Windows.  It keeps the POSIX store
implementation untouched while applying the same owner-only NTFS ACL policy used
by key generation/initialization: fixed local NTFS, protected DACL granting only
the current account SID, no links/reparse points, owner-only subdirectories and
owner-only atomically-created/replaced files.  It does not claim power-loss
durability or disk encryption.
"""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
import hashlib
import os
from pathlib import Path
import re
import stat
import sys
import uuid
from typing import Iterable

from . import windows_key_acl
from .channel_store import (
    CHUNK_SIZE,
    CasConflict,
    ImmutableConflict,
    MAX_IMMUTABLE_METADATA_BYTES,
    MAX_METADATA_FILE_BYTES,
    MAX_RELATIVE_SMALL_BYTES,
    StaticRepositoryStore,
    StoreError,
    _ROLES,
    _SHA256_RE,
    split_safe_relpath,
    validate_channel,
)

_REPARSE_ATTRIBUTE = 0x400
_SE_FILE_OBJECT = 1
_OWNER_SECURITY_INFORMATION = 0x1
_DACL_SECURITY_INFORMATION = 0x4
_SE_DACL_PROTECTED = 0x1000
_TOKEN_QUERY = 0x8
_TOKEN_USER = 1
_DRIVE_FIXED = 3
_FILE_READ_DATA = 0x1
_ACE_INHERITED = 0x10
_ACE_INHERIT_ONLY = 0x08
_LOCKFILE_FAIL_IMMEDIATELY = 0x1
_LOCKFILE_EXCLUSIVE_LOCK = 0x2


class _Acl(ctypes.Structure):
    _fields_ = [
        ("AclRevision", ctypes.c_ubyte),
        ("Sbz1", ctypes.c_ubyte),
        ("AclSize", ctypes.c_uint16),
        ("AceCount", ctypes.c_uint16),
        ("Sbz2", ctypes.c_uint16),
    ]


class _AceHeader(ctypes.Structure):
    _fields_ = [
        ("AceType", ctypes.c_ubyte),
        ("AceFlags", ctypes.c_ubyte),
        ("AceSize", ctypes.c_uint16),
    ]


class _Overlapped(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_void_p),
        ("InternalHigh", ctypes.c_void_p),
        ("Offset", ctypes.c_uint32),
        ("OffsetHigh", ctypes.c_uint32),
        ("hEvent", ctypes.c_void_p),
    ]


_ACL_API: dict[str, object] | None = None
_SID_STRING: str | None = None


def _require_windows() -> None:
    if sys.platform != "win32" or os.name != "nt":
        raise windows_key_acl.WindowsKeyPolicyError("Native Windows repository operations are available only on Windows")


def _acl_api() -> dict[str, object]:
    global _ACL_API
    _require_windows()
    if _ACL_API is not None:
        return _ACL_API
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    kernel32.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
    kernel32.GetDriveTypeW.restype = ctypes.c_uint32
    kernel32.GetVolumeInformationW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    kernel32.GetVolumeInformationW.restype = ctypes.c_int
    kernel32.LockFileEx.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    kernel32.LockFileEx.restype = ctypes.c_int
    kernel32.UnlockFileEx.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    kernel32.UnlockFileEx.restype = ctypes.c_int
    advapi32.OpenProcessToken.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.OpenProcessToken.restype = ctypes.c_int
    advapi32.GetTokenInformation.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    advapi32.GetTokenInformation.restype = ctypes.c_int
    advapi32.ConvertSidToStringSidW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.ConvertSidToStringSidW.restype = ctypes.c_int
    advapi32.GetNamedSecurityInfoW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.GetNamedSecurityInfoW.restype = ctypes.c_uint32
    advapi32.GetSecurityDescriptorControl.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint16),
        ctypes.POINTER(ctypes.c_uint32),
    ]
    advapi32.GetSecurityDescriptorControl.restype = ctypes.c_int
    advapi32.GetAce.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.GetAce.restype = ctypes.c_int
    _ACL_API = {"ctypes": ctypes, "kernel32": kernel32, "advapi32": advapi32}
    return _ACL_API


def _sid_to_string(api: dict[str, object], sid_ptr: int) -> str:
    if not sid_ptr:
        raise windows_key_acl.WindowsKeyPolicyError("Windows account SID was unavailable")
    advapi32 = api["advapi32"]
    kernel32 = api["kernel32"]
    ctypes_ = api["ctypes"]
    raw = ctypes_.c_void_p()
    if not advapi32.ConvertSidToStringSidW(ctypes_.c_void_p(sid_ptr), ctypes_.byref(raw)) or not raw.value:
        raise windows_key_acl.WindowsKeyPolicyError("Windows account SID could not be rendered")
    try:
        text = ctypes_.wstring_at(raw.value)
    finally:
        kernel32.LocalFree(raw)
    if not isinstance(text, str) or not re.fullmatch(r"S-1-[0-9]+(?:-[0-9]+){1,14}", text):
        raise windows_key_acl.WindowsKeyPolicyError("Windows account SID returned by ACL verification was invalid")
    return text


def current_windows_sid() -> str:
    """Return the current process account SID as a validated SID string."""
    global _SID_STRING
    if _SID_STRING is not None:
        return _SID_STRING
    api = _acl_api()
    advapi32 = api["advapi32"]
    kernel32 = api["kernel32"]
    ctypes_ = api["ctypes"]
    token = ctypes_.c_void_p()
    if not advapi32.OpenProcessToken(
        kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes_.byref(token)
    ) or not token.value:
        raise windows_key_acl.WindowsKeyPolicyError("Windows process token could not be opened for ACL verification")
    try:
        size = ctypes_.c_uint32(0)
        advapi32.GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes_.byref(size))
        if size.value < ctypes_.sizeof(ctypes_.c_void_p) or size.value > 65536:
            raise windows_key_acl.WindowsKeyPolicyError("Windows process token SID size is invalid")
        buffer = ctypes_.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(token, _TOKEN_USER, buffer, size.value, ctypes_.byref(size)):
            raise windows_key_acl.WindowsKeyPolicyError("Windows process token SID could not be read")
        sid_ptr = ctypes_.cast(buffer, ctypes_.POINTER(ctypes_.c_void_p)).contents.value
        _SID_STRING = _sid_to_string(api, sid_ptr)
        return _SID_STRING
    finally:
        kernel32.CloseHandle(token)


def _check_fixed_ntfs(api: dict[str, object], raw: str) -> None:
    drive = os.path.splitdrive(raw)[0]
    if not re.fullmatch(r"[A-Za-z]:", drive):
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path must be on a fixed local drive")
    root = drive + "\\"
    kernel32 = api["kernel32"]
    if kernel32.GetDriveTypeW(root) != _DRIVE_FIXED:
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path must be on a fixed local drive")
    buffer = ctypes.create_unicode_buffer(64)
    if not kernel32.GetVolumeInformationW(
        root, None, 0, None, None, None, ctypes.cast(buffer, ctypes.c_void_p), len(buffer)
    ):
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository volume could not be inspected")
    if buffer.value.casefold() != "ntfs":
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository volume must be NTFS")


def check_owner_only_acl(path: Path, kind: str, *, return_sid: bool = False) -> str | None:
    """Verify the native owner-only protected NTFS DACL policy for one path."""
    _require_windows()
    if kind not in {"file", "directory"}:
        raise windows_key_acl.WindowsKeyPolicyError("Unsupported Windows ACL path kind")
    raw = os.fspath(Path(path))
    try:
        info = os.lstat(raw)
    except OSError:
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path could not be inspected") from None
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & _REPARSE_ATTRIBUTE:
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path must not contain links or reparse points")
    if kind == "directory" and not stat.S_ISDIR(info.st_mode):
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path must be a real directory")
    if kind == "file" and not stat.S_ISREG(info.st_mode):
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository metadata must be a regular file")
    api = _acl_api()
    advapi32 = api["advapi32"]
    kernel32 = api["kernel32"]
    ctypes_ = api["ctypes"]
    _check_fixed_ntfs(api, raw)
    sid = current_windows_sid()
    owner = ctypes_.c_void_p()
    dacl = ctypes_.c_void_p()
    descriptor = ctypes_.c_void_p()
    rc = advapi32.GetNamedSecurityInfoW(
        raw,
        _SE_FILE_OBJECT,
        _OWNER_SECURITY_INFORMATION | _DACL_SECURITY_INFORMATION,
        ctypes_.byref(owner),
        None,
        ctypes_.byref(dacl),
        None,
        ctypes_.byref(descriptor),
    )
    if rc != 0 or not descriptor.value:
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path does not have an owner-only protected ACL")
    try:
        control = ctypes_.c_uint16(0)
        revision = ctypes_.c_uint32(0)
        if not advapi32.GetSecurityDescriptorControl(
            descriptor, ctypes_.byref(control), ctypes_.byref(revision)
        ):
            raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository ACL could not be inspected")
        if not (control.value & _SE_DACL_PROTECTED):
            raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path does not have an owner-only protected ACL")
        if not owner.value or not dacl.value:
            raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path does not have an owner-only protected ACL")
        if _sid_to_string(api, owner.value) != sid:
            raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path does not have an owner-only protected ACL")
        acl = ctypes_.cast(dacl, ctypes_.POINTER(_Acl)).contents
        if acl.AceCount < 1:
            raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path does not have an owner-only protected ACL")
        can_read = False
        for index in range(acl.AceCount):
            ace = ctypes_.c_void_p()
            if not advapi32.GetAce(dacl, index, ctypes_.byref(ace)) or not ace.value:
                raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository ACL could not be inspected")
            header = ctypes_.cast(ace, ctypes_.POINTER(_AceHeader)).contents
            if header.AceType != 0:
                raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path does not have an owner-only protected ACL")
            if header.AceSize < 8 or header.AceFlags & (_ACE_INHERITED | _ACE_INHERIT_ONLY):
                raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path does not have an owner-only protected ACL")
            mask = ctypes_.c_uint32.from_address(ace.value + 4).value
            ace_sid = _sid_to_string(api, ace.value + 8)
            if ace_sid != sid:
                raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path does not have an owner-only protected ACL")
            if mask & _FILE_READ_DATA:
                can_read = True
        if not can_read:
            raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path does not have an owner-only protected ACL")
        return sid if return_sid else None
    finally:
        kernel32.LocalFree(descriptor)


def _lstat_kind(raw: str, *, directory: bool) -> os.stat_result:
    try:
        info = os.lstat(raw)
    except OSError:
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path could not be inspected safely") from None
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & _REPARSE_ATTRIBUTE:
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path must not contain links or reparse points")
    if directory and not stat.S_ISDIR(info.st_mode):
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path must be a real directory")
    if not directory and not stat.S_ISREG(info.st_mode):
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository metadata must be a regular file")
    return info


def _assert_no_reparse_chain(raw: str) -> None:
    candidate = Path(raw)
    if ".." in candidate.parts:
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path must not contain parent traversal")
    for item in (candidate, *candidate.parents):
        try:
            info = os.lstat(os.fspath(item))
        except OSError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & _REPARSE_ATTRIBUTE:
            raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path must not contain links or reparse points")


def _raw_path(path: Path) -> str:
    candidate = Path(path)
    original = os.fspath(candidate)
    if not isinstance(original, str):
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path must be conventional text")
    if ".." in candidate.parts:
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path must not contain parent traversal")
    if not os.path.isabs(original):
        candidate = Path(os.path.abspath(original))
    raw, _parts = windows_key_acl._conventional_windows_path(candidate)
    _assert_no_reparse_chain(raw)
    return raw


def _store_raw(path: Path) -> str:
    try:
        return _raw_path(path)
    except windows_key_acl.WindowsKeyPolicyError as exc:
        raise StoreError(str(exc)) from None


def _store_check(path: Path, kind: str, *, return_sid: bool = False) -> str | None:
    try:
        return check_owner_only_acl(Path(path), kind, return_sid=return_sid)
    except windows_key_acl.WindowsKeyPolicyError as exc:
        raise StoreError(str(exc)) from None


def _win_api() -> dict[str, object]:
    return windows_key_acl._win32_bindings()


def _create_directory_raw(raw: str, sid: str) -> bool:
    api = _win_api()
    ctypes_ = api["ctypes"]
    with windows_key_acl.owner_only_attributes(api, sid) as attributes:
        ok = api["kernel32"].CreateDirectoryW(raw, ctypes_.byref(attributes))
    if ok:
        return True
    error = ctypes_.get_last_error()
    if error in (80, 183):
        return False
    raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository directory could not be created exclusively")


def create_owner_only_directory(path: Path) -> None:
    """Create a brand-new directory with a protected owner-only DACL."""
    _require_windows()
    try:
        raw = _raw_path(path)
    except windows_key_acl.WindowsKeyPolicyError:
        raise
    if os.path.lexists(raw):
        raise FileExistsError(raw)
    api = _win_api()
    sid = current_windows_sid()
    with windows_key_acl.locked_directories(Path(raw), api):
        if not _create_directory_raw(raw, sid):
            raise FileExistsError(raw)
    _lstat_kind(raw, directory=True)
    try:
        check_owner_only_acl(Path(raw), "directory")
    except windows_key_acl.WindowsKeyPolicyError:
        raise windows_key_acl.WindowsKeyPolicyError("New Windows TUF directory does not have an owner-only protected ACL") from None


def _create_temp_file(api: dict[str, object], raw: str, sid: str, *, label: str = "TUF repository file") -> int:
    ctypes_ = api["ctypes"]
    kernel32 = api["kernel32"]
    with windows_key_acl.owner_only_attributes(api, sid) as attributes:
        handle = kernel32.CreateFileW(raw, 0x40010080, 0, ctypes_.byref(attributes), 1, 0x00200080, None)
    if windows_key_acl._invalid_handle(api, handle):
        error = ctypes_.get_last_error()
        if error in (80, 183):
            raise FileExistsError(raw)
        raise windows_key_acl.WindowsKeyPolicyError(f"Windows {label} could not be created exclusively")
    try:
        attributes_value, links = windows_key_acl._handle_basics(api, handle)
        if attributes_value & 0x10 or attributes_value & _REPARSE_ATTRIBUTE:
            raise windows_key_acl.WindowsKeyPolicyError(f"New Windows {label} must be a real non-reparse file")
        if links != 1:
            raise windows_key_acl.WindowsKeyPolicyError(f"New Windows {label} must have exactly one hard link")
        windows_key_acl._verify_final_path(api, handle, raw)
        return handle
    except BaseException:
        disposition = api["FileDispositionInfo"](1)
        kernel32.SetFileInformationByHandle(
            handle, 4, ctypes_.byref(disposition), ctypes_.sizeof(disposition)
        )
        kernel32.CloseHandle(handle)
        raise


def _close_file_handle(api: dict[str, object], handle: int, *, delete: bool = False) -> None:
    ctypes_ = api["ctypes"]
    kernel32 = api["kernel32"]
    if delete:
        disposition = api["FileDispositionInfo"](1)
        if not kernel32.SetFileInformationByHandle(
            handle, 4, ctypes_.byref(disposition), ctypes_.sizeof(disposition)
        ):
            raise windows_key_acl.WindowsKeyPolicyError("New Windows TUF repository file could not be removed safely")
    if not kernel32.CloseHandle(handle):
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository file could not be finalized safely")


def _write_temp_bytes(parent_raw: str, data: bytes, sid: str, *, label: str = "TUF repository file") -> str:
    api = _win_api()
    ctypes_ = api["ctypes"]
    kernel32 = api["kernel32"]
    temp_raw = os.path.join(parent_raw, f".tmp-{uuid.uuid4().hex}")
    handle: int | None = None
    try:
        handle = _create_temp_file(api, temp_raw, sid, label=label)
        windows_key_acl._write_handle(handle, data, kernel32, ctypes_)
        windows_key_acl._flush_handle(handle, kernel32, ctypes_)
        _close_file_handle(api, handle)
        handle = None
        return temp_raw
    except BaseException:
        if handle is not None:
            try:
                _close_file_handle(api, handle, delete=True)
            except BaseException:
                pass
            handle = None
        try:
            os.unlink(temp_raw)
        except OSError:
            pass
        raise


def _write_owner_only_bytes_locked(target_raw: str, parent_raw: str, data: bytes, *, replace: bool, sid: str) -> bool:
    temp_raw = _write_temp_bytes(parent_raw, data, sid)
    api = _win_api()
    kernel32 = api["kernel32"]
    moved = False
    try:
        flags = 9 if replace else 8  # MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH / WRITE_THROUGH
        if kernel32.MoveFileExW(temp_raw, target_raw, flags):
            moved = True
        else:
            error = ctypes.get_last_error()
            if not replace and os.path.lexists(target_raw):
                return False
            raise windows_key_acl.WindowsKeyPolicyError(
                f"Windows TUF repository file could not be moved atomically (error {error})"
            )
        return True
    finally:
        if not moved:
            try:
                os.unlink(temp_raw)
            except OSError:
                pass


def write_owner_only_bytes(target: Path, data: bytes, *, replace: bool = False) -> bool:
    """Create/replace a small owner-only file atomically inside an owner-only parent."""
    _require_windows()
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository data is empty or invalid")
    target_raw = _raw_path(target)
    parent_raw = os.path.dirname(target_raw)
    api = _win_api()
    with windows_key_acl.locked_directories(Path(target_raw), api) as (_raw, ancestors):
        parent_raw = ancestors[-1]
        try:
            sid = check_owner_only_acl(Path(parent_raw), "directory", return_sid=True)
        except windows_key_acl.WindowsKeyPolicyError as exc:
            raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository directory does not have an owner-only protected ACL") from None
        if sid is None:
            raise windows_key_acl.WindowsKeyPolicyError("Windows account SID returned by ACL verification was invalid")
        if os.path.lexists(target_raw):
            _lstat_kind(target_raw, directory=False)
            if not replace and not os.path.isfile(target_raw):
                raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository target is not a regular file")
        created = _write_owner_only_bytes_locked(target_raw, parent_raw, bytes(data), replace=replace, sid=sid)
    if created:
        check_owner_only_acl(Path(target_raw), "file")
    return created


def _identity(info: os.stat_result) -> tuple:
    return (
        getattr(info, "st_dev", 0),
        getattr(info, "st_ino", 0),
        getattr(info, "st_size", 0),
        getattr(info, "st_nlink", 0),
        getattr(info, "st_file_attributes", 0),
    )


def _check_regular_identity(raw: str, info: os.stat_result, *, max_bytes: int | None = None) -> None:
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & _REPARSE_ATTRIBUTE:
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository path must not contain links or reparse points")
    if not stat.S_ISREG(info.st_mode):
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository object is not a regular file")
    if getattr(info, "st_nlink", 1) != 1:
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository file must not have additional hard links")
    if info.st_size <= 0 or (max_bytes is not None and info.st_size > max_bytes):
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository file is empty or exceeds its size bound")


def _read_owner_only_file(path: Path, max_bytes: int) -> bytes:
    _require_windows()
    raw = _raw_path(path)
    before = _lstat_kind(raw, directory=False)
    _check_regular_identity(raw, before, max_bytes=max_bytes)
    check_owner_only_acl(Path(raw), "file")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(raw, flags)
    except OSError:
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository file could not be opened safely") from None
    try:
        opened = os.fstat(fd)
        _check_regular_identity(raw, opened, max_bytes=max_bytes)
        if _identity(before) != _identity(opened):
            raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository file changed while being opened")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            data = stream.read(max_bytes + 1)
            closed = os.fstat(stream.fileno())
    except OSError:
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository file could not be read safely") from None
    finally:
        if fd >= 0:
            os.close(fd)
    after = _lstat_kind(raw, directory=False)
    if (
        len(data) != before.st_size
        or len(data) > max_bytes
        or _identity(after) != _identity(before)
        or _identity(closed) != _identity(before)
    ):
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository file changed while being read")
    return data


def _sha256_owner_only_file(path: Path, *, max_bytes: int = MAX_METADATA_FILE_BYTES) -> str | None:
    _require_windows()
    raw = _raw_path(path)
    if not os.path.lexists(raw):
        return None
    before = _lstat_kind(raw, directory=False)
    _check_regular_identity(raw, before, max_bytes=max_bytes)
    check_owner_only_acl(Path(raw), "file")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(raw, flags)
    except OSError:
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository file could not be opened safely") from None
    try:
        opened = os.fstat(fd)
        _check_regular_identity(raw, opened, max_bytes=max_bytes)
        if _identity(before) != _identity(opened):
            raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository file changed while being opened")
        digest = hashlib.sha256()
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            while chunk := stream.read(CHUNK_SIZE):
                digest.update(chunk)
            closed = os.fstat(stream.fileno())
    except OSError:
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository file could not be read safely") from None
    finally:
        if fd >= 0:
            os.close(fd)
    after = _lstat_kind(raw, directory=False)
    if _identity(after) != _identity(before) or _identity(closed) != _identity(before):
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository file changed while being read")
    return digest.hexdigest()


def _verify_existing_stream_windows(path: Path, *, expected_length: int, expected_sha256: str, max_bytes: int) -> bool:
    _require_windows()
    raw = _raw_path(path)
    before = _lstat_kind(raw, directory=False)
    _check_regular_identity(raw, before, max_bytes=max_bytes)
    check_owner_only_acl(Path(raw), "file")
    if before.st_size != expected_length:
        return False
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(raw, flags)
    except OSError:
        raise StoreError("Unable to open existing immutable object safely") from None
    try:
        opened = os.fstat(fd)
        if _identity(before) != _identity(opened):
            raise StoreError("Existing immutable object changed while opening")
        digest = hashlib.sha256()
        total = 0
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            while chunk := stream.read(CHUNK_SIZE):
                total += len(chunk)
                if total > max_bytes:
                    return False
                digest.update(chunk)
            closed = os.fstat(stream.fileno())
    finally:
        if fd >= 0:
            os.close(fd)
    after = _lstat_kind(raw, directory=False)
    if _identity(after) != _identity(before) or _identity(closed) != _identity(before):
        return False
    return total == expected_length and digest.hexdigest() == expected_sha256


def _open_verified_fd(path: Path) -> int:
    raw = _raw_path(path)
    before = _lstat_kind(raw, directory=False)
    _check_regular_identity(raw, before)
    check_owner_only_acl(Path(raw), "file")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(raw, flags)
    except OSError:
        raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository file could not be opened safely") from None
    try:
        opened = os.fstat(fd)
        _check_regular_identity(raw, opened)
        if _identity(before) != _identity(opened):
            raise windows_key_acl.WindowsKeyPolicyError("Windows TUF repository file changed while being opened")
        return fd
    except BaseException:
        os.close(fd)
        raise


def write_owner_only_stream(
    target: Path,
    source: Path,
    *,
    expected_length: int,
    expected_sha256: str,
    max_bytes: int,
) -> bool:
    """Stream an exact source into a new owner-only target without clobbering; return created flag."""
    _require_windows()
    target_raw = _raw_path(target)
    source_path = Path(source)
    source_raw = os.fspath(source_path)
    try:
        source_before = os.lstat(source_raw)
    except OSError:
        raise windows_key_acl.WindowsKeyPolicyError("Immutable source could not be inspected safely") from None
    if stat.S_ISLNK(source_before.st_mode) or getattr(source_before, "st_file_attributes", 0) & _REPARSE_ATTRIBUTE:
        raise windows_key_acl.WindowsKeyPolicyError("Immutable source must not be a symlink or reparse point")
    if not stat.S_ISREG(source_before.st_mode):
        raise windows_key_acl.WindowsKeyPolicyError("Immutable source is not a regular file")
    if source_before.st_size <= 0 or source_before.st_size > max_bytes or source_before.st_size != expected_length:
        raise windows_key_acl.WindowsKeyPolicyError(
            f"Source object size {source_before.st_size} does not match expected bounded length {expected_length}"
        )
    source_fd = os.open(source_raw, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
    api = _win_api()
    ctypes_ = api["ctypes"]
    kernel32 = api["kernel32"]
    temp_raw: str | None = None
    handle: int | None = None
    moved = False
    try:
        with windows_key_acl.locked_directories(Path(target_raw), api) as (_raw, ancestors):
            parent_raw = ancestors[-1]
            sid = check_owner_only_acl(Path(parent_raw), "directory", return_sid=True)
            if sid is None:
                raise windows_key_acl.WindowsKeyPolicyError("Windows account SID returned by ACL verification was invalid")
            temp_raw = os.path.join(parent_raw, f".immutable-{uuid.uuid4().hex}")
            handle = _create_temp_file(api, temp_raw, sid, label="TUF immutable target")
            digest = hashlib.sha256()
            total = 0
            with os.fdopen(source_fd, "rb") as src:
                source_fd = -1
                while chunk := src.read(CHUNK_SIZE):
                    total += len(chunk)
                    if total > max_bytes:
                        raise StoreError("Source object exceeds its size bound while reading")
                    digest.update(chunk)
                    windows_key_acl._write_handle(handle, chunk, kernel32, ctypes_)
            if total != expected_length or digest.hexdigest() != expected_sha256:
                raise StoreError("Source object changed or did not match its expected length/SHA-256")
            windows_key_acl._flush_handle(handle, kernel32, ctypes_)
            _close_file_handle(api, handle)
            handle = None
            if kernel32.MoveFileExW(temp_raw, target_raw, 8):
                moved = True
            else:
                if os.path.lexists(target_raw):
                    return False
                raise windows_key_acl.WindowsKeyPolicyError("Windows immutable target could not be moved atomically")
        if moved:
            check_owner_only_acl(Path(target_raw), "file")
        return True
    except windows_key_acl.WindowsKeyPolicyError:
        raise
    except OSError as exc:
        raise StoreError(f"Unable to store immutable object safely: {exc}") from None
    finally:
        if source_fd >= 0:
            os.close(source_fd)
        if handle is not None:
            try:
                _close_file_handle(api, handle, delete=True)
            except BaseException:
                pass
        if not moved and temp_raw is not None:
            try:
                os.unlink(temp_raw)
            except OSError:
                pass


# ------------------------------------------------------------------ locking
def _lock_api() -> dict[str, object]:
    return _acl_api()


def lock_file_descriptor(fd: int, *, blocking: bool = True) -> None:
    """Acquire an exclusive Win32 byte-range lock for an open fd."""
    import msvcrt

    api = _lock_api()
    kernel32 = api["kernel32"]
    ctypes_ = api["ctypes"]
    handle = msvcrt.get_osfhandle(fd)
    if handle == -1:
        raise OSError("Unable to obtain Windows file handle for locking")
    overlapped = _Overlapped()
    flags = _LOCKFILE_EXCLUSIVE_LOCK | (0 if blocking else _LOCKFILE_FAIL_IMMEDIATELY)
    if not kernel32.LockFileEx(
        ctypes_.c_void_p(handle), flags, 0, 1, 0, ctypes_.byref(overlapped)
    ):
        error = ctypes_.get_last_error()
        raise OSError(error, "Unable to lock Windows file safely")


def unlock_file_descriptor(fd: int) -> None:
    import msvcrt

    api = _lock_api()
    kernel32 = api["kernel32"]
    ctypes_ = api["ctypes"]
    handle = msvcrt.get_osfhandle(fd)
    if handle == -1:
        raise OSError("Unable to obtain Windows file handle for unlocking")
    overlapped = _Overlapped()
    if not kernel32.UnlockFileEx(ctypes_.c_void_p(handle), 0, 1, 0, ctypes_.byref(overlapped)):
        error = ctypes_.get_last_error()
        raise OSError(error, "Unable to unlock Windows file safely")


class WindowsStaticRepositoryStore(StaticRepositoryStore):
    """Owner-only NTFS static TUF repository store with the POSIX store API."""

    def _root_path(self, *, create: bool) -> Path | None:
        raw = _store_raw(self.root)
        if not os.path.lexists(raw):
            if not create:
                return None
            try:
                create_owner_only_directory(Path(raw))
            except FileExistsError:
                pass
            except windows_key_acl.WindowsKeyPolicyError as exc:
                raise StoreError(str(exc)) from None
            try:
                _lstat_kind(raw, directory=True)
                check_owner_only_acl(Path(raw), "directory")
            except windows_key_acl.WindowsKeyPolicyError as exc:
                raise StoreError(str(exc)) from None
            return Path(raw)
        try:
            _lstat_kind(raw, directory=True)
            check_owner_only_acl(Path(raw), "directory")
        except windows_key_acl.WindowsKeyPolicyError as exc:
            raise StoreError(str(exc)) from None
        return Path(raw)

    def _channel_path(self, channel: str, *, create: bool, writable_for_create: bool = False) -> Path | None:
        validate_channel(channel, writable=writable_for_create)
        root = self._root_path(create=create)
        if root is None:
            return None
        current = root / channel
        raw_current = _store_raw(current)
        if not os.path.lexists(raw_current):
            if not create:
                return None
            validate_channel(channel, writable=True)
            try:
                create_owner_only_directory(Path(raw_current))
            except FileExistsError:
                pass
            except windows_key_acl.WindowsKeyPolicyError as exc:
                raise StoreError(str(exc)) from None
        try:
            _lstat_kind(raw_current, directory=True)
            check_owner_only_acl(Path(raw_current), "directory")
        except windows_key_acl.WindowsKeyPolicyError as exc:
            raise StoreError(str(exc)) from None
        return Path(raw_current)

    def _secure_dir(self, channel: str, parts: Iterable[str], *, create: bool) -> Path | None:
        tuple_parts = tuple(parts)
        safe_parts = split_safe_relpath(tuple_parts) if tuple_parts else ()
        current = self._channel_path(channel, create=create, writable_for_create=create)
        if current is None:
            return None
        for part in safe_parts:
            current = current / part
            raw_current = _store_raw(current)
            if not os.path.lexists(raw_current):
                if not create:
                    return None
                try:
                    create_owner_only_directory(Path(raw_current))
                except FileExistsError:
                    pass
                except windows_key_acl.WindowsKeyPolicyError as exc:
                    raise StoreError(str(exc)) from None
            try:
                _lstat_kind(raw_current, directory=True)
                check_owner_only_acl(Path(raw_current), "directory")
            except windows_key_acl.WindowsKeyPolicyError as exc:
                raise StoreError(str(exc)) from None
        return current

    def channel_exists(self, channel: str) -> bool:
        validate_channel(channel)
        path = self._channel_path(channel, create=False)
        if path is None:
            return False
        marker = path / "metadata" / "root.json"
        return os.path.lexists(os.fspath(marker))

    def _read_regular(self, path: Path, max_bytes: int) -> bytes:
        try:
            return _read_owner_only_file(path, max_bytes)
        except windows_key_acl.WindowsKeyPolicyError as exc:
            raise StoreError(str(exc)) from None

    def _file_sha256(self, path: Path, *, max_bytes: int = MAX_METADATA_FILE_BYTES) -> str | None:
        try:
            return _sha256_owner_only_file(path, max_bytes=max_bytes)
        except windows_key_acl.WindowsKeyPolicyError as exc:
            raise StoreError(str(exc)) from None

    def open_channel_file(self, channel: str, rel_key: str | Iterable[str]) -> int:
        validate_channel(channel)
        parts = split_safe_relpath(rel_key)
        parent = self._secure_dir(channel, parts[:-1], create=False)
        if parent is None:
            raise FileNotFoundError(str(rel_key))
        target = parent / parts[-1]
        raw = _store_raw(target)
        if not os.path.lexists(raw):
            raise FileNotFoundError(str(rel_key))
        try:
            return _open_verified_fd(target)
        except windows_key_acl.WindowsKeyPolicyError as exc:
            raise StoreError(str(exc)) from None

    def read_metadata_sha256(self, channel: str, role: str) -> str | None:
        if role not in _ROLES:
            raise StoreError(f"Unsupported TUF metadata role: {role!r}")
        path = self._channel_path(channel, create=False)
        if path is None:
            return None
        meta_dir = path / "metadata"
        raw_meta = _store_raw(meta_dir)
        if not os.path.lexists(raw_meta):
            return None
        try:
            _lstat_kind(raw_meta, directory=True)
            check_owner_only_acl(Path(raw_meta), "directory")
        except windows_key_acl.WindowsKeyPolicyError as exc:
            raise StoreError(str(exc)) from None
        return self._file_sha256(meta_dir / f"{role}.json")

    def _atomic_replace(self, path: Path, data: bytes) -> None:
        raw = _store_raw(path)
        try:
            write_owner_only_bytes(Path(raw), data, replace=True)
        except windows_key_acl.WindowsKeyPolicyError as exc:
            raise StoreError(str(exc)) from None

    def _atomic_create(self, path: Path, data: bytes) -> bool:
        raw = _store_raw(path)
        try:
            return write_owner_only_bytes(Path(raw), data, replace=False)
        except windows_key_acl.WindowsKeyPolicyError as exc:
            raise StoreError(str(exc)) from None

    def _verify_existing_stream(self, path: Path, *, expected_length: int, expected_sha256: str, max_bytes: int) -> bool:
        try:
            return _verify_existing_stream_windows(
                path, expected_length=expected_length, expected_sha256=expected_sha256, max_bytes=max_bytes
            )
        except windows_key_acl.WindowsKeyPolicyError as exc:
            raise StoreError(str(exc)) from None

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
        validate_channel(channel, writable=True)
        if isinstance(expected_length, bool) or not isinstance(expected_length, int) or not (0 < expected_length <= max_bytes):
            raise StoreError("Expected object length is invalid or exceeds its size bound")
        if not isinstance(expected_sha256, str) or not _SHA256_RE.fullmatch(expected_sha256):
            raise StoreError("Expected object hash must be a SHA-256 hex digest")
        parts = split_safe_relpath(rel_key)
        parent = self._secure_dir(channel, parts[:-1], create=True)
        assert parent is not None
        target = parent / parts[-1]
        raw_target = _store_raw(target)
        if os.path.lexists(raw_target):
            try:
                _lstat_kind(raw_target, directory=False)
            except windows_key_acl.WindowsKeyPolicyError as exc:
                raise StoreError(str(exc)) from None
            if self._verify_existing_stream(
                target, expected_length=expected_length, expected_sha256=expected_sha256, max_bytes=max_bytes
            ):
                return "unchanged"
            raise ImmutableConflict("Immutable object already exists with different content")
        try:
            created = write_owner_only_stream(
                target,
                source,
                expected_length=expected_length,
                expected_sha256=expected_sha256,
                max_bytes=max_bytes,
            )
        except windows_key_acl.WindowsKeyPolicyError as exc:
            message = str(exc)
            if message.startswith("Immutable source") or "Source object size" in message:
                raise StoreError(message) from None
            raise StoreError(message) from None
        except ImmutableConflict:
            raise
        if created:
            return "created"
        if self._verify_existing_stream(
            target, expected_length=expected_length, expected_sha256=expected_sha256, max_bytes=max_bytes
        ):
            return "unchanged"
        raise ImmutableConflict("Immutable object already exists with different content")

    def existing_target_hashes(self, channel: str, logical_path: str) -> set[str]:
        validate_channel(channel)
        from .channel_store import target_storage_relpath

        parts = split_safe_relpath(logical_path)
        parent = self._secure_dir(channel, ("targets", *parts[:-1]), create=False)
        if parent is None:
            return set()
        basename = parts[-1]
        pattern = re.compile(r"([0-9a-f]{64})\." + re.escape(basename))
        result: set[str] = set()
        for entry in parent.iterdir():
            raw_entry = _store_raw(entry)
            try:
                info = os.lstat(raw_entry)
            except OSError:
                raise StoreError("Repository target path could not be inspected safely") from None
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & _REPARSE_ATTRIBUTE:
                raise StoreError("Repository target path must not contain symlinks or reparse points")
            match = pattern.fullmatch(entry.name)
            if match:
                result.add(match.group(1))
        return result

    @contextmanager
    def lock_channel(self, channel: str):
        validate_channel(channel, writable=True)
        channel_path = self._channel_path(channel, create=True, writable_for_create=True)
        assert channel_path is not None
        lock_path = channel_path / ".lock"
        raw_lock = _store_raw(lock_path)
        if not os.path.lexists(raw_lock):
            try:
                write_owner_only_bytes(Path(raw_lock), b"\0", replace=False)
            except FileExistsError:
                pass
            except windows_key_acl.WindowsKeyPolicyError as exc:
                raise StoreError(str(exc)) from None
        try:
            info = _lstat_kind(raw_lock, directory=False)
            _check_regular_identity(raw_lock, info, max_bytes=1024 * 1024)
            check_owner_only_acl(Path(raw_lock), "file")
            fd = os.open(raw_lock, os.O_RDWR | getattr(os, "O_BINARY", 0))
        except (windows_key_acl.WindowsKeyPolicyError, OSError) as exc:
            raise StoreError("Unable to open channel lock safely") from None
        try:
            lock_file_descriptor(fd, blocking=True)
            yield
        except OSError as exc:
            raise StoreError("Unable to lock channel safely") from None
        finally:
            try:
                try:
                    unlock_file_descriptor(fd)
                except OSError:
                    pass
            finally:
                os.close(fd)
