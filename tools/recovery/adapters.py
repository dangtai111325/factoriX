"""Component adapter interfaces and implementations for the G3 recovery slice.

PostgreSQL, spool SQLite and config/identity file trees are real bounded adapters. TDengine and
RabbitMQ are explicit staged NOT_APPLICABLE adapters with truthful reasons; they are never
silently omitted from the manifest.
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import stat
import urllib.parse
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Iterator

from .archive import ArchiveWriter, VerifiedArchive, extract_verified, utc_now_iso
from .docker_ops import PgEndpoint
from .errors import BackupError, FileSafetyError, GuardError, ManifestError
from .fsutil import ensure_private_dir, open_secure_read_fd, reject_symlink, validate_relative_path
from .manifest import canonical_json_bytes, require_complete_archive, sha256_hex
from .postgres import backup_postgres, restore_postgres

SPOOL_ARCHIVE_PATH = "spool/spool.sqlite"
MAX_SPOOL_SNAPSHOT_BYTES = 256 * 1024 * 1024
MAX_CONFIG_FILE_BYTES = 16 * 1024 * 1024
MAX_CONFIG_TOTAL_BYTES = 64 * 1024 * 1024
MAX_TD_LOGICAL_STAGING_BYTES = 64 * 1024 * 1024
MAX_TD_LOGICAL_STAGING_FILES = 10000
MAX_TD_LOGICAL_STAGING_DEPTH = 8
_TD_DATABASE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_TD_COMPONENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,254}$")


class ComponentAdapter(ABC):
    """Minimal component adapter contract (collect into writer, restore into target)."""

    key: str

    @abstractmethod
    def backup(self, writer: ArchiveWriter, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        """Stream the component into ``writer``; return (manifest component entry, source target entry)."""

    @abstractmethod
    def restore(self, verified: VerifiedArchive, **kwargs: Any) -> dict[str, Any]:
        """Restore the component from a verified archive and verify the target."""


class PostgresAdapter(ComponentAdapter):
    key = "postgres"

    def __init__(self, endpoint: PgEndpoint, *, max_checksum_rows: int = 50000, run_id: str | None = None) -> None:
        self.endpoint = endpoint
        self.max_checksum_rows = max_checksum_rows
        self.run_id = run_id

    def backup(self, writer: ArchiveWriter, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        return backup_postgres(
            writer,
            self.endpoint,
            max_checksum_rows=self.max_checksum_rows,
            run_id=self.run_id,
        )

    def restore(self, verified: VerifiedArchive, **kwargs: Any) -> dict[str, Any]:
        allow_marker_file = kwargs.get("allow_marker_file")
        if not allow_marker_file:
            raise GuardError("PostgreSQL restore requires an explicit --allow-marker-file")
        return restore_postgres(
            verified,
            self.endpoint,
            allow_marker_file,
            max_checksum_rows=kwargs.get("max_checksum_rows", self.max_checksum_rows),
            run_id=self.run_id,
            allow_partial_drill=bool(kwargs.get("allow_partial_drill", False)),
        )


def snapshot_sqlite_bytes(
    spool_file: str | os.PathLike[str],
    *,
    max_bytes: int = MAX_SPOOL_SNAPSHOT_BYTES,
) -> bytes:
    """Transaction-consistent in-memory SQLite snapshot using the sqlite3 online backup API.

    The backup is performed into :memory: and serialized in memory, so no plaintext temporary
    snapshot file is written to disk. The bound is strict; larger spools must use a future
    streaming adapter instead of silently truncating.
    """
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes <= 0:
        raise BackupError("invalid spool snapshot size bound")
    p = Path(spool_file)
    st = reject_symlink(p, label="spool SQLite file")
    if st is None or not stat.S_ISREG(st.st_mode):
        raise FileSafetyError("spool path must be an existing regular file")
    if st.st_size > max_bytes:
        raise FileSafetyError(f"spool SQLite file exceeds the {max_bytes}-byte bound")
    resolved = str(p.resolve())
    uri = "file:" + urllib.parse.quote(resolved, safe="/") + "?mode=ro"
    try:
        src = sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.Error as exc:
        raise BackupError(f"could not open spool SQLite database: {type(exc).__name__}") from None
    try:
        dst = sqlite3.connect(":memory:")
        try:
            src.backup(dst)
            check = dst.execute("PRAGMA integrity_check").fetchone()
            if not check or str(check[0]).lower() != "ok":
                raise BackupError("spool SQLite snapshot failed integrity_check")
            # In-memory VACUUM produces a clean serialized image that deserialize() accepts
            # deterministically; it never touches the source spool file or disk.
            dst.execute("VACUUM")
            data = dst.serialize()
        finally:
            dst.close()
    except sqlite3.Error as exc:
        raise BackupError(f"spool SQLite online backup failed: {type(exc).__name__}") from None
    finally:
        src.close()
    if not data.startswith(b"SQLite format 3\x00"):
        raise BackupError("spool snapshot is not a valid SQLite database")
    if len(data) > max_bytes:
        raise FileSafetyError(f"spool snapshot exceeds the {max_bytes}-byte bound")
    return data


class SpoolAdapter(ComponentAdapter):
    key = "spool"

    def __init__(
        self,
        spool_file: str | os.PathLike[str] | None = None,
        *,
        max_bytes: int = MAX_SPOOL_SNAPSHOT_BYTES,
    ) -> None:
        self.spool_file = Path(spool_file) if spool_file is not None else None
        self.max_bytes = max_bytes

    def backup(self, writer: ArchiveWriter, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        if self.spool_file is None:
            return (
                {
                    "status": "NOT_APPLICABLE",
                    "reason": "no spool SQLite file supplied; spool component not backed up",
                    "files": [],
                },
                {},
            )
        started_at = utc_now_iso()
        snapshot = snapshot_sqlite_bytes(self.spool_file, max_bytes=self.max_bytes)
        entry = writer.add_file_stream(SPOOL_ARCHIVE_PATH, [snapshot], component="spool")
        completed_at = utc_now_iso()
        component = {
            "status": "BACKED_UP",
            "reason": None,
            "files": [entry["path"]],
            "cutoff": {"started_at": started_at, "completed_at": completed_at},
            "verification": {
                "sqlite_integrity_check": "ok",
                "snapshot_bytes": len(snapshot),
                "snapshot_sha256": entry["sha256"],
                "table_count": _count_sqlite_tables(snapshot),
                "bounded_in_memory": True,
            },
            "details": {
                "format": "sqlite3 online backup API into memory + serialize (no plaintext temp file)",
                "max_bytes": self.max_bytes,
                "source_redacted": True,
            },
        }
        target = {
            "kind": "sqlite-spool",
            "identity_sha256": sha256_hex(str(self.spool_file.resolve()).encode("utf-8")),
            "redacted": True,
            "snapshot_bytes": len(snapshot),
        }
        return component, target

    def restore(self, verified: VerifiedArchive, **kwargs: Any) -> dict[str, Any]:
        require_complete_archive(
            verified.manifest,
            allow_partial_drill=bool(kwargs.get("allow_partial_drill", False)),
            purpose="production full restore/OTA prerequisite",
        )
        component = verified.manifest["components"]["spool"]
        if component.get("status") != "BACKED_UP":
            raise GuardError(
                f"spool component is not backed up in this archive: {component.get('reason') or 'NOT_APPLICABLE'}"
            )
        dest_root = kwargs.get("dest_root")
        if not dest_root:
            raise GuardError("spool restore requires a fresh destination directory")
        extract_verified(verified, dest_root, components={"spool"})
        restored = Path(dest_root) / SPOOL_ARCHIVE_PATH
        st = reject_symlink(restored, label="restored spool SQLite file")
        if st is None or not stat.S_ISREG(st.st_mode):
            raise BackupError("restored spool SQLite file is missing")
        if stat.S_IMODE(st.st_mode) & 0o077:
            raise FileSafetyError("restored spool SQLite file must be owner-only (0600)")
        _check_sqlite_file_integrity(restored)
        return {
            "component": "spool",
            "restored": True,
            "file": SPOOL_ARCHIVE_PATH,
            "sqlite_integrity_check": "ok",
            "tables": _count_sqlite_file_tables(restored),
        }


def _count_sqlite_tables(snapshot: bytes) -> int:
    conn = sqlite3.connect(":memory:")
    try:
        conn.deserialize(snapshot)
        row = conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchone()
        return int(row[0]) if row else 0
    except sqlite3.Error as exc:
        raise BackupError(f"spool snapshot table inspection failed: {type(exc).__name__}") from None
    finally:
        conn.close()


def _check_sqlite_file_integrity(path: Path) -> None:
    uri = "file:" + urllib.parse.quote(str(path.resolve()), safe="/") + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise BackupError(f"restored spool SQLite integrity check failed to run: {type(exc).__name__}") from None
    if not row or str(row[0]).lower() != "ok":
        raise BackupError("restored spool SQLite failed integrity_check")


def _count_sqlite_file_tables(path: Path) -> int:
    uri = "file:" + urllib.parse.quote(str(path.resolve()), safe="/") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        row = conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


class ConfigIdentityAdapter(ComponentAdapter):
    key = "config_identity"

    def __init__(
        self,
        config_dir: str | os.PathLike[str] | None = None,
        *,
        max_file_bytes: int = MAX_CONFIG_FILE_BYTES,
        max_total_bytes: int = MAX_CONFIG_TOTAL_BYTES,
    ) -> None:
        self.config_dir = Path(config_dir) if config_dir is not None else None
        self.max_file_bytes = max_file_bytes
        self.max_total_bytes = max_total_bytes

    def _collect_entries(self) -> list[tuple[str, Path, int]]:
        assert self.config_dir is not None
        root = self.config_dir
        st = reject_symlink(root, label="config/identity state directory")
        if st is None or not stat.S_ISDIR(st.st_mode):
            raise FileSafetyError("config/identity state path must be an existing directory")
        out: list[tuple[str, Path, int]] = []
        total = 0

        def _walk(abs_dir: Path, rel_base: str) -> None:
            nonlocal total
            try:
                with os.scandir(abs_dir) as it:
                    entries = sorted(list(it), key=lambda e: e.name)
            except OSError as exc:
                raise FileSafetyError(f"cannot list config/identity directory: {type(exc).__name__}") from None
            for de in entries:
                p = Path(de.path)
                entry_st = reject_symlink(p, label="config/identity entry")
                if entry_st is None:
                    raise FileSafetyError("config/identity entry disappeared during scan")
                rel = f"{rel_base}/{de.name}" if rel_base else de.name
                validate_relative_path(rel, label="config/identity path")
                if stat.S_ISDIR(entry_st.st_mode):
                    _walk(p, rel)
                elif stat.S_ISREG(entry_st.st_mode):
                    if entry_st.st_size > self.max_file_bytes:
                        raise FileSafetyError(f"config/identity file exceeds {self.max_file_bytes}-byte bound: {rel}")
                    total += entry_st.st_size
                    if total > self.max_total_bytes:
                        raise FileSafetyError("config/identity total size exceeds configured bound")
                    out.append((rel, p, entry_st.st_size))
                else:
                    raise FileSafetyError(f"config/identity entry must be a regular file or directory: {rel}")

        _walk(root, "")
        return out

    def backup(self, writer: ArchiveWriter, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        if self.config_dir is None:
            return (
                {
                    "status": "NOT_APPLICABLE",
                    "reason": "no config/identity state directory supplied; component not backed up",
                    "files": [],
                },
                {},
            )
        started_at = utc_now_iso()
        entries = self._collect_entries()
        if not entries:
            return (
                {
                    "status": "NOT_APPLICABLE",
                    "reason": "config/identity state directory contains no regular files",
                    "files": [],
                },
                {},
            )
        paths: list[str] = []
        for rel, path, expected_size in entries:
            archive_path = f"config_identity/{rel}"

            def _chunks(p: Path = path, expected: int = expected_size) -> Iterator[bytes]:
                fd = open_secure_read_fd(p, max_bytes=expected, require_private=False, label="config/identity file")
                try:
                    while True:
                        part = os.read(fd, 64 * 1024)
                        if not part:
                            break
                        yield part
                finally:
                    os.close(fd)

            entry = writer.add_file_stream(archive_path, _chunks(), component="config_identity")
            if entry["size"] != expected_size:
                raise FileSafetyError(f"config/identity file changed size during backup: {rel}")
            paths.append(entry["path"])
        completed_at = utc_now_iso()
        component = {
            "status": "BACKED_UP",
            "reason": None,
            "files": paths,
            "cutoff": {"started_at": started_at, "completed_at": completed_at},
            "details": {
                "description": "config/identity state regular files (symlinks refused)",
                "file_count": len(paths),
                "max_file_bytes": self.max_file_bytes,
                "max_total_bytes": self.max_total_bytes,
                "source_redacted": True,
            },
        }
        digest_doc = [{"path": e[0], "size": e[2]} for e in entries]
        target = {
            "kind": "config-identity-tree",
            "identity_sha256": sha256_hex(canonical_json_bytes(digest_doc)),
            "redacted": True,
            "file_count": len(entries),
        }
        return component, target

    def restore(self, verified: VerifiedArchive, **kwargs: Any) -> dict[str, Any]:
        require_complete_archive(
            verified.manifest,
            allow_partial_drill=bool(kwargs.get("allow_partial_drill", False)),
            purpose="production full restore/OTA prerequisite",
        )
        component = verified.manifest["components"]["config_identity"]
        if component.get("status") != "BACKED_UP":
            raise GuardError(
                f"config/identity component is not backed up in this archive: {component.get('reason') or 'NOT_APPLICABLE'}"
            )
        dest_root = kwargs.get("dest_root")
        if not dest_root:
            raise GuardError("config/identity restore requires a fresh destination directory")
        extract_verified(verified, dest_root, components={"config_identity"})
        restored_files = [p for p in component.get("files", []) if p.startswith("config_identity/")]
        for rel in restored_files:
            path = Path(dest_root) / rel
            st = reject_symlink(path, label="restored config/identity file")
            if st is None or not stat.S_ISREG(st.st_mode):
                raise BackupError(f"restored config/identity file is missing: {rel}")
            if stat.S_IMODE(st.st_mode) & 0o077:
                raise FileSafetyError(f"restored config/identity file must be owner-only: {rel}")
        return {
            "component": "config_identity",
            "restored": True,
            "files": len(restored_files),
        }


class _StagedUnsupportedAdapter(ComponentAdapter):
    reason: str
    limitations: str

    def backup(self, writer: ArchiveWriter, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        started_at = utc_now_iso()
        return (
            {
                "status": "NOT_APPLICABLE",
                "reason": self.reason,
                "files": [],
                "cutoff": {"started_at": started_at, "completed_at": started_at},
                "details": {
                    "implemented": False,
                    "staged": True,
                    "limitations": self.limitations,
                },
            },
            {"kind": f"{self.key}-staged", "identity_sha256": None, "redacted": True, "implemented": False},
        )

    def restore(self, verified: VerifiedArchive, **kwargs: Any) -> dict[str, Any]:
        raise GuardError(
            f"{self.key} restore is not implemented in this G3 recovery slice; manifest marks it NOT_APPLICABLE"
        )


class TdengineLogicalDumpAdapter(ComponentAdapter):
    """Stage an owner-private native taosdump output tree into an encrypted drill archive.

    This only captures bytes already written by the vendor tool; it does not execute SQL, call
    Docker, prove a coordinated engine cutoff, or restore into a TDengine service.
    """

    key = "tdengine"

    def __init__(
        self,
        dump_dir: str | os.PathLike[str],
        database: str,
        *,
        max_total_bytes: int = MAX_TD_LOGICAL_STAGING_BYTES,
        max_files: int = MAX_TD_LOGICAL_STAGING_FILES,
        max_depth: int = MAX_TD_LOGICAL_STAGING_DEPTH,
    ) -> None:
        if not isinstance(database, str) or _TD_DATABASE_RE.fullmatch(database) is None:
            raise GuardError("TDengine logical dump database name is invalid")
        for label, value in (("max_total_bytes", max_total_bytes), ("max_files", max_files), ("max_depth", max_depth)):
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                raise GuardError(f"invalid TDengine logical dump {label}")
        self.dump_dir = Path(dump_dir)
        self.database = database
        self.max_total_bytes = max_total_bytes
        self.max_files = max_files
        self.max_depth = max_depth

    @staticmethod
    def _signature(st: os.stat_result) -> tuple[int, ...]:
        return (
            st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns,
            st.st_nlink, stat.S_IMODE(st.st_mode), st.st_uid,
        )

    def _collect_entries(self) -> tuple[list[tuple[str, Path, int, os.stat_result]], int]:
        root = ensure_private_dir(self.dump_dir, create=False, label="TDengine logical dump directory")
        db_dir = ensure_private_dir(root / self.database, create=False, label="TDengine database dump directory")
        entries: list[tuple[str, Path, int, os.stat_result]] = []
        total_bytes = 0
        total_entries = 0

        def walk(directory: Path, rel_base: str) -> None:
            nonlocal total_entries, total_bytes
            try:
                with os.scandir(directory) as it:
                    items = sorted(list(it), key=lambda e: e.name)
            except OSError as exc:
                raise FileSafetyError(f"cannot list TDengine dump directory: {type(exc).__name__}") from None
            for de in items:
                component = de.name
                if _TD_COMPONENT_RE.fullmatch(component) is None:
                    raise FileSafetyError("TDengine logical dump entry name is not safely bounded")
                rel = f"{rel_base}/{component}" if rel_base else component
                if len(rel.split("/")) > self.max_depth:
                    raise FileSafetyError("TDengine logical dump exceeds maximum path depth")
                full = Path(de.path)
                archive_rel = f"tdengine/{self.database}/{rel}"
                validate_relative_path(archive_rel, label="TDengine logical dump path")
                st = reject_symlink(full, label="TDengine logical dump entry")
                if st is None:
                    raise FileSafetyError("TDengine logical dump entry disappeared during scan")
                if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
                    raise FileSafetyError("TDengine logical dump entry is not owned by the current user")
                if stat.S_IMODE(st.st_mode) & 0o077:
                    raise FileSafetyError("TDengine logical dump entry must be owner-only")
                total_entries += 1
                if total_entries > self.max_files:
                    raise FileSafetyError("TDengine logical dump exceeds maximum entry count")
                if stat.S_ISDIR(st.st_mode):
                    walk(full, rel)
                elif stat.S_ISREG(st.st_mode):
                    if st.st_nlink != 1:
                        raise FileSafetyError("TDengine logical dump file must have a single link")
                    total_bytes += st.st_size
                    if total_bytes > self.max_total_bytes:
                        raise FileSafetyError("TDengine logical dump exceeds maximum total bytes")
                    entries.append((rel, full, st.st_size, st))
                else:
                    raise FileSafetyError("TDengine logical dump contains a non-regular entry")

        walk(db_dir, "")
        files_by_rel = {rel: st for rel, _path, _size, st in entries}
        marker_stat = files_by_rel.get("backup_complete.flag")
        schema_stat = files_by_rel.get("db.sql")
        if marker_stat is None or marker_stat.st_size != 0:
            raise FileSafetyError("TDengine logical dump lacks the completed backup marker")
        if schema_stat is None or schema_stat.st_size <= 0:
            raise FileSafetyError("TDengine logical dump lacks non-empty db.sql")
        entries.sort(key=lambda item: item[0])
        return entries, total_bytes

    def backup(self, writer: ArchiveWriter, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        started_at = utc_now_iso()
        entries, expected_total = self._collect_entries()
        captured: list[dict[str, Any]] = []
        for rel, path, expected_size, initial_stat in entries:
            expected_sig = self._signature(initial_stat)
            archive_path = f"tdengine/{self.database}/{rel}"

            def _chunks(
                source_path: Path = path,
                size: int = expected_size,
                signature: tuple[int, ...] = expected_sig,
            ) -> Iterator[bytes]:
                fd = open_secure_read_fd(
                    source_path, max_bytes=size, require_private=True,
                    label="TDengine logical dump file",
                )
                try:
                    if self._signature(os.fstat(fd)) != signature:
                        raise FileSafetyError("TDengine logical dump file changed before reading")
                    remaining = size
                    while remaining > 0:
                        part = os.read(fd, min(64 * 1024, remaining))
                        if not part:
                            raise FileSafetyError("TDengine logical dump file shrank while reading")
                        remaining -= len(part)
                        yield part
                    if os.read(fd, 1):
                        raise FileSafetyError("TDengine logical dump file grew while reading")
                    if self._signature(os.fstat(fd)) != signature:
                        raise FileSafetyError("TDengine logical dump file changed while reading")
                    after = reject_symlink(source_path, label="TDengine logical dump file")
                    if after is None or self._signature(after) != signature:
                        raise FileSafetyError("TDengine logical dump file was replaced during reading")
                finally:
                    os.close(fd)

            entry = writer.add_file_stream(archive_path, _chunks(), component="tdengine")
            if entry["size"] != expected_size:
                raise FileSafetyError("TDengine logical dump file size changed during archive capture")
            captured.append(entry)
        completed_at = utc_now_iso()
        paths = [entry["path"] for entry in captured]
        digest_doc = [{"path": entry["path"], "size": entry["size"], "sha256": entry["sha256"]} for entry in captured]
        component = {
            "status": "BACKED_UP",
            "reason": None,
            "files": paths,
            "cutoff": {
                "started_at": started_at,
                "completed_at": completed_at,
                "scope": "logical_staging_read",
            },
            "verification": {
                "completed_marker_present": True,
                "schema_file_nonempty": True,
                "file_count": len(captured),
                "total_bytes": expected_total,
            },
            "details": {
                "type": "tdengine-logical-staging",
                "database": self.database,
                "format": "taosdump-logical",
                "file_count": len(captured),
                "total_bytes": expected_total,
                "engine_restore_supported": False,
                "source_redacted": True,
                "limitations": (
                    "owner-private staging capture only; not a coordinated engine snapshot, "
                    "not checkpoint/resume proof and no TDengine restore is implemented"
                ),
            },
        }
        target = {
            "kind": "tdengine-logical-staging",
            "identity_sha256": sha256_hex(canonical_json_bytes({"database": self.database, "files": digest_doc})),
            "database": self.database,
            "file_count": len(captured),
            "total_bytes": expected_total,
            "engine_restore_supported": False,
            "redacted": True,
        }
        return component, target

    def restore(self, verified: VerifiedArchive, **kwargs: Any) -> dict[str, Any]:
        raise GuardError(
            "TDengine engine restore is not implemented; only explicit staged payload extraction is supported"
        )


class TdengineAdapter(_StagedUnsupportedAdapter):
    key = "tdengine"
    reason = (
        "TDengine export/restore is not implemented in this G3 slice; no taosdump/taosdump-restore was run. "
        "Manifest entry is explicit NOT_APPLICABLE, not an omission."
    )
    limitations = (
        "Requires coordinated TDengine snapshot/restore and epoch/outbox handling in a full orchestration slice; "
        "never claim TDengine rows or schemas are protected by this archive."
    )


class RabbitMqAdapter(_StagedUnsupportedAdapter):
    key = "rmq"
    reason = (
        "RabbitMQ definitions/backlog export/restore is not implemented in this G3 slice; no rabbitmqctl export "
        "or queue/backlog restore was run. Manifest entry is explicit NOT_APPLICABLE, not an omission."
    )
    limitations = (
        "Requires broker quiesce/drain and definitions/backlog handling coordinated with the outbox/Rust "
        "orchestration; never claim queue state is protected by this archive."
    )


def default_staged_adapters() -> list[ComponentAdapter]:
    return [TdengineAdapter(), RabbitMqAdapter()]

def extract_tdengine_logical_staging(verified: VerifiedArchive, dest_root: str | os.PathLike[str]) -> dict[str, Any]:
    """Extract only a verified partial archive's validated logical-staging TDengine payload."""
    manifest = verified.manifest
    component = manifest["components"]["tdengine"]
    if component.get("status") != "BACKED_UP":
        raise GuardError("archive has no backed-up TDengine logical staging payload")
    details = component.get("details")
    if not isinstance(details, dict) or details.get("type") != "tdengine-logical-staging":
        raise GuardError("TDengine component is not a logical staging payload")
    database = details.get("database")
    if not isinstance(database, str) or _TD_DATABASE_RE.fullmatch(database) is None:
        raise GuardError("TDengine logical staging database metadata is invalid")
    prefix = f"tdengine/{database}/"
    files = component.get("files")
    if not isinstance(files, list) or not files:
        raise GuardError("TDengine logical staging component has no files")
    manifest_files = {
        entry["path"]: entry for entry in manifest["files"] if entry.get("component") == "tdengine"
    }
    if set(manifest_files) != set(files):
        raise GuardError("TDengine logical staging file inventory mismatch")
    rels: set[str] = set()
    for path in files:
        if not isinstance(path, str) or not path.startswith(prefix):
            raise GuardError("TDengine logical staging path escapes its database prefix")
        rel = path[len(prefix):]
        if len(rel.split("/")) > MAX_TD_LOGICAL_STAGING_DEPTH:
            raise GuardError("TDengine logical staging path exceeds depth bound")
        for part in rel.split("/"):
            if _TD_COMPONENT_RE.fullmatch(part) is None:
                raise GuardError("TDengine logical staging path contains an unsafe component")
        rels.add(rel)
    if "backup_complete.flag" not in rels or manifest_files[prefix + "backup_complete.flag"]["size"] != 0:
        raise GuardError("TDengine logical staging payload lacks a valid completed marker")
    if "db.sql" not in rels or manifest_files[prefix + "db.sql"]["size"] <= 0:
        raise GuardError("TDengine logical staging payload lacks non-empty db.sql")
    extract_verified(verified, dest_root, components={"tdengine"})
    return {
        "component": "tdengine",
        "extracted": True,
        "database": database,
        "staged_files": len(files),
        "target": str(dest_root),
        "engine_restored": False,
    }
