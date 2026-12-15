"""PostgreSQL logical backup/restore component using pg_dump/pg_restore inside containers."""

from __future__ import annotations

import hashlib
import os
from typing import Any

from .archive import ArchiveWriter, VerifiedArchive, utc_now_iso, verify_file_hashes
from .docker_ops import (
    PgDumpProcess,
    PgEndpoint,
    assert_synthetic_container,
    collect_pg_verification,
    compare_pg_verification,
    pg_restore_stream,
    pg_server_info,
    verify_restore_guard,
)
from .errors import BackupError, CompatibilityError, GuardError, ManifestError
from .manifest import canonical_json_bytes, require_complete_archive, sha256_hex

PG_DUMP_FILE = "postgres/database.dump"


def _identity_sha(endpoint: PgEndpoint, *, run_id: str | None) -> tuple[str, dict[str, Any], dict[str, Any]]:
    info = assert_synthetic_container(endpoint.container, run_id=run_id)
    server = pg_server_info(endpoint)
    identity = {
        "container_id": info["id"],
        "container_name": info["name"],
        "image_id": info["image_id"],
        "database": endpoint.database,
        "user": endpoint.user,
        "server_version_num": server["server_version_num"],
        "system_identifier": server["system_identifier"],
        "database_oid": server["database_oid"],
    }
    return hashlib.sha256(canonical_json_bytes(identity)).hexdigest(), info, server


def backup_postgres(
    writer: ArchiveWriter,
    endpoint: PgEndpoint,
    *,
    max_checksum_rows: int = 50000,
    run_id: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Dump one PostgreSQL database (custom format) directly into the encrypted archive stream."""
    assert_synthetic_container(endpoint.container, run_id=run_id)
    started_at = utc_now_iso()
    verification = collect_pg_verification(endpoint, max_checksum_rows=max_checksum_rows)
    identity_sha, _info, server = _identity_sha(endpoint, run_id=run_id)
    dump_started_at = utc_now_iso()
    with PgDumpProcess(endpoint) as dump:
        entry = writer.add_file_stream(PG_DUMP_FILE, dump.chunks(), component="postgres")
        dump.wait()
    dump_completed_at = utc_now_iso()
    component = {
        "status": "BACKED_UP",
        "reason": None,
        "files": [entry["path"]],
        "cutoff": {
            "started_at": started_at,
            "dump_started_at": dump_started_at,
            "dump_completed_at": dump_completed_at,
        },
        "verification": verification,
        "details": {
            "format": "pg_dump -Fc custom format (logical snapshot)",
            "physical_pitr": False,
            "cluster_roles_dumped": False,
            "verification_scope": "schema/owner/role fingerprints plus per-table row counts and text-order checksums bounded by max_checksum_rows",
        },
    }
    target = {
        "kind": "docker-postgres",
        "identity_sha256": identity_sha,
        "redacted": True,
        "server_version": server["server_version"],
        "postgres_major": server["postgres_major"],
        "database_sha256": sha256_hex(endpoint.database.encode("utf-8")),
        "role_sha256": sha256_hex(endpoint.user.encode("utf-8")),
        "image_id_sha256": sha256_hex(_info["image_id"].encode("utf-8")),
    }
    return component, target


def restore_postgres(
    verified: VerifiedArchive,
    endpoint: PgEndpoint,
    allow_marker_file: str | os.PathLike[str],
    *,
    max_checksum_rows: int | None = None,
    run_id: str | None = None,
    allow_partial_drill: bool = False,
) -> dict[str, Any]:
    """Restore the PostgreSQL component into a fresh, explicitly allowed synthetic target."""
    manifest = verified.manifest
    require_complete_archive(
        manifest,
        allow_partial_drill=allow_partial_drill,
        purpose="production full PostgreSQL restore/OTA prerequisite",
    )
    component = manifest["components"]["postgres"]
    if component.get("status") != "BACKED_UP":
        raise GuardError("archive does not contain a backed-up postgres component")
    source_verification = component.get("verification")
    if not isinstance(source_verification, dict):
        raise ManifestError("postgres component lacks verification metadata")
    target_guard = verify_restore_guard(endpoint, allow_marker_file, run_id=run_id)
    compat = manifest["restore"]["compatibility"]
    expected_major = compat.get("postgres_major")
    if expected_major is not None and target_guard["postgres_major"] != expected_major:
        raise CompatibilityError(
            f"archive requires PostgreSQL major {expected_major}, target is {target_guard['postgres_major']}"
        )
    files = [p for p in component.get("files", []) if p.endswith(".dump")]
    if len(files) != 1:
        raise ManifestError("postgres component must contain exactly one custom-format dump file")
    dump_path = files[0]
    if verified.file_entry(dump_path).get("component") != "postgres":
        raise ManifestError("postgres dump file entry has mismatched component")
    # Re-verify file hashes before starting pg_restore so auth/checksum failures never touch target.
    verify_file_hashes(verified)
    pg_restore_stream(endpoint, verified.iter_file(dump_path))
    effective_max = int(max_checksum_rows if max_checksum_rows is not None else source_verification.get("max_checksum_rows", 50000))
    restored_verification = collect_pg_verification(endpoint, max_checksum_rows=effective_max)
    compare_pg_verification(source_verification, restored_verification)
    total_rows = sum(int(t.get("rows", 0)) for t in restored_verification.get("tables", []))
    return {
        "component": "postgres",
        "restored": True,
        "clean_used": False,
        "target_fingerprint": target_guard["fingerprint"],
        "postgres_major": target_guard["postgres_major"],
        "tables": restored_verification.get("table_count"),
        "rows": total_rows,
        "verification_sha256": restored_verification.get("verification_sha256"),
        "verification_matched": True,
    }
