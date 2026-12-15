"""Atomic initial signed-metadata creation for native Windows owner-local TUF repositories.

This slice creates only a brand-new initial channel directory on a fixed local
NTFS repository directory whose existing protected DACL grants only the current
account SID. It does not change existing ACLs, replace an existing channel,
implement publish/rotation/export, or promise power-loss durability.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat
import sys
from typing import Mapping
import uuid

from . import windows_key_acl
from .channel_store import MAX_METADATA_FILE_BYTES, StoreError, validate_channel

_INITIAL_FILES = (
    "1.root.json",
    "root.json",
    "1.targets.json",
    "1.snapshot.json",
    "timestamp.json",
)
_INITIAL_FILE_SET = frozenset(_INITIAL_FILES)
_STAGE_PREFIX = "fx-tuf-init-"
_REPARSE_ATTRIBUTE = 0x400


def _validated_files(files: Mapping[str, bytes]) -> dict[str, bytes]:
    if not isinstance(files, Mapping) or frozenset(files) != _INITIAL_FILE_SET:
        raise StoreError("Initial repository metadata set is incomplete")
    payloads: dict[str, bytes] = {}
    for name in _INITIAL_FILES:
        data = files[name]
        if not isinstance(data, (bytes, bytearray)) or not data or len(data) > MAX_METADATA_FILE_BYTES:
            raise StoreError("Initial TUF metadata is invalid")
        payloads[name] = bytes(data)
    return payloads


def _lstat_kind(path: str, *, directory: bool) -> os.stat_result:
    try:
        info = os.lstat(path)
    except OSError:
        raise windows_key_acl.WindowsKeyPolicyError(
            "Windows TUF repository path could not be inspected safely"
        ) from None
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & _REPARSE_ATTRIBUTE:
        raise windows_key_acl.WindowsKeyPolicyError(
            "Windows TUF repository path must not contain links or reparse points"
        )
    if directory and not stat.S_ISDIR(info.st_mode):
        raise windows_key_acl.WindowsKeyPolicyError(
            "Windows TUF repository path must be a real directory"
        )
    if not directory and not stat.S_ISREG(info.st_mode):
        raise windows_key_acl.WindowsKeyPolicyError(
            "Windows TUF repository metadata must be a regular file"
        )
    return info


def _path_absent(path: str) -> bool:
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        raise windows_key_acl.WindowsKeyPolicyError(
            "Windows TUF repository destination could not be inspected safely"
        ) from None
    return False


def _matches_identity(path: str, expected: os.stat_result, *, directory: bool) -> bool:
    try:
        current = _lstat_kind(path, directory=directory)
    except windows_key_acl.WindowsKeyPolicyError:
        return False
    return (
        current.st_dev == expected.st_dev
        and current.st_ino == expected.st_ino
        and current.st_file_attributes == expected.st_file_attributes
    )


def _stage_intact(
    stage_path: str,
    stage_info: os.stat_result,
    metadata_path: str,
    metadata_info: os.stat_result,
    created_paths: list[str],
    created_files: dict[str, os.stat_result],
) -> bool:
    if not _matches_identity(stage_path, stage_info, directory=True):
        return False
    if not _matches_identity(metadata_path, metadata_info, directory=True):
        return False
    try:
        if frozenset(os.listdir(metadata_path)) != _INITIAL_FILE_SET:
            return False
    except OSError:
        return False
    if len(created_paths) != len(_INITIAL_FILES):
        return False
    for file_path in created_paths:
        identity = created_files.get(file_path)
        if identity is None or not _matches_identity(file_path, identity, directory=False):
            return False
    return True


def _move_exclusive(api: dict[str, object], source: str, destination: str) -> bool:
    return bool(api["kernel32"].MoveFileExW(source, destination, 8))  # MOVEFILE_WRITE_THROUGH only


def _create_directory(api: dict[str, object], path: str, attributes: object) -> None:
    kernel32 = api["kernel32"]
    if not kernel32.CreateDirectoryW(path, api["ctypes"].byref(attributes)):
        raise windows_key_acl.WindowsKeyPolicyError(
            "Windows TUF repository directory could not be created exclusively"
        )


def _initialize_channel(repository: Path, channel: str, payloads: dict[str, bytes]) -> list[str]:
    api = windows_key_acl._win32_bindings()
    ctypes = api["ctypes"]
    kernel32 = api["kernel32"]
    with windows_key_acl.locked_directories(repository, api) as (raw_root, _ancestors):
        sid = windows_key_acl._check_acl(Path(raw_root), "directory", return_sid=True)
        if sid is None:
            raise windows_key_acl.WindowsKeyPolicyError(
                "Windows account SID returned by ACL verification was invalid"
            )
        final_path = raw_root + "\\" + channel
        if not _path_absent(final_path):
            raise FileExistsError(f"TUF repository channel {channel!r} is already initialized")
        stage_path = raw_root + "\\" + _STAGE_PREFIX + uuid.uuid4().hex
        metadata_path = stage_path + "\\metadata"

        stage_created = False
        metadata_created = False
        stage_info: os.stat_result | None = None
        metadata_info: os.stat_result | None = None
        stage_handle: int | None = None
        metadata_handle: int | None = None
        created_paths: list[str] = []
        created_files: dict[str, os.stat_result] = {}
        moved = False
        try:
            with windows_key_acl.owner_only_attributes(api, sid) as attributes:
                _create_directory(api, stage_path, attributes)
            stage_created = True
            stage_info = _lstat_kind(stage_path, directory=True)
            stage_handle = windows_key_acl._open_locked_directory(api, stage_path)
            if windows_key_acl._check_acl(Path(stage_path), "directory", return_sid=True) != sid:
                raise windows_key_acl.WindowsKeyPolicyError(
                    "New TUF staging directory must have an owner-only protected ACL"
                )

            with windows_key_acl.owner_only_attributes(api, sid) as attributes:
                _create_directory(api, metadata_path, attributes)
            metadata_created = True
            metadata_info = _lstat_kind(metadata_path, directory=True)
            metadata_handle = windows_key_acl._open_locked_directory(api, metadata_path)
            if windows_key_acl._check_acl(Path(metadata_path), "directory", return_sid=True) != sid:
                raise windows_key_acl.WindowsKeyPolicyError(
                    "New TUF metadata directory must have an owner-only protected ACL"
                )

            for name in _INITIAL_FILES:
                file_path = metadata_path + "\\" + name
                try:
                    windows_key_acl.write_owner_only_key(
                        Path(file_path), payloads[name], MAX_METADATA_FILE_BYTES
                    )
                except windows_key_acl.WindowsKeyPolicyError:
                    raise windows_key_acl.WindowsKeyPolicyError(
                        "New TUF metadata file could not be created safely"
                    ) from None
                created_paths.append(file_path)
                created_files[file_path] = _lstat_kind(file_path, directory=False)

            if not kernel32.CloseHandle(metadata_handle):
                metadata_handle = None
                raise windows_key_acl.WindowsKeyPolicyError(
                    "New TUF metadata directory handle could not be closed safely"
                )
            metadata_handle = None
            if not kernel32.CloseHandle(stage_handle):
                stage_handle = None
                raise windows_key_acl.WindowsKeyPolicyError(
                    "New TUF staging directory handle could not be closed safely"
                )
            stage_handle = None

            if not _stage_intact(
                stage_path, stage_info, metadata_path, metadata_info, created_paths, created_files
            ):
                raise windows_key_acl.WindowsKeyPolicyError(
                    "Windows TUF staging directory changed before publication"
                )
            if not _move_exclusive(api, stage_path, final_path):
                if not _path_absent(final_path):
                    raise FileExistsError(
                        f"TUF repository channel {channel!r} is already initialized"
                    )
                raise windows_key_acl.WindowsKeyPolicyError(
                    "Windows TUF repository channel could not be published atomically"
                )
            moved = True
            return list(_INITIAL_FILES)
        except BaseException as exc:
            cleanup_failed = False
            stage_safe = (
                not moved
                and stage_created
                and stage_info is not None
                and _matches_identity(stage_path, stage_info, directory=True)
            )
            metadata_safe = (
                stage_safe
                and metadata_created
                and metadata_info is not None
                and _matches_identity(metadata_path, metadata_info, directory=True)
            )
            if stage_safe and metadata_created and not metadata_safe:
                cleanup_failed = True
            if stage_safe and metadata_created and metadata_safe:
                for file_path in reversed(created_paths):
                    identity = created_files.get(file_path)
                    if (
                        identity is None
                        or not _matches_identity(file_path, identity, directory=False)
                        or not kernel32.DeleteFileW(file_path)
                    ):
                        cleanup_failed = True
            if metadata_handle is not None:
                if not kernel32.CloseHandle(metadata_handle):
                    cleanup_failed = True
                metadata_handle = None
            if stage_handle is not None:
                if not kernel32.CloseHandle(stage_handle):
                    cleanup_failed = True
                stage_handle = None
            if stage_safe and metadata_created and metadata_safe:
                if not (
                    _matches_identity(metadata_path, metadata_info, directory=True)
                    and kernel32.RemoveDirectoryW(metadata_path)
                ):
                    cleanup_failed = True
            if stage_safe:
                if not (
                    _matches_identity(stage_path, stage_info, directory=True)
                    and kernel32.RemoveDirectoryW(stage_path)
                ):
                    cleanup_failed = True
            elif not moved and stage_created:
                cleanup_failed = True
            if cleanup_failed:
                raise StoreError(
                    "Windows TUF repository initialization cleanup could not be completed safely"
                ) from None
            if isinstance(exc, (FileExistsError, StoreError)):
                raise
            if isinstance(exc, windows_key_acl.WindowsKeyPolicyError):
                raise StoreError(str(exc)) from None
            if isinstance(exc, OSError):
                raise StoreError("Windows TUF repository initialization failed safely") from None
            raise


def initialize_channel_directory(repository: Path, channel: str, files: Mapping[str, bytes]) -> list[str]:
    """Atomically publish a new initial TUF channel on an existing protected NTFS directory."""
    if sys.platform != "win32" or os.name != "nt":
        raise StoreError("Native Windows TUF repository initialization is available only on Windows")
    validate_channel(channel, writable=True)
    payloads = _validated_files(files)
    try:
        return _initialize_channel(Path(repository), channel, payloads)
    except (FileExistsError, StoreError):
        raise
    except windows_key_acl.WindowsKeyPolicyError as exc:
        raise StoreError(str(exc)) from None
    except OSError:
        raise StoreError("Windows TUF repository initialization failed safely") from None
