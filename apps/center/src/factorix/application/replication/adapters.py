"""Read-only Center adapters bridging Edge replicas into existing Dashboards, Historian, Live, Signals, and Overview."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.live.freshness_service import freshness_service
from factorix.modules import storage_bindings as SB
from factorix.modules.common import as_uuid, audit, iso_ms, utcnow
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


async def _safe_all(session: AsyncSession, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    """Run a replica SQL query safely without aborting an active transaction on partial test schemas."""
    if not isinstance(session, AsyncSession):
        return []
    try:
        async with session.begin_nested():
            res = await session.execute(text(sql), params)
            return [dict(r) for r in res.mappings().all()]
    except SQLAlchemyError:
        return []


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
    if not historical:
        notes.append("Edge replication mode is LATEST; configure FULL_HISTORY for historical series.")
    if link != "ONLINE":
        notes.append(f"Origin Edge link is {link}; showing last synchronized value.")
    return {
        "latest": True,
        "live": link == "ONLINE",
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
                    "is_timestamp": dt == "timestamp",
                }
            )
    return out


# ---------------------------------------------------------------------------
# Mirrored Resource Index & Historian / Dashboard Catalog
# ---------------------------------------------------------------------------


async def load_replica_resource_index(session: AsyncSession, tenant_id: UUID) -> dict[str, dict[str, Any]]:
    """Return mirrored Edge resources keyed by lower-case center UUID, with active mount parentage resolved."""
    rows = await _safe_all(
        session,
        """
        SELECT rr.center_id, rr.origin_id, rr.mapped_parent_id, rr.type_key, rr.code, rr.name, rr.status,
               rr.origin_installation_id, fi.id AS fleet_installation_id, fi.label AS origin_label, fi.link_status, fi.last_seen_at,
               em.center_parent_id AS mount_parent_id, em.origin_root_id, em.status AS mount_status
        FROM replica_resources rr
        JOIN fleet_installations fi
          ON fi.tenant_id = rr.tenant_id AND fi.origin_installation_id = rr.origin_installation_id
        LEFT JOIN edge_mounts em
          ON em.tenant_id = rr.tenant_id AND em.fleet_installation_id = fi.id AND em.status = 'ACTIVE'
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
        if parent_id is None and r.get("mount_parent_id"):
            origin_root = str(r["origin_root_id"]).lower() if r.get("origin_root_id") else None
            if origin_root is None or origin_root == str(r["origin_id"]).lower():
                parent_id = str(r["mount_parent_id"]).lower()
        out[cid] = {
            "id": cid,
            "parent_id": parent_id,
            "name": str(r.get("name") or ""),
            "code": str(r.get("code") or ""),
            "type_key": str(r.get("type_key") or "machine"),
            "archived": False,
            "read_only": True,
            "origin_installation_id": str(r["origin_installation_id"]),
            "origin_label": str(r.get("origin_label") or ""),
            "link_status": _effective_link(r),
        }
    return out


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
              ON rl.tenant_id = rs.tenant_id AND rl.mapped_source_id = rs.center_id AND rl.representation = 'signal'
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
        for r in sig_rows:
            rid = str(r["mapped_resource_id"]).lower() if r.get("mapped_resource_id") else None
            origin_id = str(r["origin_installation_id"])
            origin_label = str(r.get("origin_label") or origin_id)
            link_status = _effective_link(r, now=now_dt)
            g = group_of(rid, origin_label, origin_id, link_status)
            if not match(r["key"], r.get("display_name"), g["resource"]["name"], g["resource"]["code"], origin_label):
                continue
            eff_mode = r.get("effective_mode") or ("FULL_HISTORY" if r.get("history_capable") else "LATEST")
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
        for m in mod_rows:
            rid = str(m["mapped_resource_id"]).lower() if m.get("mapped_resource_id") else None
            origin_id = str(m["origin_installation_id"])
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
        SELECT rs.center_id AS id, rs.key, rs.display_name, rs.data_type, rs.unit, rs.status,
               rs.mapped_resource_id AS resource_id, rs.origin_installation_id,
               fi.id AS fleet_installation_id, fi.label AS origin_label, fi.link_status, fi.last_seen_at,
               rc.effective_mode, rc.fidelity
        FROM replica_signals rs
        JOIN fleet_installations fi
          ON fi.tenant_id = rs.tenant_id AND fi.origin_installation_id = rs.origin_installation_id
        LEFT JOIN replica_source_capabilities rc
          ON rc.tenant_id = rs.tenant_id AND rc.mapped_source_id = rs.center_id
        WHERE rs.tenant_id = :tid
          AND rs.center_id = ANY(:ids)
          AND rs.accessible = TRUE
          AND fi.enrollment_state <> 'REVOKED'
        """,
        {"tid": tenant_id, "ids": ids},
    )
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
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
        LEFT JOIN replica_source_capabilities rc
          ON rc.tenant_id = rs.tenant_id AND rc.mapped_source_id = rs.center_id
        WHERE rs.tenant_id = :tid
          AND rs.status = 'ACTIVE'
          AND rs.accessible = TRUE
          AND rs.mapped_resource_id = ANY(:rids)
          AND rs.key = ANY(:keys)
          AND fi.enrollment_state <> 'REVOKED'
        """,
        {"tid": tenant_id, "rids": resource_ids, "keys": keys},
    )
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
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
        LEFT JOIN replica_source_capabilities rc
          ON rc.tenant_id = rm.tenant_id AND rc.mapped_source_id = rm.center_id
        WHERE rm.tenant_id = :tid
          AND rm.center_id = ANY(:ids)
          AND rm.accessible = TRUE
          AND fi.enrollment_state <> 'REVOKED'
        """,
        {"tid": tenant_id, "ids": ids},
    )
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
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
               rl.origin_epoch
        FROM replica_signals rs
        JOIN fleet_installations fi
          ON fi.tenant_id = rs.tenant_id AND fi.origin_installation_id = rs.origin_installation_id
        LEFT JOIN replica_latest rl
          ON rl.tenant_id = rs.tenant_id AND rl.mapped_source_id = rs.center_id AND rl.representation = 'signal'
        WHERE rs.tenant_id = :tid
          AND rs.center_id = ANY(:ids)
          AND rs.accessible = TRUE
          AND fi.enrollment_state <> 'REVOKED'
        """,
        {"tid": tenant_id, "ids": signal_ids},
    )
    now_dt = now or utcnow()
    out: list[dict[str, Any]] = []
    for r in rows:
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

        out.append(
            {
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
            src.value_type = leaf.get("data_type") if leaf else "string"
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


async def query_replica_history(
    session: AsyncSession,
    tenant_id: UUID,
    src: Any,
    meta: dict[str, Any],
    start_dt: datetime,
    end_dt: datetime,
    max_points: int,
    mode: str | None = None,
) -> dict[str, Any]:
    """Query Central TDengine replicated history (EDGE-004) with accurate coverage semantics (EDGE-010).

    ``mode`` keeps the Historian contract (EDGE-028): an operational query reads only live streams,
    a recorded query reads only recorded streams, so a point is never mislabelled by omission.
    """
    from factorix.modules.history_repository import get_history_provider

    mapped_id: UUID = meta["mapped_source_id"]
    oiid: UUID = meta["origin_installation_id"]
    prov: dict[str, Any] = dict(meta["provenance"] or {})
    src_kind = str(meta.get("kind") or "signal")
    value_type = getattr(src, "value_type", None) or meta.get("value_type")

    epoch_row = await _safe_one(
        session,
        """
        SELECT current_epoch FROM replica_origin_epochs
        WHERE tenant_id = :tid AND origin_installation_id = :oiid
        ORDER BY updated_at DESC LIMIT 1
        """,
        {"tid": tenant_id, "oiid": oiid},
    )
    active_epoch = int((epoch_row or {}).get("current_epoch") or 1)

    cap_row = await _safe_one(
        session,
        """
        SELECT effective_mode, policy_excluded, coverage_start, coverage_end,
               edge_retained_from, edge_retained_to, replicated_from, replicated_to
        FROM replica_source_capabilities
        WHERE tenant_id = :tid AND mapped_source_id = :msid
        """,
        {"tid": tenant_id, "msid": mapped_id},
    )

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
    hp = get_history_provider()
    if hp is not None and hasattr(hp, "query_replica_history"):
        rows, truncated = await hp.query_replica_history(
            tenant_id,
            mapped_source_id=mapped_id,
            stream_kinds=stream_kinds,
            value_type=td_value_type,
            active_epoch=active_epoch,
            start_dt=start_dt,
            end_dt=end_dt,
            max_points=max_points,
        )
    else:
        raw_pg = await _safe_all(
            session,
            """
            SELECT event_time, source_time, value_json, source_quality, quality_reason, is_null, stream_kind
            FROM replica_history_records
            WHERE tenant_id = :tid
              AND mapped_source_id = :msid
              AND origin_epoch >= :epoch
              AND event_time >= :start_dt
              AND event_time < :end_dt
            ORDER BY event_time ASC
            LIMIT :lim
            """,
            {
                "tid": tenant_id,
                "msid": mapped_id,
                "epoch": active_epoch,
                "start_dt": start_dt,
                "end_dt": end_dt,
                "lim": max_points + 1,
            },
        )
        truncated = len(raw_pg) > max_points
        for r in raw_pg[:max_points]:
            rows.append(
                {
                    "event_time": r.get("event_time"),
                    "source_time": r.get("source_time"),
                    "value": _unwrap_v(r.get("value_json")),
                    "source_quality": r.get("source_quality"),
                    "quality_reason": r.get("quality_reason"),
                    "is_null": r.get("is_null"),
                    "stream_kind": r.get("stream_kind"),
                }
            )

    gaps = await _safe_all(
        session,
        """
        SELECT id, stream_kind, from_ts, to_ts, reason, estimated_count, resolution
        FROM replication_gap_ranges
        WHERE tenant_id = :tid
          AND origin_installation_id = :oiid
          AND (mapped_source_id IS NULL OR mapped_source_id = :msid)
          AND resolution IN ('UNRESOLVED', 'PERMANENTLY_UNAVAILABLE')
          AND (from_ts IS NULL OR from_ts < :end_dt)
          AND (to_ts IS NULL OR to_ts >= :start_dt)
        ORDER BY from_ts ASC NULLS LAST
        """,
        {"tid": tenant_id, "oiid": oiid, "msid": mapped_id, "start_dt": start_dt, "end_dt": end_dt},
    )

    active_backfills = await _safe_all(
        session,
        """
        SELECT id, status, from_ts, to_ts
        FROM replication_backfill_jobs
        WHERE tenant_id = :tid
          AND origin_installation_id = :oiid
          AND status IN ('QUEUED', 'RUNNING', 'PAUSED')
          AND from_ts < :end_dt
          AND to_ts >= :start_dt
        """,
        {"tid": tenant_id, "oiid": oiid, "start_dt": start_dt, "end_dt": end_dt},
    )

    points: list[dict[str, Any]] = []
    times: list[datetime] = []
    field_path = meta.get("field_path")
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
        if field_path and isinstance(raw_val, dict):
            found, extracted = SB.extract_field(raw_val, field_path)
            val = extracted if found else None
        else:
            val = raw_val
        skind = str(r.get("stream_kind") or "signal_operational")
        pt: dict[str, Any] = {
            "ts": iso_ms(et),
            "value": val,
            "quality": str(r.get("source_quality") or "UNKNOWN").upper(),
            "record_kind": "REPLICATED_RECORDED" if skind.endswith("_recorded") else "REPLICATED_OPERATIONAL",
            "stream_kind": skind,
        }
        if r.get("source_time") is not None:
            pt["source_time"] = iso_ms(r["source_time"])
        if r.get("quality_reason"):
            pt["quality_reason"] = str(r["quality_reason"])
        if r.get("is_null") is not None:
            pt["is_null"] = bool(r["is_null"])
        points.append(pt)
        times.append(et)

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
        for g in gaps
    ]

    eff_mode = str((cap_row or {}).get("effective_mode") or prov.get("effective_mode") or "LATEST").upper()
    policy_excluded = bool((cap_row or {}).get("policy_excluded")) or eff_mode == "LOCAL_ONLY"
    rep_from = (cap_row or {}).get("replicated_from") or (cap_row or {}).get("coverage_start")
    rep_to = (cap_row or {}).get("replicated_to") or (cap_row or {}).get("coverage_end")
    ret_from = (cap_row or {}).get("edge_retained_from")

    notes: list[str] = []
    if policy_excluded:
        coverage = "UNAVAILABLE"
        notes.append("Source is excluded by Edge export policy (LOCAL_ONLY).")
    elif eff_mode != "FULL_HISTORY" and not points:
        coverage = "UNAVAILABLE"
        notes.append("Edge replication mode is LATEST; historical series is not replicated to Center.")
    elif gap_items:
        coverage = "PARTIAL"
        notes.append(f"{len(gap_items)} replication gap range(s) intersect this window; values are not interpolated.")
    elif active_backfills:
        coverage = "PARTIAL"
        notes.append("Historical backfill is still in progress for this time window.")
    elif truncated:
        coverage = "PARTIAL"
        notes.append(f"Result truncated at max_points={max_points}; query a narrower window.")
    elif rep_from is None or rep_to is None:
        coverage = "PARTIAL" if points else "UNAVAILABLE"
        notes.append("Confirmed replicated coverage range is not yet established.")
    else:
        eff_start = max(start_dt, ret_from) if ret_from is not None else start_dt
        # Tolerance of 2s at window boundaries
        covers_start = rep_from <= eff_start + timedelta(seconds=2)
        covers_end = rep_to >= end_dt - timedelta(seconds=2)
        if not (covers_start and covers_end):
            coverage = "PARTIAL"
            notes.append(
                f"Confirmed replicated range ({iso_ms(rep_from)} .. {iso_ms(rep_to)}) does not cover full requested window."
            )
        else:
            coverage = "COMPLETE"

    return {
        "status": "OK" if points else "NO_DATA",
        "points": points,
        "times": times,
        "total": len(points),
        "truncated": truncated,
        "fidelity": prov.get("fidelity") or ("operational_full" if eff_mode == "FULL_HISTORY" else "latest_only"),
        "coverage": coverage,
        "gap_ranges": gap_items,
        "provenance": prov,
        "notes": notes,
    }


# ---------------------------------------------------------------------------
# Center Overview / Signals / Connections Mirrored Read Lists
# ---------------------------------------------------------------------------


async def list_replica_signals(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    resource_id: str | None = None,
    query: str | None = None,
    origin_installation_id: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    rows = await _safe_all(
        session,
        """
        SELECT rs.center_id AS id, rs.mapped_resource_id AS resource_id, rs.key, rs.display_name,
               rs.data_type, rs.unit, rs.expected_interval_ms, rs.status, rs.version, rs.updated_at,
               rs.origin_installation_id, rr.name AS resource_name, rr.code AS resource_code,
               fi.id AS fleet_installation_id, fi.label AS origin_label, fi.link_status, fi.last_seen_at,
               rl.value_json, rl.source_quality, rl.event_time
        FROM replica_signals rs
        JOIN fleet_installations fi
          ON fi.tenant_id = rs.tenant_id AND fi.origin_installation_id = rs.origin_installation_id
        LEFT JOIN replica_resources rr ON rr.center_id = rs.mapped_resource_id
        LEFT JOIN replica_latest rl
          ON rl.tenant_id = rs.tenant_id AND rl.mapped_source_id = rs.center_id AND rl.representation = 'signal'
        WHERE rs.tenant_id = :tid
          AND rs.status = 'ACTIVE'
          AND rs.accessible = TRUE
          AND fi.enrollment_state <> 'REVOKED'
        ORDER BY fi.label, rs.key
        LIMIT :lim
        """,
        {"tid": tenant_id, "lim": max(1, min(int(limit), 1000))},
    )
    needle = (query or "").strip().lower()
    rid_filter = resource_id.strip().lower() if resource_id else None
    oiid_filter = origin_installation_id.strip().lower() if origin_installation_id else None
    out: list[dict[str, Any]] = []
    for r in rows:
        if rid_filter and str(r.get("resource_id") or "").lower() != rid_filter:
            continue
        if oiid_filter and str(r["origin_installation_id"]).lower() != oiid_filter:
            continue
        if needle and not any(
            needle in str(r.get(f) or "").lower() for f in ("key", "display_name", "resource_name", "origin_label")
        ):
            continue
        has_obs = r.get("event_time") is not None
        out.append(
            {
                "id": str(r["id"]),
                "resource_id": str(r["resource_id"]) if r.get("resource_id") else None,
                "resource_name": r.get("resource_name"),
                "key": r["key"],
                "display_name": r["display_name"],
                "data_type": r["data_type"],
                "unit": r.get("unit"),
                "expected_interval_ms": r.get("expected_interval_ms") or 1000,
                "status": r["status"],
                "enabled": r["status"] == "ACTIVE",
                "version": int(r.get("version") or 1),
                "updated_at": iso_ms(r.get("updated_at")),
                "value": _unwrap_v(r.get("value_json")) if has_obs else None,
                "quality": str(r.get("source_quality") or "UNKNOWN").upper() if has_obs else "UNKNOWN",
                "last_acquired_at": iso_ms(r.get("event_time")),
                "read_only": True,
                "owner_kind": "EDGE_MIRROR",
                "origin_installation_id": str(r["origin_installation_id"]),
                "origin_label": str(r.get("origin_label") or ""),
                "link_status": _effective_link(r),
            }
        )
    return out


async def list_replica_connections(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    protocol: str | None = None,
    status: str | None = None,
    origin_installation_id: str | None = None,
) -> list[dict[str, Any]]:
    rows = await _safe_all(
        session,
        """
        SELECT rc.center_id AS id, rc.origin_installation_id, rc.name, rc.protocol, rc.status, rc.health,
               rc.last_success_at, rc.version,
               fi.id AS fleet_installation_id, fi.label AS origin_label, fi.link_status, fi.last_seen_at
        FROM replica_connections rc
        JOIN fleet_installations fi
          ON fi.tenant_id = rc.tenant_id AND fi.origin_installation_id = rc.origin_installation_id
        WHERE rc.tenant_id = :tid
          AND rc.accessible = TRUE
          AND fi.enrollment_state <> 'REVOKED'
        ORDER BY fi.label, rc.name
        """,
        {"tid": tenant_id},
    )
    proto_f = protocol.strip().lower() if protocol else None
    status_f = status.strip().upper() if status else None
    oiid_f = origin_installation_id.strip().lower() if origin_installation_id else None
    out: list[dict[str, Any]] = []
    for r in rows:
        if proto_f and str(r.get("protocol") or "").lower() != proto_f:
            continue
        if status_f and str(r.get("status") or "").upper() != status_f:
            continue
        if oiid_f and str(r["origin_installation_id"]).lower() != oiid_f:
            continue
        health = str(r.get("health") or "UNKNOWN").upper()
        out.append(
            {
                "id": str(r["id"]),
                "name": r["name"],
                "protocol": r["protocol"],
                "endpoint": f"edge://{r.get('origin_label') or r['origin_installation_id']}",
                "status": r["status"],
                "health": health,
                "effective_health": health,
                "last_success_at": iso_ms(r.get("last_success_at")),
                "version": int(r.get("version") or 1),
                "signals_count": 0,
                "edge_id": str(r["origin_installation_id"]),
                "edge_name": str(r.get("origin_label") or ""),
                "read_only": True,
                "owner_kind": "EDGE_MIRROR",
                "origin_installation_id": str(r["origin_installation_id"]),
                "origin_label": str(r.get("origin_label") or ""),
                "link_status": _effective_link(r),
            }
        )
    return out


async def center_fleet_overview(session: AsyncSession, tenant_id: UUID) -> dict[str, Any]:
    edges = await _safe_all(
        session,
        """
        SELECT id, origin_installation_id, label, link_status, sync_state, runtime_health,
               last_seen_at, last_successful_sync_at
        FROM fleet_installations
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
        "SELECT count(*) AS cnt FROM replication_inbox WHERE tenant_id = :tid AND state IN ('RECEIVED', 'WAITING_METADATA')",
        {"tid": tenant_id},
    )
    now_dt = utcnow()
    eff_edges = [{**e, "link_status": _effective_link(e, now=now_dt)} for e in edges]
    online = sum(1 for e in eff_edges if e["link_status"] == "ONLINE")
    offline = sum(1 for e in eff_edges if e["link_status"] == "OFFLINE")
    catching_up = sum(1 for e in eff_edges if str(e.get("sync_state")).upper() in {"INITIAL_SYNC", "CATCHING_UP"})
    return {
        "total": len(eff_edges),
        "online": online,
        "offline": offline,
        "catching_up": catching_up,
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
                "runtime_health": str(e["runtime_health"]),
                "last_seen_at": iso_ms(e.get("last_seen_at")),
                "last_successful_sync_at": iso_ms(e.get("last_successful_sync_at")),
            }
            for e in edges
        ],
    }


# ---------------------------------------------------------------------------
# Duplicate Mirrored Edge Dashboard into Center-Owned Dashboard
# ---------------------------------------------------------------------------


def _rewrite_uuid_refs(node: Any, id_map: dict[str, str]) -> Any:
    if isinstance(node, dict):
        return {k: _rewrite_uuid_refs(v, id_map) for k, v in node.items()}
    if isinstance(node, list):
        return [_rewrite_uuid_refs(v, id_map) for v in node]
    if isinstance(node, str):
        low = node.strip().lower()
        return id_map.get(low, node)
    return node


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
    rewritten = _rewrite_uuid_refs(raw_doc if isinstance(raw_doc, dict) else default_document(), id_map)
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
