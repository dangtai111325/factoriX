"""Offline, read-only Center inventory for operators considering LEGACY transport."""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import Callable
from uuid import UUID

import asyncpg

from factorix.platform.db import to_asyncpg_dsn
from factorix_core.secret_files import resolve_database_url


# The schema downgrade is database-wide. Disclose no peer details outside
# the requested tenant. Never infer global safety from an RLS-filtered view.
_SCOPE = """
    SELECT transaction_timestamp() AS checked_at,
           current_setting('transaction_read_only') = 'on' AS read_only,
           NOT EXISTS (
               SELECT 1 FROM unnest(ARRAY['peer_trust', 'replica_identity_map', 'storage_bindings',
                                         'storage_objects']) relations(rel)
               WHERE row_security_active(rel::regclass)
           ) AS visible,
           EXISTS (SELECT 1 FROM peer_trust WHERE live_transport IS DISTINCT FROM 'LEGACY') AS pinned
    FROM installation_profile
    WHERE singleton_id=1 AND role='CENTER' AND EXISTS (SELECT 1 FROM tenants WHERE id=$1)
"""

# The legacy materializer also considers old bindings without source_origin
# when their canonical ID names a mirrored signal. Retain unresolved targets
# instead of letting an inner join make a damaged catalog look safe.
_BINDINGS = """
    SELECT sb.id, sb.status, sb.source_kind, sb.physical_db, sb.physical_subtable, sb.target_column,
           sb.model_field_path, m.origin_installation_id,
           m.origin_installation_id::text = sb.policy_config_json->>'origin_installation_id'
               AND sb.policy_config_json->>'source_origin' = 'REPLICA' AS owner_matches,
           upper(coalesce(nullif(sb.policy_config_json->>'mode',''),
               CASE WHEN sb.source_kind='model_field' THEN nullif(o.recording_json->>'mode','') END,
               'ON_CHANGE')) AS mode
    FROM storage_bindings sb
    LEFT JOIN storage_objects o ON o.tenant_id=sb.tenant_id AND o.object_type='subtable'
        AND o.physical_db=sb.physical_db AND o.physical_name=sb.physical_subtable
    LEFT JOIN replica_identity_map m ON m.tenant_id=sb.tenant_id
        AND m.kind=CASE WHEN sb.source_kind='signal' THEN 'signal' ELSE 'model' END
        AND m.center_id::text=split_part(sb.canonical_source_id, ':', 2)
    WHERE sb.tenant_id=$1 AND sb.status IN ('ACTIVE', 'PAUSED')
      AND (sb.policy_config_json->>'source_origin'='REPLICA'
           OR (sb.signal_id IS NULL AND sb.model_id IS NULL)
           OR m.center_id IS NOT NULL)
    ORDER BY sb.id
"""


def _binding(row) -> dict:
    mode = row["mode"]
    reasons = []
    if not row["owner_matches"]:
        reasons.append("REPLICA_OWNER_UNVERIFIED")
    if row["source_kind"] == "model_field":
        reasons.append("LEGACY_SKIPS_MODEL_FIELDS")
    if mode == "ON_CHANGE" and row["source_kind"] == "signal":
        reasons.append("LEGACY_MISSES_QUALITY_CHANGES")
    elif mode == "INTERVAL":
        reasons.append("LEGACY_SKIPS_INTERVAL")
    elif mode == "EVERY_ACQUISITION":
        reasons.append("LEGACY_SKIPS_EVERY_ACQUISITION")
    elif mode != "ON_CHANGE":
        reasons.append("MODE_UNVERIFIED")
        mode = "UNKNOWN"
    return {
        "type": "binding", "binding_id": str(row["id"]), "status": row["status"],
        "origin_installation_id": str(row["origin_installation_id"]) if row["owner_matches"] else None,
        "source_kind": row["source_kind"], "model_field_path": row["model_field_path"],
        "database": row["physical_db"], "table": row["physical_subtable"], "column": row["target_column"],
        "mode": mode, "reasons": reasons,
    }


async def inspect_catalog(conn: asyncpg.Connection, tenant_id: UUID, emit: Callable[[dict], None]) -> dict:
    """Stream findings in one consistent snapshot. Only the final summary is authoritative."""
    async with conn.transaction(isolation="repeatable_read", readonly=True):
        scope = await conn.fetchrow(_SCOPE, tenant_id)
        if not scope or not scope["visible"] or not scope["read_only"]:
            raise ValueError("Center catalog cannot be verified")
        count = 0
        async for row in conn.cursor(_BINDINGS, tenant_id, prefetch=128):
            emit(_binding(row))
            count += 1
    return {
        "type": "summary", "tenant_id": str(tenant_id), "checked_at": scope["checked_at"].isoformat(),
        "binding_count": count, "schema_transport_pinned": scope["pinned"],
        "status": "BLOCKED" if count or scope["pinned"] else "NO_BLOCKER_FOUND",
    }


def _emit(data: dict) -> None:
    print(json.dumps(data, separators=(",", ":")), flush=True)


async def run(tenant_id: UUID) -> int:
    try:
        dsn = resolve_database_url()
        if not dsn:
            raise ValueError("Missing database configuration")
        conn = await asyncpg.connect(
            to_asyncpg_dsn(dsn), timeout=5, command_timeout=15,
            server_settings={"default_transaction_read_only": "on", "application_name": "legacy_preflight"},
        )
        try:
            summary = await inspect_catalog(conn, tenant_id, _emit)
        finally:
            await conn.close(timeout=5)
    except Exception:
        # Exceptions from drivers or secret resolvers may include credentials.
        _emit({"type": "summary", "status": "UNAVAILABLE", "tenant_id": str(tenant_id)})
        return 2
    _emit(summary)
    return 1 if summary["status"] == "BLOCKED" else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant-id", type=UUID, required=True)
    return asyncio.run(run(parser.parse_args().tenant_id))


if __name__ == "__main__":
    raise SystemExit(main())
