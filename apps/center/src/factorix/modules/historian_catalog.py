"""Historian source picker grouped by machine (plan §8.3 "Source Explorer", WS-D request).

One read model for the Historian picker: every Factory Model resource that owns data, with
* its signals (live quality + freshness from ``latest_signal_state``),
* the fields of its Data Models (last value of the latest body, model freshness),
* the user subtables recording those fields (``storage_bindings``).

Every item carries the Historian series ``token`` accepted by ``POST /api/v1/historian/query``
(``<signal uuid>``, ``mod:<model uuid>:<field path>``, ``subtable:<db>.<table>:<column>``), so the UI
never builds identifiers itself. Quality is reported as stored; nothing is defaulted to GOOD.
"""

from __future__ import annotations

from datetime import datetime
import json
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.live.freshness_service import FreshnessService, freshness_service
from factorix.application.replication.adapters import load_replica_catalog_groups
from factorix.modules import storage_bindings as SB
from factorix.modules.common import fetch_all, iso_ms, utcnow

UNASSIGNED = "unassigned"


def _freshness(
    last: datetime | None,
    interval_ms: int | None,
    now: datetime,
    *,
    signal_id: Any = None,
    job_interval_ms: int | None = None,
    connection_id: Any = None,
    service: FreshnessService | None = None,
) -> str:
    """Badge ``NO_DATA | FRESH | DELAYED | STALE`` from ``FreshnessService`` (R2-E C1 / CT-10): the job
    interval is the fallback of the signal interval, and pipeline evidence separates DELAYED from STALE."""
    return (service or freshness_service()).classify(
        signal_id=signal_id, last_acquired_at=last, now=now, expected_interval_ms=interval_ms,
        job_interval_ms=job_interval_ms, connection_id=connection_id,
    )


def _value_of(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return raw
    return raw.get("v") if isinstance(raw, dict) else raw


async def sources_by_machine(session: AsyncSession, tenant_id: UUID, *, search: str | None = None,
                             kinds: set[str] | None = None) -> dict[str, Any]:
    kinds = kinds or {"signal", "model_field", "subtable"}
    needle = (search or "").strip().lower()
    now = utcnow()
    resources = await SB.load_resource_index(session, tenant_id)
    groups: dict[str, dict[str, Any]] = {}

    def group_of(resource_id: str | None) -> dict[str, Any]:
        rid = resource_id if resource_id in resources else UNASSIGNED
        g = groups.get(rid)
        if g is None:
            ctx = SB.resource_context(resources, rid if rid != UNASSIGNED else None)
            res_obj = ctx["resource"] or {"id": None, "name": "Unassigned", "code": "", "type_key": ""}
            g = groups[rid] = {
                "resource": res_obj,
                "path": [a["name"] for a in reversed(ctx["ancestors"])],
                "ancestors": ctx["ancestors"],
                "signals": [], "models": [], "subtables": [],
            }
            res_meta = resources.get(rid) if rid != UNASSIGNED else None
            if isinstance(res_meta, dict) and (res_meta.get("read_only") or res_meta.get("origin_installation_id")):
                for key in ("read_only", "origin_installation_id", "origin_label", "link_status"):
                    if key in res_meta:
                        g[key] = res_meta[key]
                        if g["resource"].get("id"):
                            g["resource"] = {**g["resource"], key: res_meta[key]}
        return g

    def match(*texts: Any) -> bool:
        return not needle or any(needle in str(t or "").lower() for t in texts)

    if "signal" in kinds:
        rows = await fetch_all(
            session,
            """
            SELECT s.id, s.key, s.display_name, s.data_type, s.unit, s.resource_id, s.expected_interval_ms,
                   l.quality, l.last_acquired_at, l.value_json, nb.connection_id, nb.job_interval_ms
            FROM signal_definitions s
            LEFT JOIN latest_signal_state l ON l.tenant_id = s.tenant_id AND l.signal_id = s.id
            LEFT JOIN LATERAL (
                SELECT j.connection_id, j.interval_ms AS job_interval_ms
                FROM signal_bindings b
                JOIN source_fields f ON f.id = b.source_field_id
                JOIN acquisition_jobs j ON j.id = f.acquisition_job_id
                WHERE b.signal_id = s.id AND b.valid_to IS NULL
                ORDER BY b.enabled DESC, b.valid_from DESC
                LIMIT 1
            ) nb ON TRUE
            WHERE s.tenant_id = :tenant_id AND s.status = 'ACTIVE'
            ORDER BY s.key
            """,
            {"tenant_id": tenant_id},
        )
        for r in rows:
            rid = str(r["resource_id"]) if r.get("resource_id") else None
            g = group_of(rid)
            if not match(r["key"], r.get("display_name"), g["resource"]["name"], g["resource"]["code"]):
                continue
            g["signals"].append({
                "kind": "signal", "token": str(r["id"]), "key": r["key"], "label": r.get("display_name") or r["key"],
                "value_type": r.get("data_type"), "unit": r.get("unit"),
                "quality": (str(r["quality"]).upper() if r.get("quality") else None),
                "freshness": _freshness(
                    r.get("last_acquired_at"), r.get("expected_interval_ms"), now, signal_id=r["id"],
                    job_interval_ms=r.get("job_interval_ms"), connection_id=r.get("connection_id"),
                ),
                "last_value": _value_of(r.get("value_json")),
                "last_at": iso_ms(r["last_acquired_at"]) if r.get("last_acquired_at") else None,
            })

    recorded = await fetch_all(
        session,
        """
        SELECT b.model_id, b.model_field_path, b.signal_id, b.physical_db, b.physical_subtable, b.target_column,
               o.display_name, o.status
        FROM storage_bindings b
        JOIN storage_objects o ON o.tenant_id = b.tenant_id AND o.object_type = 'subtable'
         AND o.physical_db = b.physical_db AND o.physical_name = b.physical_subtable AND o.status <> 'PURGED'
        WHERE b.tenant_id = :tenant_id AND b.status = 'ACTIVE'
        """,
        {"tenant_id": tenant_id},
    )
    by_field = {(str(r["model_id"]), SB.normalize_field_path(r["model_field_path"])): r for r in recorded if r.get("model_id")}

    model_resource: dict[str, str | None] = {}
    if "model_field" in kinds or "subtable" in kinds:
        signal_resources = await SB.signal_resource_map(session, tenant_id)
        models = await fetch_all(
            session,
            """
            SELECT m.id, m.display_name, m.resource_id, m.spec_json, m.sample_ms, m.state, s.body_text, s.sampled_at, s.error_count
            FROM output_groups m LEFT JOIN model_state s ON s.group_id = m.id
            WHERE m.tenant_id = :tenant_id AND m.status = 'ACTIVE'
            ORDER BY m.display_name
            """,
            {"tenant_id": tenant_id},
        )
        for m in models:
            mid = str(m["id"])
            rid = str(m["resource_id"]) if m.get("resource_id") else SB.model_resource_id(m.get("spec_json"), resources, signal_resources)
            model_resource[mid] = rid
            if "model_field" not in kinds:
                continue
            g = group_of(rid)
            try:
                body = json.loads(m["body_text"]) if m.get("body_text") else None
            except ValueError:
                body = None
            fresh = _freshness(m.get("sampled_at"), m.get("sample_ms"), now)
            fields = []
            for leaf in SB.model_leaf_fields(m.get("spec_json"), include_generated=True):
                if not match(leaf["path"], m["display_name"], g["resource"]["name"], g["resource"]["code"]):
                    continue
                found, value = SB.extract_field(body, leaf["path"]) if body is not None else (False, None)
                rec = by_field.get((mid, leaf["path"]))
                fields.append({
                    "kind": "model_field", "token": f"mod:{mid}:{leaf['path']}", "key": leaf["key"],
                    "field_path": leaf["path"], "label": f"{m['display_name']} · {leaf['path']}",
                    "value_type": leaf["value_type"], "is_timestamp": leaf["is_timestamp"],
                    "unit": leaf.get("unit"),
                    "freshness": fresh, "model_state": m.get("state"),
                    "quality": "BAD" if int(m.get("error_count") or 0) else ("GOOD" if m.get("sampled_at") else None),
                    "last_value": value if found else None, "has_last_value": bool(found),
                    "last_at": iso_ms(m["sampled_at"]) if m.get("sampled_at") else None,
                    "recorded_in": {"token": f"subtable:{rec['physical_db']}.{rec['physical_subtable']}:{rec['target_column']}",
                                    "status": rec["status"]} if rec else None,
                })
            if fields:
                g["models"].append({"model_id": mid, "name": m["display_name"], "state": m.get("state"),
                                    "freshness": fresh, "fields": fields})

    if "subtable" in kinds:
        sig_res = {}
        if any(r.get("signal_id") for r in recorded):
            sig_res = await SB.signal_resource_map(session, tenant_id)
        for r in recorded:
            rid = model_resource.get(str(r["model_id"])) if r.get("model_id") else sig_res.get(str(r["signal_id"]).lower())
            g = group_of(rid)
            label = r.get("display_name") or r["physical_subtable"]
            if not match(label, r["physical_subtable"], g["resource"]["name"], g["resource"]["code"]):
                continue
            g["subtables"].append({
                "kind": "subtable", "token": f"subtable:{r['physical_db']}.{r['physical_subtable']}:{r['target_column']}",
                "label": label, "database": r["physical_db"], "subtable": r["physical_subtable"],
                "column": r["target_column"], "recording": r["status"],
                "source": f"mod:{r['model_id']}:{r['model_field_path']}" if r.get("model_id") else str(r.get("signal_id")),
            })

    items = [g for g in groups.values() if g["signals"] or g["models"] or g["subtables"]]
    replica_groups = await load_replica_catalog_groups(
        session,
        tenant_id,
        search=search,
        kinds=kinds,
        now=now,
        base_resources=resources,
    )
    by_rid: dict[str, dict[str, Any]] = {}
    for g in items:
        rid = g["resource"].get("id")
        if rid:
            by_rid[str(rid).lower()] = g
    for rep in replica_groups:
        rid = rep["resource"].get("id")
        existing = by_rid.get(str(rid).lower()) if rid else None
        if existing is None:
            items.append(rep)
            if rid:
                by_rid[str(rid).lower()] = rep
            continue
        # A local subtable may be bound to a mirrored Edge signal/model on the same resource id:
        # merge the replica signals/models into that group instead of listing the resource twice.
        seen_signals = {str(s.get("token")).lower() for s in existing["signals"]}
        for s in rep.get("signals") or []:
            if str(s.get("token")).lower() not in seen_signals:
                existing["signals"].append(s)
                seen_signals.add(str(s.get("token")).lower())
        seen_models = {str(m.get("model_id") or m.get("id") or "").lower() for m in existing["models"]}
        for m in rep.get("models") or []:
            mid = str(m.get("model_id") or m.get("id") or "").lower()
            if mid and mid not in seen_models:
                existing["models"].append(m)
                seen_models.add(mid)
            elif mid:
                for old in existing["models"]:
                    if str(old.get("model_id") or old.get("id") or "").lower() == mid:
                        seen_fields = {str(f.get("field_path") or f.get("path") or "").lower() for f in old.get("fields") or []}
                        for f in m.get("fields") or []:
                            fp = str(f.get("field_path") or f.get("path") or "").lower()
                            if fp not in seen_fields:
                                old.setdefault("fields", []).append(f)
                                seen_fields.add(fp)
                        break
        seen_subtables = {str(s.get("token")).lower() for s in existing["subtables"]}
        for st in rep.get("subtables") or []:
            if str(st.get("token")).lower() not in seen_subtables:
                existing["subtables"].append(st)
                seen_subtables.add(str(st.get("token")).lower())
        if rep.get("read_only"):
            existing["read_only"] = True
            existing["resource"] = {**existing["resource"], **{
                k: rep[k] for k in ("read_only", "origin_installation_id", "origin_label", "link_status") if k in rep
            }}
            for k in ("origin_installation_id", "origin_label", "link_status"):
                if k in rep and k not in existing:
                    existing[k] = rep[k]
    items.sort(key=lambda g: (g["resource"]["id"] is None, " / ".join(g["path"]), g["resource"]["name"]))
    return {
        "items": items,
        "total_groups": len(items),
        "total_series": sum(len(g["signals"]) + sum(len(m["fields"]) for m in g["models"]) + len(g["subtables"]) for g in items),
        "observed_at": iso_ms(now),
    }
