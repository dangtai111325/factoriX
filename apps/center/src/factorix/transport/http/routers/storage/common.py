"""Tenant/database guards and error mapping shared by the TDengine storage routes (R2-E B3).

Moved verbatim (dedented) from the ``build_router`` closure of ``factorix.transport.storage_api``; none of
them read a closure variable."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.modules.storage_bindings import visible_recording_rows
from factorix.modules.storage_dsl import tenant_td_database
from factorix.modules.storage_objects import StorageObjectError
from factorix.modules.common import fetch_all, fetch_one
from factorix.platform.errors import AppError


def tenant_db(tenant_id: UUID) -> str:
    """The tenant's own TDengine database, with the configured ``tdengine_db_prefix`` (B-13)."""
    return tenant_td_database(tenant_id)


async def _assert_tenant_database_access(
    sess: AsyncSession | None, tenant_id: UUID, db_name: str | None
) -> bool:
    if not db_name:
        return False
    canonical_tenant_db = tenant_db(tenant_id)
    if db_name.lower() == canonical_tenant_db.lower():
        return True
    if sess is not None:
        row = await fetch_one(
            sess,
            "SELECT 1 FROM storage_objects WHERE tenant_id = :tenant_id AND physical_db = :db "
            "AND status <> 'PURGED' LIMIT 1",
            {"tenant_id": tenant_id, "db": db_name},
        )
        if row:
            return True
    return False


async def _require_db(sess: AsyncSession, tenant_id: UUID, db_name: str | None, what: str) -> str:
    """Tenant check for every ``?database=`` / object id (P1-13)."""
    db = db_name or tenant_db(tenant_id)
    if not await _assert_tenant_database_access(sess, tenant_id, db):
        raise AppError(404, "NOT_FOUND", f"{what} not found")
    return db


def _storage_error(exc: StorageObjectError) -> AppError:
    return AppError(
        int(getattr(exc, "http_status", 422)),
        exc.code or "STORAGE_OPERATION_FAILED",
        str(exc),
        field_errors=getattr(exc, "field_errors", None) or [],
        retryable=exc.code in ("STORAGE_ENGINE_UNAVAILABLE", "PUBLISH_FAILED"),
    )


async def _bindings_of(sess: AsyncSession, tenant_id: UUID, db: str, sub: str) -> list[dict[str, Any]]:
    rows = await fetch_all(
        sess,
        """
        SELECT b.id, b.source_kind, b.canonical_source_id, b.target_column,
               COALESCE(b.signal_id, rs.center_id) AS signal_id, COALESCE(b.model_id, rm.center_id) AS model_id,
               b.physical_db, b.physical_subtable AS physical_name, b.policy_config_json->>'source_origin' AS source_origin,
               b.model_field_path, b.row_assembly_policy, b.policy_config_json, b.status, b.source_data_type,
               COALESCE(m.display_name, rm.name) AS model_name,
               COALESCE(s.key, rs.key) AS signal_key,
               COALESCE(s.unit, rs.unit) AS unit,
               rm.center_id AS replica_model_id, rs.center_id AS replica_signal_id,
               COALESCE(rm.origin_installation_id, rs.origin_installation_id) AS origin_installation_id,
               COALESCE(fim.label, fis.label) AS origin_label
        FROM storage_bindings b
        LEFT JOIN output_groups m ON m.id = b.model_id AND m.tenant_id = b.tenant_id
        LEFT JOIN signal_definitions s ON s.id = b.signal_id AND s.tenant_id = b.tenant_id
        LEFT JOIN replica_models rm ON rm.tenant_id = b.tenant_id AND b.model_id IS NULL
          AND b.policy_config_json->>'source_origin'='REPLICA'
          AND b.canonical_source_id=concat('mod:',rm.center_id::text,chr(58),b.model_field_path)
          AND b.policy_config_json->>'origin_installation_id'=rm.origin_installation_id::text
        LEFT JOIN replica_signals rs ON rs.tenant_id = b.tenant_id AND b.signal_id IS NULL
          AND b.policy_config_json->>'source_origin'='REPLICA'
          AND b.canonical_source_id=concat('sig:',rs.center_id::text)
          AND b.policy_config_json->>'origin_installation_id'=rs.origin_installation_id::text
        LEFT JOIN fleet_installations fim ON fim.tenant_id = b.tenant_id
         AND fim.origin_installation_id = rm.origin_installation_id
        LEFT JOIN fleet_installations fis ON fis.tenant_id = b.tenant_id
         AND fis.origin_installation_id = rs.origin_installation_id
        WHERE b.tenant_id = :tenant_id AND b.physical_db = :db AND b.physical_subtable = :sub
        ORDER BY b.target_column
        """,
        {"tenant_id": tenant_id, "db": db, "sub": sub},
    )
    out = []
    for r in await visible_recording_rows(sess, tenant_id, rows):
        cfg = r.get("policy_config_json")
        if isinstance(cfg, str):
            try:
                cfg = json.loads(cfg)
            except ValueError:
                cfg = {}
        replica = bool(r.get("replica_model_id") or r.get("replica_signal_id"))
        origin_id = str(r["origin_installation_id"]) if r.get("origin_installation_id") else None
        origin_label = (str(r.get("origin_label") or "") or origin_id) if (origin_id or r.get("origin_label")) else None
        item = {
            "id": str(r["id"]),
            "source_kind": r["source_kind"],
            "source_id": r["canonical_source_id"],
            "column_name": r["target_column"],
            "target_column": r["target_column"],
            "signal_id": str(r["signal_id"]) if r.get("signal_id") else None,
            "signal_key": r.get("signal_key"),
            "model_id": str(r["model_id"]) if r.get("model_id") else None,
            "model_name": r.get("model_name"),
            "model_field_path": r.get("model_field_path"),
            "source_path": r.get("model_field_path") or r.get("signal_key") or r.get("canonical_source_id"),
            "row_assembly_policy": r["row_assembly_policy"],
            "recording_mode": (cfg or {}).get("mode", "ON_CHANGE"),
            "source_data_type": r.get("source_data_type"),
            "unit": r.get("unit"),
            "status": r["status"],
        }
        if origin_id or origin_label or replica:
            item["source_origin"] = "REPLICA" if replica else "LOCAL"
            item["read_only"] = bool(replica)
            item["origin_installation_id"] = origin_id
            item["origin_label"] = origin_label
            if replica:
                item["provenance"] = {
                    "owner_kind": "EDGE_MIRROR",
                    "origin_installation_id": origin_id,
                    "origin_label": origin_label,
                    "effective_mode": "LATEST",
                }
        out.append(item)
    return out
