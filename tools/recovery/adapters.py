"""Component adapter interfaces and implementations for the G3 recovery slice.

PostgreSQL, spool SQLite and config/identity file trees are real bounded adapters. TDengine and
RabbitMQ are explicit staged NOT_APPLICABLE adapters with truthful reasons; they are never
silently omitted from the manifest.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import stat
import urllib.parse
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Iterator

from .archive import ArchiveWriter, VerifiedArchive, extract_verified, utc_now_iso
from .docker_ops import PgEndpoint
from .errors import BackupError, FileSafetyError, GuardError, ManifestError
from .fsutil import open_secure_read_fd, reject_symlink, validate_relative_path
from .manifest import canonical_json_bytes, require_complete_archive, sha256_hex
from .postgres import backup_postgres, restore_postgres

SPOOL_ARCHIVE_PATH = "spool/spool.sqlite"
MAX_SPOOL_SNAPSHOT_BYTES = 256 * 1024 * 1024
MAX_CONFIG_FILE_BYTES = 16 * 1024 * 1024
MAX_CONFIG_TOTAL_BYTES = 64 * 1024 * 1024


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
