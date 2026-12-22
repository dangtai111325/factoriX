"""Operator view of recording configuration. Writer receipts are scoped to a target, not a column."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.modules.common import fetch_all, iso_ms
from factorix.modules.historian_recorded import recorded_items
from factorix.modules.recording_policy import global_operational_recording_enabled
from factorix.modules.storage_dsl import tenant_td_database


def _raw_policy(inherit: bool | None, enabled: bool) -> str | None:
    if inherit is None:
        return None
    if not inherit:
        return "OFF"
    return "INHERIT" if enabled else "INSTALLATION_OFF"


def _managed_state(item: dict[str, Any], receipt: dict[str, Any]) -> str:
    # A table confirmation may belong to another column. Never call an individual
    # field "recorded" until the operator reads its physical series.
    if receipt.get("failed"):
        return "ERROR"
    for key in ("recording", "binding_status"):
        if item.get(key) != "ACTIVE":
            return item.get(key) or "UNKNOWN"
    if receipt.get("pending"):
        return "PENDING"
    return "ENABLED"


async def _receipts(session: AsyncSession, tenant_id: UUID) -> dict[tuple[str, str], dict[str, Any]]:
    rows = await fetch_all(session, """
        SELECT physical_db, physical_subtable,
               count(*) FILTER (WHERE status='PENDING') AS pending,
               count(*) FILTER (WHERE status='FAILED') AS failed,
               min(confirmed_at) FILTER (WHERE status='CONFIRMED') AS first_ack,
               max(confirmed_at) FILTER (WHERE status='CONFIRMED') AS last_ack
        FROM storage_record_outbox WHERE tenant_id=:tid
        GROUP BY physical_db, physical_subtable
    """, {"tid": tenant_id})
    return {
        (row["physical_db"], row["physical_subtable"]): {
            "pending": row["pending"], "failed": row["failed"],
            "first_ack": iso_ms(row["first_ack"]) if row["first_ack"] else None,
            "last_ack": iso_ms(row["last_ack"]) if row["last_ack"] else None,
        }
        for row in rows
    }


async def _raw_page(
    session: AsyncSession, tenant_id: UUID, *, enabled: bool, search: str,
    state: str | None, offset: int, limit: int,
) -> tuple[list[dict[str, Any]], int]:
    # Mirrors have no local Raw switch. Their retained history is governed by Edge sharing.
    rows = await fetch_all(session, """
        WITH sources AS (
            SELECT s.id, s.key, s.display_name, s.raw_inherit, s.raw_policy_changed_at, s.unit,
                   s.expected_interval_ms, r.name, r.code,
                   CASE WHEN NOT s.raw_inherit THEN 'OFF'
                        WHEN :enabled THEN 'INHERIT' ELSE 'INSTALLATION_OFF' END AS policy,
                   (SELECT count(*) FROM storage_bindings b
                    JOIN storage_objects o ON o.tenant_id=b.tenant_id AND o.id=b.subtable_id
                    WHERE b.tenant_id=s.tenant_id AND b.signal_id=s.id AND b.status='ACTIVE'
                      AND o.status='ACTIVE') AS managed_count
            FROM signal_definitions s
            LEFT JOIN resources r ON r.id=s.resource_id AND r.tenant_id=s.tenant_id
            WHERE s.tenant_id=:tid AND s.status='ACTIVE'
              AND (s.resource_id IS NULL OR (r.status='ACTIVE' AND r.archived_at IS NULL))
              AND strpos(lower(concat_ws(' ',s.key,s.display_name,r.name,r.code,s.unit)),lower(:needle)) > 0
        ), filtered AS (
            SELECT * FROM sources WHERE CAST(:state AS text) IS NULL OR policy=:state
        )
        SELECT f.*, totals.total FROM (SELECT count(*) AS total FROM filtered) totals
        LEFT JOIN (SELECT * FROM filtered ORDER BY key,id LIMIT :limit OFFSET :offset) f ON TRUE
        ORDER BY f.key, f.id
    """, {"tid": tenant_id, "enabled": enabled, "needle": search, "state": state, "limit": limit, "offset": offset})
    database = tenant_td_database(tenant_id)
    return [{
        "token": str(r["id"]), "source_kind": "signal", "signal_id": str(r["id"]),
        "signal_key": r["key"], "label": r["display_name"], "unit": r["unit"],
        "machine": {"name": r["name"], "code": r["code"]}, "database": database,
        "raw_policy": r["policy"], "state": r["policy"], "managed_count": r["managed_count"],
        "raw_changed_at": iso_ms(r["raw_policy_changed_at"]) if r["raw_policy_changed_at"] else None,
        "expected_interval_ms": r["expected_interval_ms"],
    } for r in rows if r["id"]], int(rows[0]["total"]) if rows else 0


async def list_streams(
    session: AsyncSession, tenant_id: UUID, *, lane: str, search: str = "",
    kind: str | None = None, state: str | None = None, page: int = 1, page_size: int = 25,
) -> dict[str, Any]:
    enabled = global_operational_recording_enabled()
    offset = (page - 1) * page_size
    items = []
    search = search.strip()
    if lane == "raw":
        if kind == "model_field":
            total = 0
        else:
            items, total = await _raw_page(
                session, tenant_id, enabled=enabled, search=search, state=state, offset=offset, limit=page_size,
            )
    else:
        # Reuse Historian's live grants, even for a saved binding to an old mirror.
        bindings = await recorded_items(session, tenant_id, include_policy=True)
        receipts = await _receipts(session, tenant_id) if bindings else {}
        total = 0
        needle = search.casefold()
        for item in sorted(bindings, key=lambda x: x["token"]):
            if kind and item["source_kind"] != kind:
                continue
            machine = item.get("machine") or {}
            fields = [item.get(k) for k in (
                "token", "signal_key", "model_name", "field_path", "label", "origin_label",
                "origin_installation_id", "stable", "unit",
            )]
            fields.extend([machine.get("name"), machine.get("code")])
            if needle and not any(needle in str(value).casefold() for value in fields if value):
                continue
            receipt = receipts.get((item["database"], item["subtable"]), {})
            status = _managed_state(item, receipt)
            if state and status != state:
                continue
            total += 1
            if offset < total <= offset + page_size:
                items.append({
                    **item, "state": status, "target_receipt": receipt or None,
                    "raw_policy": _raw_policy(item.get("raw_inherit"), enabled),
                })
    return {
        "items": items, "total": total, "page": page, "page_size": page_size,
        "raw_database": tenant_td_database(tenant_id), "raw_enabled": enabled,
    }
