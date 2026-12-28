"""Read-only Center adapters bridging Edge replicas into existing Dashboards, Historian, Live, Signals, and Overview."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Mapping
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.fleet.history import public_summary
from factorix.application.fleet.progress import (
    FLEET_HAS_PENDING_SQL,
    fleet_sync_progress as _fallback_fleet_sync_progress,
    fleet_sync_state as _fallback_fleet_sync_state,
)
from factorix.application.live.freshness_service import freshness_service
from factorix.application.replication.history_evidence import HISTORY_WITNESSES, RECORDED_SCOPE, window_params
from factorix.application.replication.read_access import ReadGrant, replica_grants
from factorix.application.replication.recorded_history import read_wrapped_recordings, unpack_signal_value
from factorix.modules import storage_bindings as SB
from factorix.modules.common import as_uuid, audit, fetch_all, fetch_one, iso_ms, parse_uuid, utcnow
from factorix.platform.errors import AppError

logger = logging.getLogger(__name__)


def _json_val(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return default
    return raw


def _unwrap_v(raw: Any) -> Any:
    parsed = _json_val(raw, raw)
    return parsed.get("v") if isinstance(parsed, dict) and "v" in parsed else parsed


async def _optional_rows(
    session: AsyncSession, sql: str, params: dict[str, Any],
) -> list[dict[str, Any]] | None:
    """Isolate optional replica reads. A failed read is different from a successful empty result."""
    if not isinstance(session, AsyncSession):
        return None
    try:
        async with session.begin_nested():
            res = await session.execute(text(sql), params)
            return [dict(r) for r in res.mappings().all()]
    except SQLAlchemyError:
        return None


async def _safe_all(session: AsyncSession, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    """Allow partial test schemas for surfaces where a missing projection can be omitted."""
    return await _optional_rows(session, sql, params) or []


async def _safe_one(session: AsyncSession, sql: str, params: dict[str, Any]) -> dict[str, Any] | None:
    rows = await _safe_all(session, sql, params)
    return rows[0] if rows else None


def replica_capabilities_for(
    *,
    effective_mode: str | None,
    fidelity: str | None,
    link_status: str | None,
) -> dict[str, Any]:
    """Compute honest dashboard source capabilities for a mirrored Edge signal or model field."""
    mode = str(effective_mode or "LATEST").upper()
    link = str(link_status or "OFFLINE").upper()
    historical = mode == "FULL_HISTORY"
    notes: list[str] = []
    if mode == "LOCAL_ONLY":
        notes.append("This source is excluded by the current Edge policy.")
    elif not historical:
        notes.append("Edge replication mode is LATEST; configure FULL_HISTORY for historical series.")
    if link != "ONLINE":
        notes.append(f"Origin Edge link is {link}; showing last synchronized value.")
    return {
        "latest": mode != "LOCAL_ONLY",
        "live": mode != "LOCAL_ONLY" and link == "ONLINE",
        "historical": historical,
        "history_modes": ["operational"] if historical else [],
        "fidelity": fidelity or ("operational_full" if historical else "latest_only"),
        "notes": notes,
    }


_HEARTBEAT_OFFLINE_AFTER_S = 20


def _effective_link(row: dict[str, Any], *, now: datetime | None = None) -> str:
    """Compute effective Edge link status synchronously with ``fleet.service._effective_link_status``."""
    st = str(row.get("link_status") or "OFFLINE").upper()
    if st in {"REVOKED", "AUTH_ERROR", "INCOMPATIBLE", "PAIRING", "UNPAIRED"}:
        return st
    if "last_seen_at" in row:
        last_seen = row.get("last_seen_at")
        if last_seen is None:
            return "OFFLINE"
        if ((now or utcnow()) - last_seen).total_seconds() > _HEARTBEAT_OFFLINE_AFTER_S:
            return "OFFLINE"
    return st


def _provenance(row: dict[str, Any], *, effective_mode: str | None = None, fidelity: str | None = None) -> dict[str, Any]:
    return {
        "owner_kind": "EDGE_MIRROR",
        "origin_installation_id": str(row["origin_installation_id"]),
        "origin_label": str(row.get("origin_label") or ""),
        "fleet_installation_id": str(row["fleet_installation_id"]) if row.get("fleet_installation_id") else None,
        "link_status": _effective_link(row),
        "effective_mode": str(effective_mode or row.get("effective_mode") or "LATEST").upper(),
        "fidelity": str(fidelity or row.get("fidelity") or "latest_only"),
    }


def _extract_model_leaves(row: dict[str, Any]) -> list[dict[str, Any]]:
    spec = _json_val(row.get("safe_spec_json"), {})
    if isinstance(spec, dict) and isinstance(spec.get("root"), dict):
        return SB.model_leaf_fields(spec)
    fields_raw = _json_val(row.get("fields_json"), [])
    out: list[dict[str, Any]] = []
    if isinstance(fields_raw, list):
        for item in fields_raw:
            if not isinstance(item, dict) or not item.get("path"):
                continue
            path = SB.normalize_field_path(str(item["path"]))
            dt = str(item.get("data_type") or item.get("value_type") or "float64")
            out.append(
                {
                    "path": path,
                    "key": path.split(".")[-1],
                    "value_type": dt,
                    "data_type": dt,
                    "unit": item.get("unit") if isinstance(item.get("unit"), str) else None,
                    "is_timestamp": dt == "timestamp",
                }
            )
    return out


# ---------------------------------------------------------------------------
# Mirrored Resource Index & Historian / Dashboard Catalog
# ---------------------------------------------------------------------------


async def load_replica_resource_index(session: AsyncSession, tenant_id: UUID) -> dict[str, dict[str, Any]]:
    """Return mirrored Edge resources keyed by lower-case center UUID, with the shared business mount projection overlaid on technical origin paths."""
    rows = await _safe_all(
        session,
        """
        SELECT rr.center_id, rr.origin_id, rr.mapped_parent_id, rr.type_key, rr.code, rr.name, rr.status,
               rr.origin_installation_id, fi.id AS fleet_installation_id, fi.label AS origin_label, fi.link_status, fi.last_seen_at
        FROM replica_resources rr
        JOIN fleet_installations fi
          ON fi.tenant_id = rr.tenant_id AND fi.origin_installation_id = rr.origin_installation_id
        JOIN replica_identity_map im ON im.tenant_id=rr.tenant_id AND im.center_id=rr.center_id
          AND im.origin_installation_id=rr.origin_installation_id AND im.origin_id=rr.origin_id
          AND im.origin_tenant_id=fi.origin_tenant_id AND im.kind='resource'
        WHERE rr.tenant_id = :tid
          AND rr.status = 'ACTIVE'
          AND rr.accessible = TRUE
          AND fi.enrollment_state <> 'REVOKED'
        """,
        {"tid": tenant_id},
    )
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        cid = str(r["center_id"]).lower()
        parent_id = str(r["mapped_parent_id"]).lower() if r.get("mapped_parent_id") else None
        out[cid] = {
            "id": cid,
            "parent_id": parent_id,
            "name": str(r.get("name") or ""),
            "code": str(r.get("code") or ""),
            "type_key": str(r.get("type_key") or "machine"),
            "archived": False,
            "status": "ACTIVE",
            "business_mounted": False,
            "read_only": True,
            "origin_installation_id": str(r["origin_installation_id"]),
            "origin_label": str(r.get("origin_label") or ""),
            "link_status": _effective_link(r),
        }
    from factorix.application.replication.mounts import load_mounted_resource_rows

    for row in await load_mounted_resource_rows(session, tenant_id):
        cid = str(row["id"]).lower()
        if cid in out:
            out[cid].update(parent_id=row["parent_id"], business_mounted=True, path_code=row["path_code"])
    for item in out.values():
        parent = out.get(item.get("parent_id") or "")
        if not item["business_mounted"] and parent and (parent["business_mounted"] or parent["origin_installation_id"] != item["origin_installation_id"]):
            item["parent_id"] = None
    return out


async def _shared_rows(
    session: AsyncSession, tenant_id: UUID, rows: list[dict[str, Any]], key: str,
) -> list[dict[str, Any]]:
    grants = await replica_grants(session, tenant_id, [as_uuid(row[key]) for row in rows])
    shared = []
    for row in rows:
        grant = grants.get(as_uuid(row[key]))
        if not grant or grant.origin != row["origin_installation_id"]:
            continue
        if grant.kind == "model":
            # A legacy safe spec can contain a second, unfiltered copy of the field tree.
            row = {**row, "fields_json": [
                field for field in _json_val(row.get("fields_json"), [])
                if isinstance(field, dict) and field.get("path") in grant.fields
            ]}
            row.pop("spec_json", None)
            row.pop("safe_spec_json", None)
            if not row["fields_json"]:
                continue
        shared.append(row)
    return shared


async def load_replica_catalog_groups(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    search: str | None = None,
    kinds: set[str] | None = None,
    now: datetime | None = None,
    base_resources: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Build Historian/Dashboard picker groups for mirrored Edge signals and model fields."""
    kinds = kinds or {"signal", "model_field"}
    if not (kinds & {"signal", "model_field"}):
        return []
    replica_res = await load_replica_resource_index(session, tenant_id)
    if not replica_res:
        return []

    merged_res: dict[str, dict[str, Any]] = dict(base_resources or {})
    merged_res.update(replica_res)
    now_dt = now or utcnow()
    needle = (search or "").strip().lower()

    def match(*texts: Any) -> bool:
        return not needle or any(needle in str(t or "").lower() for t in texts)

    groups: dict[str, dict[str, Any]] = {}

    def group_of(res_id: str | None, origin_label: str, origin_id: str, link_status: str) -> dict[str, Any]:
        key = res_id if res_id in merged_res else f"unassigned:{origin_id}"
        g = groups.get(key)
        if g is None:
            ctx = SB.resource_context(merged_res, res_id if res_id in merged_res else None)
            res_obj = ctx["resource"] or {
                "id": None,
                "name": f"{origin_label} (Unassigned)",
                "code": "",
                "type_key": "",
            }
            g = groups[key] = {
                "resource": {
                    **res_obj,
                    "read_only": True,
                    "origin_installation_id": origin_id,
                    "origin_label": origin_label,
                    "link_status": link_status,
                },
                "path": [a["name"] for a in reversed(ctx["ancestors"])],
                "ancestors": ctx["ancestors"],
                "read_only": True,
                "origin_installation_id": origin_id,
                "origin_label": origin_label,
                "link_status": link_status,
                "signals": [],
                "models": [],
                "subtables": [],
            }
        return g

    if "signal" in kinds:
        sig_rows = await _safe_all(
            session,
            """
            SELECT rs.center_id, rs.origin_installation_id, rs.mapped_resource_id, rs.key, rs.display_name,
                   rs.data_type, rs.unit, rs.expected_interval_ms, rs.history_capable,
                   fi.id AS fleet_installation_id, fi.label AS origin_label, fi.link_status, fi.last_seen_at,
                   rl.value_json, rl.source_quality, rl.event_time,
                   rc.effective_mode, rc.fidelity
            FROM replica_signals rs
            JOIN fleet_installations fi
              ON fi.tenant_id = rs.tenant_id AND fi.origin_installation_id = rs.origin_installation_id
            LEFT JOIN replica_latest rl
              ON rl.tenant_id = rs.tenant_id AND rl.mapped_source_id = rs.center_id
             AND rl.representation = 'signal' AND rl.origin_installation_id = rs.origin_installation_id
             AND rl.origin_tenant_id=fi.origin_tenant_id
            LEFT JOIN replica_source_capabilities rc
              ON rc.tenant_id = rs.tenant_id AND rc.mapped_source_id = rs.center_id
            WHERE rs.tenant_id = :tid
              AND rs.status = 'ACTIVE'
              AND rs.accessible = TRUE
              AND fi.enrollment_state <> 'REVOKED'
            ORDER BY fi.label, rs.key
            """,
            {"tid": tenant_id},
        )
        for r in await _shared_rows(session, tenant_id, sig_rows, "center_id"):
            rid = str(r["mapped_resource_id"]).lower() if r.get("mapped_resource_id") else None
            origin_id = str(r["origin_installation_id"])
            if rid and (rid not in replica_res or replica_res[rid]["origin_installation_id"] != origin_id):
                continue
            origin_label = str(r.get("origin_label") or origin_id)
            link_status = _effective_link(r, now=now_dt)
            g = group_of(rid, origin_label, origin_id, link_status)
            if not match(r["key"], r.get("display_name"), g["resource"]["name"], g["resource"]["code"], origin_label):
                continue
            eff_mode = r.get("effective_mode") or "LATEST"
            if r.get("event_time") is None:
                fresh = "NO_DATA"
            elif link_status.upper() != "ONLINE":
                fresh = "STALE"
            else:
                fresh = freshness_service().classify(
                    signal_id=r["center_id"],
                    last_acquired_at=r.get("event_time"),
                    now=now_dt,
                    expected_interval_ms=r.get("expected_interval_ms"),
                )
            prov = _provenance(r, effective_mode=eff_mode)
            g["signals"].append(
                {
                    "kind": "signal",
                    "token": str(r["center_id"]),
                    "key": r["key"],
                    "label": r.get("display_name") or r["key"],
                    "value_type": r.get("data_type"),
                    "unit": r.get("unit"),
                    "quality": (str(r["source_quality"]).upper() if r.get("source_quality") else None),
                    "freshness": fresh,
                    "last_value": _unwrap_v(r.get("value_json")) if r.get("event_time") is not None else None,
                    "last_at": iso_ms(r["event_time"]) if r.get("event_time") else None,
                    "read_only": True,
                    "provenance": prov,
                }
            )

    if "model_field" in kinds:
        mod_rows = await _safe_all(
            session,
            """
            SELECT rm.center_id, rm.origin_installation_id, rm.mapped_resource_id, rm.name, rm.status,
                   rm.fields_json, rm.safe_spec_json,
                   fi.id AS fleet_installation_id, fi.label AS origin_label, fi.link_status, fi.last_seen_at,
                   rl.value_json, rl.source_quality, rl.event_time,
                   rc.effective_mode, rc.fidelity
            FROM replica_models rm
            JOIN fleet_installations fi
              ON fi.tenant_id = rm.tenant_id AND fi.origin_installation_id = rm.origin_installation_id
            LEFT JOIN replica_latest rl
              ON rl.tenant_id = rm.tenant_id AND rl.mapped_source_id = rm.center_id AND rl.representation = 'model'
             AND rl.origin_installation_id=rm.origin_installation_id AND rl.origin_tenant_id=fi.origin_tenant_id
            LEFT JOIN replica_source_capabilities rc
              ON rc.tenant_id = rm.tenant_id AND rc.mapped_source_id = rm.center_id
            WHERE rm.tenant_id = :tid
              AND rm.status = 'ACTIVE'
              AND rm.accessible = TRUE
              AND fi.enrollment_state <> 'REVOKED'
            ORDER BY fi.label, rm.name
            """,
            {"tid": tenant_id},
        )
        for m in await _shared_rows(session, tenant_id, mod_rows, "center_id"):
            rid = str(m["mapped_resource_id"]).lower() if m.get("mapped_resource_id") else None
            origin_id = str(m["origin_installation_id"])
            if rid and (rid not in replica_res or replica_res[rid]["origin_installation_id"] != origin_id):
                continue
            origin_label = str(m.get("origin_label") or origin_id)
            link_status = _effective_link(m, now=now_dt)
            g = group_of(rid, origin_label, origin_id, link_status)
            body = _unwrap_v(m.get("value_json"))
            body_dict = body if isinstance(body, dict) else None
            fresh = "NO_DATA" if m.get("event_time") is None else ("STALE" if link_status.upper() != "ONLINE" else "FRESH")
            prov = _provenance(m, effective_mode=m.get("effective_mode") or "LATEST")
            fields: list[dict[str, Any]] = []
            for leaf in _extract_model_leaves(m):
                if not match(leaf["path"], m["name"], g["resource"]["name"], g["resource"]["code"], origin_label):
                    continue
                found, val = SB.extract_field(body_dict, leaf["path"]) if body_dict is not None else (False, None)
                fields.append(
                    {
                        "kind": "model_field",
                        "token": f"mod:{m['center_id']}:{leaf['path']}",
                        "key": leaf["key"],
                        "field_path": leaf["path"],
                        "label": f"{m['name']} \u00b7 {leaf['path']}",
                        "value_type": leaf["value_type"],
                        "unit": leaf.get("unit"),
                        "is_timestamp": bool(leaf.get("is_timestamp")),
                        "freshness": fresh,
                        "model_state": m.get("status"),
                        "quality": (str(m["source_quality"]).upper() if m.get("source_quality") else None),
                        "last_value": val if found else None,
                        "has_last_value": bool(found),
                        "last_at": iso_ms(m["event_time"]) if m.get("event_time") else None,
                        "recorded_in": None,
                        "read_only": True,
                        "provenance": prov,
                    }
                )
            if fields:
                g["models"].append(
                    {
                        "model_id": str(m["center_id"]),
                        "name": str(m["name"]),
                        "state": str(m.get("status") or "ACTIVE"),
                        "freshness": fresh,
                        "read_only": True,
                        "provenance": prov,
                        "fields": fields,
                    }
                )

    return [g for g in groups.values() if g["signals"] or g["models"]]


# ---------------------------------------------------------------------------
# Dashboard Source Resolution Adapters
# ---------------------------------------------------------------------------


async def resolve_replica_signals_by_id(
    session: AsyncSession,
    tenant_id: UUID,
    ids: list[UUID],
) -> dict[str, dict[str, Any]]:
    if not ids:
        return {}
    rows = await _safe_all(
        session,
        """
        SELECT rs.center_id AS id, rs.version, rs.key, rs.display_name, rs.data_type, rs.unit, rs.status,
               rs.mapped_resource_id AS resource_id, rs.origin_installation_id,
               fi.id AS fleet_installation_id, fi.label AS origin_label, fi.link_status, fi.last_seen_at,
               rc.effective_mode, rc.fidelity
        FROM replica_signals rs
        JOIN fleet_installations fi
          ON fi.tenant_id = rs.tenant_id AND fi.origin_installation_id = rs.origin_installation_id
        JOIN replica_identity_map im ON im.tenant_id=rs.tenant_id AND im.center_id=rs.center_id
          AND im.origin_installation_id=rs.origin_installation_id AND im.origin_id=rs.origin_id
          AND im.origin_tenant_id=fi.origin_tenant_id AND im.kind='signal'
        LEFT JOIN replica_source_capabilities rc
          ON rc.tenant_id = rs.tenant_id AND rc.mapped_source_id = rs.center_id
        WHERE rs.tenant_id = :tid
          AND rs.center_id = ANY(:ids)
          AND rs.status = 'ACTIVE'
          AND rs.accessible = TRUE
          AND fi.enrollment_state='CONFIRMED' AND fi.revoked_at IS NULL
        """,
        {"tid": tenant_id, "ids": ids},
    )
    out: dict[str, dict[str, Any]] = {}
    for r in await _shared_rows(session, tenant_id, rows, "id"):
        prov = _provenance(r, effective_mode=r.get("effective_mode") or "LATEST")
        caps = replica_capabilities_for(
            effective_mode=prov["effective_mode"],
            fidelity=prov["fidelity"],
            link_status=prov["link_status"],
        )
        r["read_only"] = True
        r["provenance"] = prov
        r["replica_capabilities"] = caps
        out[str(r["id"]).lower()] = r
    return out


async def resolve_replica_signals_by_key(
    session: AsyncSession,
    tenant_id: UUID,
    resource_ids: list[UUID],
    keys: list[str],
) -> dict[tuple[str, str], dict[str, Any]]:
    if not resource_ids or not keys:
        return {}
    rows = await _safe_all(
        session,
        """
        SELECT rs.center_id AS id, rs.key, rs.display_name, rs.data_type, rs.unit, rs.status,
               rs.mapped_resource_id AS resource_id, rs.origin_installation_id,
               fi.id AS fleet_installation_id, fi.label AS origin_label, fi.link_status, fi.last_seen_at,
               rc.effective_mode, rc.fidelity
        FROM replica_signals rs
        JOIN fleet_installations fi
          ON fi.tenant_id = rs.tenant_id AND fi.origin_installation_id = rs.origin_installation_id
        JOIN replica_identity_map im ON im.tenant_id=rs.tenant_id AND im.center_id=rs.center_id
          AND im.origin_installation_id=rs.origin_installation_id AND im.origin_id=rs.origin_id
          AND im.origin_tenant_id=fi.origin_tenant_id AND im.kind='signal'
        LEFT JOIN replica_source_capabilities rc
          ON rc.tenant_id = rs.tenant_id AND rc.mapped_source_id = rs.center_id
        WHERE rs.tenant_id = :tid
          AND rs.status = 'ACTIVE'
          AND rs.accessible = TRUE
          AND rs.mapped_resource_id = ANY(:rids)
          AND rs.key = ANY(:keys)
          AND fi.enrollment_state='CONFIRMED' AND fi.revoked_at IS NULL
        """,
        {"tid": tenant_id, "rids": resource_ids, "keys": keys},
    )
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for r in await _shared_rows(session, tenant_id, rows, "id"):
        prov = _provenance(r, effective_mode=r.get("effective_mode") or "LATEST")
        r["read_only"] = True
        r["provenance"] = prov
        r["replica_capabilities"] = replica_capabilities_for(
            effective_mode=prov["effective_mode"],
            fidelity=prov["fidelity"],
            link_status=prov["link_status"],
        )
        out[(str(r["resource_id"]).lower(), str(r["key"]))] = r
    return out


async def resolve_replica_models(
    session: AsyncSession,
    tenant_id: UUID,
    ids: list[UUID],
) -> dict[str, dict[str, Any]]:
    if not ids:
        return {}
    rows = await _safe_all(
        session,
        """
        SELECT rm.center_id AS id, rm.name AS display_name, rm.status, rm.mapped_resource_id AS resource_id,
               rm.fields_json, rm.safe_spec_json AS spec_json, rm.origin_installation_id,
               fi.id AS fleet_installation_id, fi.label AS origin_label, fi.link_status, fi.last_seen_at,
               rc.effective_mode, rc.fidelity
        FROM replica_models rm
        JOIN fleet_installations fi
          ON fi.tenant_id = rm.tenant_id AND fi.origin_installation_id = rm.origin_installation_id
        JOIN replica_identity_map im ON im.tenant_id=rm.tenant_id AND im.center_id=rm.center_id
          AND im.origin_installation_id=rm.origin_installation_id AND im.origin_id=rm.origin_id
          AND im.origin_tenant_id=fi.origin_tenant_id AND im.kind='model'
        LEFT JOIN replica_source_capabilities rc
          ON rc.tenant_id = rm.tenant_id AND rc.mapped_source_id = rm.center_id
        WHERE rm.tenant_id = :tid
          AND rm.center_id = ANY(:ids)
          AND rm.accessible = TRUE
          AND fi.enrollment_state='CONFIRMED' AND fi.revoked_at IS NULL
        """,
        {"tid": tenant_id, "ids": ids},
    )
    out: dict[str, dict[str, Any]] = {}
    for r in await _shared_rows(session, tenant_id, rows, "id"):
        prov = _provenance(r, effective_mode=r.get("effective_mode") or "LATEST")
        r["read_only"] = True
        r["provenance"] = prov
        r["replica_capabilities"] = replica_capabilities_for(
            effective_mode=prov["effective_mode"],
            fidelity=prov["fidelity"],
            link_status=prov["link_status"],
        )
        out[str(r["id"]).lower()] = r
    return out


# ---------------------------------------------------------------------------
# Live / Latest Read Adapter (preserves last-known quality when Edge is OFFLINE)
# ---------------------------------------------------------------------------


async def load_replica_latest_states(
    session: AsyncSession,
    tenant_id: UUID,
    signal_ids: list[UUID],
    *,
    now: datetime | None = None,
    include_trace: bool = False,
) -> list[dict[str, Any]]:
    """Return latest replicated state for mirrored Edge signals without overwriting raw quality on WAN outage."""
    if not signal_ids:
        return []
    rows = await _safe_all(
        session,
        """
        SELECT rs.center_id AS signal_id, rs.mapped_resource_id AS resource_id, rs.key, rs.display_name,
               rs.data_type, rs.unit, rs.expected_interval_ms, rs.origin_installation_id,
               fi.id AS fleet_installation_id, fi.label AS origin_label, fi.link_status, fi.last_seen_at,
               rl.value_type, rl.value_json, rl.unit AS latest_unit, rl.source_quality,
               rl.event_time, rl.source_time, rl.edge_received_time, rl.center_received_at, rl.center_applied_at,
               rl.origin_epoch, rs.origin_id, fi.origin_tenant_id, rl.source_evidence_json
        FROM replica_signals rs
        JOIN fleet_installations fi
          ON fi.tenant_id = rs.tenant_id AND fi.origin_installation_id = rs.origin_installation_id
        JOIN replica_identity_map im ON im.tenant_id=rs.tenant_id AND im.center_id=rs.center_id
          AND im.origin_installation_id=rs.origin_installation_id AND im.origin_id=rs.origin_id
          AND im.origin_tenant_id=fi.origin_tenant_id AND im.kind='signal'
        LEFT JOIN replica_latest rl
          ON rl.tenant_id = rs.tenant_id AND rl.mapped_source_id = rs.center_id
         AND rl.representation = 'signal' AND rl.origin_installation_id = rs.origin_installation_id
         AND rl.origin_tenant_id=fi.origin_tenant_id
        WHERE rs.tenant_id = :tid
          AND rs.center_id = ANY(:ids)
          AND rs.status = 'ACTIVE'
          AND rs.accessible = TRUE
          AND fi.enrollment_state='CONFIRMED' AND fi.revoked_at IS NULL
        """,
        {"tid": tenant_id, "ids": signal_ids},
    )
    now_dt = now or utcnow()
    out: list[dict[str, Any]] = []
    for r in await _shared_rows(session, tenant_id, rows, "signal_id"):
        has_obs = r.get("event_time") is not None
        val = _unwrap_v(r.get("value_json")) if has_obs else None
        raw_quality = str(r.get("source_quality") or "UNKNOWN").upper() if has_obs else None
        link = _effective_link(r, now=now_dt)
        sid = as_uuid(r["signal_id"])
        expected_ms = r.get("expected_interval_ms") or 1000

        if not has_obs:
            freshness = "NO_DATA"
            effective_status = "NO_DATA"
            reason_code = "EDGE_OFFLINE" if link != "ONLINE" else "NO_DATA"
            lag_ms = None
        elif link != "ONLINE":
            # Edge WAN outage: keep exact last-known value & source_quality; surface stale link reason honestly.
            freshness = "STALE"
            effective_status = "STALE"
            reason_code = "EDGE_OFFLINE"
            et_dt = r["event_time"]
            lag_ms = max(0, int((now_dt - et_dt).total_seconds() * 1000)) if isinstance(et_dt, datetime) else None
        else:
            eval_res = freshness_service().evaluate(
                signal_id=sid,
                has_observation=True,
                raw_quality=raw_quality,
                raw_value=val,
                event_time=r.get("event_time"),
                last_acquired_at=r.get("edge_received_time") or r.get("event_time"),
                expected_interval_ms=expected_ms,
                binding_enabled=True,
                now=now_dt,
            )
            freshness = eval_res.freshness
            effective_status = eval_res.effective_status
            reason_code = eval_res.reason_code
            lag_ms = eval_res.delivery_lag_ms

        from factorix.application import browser_trace, live_trace
        trace_event = live_trace.replica_event(r.get("origin_tenant_id"), r.get("origin_id"),
            r.get("origin_epoch"), r.get("edge_received_time"), r.get("source_evidence_json")) if include_trace and browser_trace.wants(tenant_id, sid) else None
        out.append(
            {
                **({"_trace_event": trace_event} if trace_event else {}),
                "tenant_id": tenant_id,
                "signal_id": sid,
                "resource_id": r.get("resource_id"),
                "key": r.get("key"),
                "display_name": r.get("display_name"),
                "expected_interval_ms": expected_ms,
                "value_type": r.get("value_type") or r.get("data_type"),
                "value_json": {"v": val} if has_obs else None,
                "value": val,
                "unit": r.get("latest_unit") or r.get("unit"),
                "raw_quality": raw_quality,
                "source_quality": raw_quality,
                "quality": effective_status,
                "effective_status": effective_status,
                "freshness": freshness,
                "reason_code": reason_code,
                "delivery_lag_ms": lag_ms,
                "event_time": iso_ms(r.get("event_time")),
                "received_time": iso_ms(r.get("edge_received_time") or r.get("event_time")),
                "source_time": iso_ms(r.get("source_time")),
                "last_acquired_at": iso_ms(r.get("edge_received_time") or r.get("event_time")),
                "data_epoch": int(r.get("origin_epoch") or 1),
                "evaluated_at": iso_ms(now_dt),
                "read_only": True,
                "provenance": {
                    **_provenance(r),
                    "center_received_at": iso_ms(r.get("center_received_at")),
                    "center_applied_at": iso_ms(r.get("center_applied_at")),
                },
            }
        )
    return out


async def load_replica_strict_inputs(
    session: AsyncSession,
    tenant_id: UUID,
    signal_ids: list[UUID],
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Strict model inputs for mirrored signals, including origin/authorization metadata.

    Canonical observed time is ``replica_latest.event_time`` (persisted ``sample.acquired_at``);
    ``source_time`` and ``center_received_at`` are deliberately never used for strict age/skew.
    Strict multi-origin mode accepts only CONFIRMED Edge origins and never falls back to local signals.
    Unauthorized/inactive/unconfirmed rows return no value or status detail.
    """
    if not signal_ids:
        return []
    scope = await _safe_all(
        session,
        """
        SELECT rs.center_id AS signal_id, rs.unit AS definition_unit, rs.status AS signal_status,
               rs.accessible, rs.origin_installation_id, fi.enrollment_state
        FROM replica_signals rs
        JOIN fleet_installations fi
          ON fi.tenant_id = rs.tenant_id AND fi.origin_installation_id = rs.origin_installation_id
        JOIN replica_identity_map im ON im.tenant_id=rs.tenant_id AND im.center_id=rs.center_id
          AND im.origin_installation_id=rs.origin_installation_id AND im.origin_id=rs.origin_id
          AND im.origin_tenant_id=fi.origin_tenant_id AND im.kind='signal'
        WHERE rs.tenant_id = :tid AND rs.center_id = ANY(:ids)
        """,
        {"tid": tenant_id, "ids": signal_ids},
    )
    if not scope:
        return []
    allow_ids: list[UUID] = []
    for row in scope:
        confirmed = str(row.get("enrollment_state") or "").upper() == "CONFIRMED"
        if bool(row.get("accessible")) and confirmed and str(row.get("signal_status") or "").upper() == "ACTIVE":
            allow_ids.append(as_uuid(row["signal_id"]))
    latest_rows = await load_replica_latest_states(session, tenant_id, allow_ids, now=now) if allow_ids else []
    latest_by_id = {str(row["signal_id"]).lower(): row for row in latest_rows}
    out: list[dict[str, Any]] = []
    for row in scope:
        sid = str(row["signal_id"]).lower()
        confirmed = str(row.get("enrollment_state") or "").upper() == "CONFIRMED"
        authorized = bool(row.get("accessible")) and confirmed
        active = str(row.get("signal_status") or "").upper() == "ACTIVE"
        origin_id = str(row.get("origin_installation_id") or "").lower() or None
        latest = latest_by_id.get(sid)
        if active and latest is None:
            authorized = False
        if authorized and active and latest is not None:
            out.append(
                {
                    "signal_id": as_uuid(row["signal_id"]),
                    "origin_installation_id": origin_id,
                    "origin_confirmed": confirmed,
                    "authorized": True,
                    "active": True,
                    "value": latest.get("value"),
                    "quality": latest.get("effective_status"),
                    "unit": latest.get("unit") or row.get("definition_unit"),
                    "observed_at": latest.get("event_time"),
                }
            )
        else:
            out.append(
                {
                    "signal_id": as_uuid(row["signal_id"]),
                    "origin_installation_id": origin_id,
                    "origin_confirmed": confirmed,
                    "authorized": authorized,
                    "active": active,
                    "value": None,
                    "quality": None,
                    "unit": row.get("definition_unit") if authorized else None,
                    "observed_at": None,
                }
            )
    return out


async def strict_origin_issues(
    session: AsyncSession,
    tenant_id: UUID,
    strict: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Validate the complete strict source set with one batched read and grant check."""
    from factorix.domain.strict_model import STRICT_MAX_ORIGINS, STRICT_MIN_ORIGINS

    factories = strict.get("factories")
    if not isinstance(factories, list) or len(factories) < STRICT_MIN_ORIGINS:
        return [{"path": "/strict/factories", "severity": "error", "code": "STRICT_TWO_ORIGINS", "message": "Select at least two distinct Edge origins."}]
    if len(factories) > STRICT_MAX_ORIGINS:
        return [{"path": "/strict/factories", "severity": "error", "code": "STRICT_ORIGIN_LIMIT", "message": f"Choose at most {STRICT_MAX_ORIGINS} Edge origins."}]
    issues: list[dict[str, Any]] = []
    origins = [str(factory.get("origin_installation_id") or "").lower() for factory in factories if isinstance(factory, Mapping)]
    if len(origins) != len(factories) or not all(origins) or len(set(origins)) != len(factories):
        issues.append({"path": "/strict/factories", "severity": "error", "code": "STRICT_DUPLICATE_ORIGIN", "message": "Each source must reference a distinct confirmed Edge origin."})
    signal_ids: list[UUID] = []
    for factory in factories:
        if not isinstance(factory, Mapping):
            continue
        for role in ("production_rate_signal_id", "power_signal_id"):
            raw_sid = factory.get(role)
            if raw_sid:
                try:
                    signal_ids.append(as_uuid(raw_sid))
                except Exception:  # noqa: BLE001 - malformed id is reported by body validation
                    pass
    rows = await _safe_all(
        session,
        """
        SELECT rs.center_id AS signal_id, rs.origin_installation_id, rs.status AS signal_status,
               rs.accessible, fi.enrollment_state
        FROM replica_signals rs
        LEFT JOIN fleet_installations fi
          ON fi.tenant_id = rs.tenant_id AND fi.origin_installation_id = rs.origin_installation_id
        JOIN replica_identity_map im ON im.tenant_id=rs.tenant_id AND im.center_id=rs.center_id
          AND im.origin_installation_id=rs.origin_installation_id AND im.origin_id=rs.origin_id
          AND im.origin_tenant_id=fi.origin_tenant_id AND im.kind='signal'
        WHERE rs.tenant_id = :tid AND rs.center_id = ANY(:ids)
        """,
        {"tid": tenant_id, "ids": signal_ids},
    ) if signal_ids else []
    grants = await replica_grants(session, tenant_id, signal_ids)
    by_id = {str(row["signal_id"]).lower(): row for row in rows}
    for index, factory in enumerate(factories):
        if not isinstance(factory, Mapping):
            continue
        origin = str(factory.get("origin_installation_id") or "").lower()
        for role in ("production_rate_signal_id", "power_signal_id"):
            raw_sid = factory.get(role)
            path = f"/strict/factories/{index}/{role}"
            if not raw_sid:
                continue
            row = by_id.get(str(raw_sid).lower())
            if row is None:
                issues.append({"path": path, "severity": "error", "code": "STRICT_LOCAL_ORIGIN_SOURCE", "message": "Select a mirrored signal from a confirmed Edge origin."})
                continue
            actual_origin = str(row.get("origin_installation_id") or "").lower()
            if origin and actual_origin != origin:
                issues.append({"path": path, "severity": "error", "code": "STRICT_ORIGIN_MISMATCH", "message": "Signal does not belong to the configured Edge origin."})
                continue
            if str(row.get("enrollment_state") or "").upper() != "CONFIRMED":
                issues.append({"path": path, "severity": "error", "code": "STRICT_ORIGIN_UNCONFIRMED", "message": "Edge origin must be CONFIRMED."})
                continue
            if not bool(row.get("accessible")) or str(row.get("signal_status") or "").upper() != "ACTIVE" or not grants.get(as_uuid(row["signal_id"])):
                issues.append({"path": path, "severity": "error", "code": "STRICT_SOURCE_UNAVAILABLE", "message": "Strict source must be active and accessible."})
    return issues


# ---------------------------------------------------------------------------
# Historian Replicated Series & Gap Coverage Adapter
# ---------------------------------------------------------------------------


async def enrich_replica_historian_sources(
    session: AsyncSession,
    tenant_id: UUID,
    sources: list[Any],
) -> dict[str, dict[str, Any]]:
    """Enrich unresolved Historian `SeriesSource` items from `replica_signals` and `replica_models`."""
    replica_meta: dict[str, dict[str, Any]] = {}
    unresolved_sigs = [s for s in sources if s.kind == "signal" and s.signal_id and s.value_type is None]
    if unresolved_sigs:
        sig_map = await resolve_replica_signals_by_id(session, tenant_id, [s.signal_id for s in unresolved_sigs])
        res_index = await load_replica_resource_index(session, tenant_id)
        for src in unresolved_sigs:
            m = sig_map.get(str(src.signal_id).lower())
            if m is None:
                continue
            src.notes = [n for n in src.notes if "not found" not in n.lower()]
            src.value_type = str(m.get("data_type") or "float64")
            src.unit = m.get("unit")
            src.resource_id = str(m["resource_id"]) if m.get("resource_id") else None
            res_info = res_index.get(src.resource_id or "")
            src.resource_name = res_info["name"] if res_info else None
            origin_label = str(m.get("origin_label") or "")
            src.label = f"{origin_label} \u00b7 {src.resource_name} \u00b7 {m['key']}" if src.resource_name else f"{origin_label} \u00b7 {m['key']}"
            replica_meta[src.key] = {
                "kind": "signal",
                "mapped_source_id": as_uuid(m["id"]),
                "origin_installation_id": as_uuid(m["origin_installation_id"]),
                "provenance": m["provenance"],
                "capabilities": m["replica_capabilities"],
                "field_path": None,
            }

    unresolved_mods = [s for s in sources if s.kind == "model_field" and s.model_id and s.value_type is None]
    if unresolved_mods:
        mod_map = await resolve_replica_models(session, tenant_id, [s.model_id for s in unresolved_mods])
        res_index = await load_replica_resource_index(session, tenant_id)
        for src in unresolved_mods:
            m = mod_map.get(str(src.model_id).lower())
            if m is None:
                continue
            src.notes = [n for n in src.notes if "not found" not in n.lower()]
            leaves = {leaf["path"]: leaf for leaf in _extract_model_leaves(m)}
            leaf = leaves.get(src.field_path or "")
            if leaf is None:
                src.notes.append("Model field is outside the current shared catalog.")
                continue
            src.value_type = leaf.get("data_type")
            src.unit = leaf.get("unit")
            src.resource_id = str(m["resource_id"]) if m.get("resource_id") else None
            res_info = res_index.get(src.resource_id or "")
            src.resource_name = res_info["name"] if res_info else None
            origin_label = str(m.get("origin_label") or "")
            src.label = f"{origin_label} \u00b7 {m['display_name']} \u00b7 {src.field_path}"
            replica_meta[src.key] = {
                "kind": "model_field",
                "mapped_source_id": as_uuid(m["id"]),
                "origin_installation_id": as_uuid(m["origin_installation_id"]),
                "provenance": m["provenance"],
                "capabilities": m["replica_capabilities"],
                "field_path": src.field_path or "",
            }

    return replica_meta


def _unavailable_history(reason: str = "Source is not currently shared.") -> dict[str, Any]:
    return {
        "status": "NO_DATA", "points": [], "times": [], "total": 0, "truncated": False,
        "coverage": "UNAVAILABLE", "gap_ranges": [], "notes": [reason],
    }


async def _window_gaps(
    session: AsyncSession, gaps: list[dict[str, Any]], *, tenant: UUID, origin: UUID,
    mapped: UUID, identity: dict[str, Any], field: str | None, modes: tuple[str, ...],
    start: datetime, end: datetime,
) -> tuple[list[dict[str, Any]], str | None]:
    """Check the whole requested window, never just the current page or latest checkpoint."""
    candidates = [
        g for g in gaps if g.get("mapped_source_id") == mapped and g.get("stream_generation")
        and g.get("from_ts") is not None and g.get("to_ts") is not None and g["from_ts"] <= g["to_ts"]
    ]
    if not candidates and not field:
        return [], None
    if not identity.get("source_id") or not identity.get("origin_tenant_id"):
        return [], None
    allowed = {
        "mapped": str(mapped), "origin": str(origin), "otid": str(identity["origin_tenant_id"]),
        "source": str(identity["source_id"]), "fields": [field] if field else [],
    }
    witnesses = await _optional_rows(session, HISTORY_WITNESSES, window_params(tenant, [allowed], modes, start, end))
    if not witnesses or any(w["epoch"] != identity["current_epoch"] for w in witnesses):
        return [], "Coverage UNKNOWN. Applied receipts could not be verified for the selected epoch."
    if witnesses[0]["exceeded"]:
        return [], "Coverage UNKNOWN. Choose a shorter window to verify all applied receipts."
    verified = {(w["stream"], w["stream_generation"]) for w in witnesses if w["stream_generation"]}
    matching = [g for g in candidates if (g["stream_kind"], g["stream_generation"]) in verified]
    if not field:
        return matching, None
    # A model-level incident has no field identity. Positive evidence for a
    # field in one generation does not assign a missing event to that field.
    observed = sum(w["observed"] for w in witnesses)
    note = (f"Applied receipts for this field in the requested window: {observed} "
            f"across {len(verified)} stream generation(s), regardless of quality. "
            "Receipts do not prove continuous coverage.")
    if matching:
        note += " A model incident matches a generation but does not identify the affected field."
    return [], note


async def query_replica_history(
    session: AsyncSession,
    tenant_id: UUID,
    src: Any,
    meta: dict[str, Any],
    start_dt: datetime,
    end_dt: datetime,
    max_points: int,
    mode: str | None = None,
    *,
    resolution: str = "raw",
    bucket_ms: int | None = None,
    after: datetime | None = None,
    at_offset: int = 0,
    _request_grants: dict[UUID, ReadGrant | None] | None = None,
) -> dict[str, Any]:
    """Query Central TDengine replicated history (EDGE-004) with accurate coverage semantics (EDGE-010).

    ``mode`` keeps the Historian contract (EDGE-028): an operational query reads only live streams,
    a recorded query reads only recorded streams, so a point is never mislabelled by omission.
    """
    from factorix.modules.history_repository import get_history_provider
    from factorix.modules.historian_sources import choose_bucket_ms, sample_timestamp

    mapped_id: UUID = meta["mapped_source_id"]
    oiid: UUID = meta["origin_installation_id"]
    prov: dict[str, Any] = dict(meta["provenance"] or {})
    src_kind = str(meta.get("kind") or "signal")
    value_type = getattr(src, "value_type", None) or meta.get("value_type")

    if _request_grants is None:
        _request_grants = await replica_grants(session, tenant_id, [mapped_id])
    grant = _request_grants.get(mapped_id)
    if (not grant or grant.origin != oiid or not grant.allows(meta.get("field_path"))
            or grant.kind != ("model" if src_kind == "model_field" else "signal")):
        return _unavailable_history()

    epoch_row = await _safe_one(
        session,
        """
        SELECT COALESCE(ep.current_epoch, 1) AS current_epoch,
               m.origin_id AS source_id, m.origin_tenant_id, resource.origin_id AS resource_id
        FROM replica_identity_map m
        LEFT JOIN replica_origin_epochs ep ON ep.tenant_id=m.tenant_id
          AND ep.origin_installation_id=m.origin_installation_id AND ep.origin_tenant_id=m.origin_tenant_id
        LEFT JOIN replica_signals s ON m.kind='signal' AND s.tenant_id=m.tenant_id
          AND s.center_id=m.center_id AND s.origin_installation_id=m.origin_installation_id
          AND s.origin_id=m.origin_id
        LEFT JOIN replica_identity_map resource ON resource.tenant_id=m.tenant_id
          AND resource.origin_installation_id=m.origin_installation_id AND resource.origin_tenant_id=m.origin_tenant_id
          AND resource.kind='resource' AND resource.center_id=s.mapped_resource_id
        WHERE m.tenant_id=:tid AND m.origin_installation_id=:oiid AND m.center_id=:msid AND m.kind=:kind
        """,
        {"tid": tenant_id, "oiid": oiid, "msid": mapped_id, "kind": grant.kind},
    )
    if not epoch_row:
        return _unavailable_history("The current origin and epoch could not be verified.")
    active_epoch = int(epoch_row["current_epoch"])

    cap_row = await _safe_one(
        session,
        """
        SELECT effective_mode, policy_excluded
        FROM replica_source_capabilities
        WHERE tenant_id = :tid AND mapped_source_id = :msid
        """,
        {"tid": tenant_id, "msid": mapped_id},
    )

    eff_mode = str((cap_row or {}).get("effective_mode") or prov.get("effective_mode") or "LATEST").upper()
    if (cap_row or {}).get("policy_excluded") or eff_mode == "LOCAL_ONLY":
        return _unavailable_history()

    requested = str(mode or "").lower()
    recorded_only = requested in {"recorded", "reconstructed"}
    if src_kind == "model_field":
        stream_kinds = ("model_recorded",) if recorded_only else ("model_snapshot",)
        td_value_type = "json"
    else:
        stream_kinds = ("signal_recorded",) if recorded_only else ("signal_operational",)
        td_value_type = str(value_type).lower() if value_type else None
    if mode is None:  # callers that do not state a mode keep the previous (both-stream) behaviour
        if src_kind == "model_field":
            stream_kinds = ("model_snapshot", "model_recorded")
        else:
            stream_kinds = ("signal_operational", "signal_recorded")

    truncated = False
    rows: list[dict[str, Any]] = []
    interval = None
    scalar_recorded = stream_kinds == ("signal_recorded",) and td_value_type in {
        "float64", "int64", "bool", "string", "enum",
    }
    mixed_page = None
    can_bucket = False
    hp = get_history_provider()
    if hp is not None and hasattr(hp, "query_replica_history"):
        if scalar_recorded:
            mixed_page = await read_wrapped_recordings(
                hp, tenant_id, mapped_source_id=mapped_id, value_type=td_value_type,
                active_epoch=active_epoch, strict_epoch=True, start_dt=after or start_dt,
                end_dt=end_dt, max_points=max_points, at_offset=at_offset,
            )
        can_bucket = (
            len(stream_kinds) == 1 and src_kind == "signal" and td_value_type in {"float64", "int64"}
            and hasattr(hp, "query_replica_buckets")
        )
        if mixed_page is not None:
            rows, truncated = mixed_page
            can_bucket = False
        elif not (can_bucket and resolution == "bucket"):
            rows, truncated = await hp.query_replica_history(
                tenant_id, mapped_source_id=mapped_id, stream_kinds=stream_kinds, value_type=td_value_type,
                active_epoch=active_epoch, strict_epoch=True, start_dt=after or start_dt, end_dt=end_dt,
                max_points=max_points, at_offset=at_offset,
            )
        if can_bucket and (resolution == "bucket" or (resolution == "auto" and truncated)):
            # Allow for a partial bucket at each window boundary. Raw exports keep event-level fidelity.
            interval = bucket_ms or choose_bucket_ms(start_dt, end_dt, max(1, max_points - 1))
            rows, truncated = await hp.query_replica_buckets(
                tenant_id, mapped_source_id=mapped_id, stream_kind=stream_kinds[0], value_type=td_value_type,
                active_epoch=active_epoch, strict_epoch=True, start_dt=start_dt, end_dt=end_dt,
                max_points=max_points, bucket_ms=interval,
            )
    else:
        raw_pg = await _optional_rows(
            session,
            """
            SELECT event_key, event_time, source_time, value_json, source_quality, quality_reason, is_null, stream_kind
            FROM replica_history_records
            WHERE tenant_id = :tid
              AND mapped_source_id = :msid
              AND stream_kind = ANY(CAST(:kinds AS text[]))
              AND origin_installation_id = :oiid
              AND origin_epoch = :epoch
              AND event_time >= :start_dt
              AND event_time < :end_dt
            ORDER BY event_time ASC, event_key ASC
            LIMIT :lim OFFSET :at_offset
            """,
            {
                "tid": tenant_id,
                "msid": mapped_id,
                "oiid": oiid,
                "epoch": active_epoch,
                "start_dt": after or start_dt,
                "end_dt": end_dt,
                "at_offset": at_offset,
                "lim": max_points + 1,
                "kinds": list(stream_kinds),
            },
        )
        if raw_pg is None:
            raise AppError(503, "REPLICA_HISTORY_UNAVAILABLE", "Replicated history could not be read.")
        truncated = len(raw_pg) > max_points
        for r in raw_pg[:max_points]:
            rows.append(
                {
                    "event_key": r.get("event_key"),
                    "event_time": r.get("event_time"),
                    "source_time": r.get("source_time"),
                    "value": _unwrap_v(r.get("value_json")),
                    "source_quality": r.get("source_quality"),
                    "quality_reason": r.get("quality_reason"),
                    "is_null": r.get("is_null"),
                    "stream_kind": r.get("stream_kind"),
                }
            )

    # The source table sorts equal times by event_key. Consume the
    # prefix of this timestamp before extracting fields or filtering quality.
    next_cursor = None
    if truncated and rows and resolution == "raw" and len(stream_kinds) == 1:
        last = rows[-1]["event_time"]
        consumed = sum(row["event_time"] == last for row in rows) + (at_offset if after == last else 0)
        next_cursor = f"{sample_timestamp(last)}#{consumed}"

    field_path = meta.get("field_path")
    window = {
        "tid": tenant_id, "oiid": oiid, "start_dt": start_dt, "end_dt": end_dt, "kinds": list(stream_kinds),
    }
    gaps = await _optional_rows(
        session,
        """
        SELECT id, stream_kind, mapped_source_id, stream_generation, from_ts, to_ts, reason, estimated_count, resolution
        FROM replication_gap_ranges
        WHERE tenant_id = :tid
          AND origin_installation_id = :oiid
          AND source_epoch = :epoch
          AND stream_kind = ANY(CAST(:kinds AS text[]))
          AND (mapped_source_id IS NULL OR mapped_source_id = :msid)
          AND resolution IN ('UNRESOLVED', 'PERMANENTLY_UNAVAILABLE')
          AND (from_ts IS NULL OR from_ts < :end_dt)
          AND (to_ts IS NULL OR to_ts >= :start_dt)
        ORDER BY from_ts ASC NULLS LAST, id
        """,
        {**window, "msid": mapped_id, "epoch": active_epoch},
    )

    # Jobs address original Edge IDs and half-open windows. An unrestricted
    # selector applies to the entire representation, a restricted one must
    # match every dimension including the exact (model, field) pair.
    source_id = str(epoch_row.get("source_id"))
    active_backfills = await _optional_rows(
        session,
        """
        SELECT id
        FROM replication_backfill_jobs
        WHERE tenant_id = :tid
          AND origin_installation_id = :oiid
          AND history_mode = ANY(CAST(:kinds AS text[]))
          AND status IN ('QUEUED', 'RUNNING', 'PAUSED')
          AND from_ts < :end_dt
          AND to_ts > :start_dt
          AND (NOT jsonb_exists(selector_json, 'signal_ids') OR jsonb_exists(selector_json->'signal_ids', :source))
          AND (NOT jsonb_exists(selector_json, 'model_ids') OR jsonb_exists(selector_json->'model_ids', :source))
          AND (NOT jsonb_exists(selector_json, 'resource_ids') OR jsonb_exists(selector_json->'resource_ids', :resource))
          AND (NOT jsonb_exists(selector_json, 'model_fields') OR selector_json->'model_fields' @> CAST(:fields AS jsonb))
        LIMIT 1
        """,
        {**window, "source": source_id, "resource": str(epoch_row.get("resource_id")),
         "fields": json.dumps([{"model_id": source_id, "field_path": field_path}])},
    )

    recordings = [r for r in rows if r.get("stream_kind") == "model_recorded" and r.get("event_key")]
    confirmed_fields = set()
    if recordings and field_path:
        scoped = await _optional_rows(session, RECORDED_SCOPE, {
            "keys": [r["event_key"] for r in recordings], "times": [r["event_time"] for r in recordings],
            "mapped": mapped_id, "tid": tenant_id, "origin": oiid, "otid": epoch_row["origin_tenant_id"],
            "source": epoch_row["source_id"], "epoch": active_epoch, "path": field_path,
        })
        confirmed_fields = {(item["event_key"], item["stamp"]) for item in scoped or [] if item["exact"] is True}

    points: list[dict[str, Any]] = []
    times: list[datetime] = []
    for r in rows:
        et = r.get("event_time")
        if not isinstance(et, datetime):
            continue
        raw_val = r.get("value")
        if field_path and isinstance(raw_val, str):
            try:
                import json as _json
                parsed_body = _json.loads(raw_val)
                if isinstance(parsed_body, dict):
                    raw_val = parsed_body
            except Exception:
                pass
        if field_path:
            if r.get("stream_kind") not in stream_kinds:
                continue
            recorded = r["stream_kind"] == "model_recorded"
            # A logical path and a physical column can have the same name on
            # different bindings. Neither direct reads nor aliases are safe
            # without a positive field match for this exact event and time.
            if recorded and (r.get("event_key"), et) not in confirmed_fields:
                continue
            found, val = SB.extract_field(raw_val, field_path)
            if not found and recorded and isinstance(raw_val, dict) and len(raw_val) == 1:
                # Backfill wraps a single physical column. A verified field
                # receipt is required before reading an alias, including null.
                val = next(iter(raw_val.values()))
                found = not isinstance(val, (dict, list))
            if not found:
                # An unrelated field's sample cannot establish even a null
                # observation for the requested path. Explicit null is kept.
                continue
        else:
            val = raw_val
        skind = str(r.get("stream_kind") or "signal_operational")
        if scalar_recorded:
            val = unpack_signal_value(val, td_value_type)
        pt: dict[str, Any] = {
            "ts": sample_timestamp(et),
            "data_epoch": active_epoch,
            "value": val,
            "quality": str(r.get("source_quality") or "UNKNOWN").upper(),
            "record_kind": "REPLICATED_RECORDED" if skind.endswith("_recorded") else "REPLICATED_OPERATIONAL",
            "stream_kind": skind,
        }
        if interval is not None:
            pt.update(record_kind="AGGREGATE", quality=None, min=r["min"], max=r["max"],
                      count=r["count"], first=r.get("first"), last=r["last"],
                      first_quality=r.get("first_quality"), last_quality=r.get("last_quality"))
            for key in ("first_ts", "last_ts"):
                if r.get(key) is not None:
                    pt[key] = sample_timestamp(r[key])
        if r.get("source_time") is not None:
            pt["source_time"] = sample_timestamp(r["source_time"])
        if r.get("quality_reason"):
            pt["quality_reason"] = str(r["quality_reason"])
        if r.get("is_null") is not None:
            pt["is_null"] = bool(r["is_null"])
        points.append(pt)
        times.append(et)

    verified_gaps, evidence_note = await _window_gaps(
        session, gaps or [], tenant=tenant_id, origin=oiid, mapped=mapped_id, identity=epoch_row,
        field=field_path, modes=stream_kinds, start=start_dt, end=end_dt,
    )
    gap_items = [
        {
            "id": str(g["id"]),
            "stream_kind": str(g["stream_kind"]),
            "from_ts": iso_ms(g.get("from_ts")),
            "to_ts": iso_ms(g.get("to_ts")),
            "reason": str(g["reason"]),
            "estimated_count": g.get("estimated_count"),
            "resolution": str(g["resolution"]),
        }
        for g in verified_gaps
    ]

    # Capabilities combine modes and epochs. Even the extrema of the right
    # stream do not prove every required event between them arrived. Keep
    # the wire enum stable and distinguish uncertainty from observed gaps.
    notes: list[str] = []
    coverage = "PARTIAL" if points or gap_items or active_backfills or truncated else "UNAVAILABLE"
    if mixed_page is not None and (resolution == "bucket" or (resolution == "auto" and truncated)):
        notes.append("Recorded backfill includes column values. Showing raw events because a numeric "
                     "bucket would omit those values. Use a shorter window or page through Raw.")
    if eff_mode != "FULL_HISTORY" and not points:
        notes.append("Edge replication mode is LATEST. Historical series are not currently replicated to Center.")
    if gaps is None or active_backfills is None:
        notes.append("Replication gap or backfill evidence could not be read. Coverage is unverified.")
    if gap_items:
        notes.append(f"{len(gap_items)} replication gap range(s) overlap this window. Values are not interpolated.")
    if active_backfills:
        notes.append("Historical backfill is still in progress for this source and time window.")
    if truncated:
        notes.append(f"Result truncated at max_points={max_points}. Query a narrower window.")
    if len(gaps or []) > len(gap_items):
        notes.append("Coverage UNKNOWN. Some Sync Health entries could not be matched to this source, "
                     "field, time window and stream generation. This does not establish data loss.")
    elif not gap_items and (field_path or points or eff_mode == "FULL_HISTORY"):
        notes.append("Coverage UNKNOWN. Continuous coverage for this stream and epoch is unverified. "
                     "This does not establish data loss.")
    if evidence_note:
        notes.append(evidence_note)
    if field_path and any(
        r.get("stream_kind") == "model_recorded"
        and (r.get("event_key"), r.get("event_time")) not in confirmed_fields for r in rows
    ):
        notes.append("Recorded rows without a verified match to this field are omitted.")

    return {
        "status": "OK" if points else "NO_DATA",
        "points": points,
        "times": times,
        "total": sum(p["count"] for p in points) if interval is not None else len(points),
        "scanned": len(rows),
        # Use the same endpoint population for raw and grouped reads. Wrapped
        # recordings, PostgreSQL fallback and untyped streams remain raw-only.
        **({"endpoint_policy": "numeric_contributors"} if can_bucket else {}),
        "downsampled": interval is not None,
        "bucket_ms": interval,
        "truncated": truncated,
        "next_cursor": next_cursor,
        "data_epoch": active_epoch,
        "fidelity": prov.get("fidelity") or ("operational_full" if eff_mode == "FULL_HISTORY" else "latest_only"),
        "coverage": coverage,
        "gap_ranges": gap_items,
        "provenance": prov,
        "notes": notes,
    }


# ---------------------------------------------------------------------------
# Center Overview / Signals / Connections Mirrored Read Lists
# ---------------------------------------------------------------------------

def _parse_page_offset(cursor: str | None, offset: int | None) -> int:
    if cursor is not None and str(cursor).strip() != "":
        try:
            value = int(str(cursor).strip())
        except ValueError:
            raise AppError(422, "INVALID_CURSOR", "Invalid pagination cursor.") from None
        if value < 0:
            raise AppError(422, "INVALID_CURSOR", "Invalid pagination cursor.")
        return value
    if offset is not None:
        try:
            value = int(offset)
        except (TypeError, ValueError):
            raise AppError(422, "INVALID_CURSOR", "Invalid pagination offset.") from None
        if value < 0:
            raise AppError(422, "INVALID_CURSOR", "Invalid pagination offset.")
        return value
    return 0


def _try_uuid(value: str | None) -> tuple[bool, UUID | None]:
    if not value or not str(value).strip():
        return True, None
    try:
        return True, parse_uuid(str(value).strip())
    except Exception:
        return False, None


def _local_signal_filters(
    tenant_id: UUID,
    *,
    resource_id: str | None,
    query: str | None,
) -> tuple[str, dict[str, Any]]:
    where = ["s.tenant_id = :tenant_id", "s.status = 'ACTIVE'"]
    params: dict[str, Any] = {"tenant_id": tenant_id}
    if resource_id:
        where.append("s.resource_id = :resource_id")
        params["resource_id"] = parse_uuid(resource_id)
    needle = (query or "").strip()
    if needle:
        where.append("(s.display_name ILIKE :q OR s.key ILIKE :q OR r.name ILIKE :q OR r.code ILIKE :q)")
        params["q"] = f"%{needle}%"
    return " AND ".join(where), params


def _decorate_local_signal(row: dict[str, Any], freshness: Any) -> dict[str, Any]:
    if row.get("data_type") == "bool":
        row["data_type"] = "boolean"
    row["raw_inherit"] = True if row.get("raw_inherit") is None else bool(row.get("raw_inherit"))
    row["signal_id"] = str(row["id"])
    row["stale_after_ms"] = freshness.stale_after_ms(
        row["id"],
        expected_interval_ms=row.get("expected_interval_ms"),
        job_interval_ms=row.pop("job_interval_ms", None),
    )
    conn_id = str(row["connection_id"]) if row.get("connection_id") else None
    row["connection_id"] = conn_id
    row["binding_enabled"] = None if row.get("binding_enabled") is None else bool(row.get("binding_enabled"))
    row["enabled"] = bool(row["binding_enabled"])
    if conn_id:
        row["source"] = {
            "connection_id": conn_id,
            "connection_name": str(row.get("connection_name") or ""),
            "edge_id": str(row["edge_id"]) if row.get("edge_id") else None,
            "edge_name": str(row.get("edge_name") or "Local Acquisition"),
            "protocol": str(row.get("connection_protocol") or ""),
            "address_kind": str(row.get("address_kind") or ""),
            "job_id": str(row["job_id"]) if row.get("job_id") else None,
            "connection_status": str(row.get("connection_status") or ""),
            "binding_enabled": row["binding_enabled"],
        }
    else:
        row["source"] = None
    row["read_only"] = False
    row["mirrored"] = False
    row["owner_kind"] = "CENTER"
    row["origin_kind"] = "CENTER"
    row["origin_installation_id"] = None
    row["origin_label"] = None
    row["link_status"] = None
    row["fleet_installation_id"] = None
    row["provenance"] = {"owner_kind": "CENTER", "origin_kind": "CENTER"}
    return row


async def _list_local_signals_page(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    resource_id: str | None,
    query: str | None,
    limit: int,
    offset: int,
) -> tuple[list[dict[str, Any]], int]:
    where, params = _local_signal_filters(tenant_id, resource_id=resource_id, query=query)
    count_row = await fetch_one(
        session,
        f"""
        SELECT count(*) AS count
        FROM signal_definitions s
        JOIN resources r ON r.id = s.resource_id
        WHERE {where}
        """,
        params,
    )
    total = int((count_row or {}).get("count") or 0)
    if total == 0 or offset >= total or limit <= 0:
        return [], total
    rows = await fetch_all(
        session,
        f"""
        SELECT s.id, s.key, s.display_name, s.data_type, s.unit, s.category, s.resource_id, s.version, s.expected_interval_ms,
               s.raw_inherit, s.raw_policy_changed_at,
               r.code AS resource_code, r.name AS resource_name, r.path_code,
               c.id AS connection_id, c.name AS connection_name, c.protocol AS connection_protocol, c.status AS connection_status,
               c.edge_id AS edge_id, NULL::text AS edge_name,
               f.address_kind, f.address_json, COALESCE(f.ordinal, 0) AS source_ordinal, j.id AS job_id, b.enabled AS binding_enabled,
               j.interval_ms AS job_interval_ms
        FROM signal_definitions s
        JOIN resources r ON r.id = s.resource_id
        LEFT JOIN LATERAL (
            SELECT b.id, b.source_field_id, b.enabled
            FROM signal_bindings b
            WHERE b.signal_id = s.id AND b.valid_to IS NULL
            ORDER BY b.enabled DESC, b.valid_from DESC, b.revision DESC
            LIMIT 1
        ) b ON TRUE
        LEFT JOIN source_fields f ON f.id = b.source_field_id
        LEFT JOIN acquisition_jobs j ON j.id = f.acquisition_job_id
        LEFT JOIN connections c ON c.id = j.connection_id
        WHERE {where}
        ORDER BY r.code, s.created_at, COALESCE(f.ordinal, 0), s.key, s.id
        LIMIT :limit OFFSET :offset
        """,
        {**params, "limit": int(limit), "offset": int(offset)},
    )
    freshness = freshness_service()
    return [_decorate_local_signal(row, freshness) for row in rows], total


def _replica_signal_where(
    tenant_id: UUID,
    *,
    resource_id: str | None,
    query: str | None,
    origin_installation_id: str | None,
) -> tuple[str | None, dict[str, Any]]:
    where = [
        "rs.tenant_id = :tid",
        "rs.status = 'ACTIVE'",
        "rs.accessible = TRUE",
        "fi.enrollment_state = 'CONFIRMED' AND fi.revoked_at IS NULL",
        """EXISTS (SELECT 1 FROM replica_identity_map im WHERE im.tenant_id=rs.tenant_id
          AND im.center_id=rs.center_id AND im.origin_id=rs.origin_id AND im.kind='signal'
          AND im.origin_installation_id=rs.origin_installation_id AND im.origin_tenant_id=fi.origin_tenant_id)""",
        """(rs.mapped_resource_id IS NULL OR (rr.center_id IS NOT NULL AND rr.accessible AND rr.status='ACTIVE'
          AND EXISTS (SELECT 1 FROM replica_identity_map rm WHERE rm.tenant_id=rr.tenant_id
            AND rm.center_id=rr.center_id AND rm.origin_id=rr.origin_id AND rm.kind='resource'
            AND rm.origin_installation_id=rs.origin_installation_id AND rm.origin_tenant_id=fi.origin_tenant_id)))""",
    ]
    params: dict[str, Any] = {"tid": tenant_id}
    if resource_id:
        valid, rid = _try_uuid(resource_id)
        if not valid:
            return None, params
        where.append("rs.mapped_resource_id = :rid")
        params["rid"] = rid
    if origin_installation_id:
        valid, oiid = _try_uuid(origin_installation_id)
        if not valid:
            return None, params
        where.append("rs.origin_installation_id = :oiid")
        params["oiid"] = oiid
    needle = (query or "").strip()
    if needle:
        where.append(
            "(rs.key ILIKE :q OR rs.display_name ILIKE :q OR COALESCE(rr.name, '') ILIKE :q "
            "OR COALESCE(rr.code, '') ILIKE :q OR COALESCE(fi.label, '') ILIKE :q)"
        )
        params["q"] = f"%{needle}%"
    return " AND ".join(where), params


def _map_replica_signal_row(r: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    now_dt = now or utcnow()
    link = _effective_link(r, now=now_dt)
    has_obs = r.get("event_time") is not None
    connection_id = str(r["connection_id"]) if r.get("connection_id") else None
    source: dict[str, Any] | None = None
    if connection_id:
        source = {
            "connection_id": connection_id,
            "connection_name": str(r.get("connection_name") or ""),
            "edge_id": str(r.get("fleet_installation_id") or ""),
            "edge_name": str(r.get("origin_label") or ""),
            "origin_installation_id": str(r.get("origin_installation_id") or ""),
            "protocol": str(r.get("connection_protocol") or ""),
            "address_kind": "",
            "job_id": None,
            "connection_status": str(r.get("connection_status") or ""),
            "binding_enabled": str(r.get("status") or "").upper() == "ACTIVE",
        }
    data_type = r.get("data_type")
    if data_type == "bool":
        data_type = "boolean"
    origin_installation_id = str(r["origin_installation_id"])
    origin_label = str(r.get("origin_label") or "")
    provenance = {
        **_provenance(r, effective_mode=r.get("effective_mode") or "LATEST"),
        "owner_kind": "EDGE_MIRROR",
        "origin_kind": "EDGE",
    }
    return {
        "id": str(r["id"]),
        "signal_id": str(r["id"]),
        "origin_id": str(r["origin_id"]),
        "resource_id": str(r["resource_id"]) if r.get("resource_id") else None,
        "resource_name": r.get("resource_name"),
        "resource_code": r.get("resource_code"),
        "key": r["key"],
        "display_name": r["display_name"],
        "data_type": data_type,
        "unit": r.get("unit"),
        "category": "COLLECTED",
        "expected_interval_ms": r.get("expected_interval_ms") or 1000,
        "status": r["status"],
        "enabled": r["status"] == "ACTIVE",
        "binding_enabled": r["status"] == "ACTIVE",
        "version": int(r.get("version") or 1),
        "updated_at": iso_ms(r.get("updated_at")),
        "connection_id": connection_id,
        "connection_name": r.get("connection_name"),
        "connection_protocol": r.get("connection_protocol"),
        "connection_status": r.get("connection_status"),
        "source": source,
        "value": _unwrap_v(r.get("value_json")) if has_obs else None,
        "quality": str(r.get("source_quality") or "UNKNOWN").upper() if has_obs else "UNKNOWN",
        "last_acquired_at": iso_ms(r.get("event_time")),
        "read_only": True,
        "mirrored": True,
        "owner_kind": "EDGE_MIRROR",
        "origin_kind": "EDGE",
        "origin_installation_id": origin_installation_id,
        "origin_label": origin_label,
        "link_status": link,
        "fleet_installation_id": str(r["fleet_installation_id"]) if r.get("fleet_installation_id") else None,
        "provenance": provenance,
    }


async def _query_replica_signals_page(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    resource_id: str | None,
    query: str | None,
    origin_installation_id: str | None,
    limit: int,
    offset: int,
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], int]:
    where, params = _replica_signal_where(
        tenant_id,
        resource_id=resource_id,
        query=query,
        origin_installation_id=origin_installation_id,
    )
    if where is None:
        return [], 0
    grants = await replica_grants(session, tenant_id, None)
    params["shared"] = [sid for sid, grant in grants.items() if grant]
    where += " AND rs.center_id=ANY(CAST(:shared AS uuid[]))"
    count_row = await _safe_one(
        session,
        f"""
        SELECT count(*) AS count
        FROM replica_signals rs
        JOIN fleet_installations fi
          ON fi.tenant_id = rs.tenant_id AND fi.origin_installation_id = rs.origin_installation_id
        LEFT JOIN replica_resources rr
          ON rr.tenant_id = rs.tenant_id AND rr.center_id = rs.mapped_resource_id
          AND rr.origin_installation_id=rs.origin_installation_id
        WHERE {where}
        """,
        params,
    )
    total = int((count_row or {}).get("count") or 0)
    if total == 0 or offset >= total or limit <= 0:
        return [], total
    rows = await _safe_all(
        session,
        f"""
        SELECT rs.center_id AS id, rs.origin_id, rs.mapped_resource_id AS resource_id, rs.key, rs.display_name,
               rs.data_type, rs.unit, rs.expected_interval_ms, rs.status, rs.version, rs.updated_at,
               rs.origin_installation_id, rr.name AS resource_name, rr.code AS resource_code,
               fi.id AS fleet_installation_id, fi.label AS origin_label, fi.link_status, fi.last_seen_at,
               rl.value_json, rl.source_quality, rl.event_time,
               c_center.center_id AS connection_id, c_center.name AS connection_name,
               c_center.protocol AS connection_protocol, c_center.status AS connection_status
        FROM replica_signals rs
        JOIN fleet_installations fi
          ON fi.tenant_id = rs.tenant_id AND fi.origin_installation_id = rs.origin_installation_id
        LEFT JOIN replica_resources rr
          ON rr.tenant_id = rs.tenant_id AND rr.center_id = rs.mapped_resource_id
          AND rr.origin_installation_id=rs.origin_installation_id
        LEFT JOIN replica_latest rl
          ON rl.tenant_id = rs.tenant_id AND rl.mapped_source_id = rs.center_id
         AND rl.representation = 'signal' AND rl.origin_installation_id = rs.origin_installation_id
         AND rl.origin_tenant_id=fi.origin_tenant_id
        LEFT JOIN (
            SELECT DISTINCT ON (rel.tenant_id, rel.origin_installation_id, rel.mapped_from_id)
                   rel.tenant_id, rel.origin_installation_id, rel.mapped_from_id, rel.mapped_to_id AS connection_id
            FROM replica_relations rel
            WHERE rel.tenant_id = :tid
              AND rel.relation_code = 'COLLECTED_VIA'
              AND (rel.valid_to IS NULL OR rel.valid_to > now())
            ORDER BY rel.tenant_id, rel.origin_installation_id, rel.mapped_from_id,
                     rel.valid_from DESC NULLS LAST, rel.origin_id ASC
        ) bind ON bind.tenant_id = rs.tenant_id
              AND bind.origin_installation_id = rs.origin_installation_id
              AND bind.mapped_from_id = rs.center_id
        LEFT JOIN replica_connections c_center
          ON c_center.tenant_id = rs.tenant_id
         AND c_center.center_id = bind.connection_id
         AND c_center.accessible = TRUE
         AND c_center.origin_installation_id=rs.origin_installation_id AND c_center.status='ACTIVE'
        WHERE {where}
        ORDER BY LOWER(COALESCE(fi.label, '')), COALESCE(rr.code, ''), rs.key ASC, rs.center_id ASC
        LIMIT :lim OFFSET :off
        """,
        {**params, "lim": int(limit), "off": int(offset)},
    )
    now_dt = now or utcnow()
    return [_map_replica_signal_row(row, now=now_dt) for row in rows], total


async def list_replica_signals(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    resource_id: str | None = None,
    query: str | None = None,
    origin_installation_id: str | None = None,
    limit: int = 200,
    offset: int = 0,
    cursor: str | None = None,
) -> list[dict[str, Any]]:
    """List active mirrored Edge signals with origin + connection attribution (SQL filters/pagination)."""
    off = _parse_page_offset(cursor, offset)
    lim = max(1, min(int(limit), 5000))
    items, _total = await _query_replica_signals_page(
        session,
        tenant_id,
        resource_id=resource_id,
        query=query,
        origin_installation_id=origin_installation_id,
        limit=lim,
        offset=off,
    )
    return items


async def list_unified_signals(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    resource_id: str | None = None,
    query: str | None = None,
    origin_installation_id: str | None = None,
    limit: int = 200,
    offset: int | None = None,
    cursor: str | None = None,
) -> dict[str, Any]:
    """Unified local + mirrored signal page. Local Center signals sort first, then Edge mirrors."""
    page_limit = max(1, min(int(limit), 1000))
    off = _parse_page_offset(cursor, offset)
    # Each reader returns its own filtered total, even for an empty slice.
    # Resolve the mirror grants only once, including at a local/mirror boundary.
    local_items: list[dict[str, Any]] = []
    local_total = 0
    if not origin_installation_id:
        local_items, local_total = await _list_local_signals_page(
            session, tenant_id, resource_id=resource_id, query=query, limit=page_limit, offset=off,
        )
    replica_items, replica_total = await _query_replica_signals_page(
        session,
        tenant_id,
        resource_id=resource_id,
        query=query,
        origin_installation_id=origin_installation_id,
        limit=page_limit - len(local_items),
        offset=max(0, off - local_total),
    )
    page = local_items + replica_items
    total = local_total + replica_total
    end = off + len(page)
    return {"items": page, "next_cursor": str(end) if page and end < total else None, "total": total}


def _map_replica_connection_row(r: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    now_dt = now or utcnow()
    link = _effective_link(r, now=now_dt)
    health = str(r.get("health") or "UNKNOWN").upper()
    origin_label = str(r.get("origin_label") or "")
    origin_id = str(r["origin_installation_id"])
    fleet_id = str(r["fleet_installation_id"]) if r.get("fleet_installation_id") else None
    endpoint = f"edge://{origin_label or origin_id}"
    signal_count = int(r.get("signal_count") or r.get("signals_count") or 0)
    return {
        "id": str(r["id"]),
        "name": r["name"],
        "protocol": r["protocol"],
        "endpoint": endpoint,
        "endpoint_redacted": endpoint,
        "config_json": {},
        "config": {},
        "secret_configured": False,
        "status": r["status"],
        "health": health,
        "effective_health": health,
        "last_success_at": iso_ms(r.get("last_success_at")),
        "version": int(r.get("version") or 1),
        "signal_count": signal_count,
        "signals_count": signal_count,
        "messages_per_min": 0,
        "interval_ms": None,
        "site_id": None,
        "edge_id": fleet_id,
        "edge_name": origin_label,
        "fleet_installation_id": fleet_id,
        "read_only": True,
        "mirrored": True,
        "owner_kind": "EDGE_MIRROR",
        "origin_kind": "EDGE",
        "origin_installation_id": origin_id,
        "origin_label": origin_label,
        "link_status": link,
        "jobs": [],
    }


def _replica_connection_where(
    tenant_id: UUID,
    *,
    protocol: str | None,
    status: str | None,
    origin_installation_id: str | None,
    query: str | None,
) -> tuple[str | None, dict[str, Any]]:
    where = ["rc.tenant_id = :tid", "rc.accessible = TRUE", "fi.enrollment_state <> 'REVOKED'"]
    params: dict[str, Any] = {"tid": tenant_id}
    proto_f = protocol.strip().lower() if protocol else None
    if proto_f:
        alts = [proto_f]
        if proto_f == "modbus":
            alts.append("modbus_tcp")
        elif proto_f == "modbus_tcp":
            alts.append("modbus")
        where.append("LOWER(rc.protocol) = ANY(:protos)")
        params["protos"] = alts
    status_f = status.strip().upper() if status else None
    if status_f:
        where.append("UPPER(rc.status) = :status_f")
        params["status_f"] = status_f
    if origin_installation_id:
        valid, oiid = _try_uuid(origin_installation_id)
        if not valid:
            return None, params
        where.append("rc.origin_installation_id = :oiid")
        params["oiid"] = oiid
    needle = (query or "").strip()
    if needle:
        where.append("(rc.name ILIKE :q OR rc.protocol ILIKE :q OR COALESCE(fi.label, '') ILIKE :q)")
        params["q"] = f"%{needle}%"
    return " AND ".join(where), params


async def _count_replica_connections(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    protocol: str | None,
    status: str | None,
    origin_installation_id: str | None,
    query: str | None,
) -> int:
    where_sql, params = _replica_connection_where(
        tenant_id,
        protocol=protocol,
        status=status,
        origin_installation_id=origin_installation_id,
        query=query,
    )
    if where_sql is None:
        return 0
    row = await _safe_one(
        session,
        f"""
        SELECT count(*) AS count
        FROM replica_connections rc
        JOIN fleet_installations fi
          ON fi.tenant_id = rc.tenant_id AND fi.origin_installation_id = rc.origin_installation_id
        WHERE {where_sql}
        """,
        params,
    )
    return int((row or {}).get("count") or 0)


async def _query_replica_connections_page(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    protocol: str | None,
    status: str | None,
    origin_installation_id: str | None,
    query: str | None,
    limit: int | None,
    offset: int,
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], int]:
    where_sql, params = _replica_connection_where(
        tenant_id,
        protocol=protocol,
        status=status,
        origin_installation_id=origin_installation_id,
        query=query,
    )
    if where_sql is None:
        return [], 0
    count_row = await _safe_one(
        session,
        f"""
        SELECT count(*) AS count
        FROM replica_connections rc
        JOIN fleet_installations fi
          ON fi.tenant_id = rc.tenant_id AND fi.origin_installation_id = rc.origin_installation_id
        WHERE {where_sql}
        """,
        params,
    )
    total = int((count_row or {}).get("count") or 0)
    if total == 0:
        return [], 0
    if limit is not None:
        if offset >= total:
            return [], total
        limit_sql = "LIMIT :lim OFFSET :off"
        params = {**params, "lim": max(1, min(int(limit), 5000)), "off": max(0, int(offset))}
    else:
        limit_sql = ""
    rows = await _safe_all(
        session,
        f"""
        SELECT rc.center_id AS id, rc.origin_installation_id, rc.origin_id, rc.name, rc.protocol, rc.status, rc.health,
               rc.last_success_at, rc.version,
               fi.id AS fleet_installation_id, fi.label AS origin_label, fi.link_status, fi.last_seen_at,
               COALESCE(sc.signal_count, 0) AS signal_count
        FROM replica_connections rc
        JOIN fleet_installations fi
          ON fi.tenant_id = rc.tenant_id AND fi.origin_installation_id = rc.origin_installation_id
        LEFT JOIN LATERAL (
            SELECT count(DISTINCT rs.center_id) AS signal_count
            FROM replica_relations rel
            JOIN replica_signals rs
              ON rs.tenant_id = rel.tenant_id
             AND rs.center_id = rel.mapped_from_id
             AND rs.status = 'ACTIVE'
             AND rs.accessible = TRUE
            WHERE rel.tenant_id = rc.tenant_id
              AND rel.mapped_to_id = rc.center_id
              AND rel.relation_code = 'COLLECTED_VIA'
              AND (rel.valid_to IS NULL OR rel.valid_to > now())
        ) sc ON TRUE
        WHERE {where_sql}
        ORDER BY LOWER(COALESCE(fi.label, '')), LOWER(COALESCE(rc.name, '')), rc.center_id ASC
        {limit_sql}
        """,
        params,
    )
    now_dt = now or utcnow()
    return [_map_replica_connection_row(row, now=now_dt) for row in rows], total


def _decorate_local_connection(item: dict[str, Any]) -> dict[str, Any]:
    row = dict(item)
    row.setdefault("read_only", False)
    row.setdefault("mirrored", False)
    row.setdefault("owner_kind", "CENTER")
    row.setdefault("origin_kind", "CENTER")
    row.setdefault("origin_installation_id", None)
    row.setdefault("origin_label", None)
    row.setdefault("link_status", None)
    row.setdefault("fleet_installation_id", None)
    if "signal_count" not in row and "signals_count" in row:
        row["signal_count"] = row.get("signals_count") or 0
    if "signals_count" not in row and "signal_count" in row:
        row["signals_count"] = row.get("signal_count") or 0
    return row


async def list_unified_connections(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    local_items: list[dict[str, Any]],
    include_replica: bool = True,
    protocol: str | None = None,
    status: str | None = None,
    origin_installation_id: str | None = None,
    query: str | None = None,
    limit: int = 200,
    offset: int | None = None,
    cursor: str | None = None,
) -> dict[str, Any]:
    """Unified local + mirrored connection page (local Center rows first, then Edge mirrors)."""
    page_limit = max(1, min(int(limit), 1000))
    off = _parse_page_offset(cursor, offset)
    needle = (query or "").strip().lower()
    local_filtered: list[dict[str, Any]] = []
    for raw in local_items:
        row = _decorate_local_connection(raw)
        if needle:
            hay = " ".join(
                str(row.get(key) or "")
                for key in ("name", "protocol", "endpoint", "endpoint_redacted", "edge_name", "origin_label")
            ).lower()
            if needle not in hay:
                continue
        local_filtered.append(row)
    local_total = len(local_filtered)
    replica_total = (
        await _count_replica_connections(
            session,
            tenant_id,
            protocol=protocol,
            status=status,
            origin_installation_id=origin_installation_id,
            query=query,
        )
        if include_replica
        else 0
    )
    total = local_total + replica_total
    now_dt = utcnow()
    page: list[dict[str, Any]] = []
    next_cursor: str | None = None
    if off < local_total:
        page = local_filtered[off : off + page_limit]
        remaining = page_limit - len(page)
        if remaining > 0 and include_replica and replica_total > 0:
            replica_items, _ = await _query_replica_connections_page(
                session,
                tenant_id,
                protocol=protocol,
                status=status,
                origin_installation_id=origin_installation_id,
                query=query,
                limit=remaining + 1,
                offset=0,
                now=now_dt,
            )
            if len(replica_items) > remaining:
                page.extend(replica_items[:remaining])
                next_cursor = str(off + len(page))
            else:
                page.extend(replica_items)
        if next_cursor is None and off + len(page) < total:
            next_cursor = str(off + len(page))
        return {"items": page, "next_cursor": next_cursor, "total": total}

    replica_offset = off - local_total
    if include_replica and replica_offset < replica_total:
        replica_items, _ = await _query_replica_connections_page(
            session,
            tenant_id,
            protocol=protocol,
            status=status,
            origin_installation_id=origin_installation_id,
            query=query,
            limit=page_limit + 1,
            offset=replica_offset,
            now=now_dt,
        )
        if len(replica_items) > page_limit:
            page = replica_items[:page_limit]
            next_cursor = str(off + page_limit)
        else:
            page = replica_items
            if off + len(page) < total:
                next_cursor = str(off + len(page))
    return {"items": page, "next_cursor": next_cursor, "total": total}


async def list_replica_connections(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    protocol: str | None = None,
    status: str | None = None,
    origin_installation_id: str | None = None,
    query: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """List mirrored Edge connections with origin attribution and linked signal counts."""
    items, _total = await _query_replica_connections_page(
        session,
        tenant_id,
        protocol=protocol,
        status=status,
        origin_installation_id=origin_installation_id,
        query=query,
        limit=limit,
        offset=offset,
    )
    return items


async def get_replica_connection(session: AsyncSession, tenant_id: UUID, connection_id: UUID) -> dict[str, Any] | None:
    """Read a single mirrored Edge connection by its mapped Center UUID (or None)."""
    row = await _safe_one(
        session,
        """
        SELECT rc.center_id AS id, rc.origin_installation_id, rc.origin_id, rc.name, rc.protocol, rc.status, rc.health,
               rc.last_success_at, rc.version,
               fi.id AS fleet_installation_id, fi.label AS origin_label, fi.link_status, fi.last_seen_at,
               COALESCE(sc.signal_count, 0) AS signal_count
        FROM replica_connections rc
        JOIN fleet_installations fi
          ON fi.tenant_id = rc.tenant_id AND fi.origin_installation_id = rc.origin_installation_id
        LEFT JOIN LATERAL (
            SELECT count(DISTINCT rs.center_id) AS signal_count
            FROM replica_relations rel
            JOIN replica_signals rs
              ON rs.tenant_id = rel.tenant_id
             AND rs.center_id = rel.mapped_from_id
             AND rs.status = 'ACTIVE'
             AND rs.accessible = TRUE
            WHERE rel.tenant_id = rc.tenant_id
              AND rel.mapped_to_id = rc.center_id
              AND rel.relation_code = 'COLLECTED_VIA'
              AND (rel.valid_to IS NULL OR rel.valid_to > now())
        ) sc ON TRUE
        WHERE rc.tenant_id = :tid
          AND rc.center_id = :cid
          AND rc.accessible = TRUE
          AND fi.enrollment_state <> 'REVOKED'
        LIMIT 1
        """,
        {"tid": tenant_id, "cid": connection_id},
    )
    return _map_replica_connection_row(row) if row is not None else None


def _normalize_health_summary(raw: Any) -> dict[str, Any]:
    parsed = _json_val(raw, {})
    return public_summary(parsed) if isinstance(parsed, dict) else {}


async def center_fleet_overview(session: AsyncSession, tenant_id: UUID) -> dict[str, Any]:
    edges = await _safe_all(
        session,
        f"""
        SELECT id, origin_installation_id, label, link_status, sync_state, runtime_health,
               desired_paused, health_summary_json, last_seen_at, last_successful_sync_at,
               desired_policy_revision, applied_policy_revision, {FLEET_HAS_PENDING_SQL}
        FROM fleet_installations fi
        WHERE tenant_id = :tid AND enrollment_state <> 'REVOKED'
        ORDER BY label
        """,
        {"tid": tenant_id},
    )
    res_cnt = await _safe_one(
        session,
        "SELECT count(*) AS cnt FROM replica_resources WHERE tenant_id = :tid AND status = 'ACTIVE' AND accessible = TRUE",
        {"tid": tenant_id},
    )
    sig_cnt = await _safe_one(
        session,
        "SELECT count(*) AS cnt FROM replica_signals WHERE tenant_id = :tid AND status = 'ACTIVE' AND accessible = TRUE",
        {"tid": tenant_id},
    )
    conn_cnt = await _safe_one(
        session,
        "SELECT count(*) AS cnt FROM replica_connections WHERE tenant_id = :tid AND accessible = TRUE",
        {"tid": tenant_id},
    )
    pending_cnt = await _safe_one(
        session,
        "SELECT count(*) AS cnt FROM replication_inbox WHERE tenant_id = :tid AND state IN ('RECEIVED', 'WAITING_METADATA', 'APPLYING')",
        {"tid": tenant_id},
    )
    try:
        from factorix.application.fleet.service import (
            _fleet_sync_progress as fleet_sync_progress,
            _fleet_sync_state as fleet_sync_state,
        )
    except Exception:  # pragma: no cover - defensive for partial imports in tests
        fleet_sync_state = _fallback_fleet_sync_state
        fleet_sync_progress = _fallback_fleet_sync_progress

    now_dt = utcnow()
    eff_edges: list[dict[str, Any]] = []
    for e in edges:
        summary = _normalize_health_summary(e.get("health_summary_json"))
        row_for_sync = {**e, "health_summary_json": summary, "link_status": _effective_link(e, now=now_dt)}
        try:
            sync_progress = str(fleet_sync_progress(row_for_sync))
        except Exception:
            sync_progress = _fallback_fleet_sync_progress(row_for_sync)
        try:
            sync_state = str(fleet_sync_state(row_for_sync))
        except Exception:
            sync_state = _fallback_fleet_sync_state(row_for_sync)
        eff_edges.append(
            {
                **e,
                "link_status": row_for_sync["link_status"],
                "sync_state": sync_state,
                "sync_progress": sync_progress,
                "desired_paused": bool(e.get("desired_paused")),
                "health_summary": summary,
            }
        )
    online = sum(1 for e in eff_edges if e["link_status"] == "ONLINE")
    offline = sum(1 for e in eff_edges if e["link_status"] == "OFFLINE")
    catching_up = sum(1 for e in eff_edges if str(e.get("sync_state")).upper() in {"INITIAL_SYNC", "CATCHING_UP"})
    unknown_progress = sum(1 for e in eff_edges if e.get("sync_progress") == "UNKNOWN")
    transmitting = sum(1 for e in eff_edges if e.get("sync_progress") == "TRANSMITTING")
    return {
        "total": len(eff_edges),
        "online": online,
        "offline": offline,
        "catching_up": catching_up,
        "unknown_progress": unknown_progress,
        "transmitting": transmitting,
        "pending_inbox": int((pending_cnt or {}).get("cnt") or 0),
        "mirrored_resources": int((res_cnt or {}).get("cnt") or 0),
        "mirrored_signals": int((sig_cnt or {}).get("cnt") or 0),
        "mirrored_connections": int((conn_cnt or {}).get("cnt") or 0),
        "edges": [
            {
                "id": str(e["id"]),
                "origin_installation_id": str(e["origin_installation_id"]),
                "label": str(e["label"]),
                "link_status": e["link_status"],
                "sync_state": str(e["sync_state"]),
                "sync_progress": str(e["sync_progress"]),
                "desired_paused": bool(e.get("desired_paused")),
                "runtime_health": str(e["runtime_health"]),
                "health_summary": e.get("health_summary") or {},
                "last_seen_at": iso_ms(e.get("last_seen_at")),
                "last_successful_sync_at": iso_ms(e.get("last_successful_sync_at")),
            }
            for e in eff_edges
        ],
    }


# ---------------------------------------------------------------------------
# Unified Graph Neighbor Helpers (mounted mirrored resources + local augmentation)
# ---------------------------------------------------------------------------


def _iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _mounted_resource_node(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "kind": "resource",
        "label": row.get("name") or row.get("code") or "",
        "name": row.get("name") or "",
        "code": row.get("code") or "",
        "type_key": row.get("type_key") or "machine",
        "type_category": row.get("type_category") or "",
        "description": row.get("description") or "",
        "status": row.get("status") or "ACTIVE",
        "parent_id": row.get("parent_id"),
        "archived_at": None,
        "read_only": True,
        "mirrored": True,
        "owner_kind": "EDGE_MIRROR",
        "origin_kind": "EDGE",
        "origin_id": row.get("origin_id"),
        "origin_installation_id": row.get("origin_installation_id"),
        "origin_label": row.get("origin_label") or row.get("edge_label"),
        "edge_label": row.get("edge_label"),
        "link_status": row.get("link_status"),
        "fleet_installation_id": row.get("fleet_installation_id"),
        "mount_id": row.get("mount_id"),
        "mount_alias": row.get("mount_alias"),
        "is_mount_root": bool(row.get("is_mount_root")),
    }


async def _append_replica_graph_data(
    session: AsyncSession,
    tenant_id: UUID,
    res_ids: list[UUID],
    *,
    mounted_by_id: dict[str, dict[str, Any]],
    depth: int,
    moment: datetime,
    relation_codes: list[str],
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    seen: set[str],
) -> None:
    if not res_ids or len(nodes) >= 200:
        return
    now_iso = _iso_z(moment)
    allow_all = not relation_codes
    sig_nodes: list[dict[str, Any]] = []
    if allow_all or "HAS_SIGNAL" in relation_codes:
        sig_rows = await _safe_all(
            session,
            """
            SELECT rs.center_id, rs.mapped_resource_id, rs.key, rs.display_name, rs.data_type, rs.unit,
                   rs.expected_interval_ms, rs.origin_installation_id,
                   fi.id AS fleet_installation_id, fi.label AS origin_label, fi.link_status, fi.last_seen_at,
                   rl.value_json, rl.source_quality, rl.event_time
            FROM replica_signals rs
            JOIN fleet_installations fi
              ON fi.tenant_id = rs.tenant_id AND fi.origin_installation_id = rs.origin_installation_id
            LEFT JOIN replica_latest rl
              ON rl.tenant_id = rs.tenant_id AND rl.mapped_source_id = rs.center_id AND rl.representation = 'signal'
             AND rl.origin_installation_id=rs.origin_installation_id AND rl.origin_tenant_id=fi.origin_tenant_id
            WHERE rs.tenant_id = :tid
              AND rs.status = 'ACTIVE'
              AND rs.accessible = TRUE
              AND fi.enrollment_state <> 'REVOKED'
              AND rs.mapped_resource_id = ANY(:rids)
            ORDER BY rs.key ASC
            """,
            {"tid": tenant_id, "rids": res_ids},
        )
        for sig in await _shared_rows(session, tenant_id, sig_rows, "center_id"):
            sid = str(sig["center_id"])
            if sid in seen or len(nodes) >= 200:
                continue
            seen.add(sid)
            link = _effective_link(sig, now=moment)
            has_obs = sig.get("event_time") is not None
            node = {
                "id": sid,
                "kind": "signal",
                "type": "signal",
                "key": sig["key"],
                "label": sig.get("display_name") or sig["key"],
                "name": sig.get("display_name") or sig["key"],
                "quality": str(sig.get("source_quality") or "UNKNOWN").upper() if has_obs else "UNKNOWN",
                "value": _unwrap_v(sig.get("value_json")) if has_obs else None,
                "data_type": sig.get("data_type"),
                "freshness": ("STALE" if link != "ONLINE" else ("REALTIME" if has_obs else "UNKNOWN")),
                "resource_id": str(sig["mapped_resource_id"]) if sig.get("mapped_resource_id") else None,
                "read_only": True,
                "mirrored": True,
                "owner_kind": "EDGE_MIRROR",
                "origin_kind": "EDGE",
                "origin_installation_id": str(sig["origin_installation_id"]),
                "origin_label": str(sig.get("origin_label") or ""),
                "link_status": link,
                "fleet_installation_id": str(sig.get("fleet_installation_id") or ""),
            }
            nodes.append(node)
            sig_nodes.append({"id": sid, "resource_id": str(sig["mapped_resource_id"])})
            edges.append(
                {
                    "id": f"{sig['mapped_resource_id']}->{sid}-HAS_SIGNAL",
                    "from_id": str(sig["mapped_resource_id"]),
                    "to_id": sid,
                    "from": str(sig["mapped_resource_id"]),
                    "to": sid,
                    "relation_code": "HAS_SIGNAL",
                    "since": now_iso,
                }
            )

    if depth < 2 or not sig_nodes or len(nodes) >= 200:
        return
    sig_ids = [as_uuid(item["id"]) for item in sig_nodes]
    if allow_all or "COLLECTED_VIA" in relation_codes:
        conns = await _safe_all(
            session,
            """
            SELECT rel.mapped_from_id AS signal_id, rc.center_id AS connection_id, rc.name AS connection_name,
                   rc.protocol, rc.health, rc.status, rc.origin_installation_id,
                   fi.id AS fleet_installation_id, fi.label AS origin_label, fi.link_status, fi.last_seen_at
            FROM replica_relations rel
            JOIN replica_connections rc
              ON rc.tenant_id = rel.tenant_id AND rc.center_id = rel.mapped_to_id AND rc.accessible = TRUE
            JOIN fleet_installations fi
              ON fi.tenant_id = rc.tenant_id AND fi.origin_installation_id = rc.origin_installation_id
            WHERE rel.tenant_id = :tid
              AND rel.relation_code = 'COLLECTED_VIA'
              AND rel.mapped_from_id = ANY(:sids)
              AND (rel.valid_to IS NULL OR rel.valid_to > :moment)
              AND fi.enrollment_state <> 'REVOKED'
            ORDER BY rc.name ASC
            """,
            {"tid": tenant_id, "sids": sig_ids, "moment": moment},
        )
        for conn in conns:
            cid = str(conn["connection_id"])
            if cid not in seen and len(nodes) < 200:
                seen.add(cid)
                link = _effective_link(conn, now=moment)
                nodes.append(
                    {
                        "id": cid,
                        "kind": "connection",
                        "type": "connection",
                        "label": conn["connection_name"],
                        "name": conn["connection_name"],
                        "protocol": conn["protocol"],
                        "health": str(conn.get("health") or "UNKNOWN").upper(),
                        "status": str(conn.get("status") or ""),
                        "read_only": True,
                        "mirrored": True,
                        "owner_kind": "EDGE_MIRROR",
                        "origin_kind": "EDGE",
                        "origin_installation_id": str(conn["origin_installation_id"]),
                        "origin_label": str(conn.get("origin_label") or ""),
                        "link_status": link,
                        "fleet_installation_id": str(conn.get("fleet_installation_id") or ""),
                    }
                )
            edges.append(
                {
                    "id": f"{conn['signal_id']}->{cid}-COLLECTED_VIA",
                    "from_id": str(conn["signal_id"]),
                    "to_id": cid,
                    "from": str(conn["signal_id"]),
                    "to": cid,
                    "relation_code": "COLLECTED_VIA",
                    "since": now_iso,
                }
            )

    if allow_all or "USED_IN" in relation_codes:
        models = await _safe_all(
            session,
            """
            SELECT rel.mapped_from_id AS signal_id, rm.center_id AS model_id, rm.name AS model_name, rm.status,
                   rm.origin_installation_id,
                   fi.id AS fleet_installation_id, fi.label AS origin_label, fi.link_status, fi.last_seen_at
            FROM replica_relations rel
            JOIN replica_models rm
              ON rm.tenant_id = rel.tenant_id AND rm.center_id = rel.mapped_to_id AND rm.accessible = TRUE
            JOIN fleet_installations fi
              ON fi.tenant_id = rm.tenant_id AND fi.origin_installation_id = rm.origin_installation_id
            WHERE rel.tenant_id = :tid
              AND rel.relation_code = 'USED_IN'
              AND rel.mapped_from_id = ANY(:sids)
              AND (rel.valid_to IS NULL OR rel.valid_to > :moment)
              AND fi.enrollment_state <> 'REVOKED'
            ORDER BY rm.name ASC
            """,
            {"tid": tenant_id, "sids": sig_ids, "moment": moment},
        )
        for model in models:
            mid = str(model["model_id"])
            if mid not in seen and len(nodes) < 200:
                seen.add(mid)
                link = _effective_link(model, now=moment)
                nodes.append(
                    {
                        "id": mid,
                        "kind": "model",
                        "type": "model",
                        "label": model["model_name"],
                        "name": model["model_name"],
                        "status": str(model.get("status") or ""),
                        "read_only": True,
                        "mirrored": True,
                        "owner_kind": "EDGE_MIRROR",
                        "origin_kind": "EDGE",
                        "origin_installation_id": str(model["origin_installation_id"]),
                        "origin_label": str(model.get("origin_label") or ""),
                        "link_status": link,
                        "fleet_installation_id": str(model.get("fleet_installation_id") or ""),
                    }
                )
            edges.append(
                {
                    "id": f"{model['signal_id']}->{mid}-USED_IN",
                    "from_id": str(model["signal_id"]),
                    "to_id": mid,
                    "from": str(model["signal_id"]),
                    "to": mid,
                    "relation_code": "USED_IN",
                    "since": now_iso,
                }
            )


async def replica_resource_graph_neighbors(
    session: AsyncSession,
    tenant_id: UUID,
    resource_id: UUID,
    *,
    depth: int = 1,
    relation_codes: list[str] | None = None,
    as_of: datetime | None = None,
    include_data: bool = False,
) -> dict[str, Any] | None:
    """Graph neighbors centered on a mounted mirrored Edge resource; returns None if not mounted."""
    from factorix.application.replication.mounts import load_mounted_resource_rows

    depth = min(max(int(depth), 1), 3)
    mounted_rows = await load_mounted_resource_rows(session, tenant_id)
    mounted_by_id = {str(r["id"]): r for r in mounted_rows}
    root = mounted_by_id.get(str(resource_id).lower())
    if root is None:
        return None
    moment = as_of or utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    elif moment.tzinfo not in (None, timezone.utc):
        moment = moment.astimezone(timezone.utc)
    codes = list(relation_codes or [])
    structural_codes = [c for c in codes if c not in {"HAS_SIGNAL", "COLLECTED_VIA", "USED_IN", "RUNS_ON"}]
    default_structural = not codes
    if default_structural:
        structural_codes = ["CONTAINS", "INSTALLED_AT", "FEEDS", "CONNECTED_TO", "MONITORED_BY", "PART_OF"]
    allow_contains = default_structural or "CONTAINS" in structural_codes
    allow_cross = [c for c in structural_codes if c != "CONTAINS"]
    now_iso = _iso_z(moment)

    nodes: list[dict[str, Any]] = [_mounted_resource_node(root)]
    edges: list[dict[str, Any]] = []
    seen: set[str] = {str(resource_id).lower()}
    frontier: set[str] = seen

    parent_to_children: dict[str, list[str]] = {}
    for mid, row in mounted_by_id.items():
        pid = str(row.get("parent_id") or "").lower()
        if pid:
            parent_to_children.setdefault(pid, []).append(mid)

    for _step in range(depth):
        if not frontier or len(nodes) >= 200:
            break
        next_frontier: set[str] = set()
        if allow_contains:
            for current in frontier:
                parent_id = str(mounted_by_id[current].get("parent_id") or "").lower() if current in mounted_by_id else ""
                if parent_id:
                    parent_linked = False
                    if parent_id in mounted_by_id:
                        parent_linked = True
                        if parent_id not in seen and len(nodes) < 200:
                            seen.add(parent_id)
                            next_frontier.add(parent_id)
                            nodes.append(_mounted_resource_node(mounted_by_id[parent_id]))
                    else:
                        local_parent = await _safe_one(
                            session,
                            """
                            SELECT r.id, r.name, r.code, r.description, r.status, r.parent_id, r.archived_at,
                                   t.key AS type_key, t.category AS type_category
                            FROM resources r JOIN resource_types t ON t.id = r.type_id
                            WHERE r.tenant_id = :tid AND r.id = :rid
                            """,
                            {"tid": tenant_id, "rid": as_uuid(parent_id)},
                        )
                        if local_parent is not None:
                            parent_linked = True
                            if str(local_parent["id"]).lower() not in seen and len(nodes) < 200:
                                lid = str(local_parent["id"]).lower()
                                seen.add(lid)
                                nodes.append(
                                    {
                                        **local_parent,
                                        "id": lid,
                                        "kind": "resource",
                                        "label": local_parent.get("name") or local_parent.get("code") or "",
                                        "read_only": False,
                                        "mirrored": False,
                                        "owner_kind": "CENTER",
                                        "origin_kind": "CENTER",
                                    }
                                )
                    if parent_linked:
                        edges.append(
                            {
                                "id": f"{parent_id}->{current}-CONTAINS",
                                "from_id": parent_id,
                                "to_id": current,
                                "from": parent_id,
                                "to": current,
                                "relation_code": "CONTAINS",
                                "since": now_iso,
                            }
                        )
                for child_id in parent_to_children.get(current, []):
                    if child_id in seen or len(nodes) >= 200:
                        continue
                    seen.add(child_id)
                    next_frontier.add(child_id)
                    nodes.append(_mounted_resource_node(mounted_by_id[child_id]))
                    edges.append(
                        {
                            "id": f"{current}->{child_id}-CONTAINS",
                            "from_id": current,
                            "to_id": child_id,
                            "from": current,
                            "to": child_id,
                            "relation_code": "CONTAINS",
                            "since": now_iso,
                        }
                    )
        if allow_cross and frontier:
            frontier_uuids = [as_uuid(x) for x in frontier]
            rel_rows = await _safe_all(
                session,
                """
                SELECT center_id, mapped_from_id, mapped_to_id, relation_code, valid_from, valid_to
                FROM replica_relations
                WHERE tenant_id = :tid
                  AND relation_code = ANY(:codes)
                  AND (mapped_from_id = ANY(:frontier) OR mapped_to_id = ANY(:frontier))
                  AND (valid_to IS NULL OR valid_to > :moment)
                """,
                {"tid": tenant_id, "codes": allow_cross, "frontier": frontier_uuids, "moment": moment},
            )
            for rel in rel_rows:
                f_id = str(rel["mapped_from_id"]).lower()
                t_id = str(rel["mapped_to_id"]).lower()
                for endpoint in (f_id, t_id):
                    if endpoint in seen or len(nodes) >= 200:
                        continue
                    if endpoint in mounted_by_id:
                        seen.add(endpoint)
                        next_frontier.add(endpoint)
                        nodes.append(_mounted_resource_node(mounted_by_id[endpoint]))
                edges.append(
                    {
                        "id": str(rel["center_id"]),
                        "from_id": f_id,
                        "to_id": t_id,
                        "from": f_id,
                        "to": t_id,
                        "relation_code": str(rel["relation_code"]),
                        "since": _iso_z(rel["valid_from"]) if rel.get("valid_from") else now_iso,
                    }
                )
        frontier = next_frontier

    if include_data and len(nodes) < 200:
        res_ids = [as_uuid(n["id"]) for n in nodes if n.get("id") in mounted_by_id]
        await _append_replica_graph_data(
            session,
            tenant_id,
            res_ids,
            mounted_by_id=mounted_by_id,
            depth=depth,
            moment=moment,
            relation_codes=codes,
            nodes=nodes,
            edges=edges,
            seen=seen,
        )

    return {
        "nodes": nodes[:200],
        "edges": edges,
        "truncated": len(nodes) >= 200,
        "as_of": now_iso,
    }


async def augment_local_resource_neighbors(
    session: AsyncSession,
    tenant_id: UUID,
    payload: dict[str, Any],
    *,
    resource_id: UUID,
    depth: int,
    relation_codes: list[str] | None = None,
    include_data: bool = False,
) -> dict[str, Any]:
    """Add mounted Edge children and their mirrored data to a local resources.neighbors response."""
    from factorix.application.replication.mounts import load_mounted_resource_rows

    codes = list(relation_codes or [])
    allow_contains = not codes or "CONTAINS" in codes
    mounted_rows = await load_mounted_resource_rows(session, tenant_id)
    if not mounted_rows:
        return payload
    mounted_by_id = {str(r["id"]): r for r in mounted_rows}
    parent_to_children: dict[str, list[str]] = {}
    for mid, row in mounted_by_id.items():
        pid = str(row.get("parent_id") or "").lower()
        if pid:
            parent_to_children.setdefault(pid, []).append(mid)

    nodes = list(payload.get("nodes") or [])
    edges = list(payload.get("edges") or [])
    seen = {str(n.get("id")).lower() for n in nodes if n.get("id") is not None}
    for n in nodes:
        if n.get("kind") == "resource" or n.get("type_key"):
            n.setdefault("read_only", False)
            n.setdefault("mirrored", False)
            n.setdefault("owner_kind", "CENTER")
            n.setdefault("origin_kind", "CENTER")
    edge_ids = {str(e.get("id")).lower() for e in edges}

    added_mounted: list[str] = []
    frontier = {str(resource_id).lower()}
    for _step in range(min(max(int(depth), 1), 3)):
        if not frontier or len(nodes) >= 200:
            break
        next_frontier: set[str] = set()
        for pid in frontier:
            for child_id in parent_to_children.get(pid, []):
                if child_id in seen or len(nodes) >= 200:
                    continue
                seen.add(child_id)
                next_frontier.add(child_id)
                added_mounted.append(child_id)
                child = mounted_by_id[child_id]
                nodes.append(_mounted_resource_node(child))
                if allow_contains:
                    eid = f"{pid}->{child_id}-CONTAINS"
                    if eid not in edge_ids:
                        edge_ids.add(eid)
                        edges.append(
                            {
                                "id": eid,
                                "from_id": pid,
                                "to_id": child_id,
                                "from": pid,
                                "to": child_id,
                                "relation_code": "CONTAINS",
                                "since": _iso_z(utcnow()),
                            }
                        )
        frontier = next_frontier

    if include_data and added_mounted and len(nodes) < 200:
        moment = utcnow()
        await _append_replica_graph_data(
            session,
            tenant_id,
            [as_uuid(mid) for mid in added_mounted],
            mounted_by_id=mounted_by_id,
            depth=depth,
            moment=moment,
            relation_codes=codes,
            nodes=nodes,
            edges=edges,
            seen=seen,
        )

    return {
        **payload,
        "nodes": nodes[:200],
        "edges": edges,
        "truncated": bool(payload.get("truncated")) or len(nodes) >= 200,
    }


# ---------------------------------------------------------------------------
# Duplicate Mirrored Edge Dashboard into Center-Owned Dashboard
# ---------------------------------------------------------------------------


async def duplicate_edge_dashboard_to_center(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    fleet_id: UUID,
    center_dashboard_id: UUID,
    name: str | None = None,
    correlation_id: str = "",
) -> dict[str, Any]:
    """Copy a mirrored Edge dashboard into a Center-owned editable dashboard rewriting internal UUIDs."""
    from factorix.application.dashboards import store as dashboard_store
    from factorix.application.dashboards.remote import rewrite_uuid_refs
    from factorix.application.dashboards.documents import default_document, upgrade_document, validate_structure

    row = await _safe_one(
        session,
        """
        SELECT rd.center_id, rd.origin_id, rd.origin_installation_id, rd.name, rd.description, rd.document_json,
               fi.label AS origin_label
        FROM replica_dashboards rd
        JOIN fleet_installations fi
          ON fi.tenant_id = rd.tenant_id AND fi.origin_installation_id = rd.origin_installation_id
        WHERE rd.tenant_id = :tid AND fi.id = :fid AND rd.center_id = :did
        """,
        {"tid": tenant_id, "fid": fleet_id, "did": center_dashboard_id},
    )
    if row is None:
        raise AppError(404, "NOT_FOUND", "Mirrored Edge dashboard not found.")

    oiid = as_uuid(row["origin_installation_id"])
    map_rows = await _safe_all(
        session,
        """
        SELECT origin_id, center_id FROM replica_identity_map
        WHERE tenant_id = :tid AND origin_installation_id = :oiid
        """,
        {"tid": tenant_id, "oiid": oiid},
    )
    id_map = {str(m["origin_id"]).lower(): str(m["center_id"]).lower() for m in map_rows}

    raw_doc = _json_val(row.get("document_json"), {})
    rewritten = rewrite_uuid_refs(raw_doc if isinstance(raw_doc, dict) else default_document(), id_map)
    document, _issues = validate_structure(rewritten)
    if document is None:
        upgraded, _notes = upgrade_document(rewritten)
        document = upgraded if isinstance(upgraded, dict) else default_document()

    new_id = uuid4()
    new_name = (name or f"{row['name']} ({row['origin_label']})").strip()[:120]
    now = utcnow()
    await dashboard_store.insert_dashboard(
        session,
        dashboard_id=new_id,
        tenant_id=tenant_id,
        site_id=None,
        name=new_name,
        description=str(row.get("description") or ""),
        owner=actor_id,
        document=document,
        now=now,
    )
    await audit(
        session,
        tenant_id=tenant_id,
        event_type="DASHBOARD_DUPLICATE_FROM_EDGE",
        actor_id=actor_id,
        entity_type="dashboard",
        entity_id=new_id,
        after={
            "origin_installation_id": str(oiid),
            "source_dashboard_id": str(center_dashboard_id),
            "name": new_name,
        },
        correlation_id=correlation_id,
    )
    created = await dashboard_store.get_dashboard(session, tenant_id, new_id)
    if created is None:
        raise AppError(500, "INTERNAL_ERROR", "Created dashboard could not be loaded.")
    return {
        "id": str(created["id"]),
        "name": created["name"],
        "description": created.get("description") or "",
        "status": "DRAFT",
        "version": int(created.get("version") or 1),
        "document": document,
        "provenance": {
            "duplicated_from_edge": str(oiid),
            "origin_label": str(row.get("origin_label") or ""),
            "source_dashboard_id": str(center_dashboard_id),
        },
    }
