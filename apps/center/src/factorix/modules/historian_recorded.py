"""Recorded tables for the Historian picker: server-side search and paging (R2-03), and "where is this
raw signal recorded" hints (R2-17).

PostgreSQL only (registry + bindings + Factory Model), no TDengine call, so it is cheap for any number of
tables. One item per bound value column of a user subtable (the token the Historian query accepts:
``subtable:<db>.<table>:<column>``). FactoriX system tables (``op_*`` / ``ms_*``) are the raw store and are
never listed here.

The machine of an item is, strongest first: the subtable tag whose value is a *machine* of the Factory
Model, the Data Model's machine (``output_groups.resource_id`` or derived from its rules, same as the
picker), the bound signal's resource. Nothing is guessed when none of them is known.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.modules import storage_bindings as SB
from factorix.modules.common import fetch_all, iso_ms, utcnow
from factorix.modules.model_field_units import LOCAL_FIELD_UNIT
from factorix.modules.storage_objects import friendly_system_display_name, is_system_stable

MAX_PAGE_SIZE = 500


def _json(raw: Any, default: Any) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return default
    return raw if raw is not None else default


def _tag_map(raw: Any) -> dict[str, Any]:
    tags = _json(raw, {})
    if isinstance(tags, list):  # [{name, value}] as some wizard payloads store it
        return {str(t.get("name")): t.get("value") for t in tags if isinstance(t, dict) and t.get("name")}
    return dict(tags) if isinstance(tags, dict) else {}


# Use only the exact, active model identity behind the binding. Replica units
# must come from the shared catalog and never from an unrelated local model.
_MODEL_UNITS = """
        LEFT JOIN output_groups g ON g.tenant_id=b.tenant_id AND g.id=b.model_id
        LEFT JOIN integration_model_fields i ON i.tenant_id=g.tenant_id AND i.model_id=g.id AND NOT i.replica
          AND g.status='ACTIVE' AND b.source_kind='model_field'
          AND COALESCE(b.policy_config_json->>'source_origin','LOCAL')='LOCAL'
          AND b.canonical_source_id=concat('mod:',g.id::text,chr(58),b.model_field_path)
          AND i.active AND i.schema_revision=g.version AND i.field_path=b.model_field_path
        LEFT JOIN integration_model_fields mi ON mi.tenant_id=rm.tenant_id AND mi.model_id=rm.center_id
          AND mi.active AND mi.replica AND mi.schema_revision=rm.revision AND mi.field_path=b.model_field_path
          AND rm.accessible AND rm.status IN ('RUNNING','PAUSED','ACTIVE')
          AND b.policy_config_json->>'origin_installation_id'=rm.origin_installation_id::text
"""
_BOUND_UNIT = (
    "CASE WHEN b.source_kind='signal' THEN COALESCE(s.unit, rs.unit) "
    "WHEN b.source_kind='model_field' THEN COALESCE(" + LOCAL_FIELD_UNIT + ", mi.unit) END"
)


async def _rows(session: AsyncSession, tenant_id: UUID) -> list[dict[str, Any]]:
    rows = await fetch_all(
        session,
        """
        SELECT b.id AS binding_id, b.source_kind, b.canonical_source_id, b.policy_config_json->>'source_origin' AS source_origin,
               COALESCE(b.model_id, rm.center_id) AS model_id, b.model_field_path,
               COALESCE(b.signal_id, rs.center_id) AS signal_id, b.target_column,
               b.status AS binding_status, b.source_data_type,
               b.policy_config_json, o.recording_json, s.raw_inherit, s.raw_policy_changed_at,
               o.physical_db, o.physical_name, o.parent_name, o.display_name, o.status AS object_status, o.tags_json,
               COALESCE(g.display_name, rm.name) AS model_name,
               COALESCE(g.resource_id, rm.mapped_resource_id) AS model_resource_id,
               COALESCE(g.spec_json, rm.safe_spec_json) AS spec_json,
               COALESCE(s.key, rs.key) AS signal_key,
               COALESCE(s.resource_id, rs.mapped_resource_id) AS signal_resource_id,
               """ + _BOUND_UNIT + """ AS unit,
               rm.center_id AS replica_model_id, rs.center_id AS replica_signal_id,
               COALESCE(rm.origin_installation_id, rs.origin_installation_id) AS origin_installation_id,
               COALESCE(fim.label, fis.label) AS origin_label
        FROM storage_bindings b
        JOIN storage_objects o ON o.tenant_id = b.tenant_id AND o.object_type = 'subtable'
         AND o.physical_db = b.physical_db AND o.physical_name = b.physical_subtable AND o.status <> 'PURGED'
        LEFT JOIN signal_definitions s ON s.id=b.signal_id AND s.tenant_id=b.tenant_id
        LEFT JOIN replica_models rm ON rm.tenant_id=b.tenant_id AND b.model_id IS NULL
          AND b.policy_config_json->>'source_origin'='REPLICA'
          AND b.canonical_source_id=concat('mod:',rm.center_id::text,chr(58),b.model_field_path)
        LEFT JOIN replica_signals rs ON rs.tenant_id=b.tenant_id AND b.signal_id IS NULL
          AND b.policy_config_json->>'source_origin'='REPLICA'
          AND b.canonical_source_id=concat('sig:',rs.center_id::text)
        """ + _MODEL_UNITS + """
        LEFT JOIN fleet_installations fim ON fim.tenant_id = b.tenant_id
         AND fim.origin_installation_id = rm.origin_installation_id
        LEFT JOIN fleet_installations fis ON fis.tenant_id = b.tenant_id
         AND fis.origin_installation_id = rs.origin_installation_id
        WHERE b.tenant_id = :tenant_id AND b.status <> 'RETIRED'
        ORDER BY o.physical_name, b.target_column
        """,
        {"tenant_id": tenant_id},
    )
    return await SB.visible_recording_rows(session, tenant_id, rows)


async def subtable_column_units(
    session: AsyncSession, tenant_id: UUID, database: str, subtable: str, column: str | None,
) -> dict[str, str]:
    """Unit metadata of exact registered bindings, by physical target column.

    Call only after the normal database and mirror-target authorization. In particular a
    table-only Historian token must use the unit of the column actually resolved by DESCRIBE,
    not the first registered binding or a same-named signal.
    """
    sql = """
        SELECT b.target_column,
               """ + _BOUND_UNIT + """ AS unit
        FROM storage_bindings b
        JOIN storage_objects o ON o.tenant_id=b.tenant_id AND o.id=b.subtable_id
          AND o.object_type='subtable' AND o.physical_db=b.physical_db
          AND o.physical_name=b.physical_subtable AND o.status <> 'PURGED'
        LEFT JOIN signal_definitions s ON s.tenant_id=b.tenant_id AND s.id=b.signal_id
          AND b.canonical_source_id=concat('sig:',s.id::text)
          AND COALESCE(b.policy_config_json->>'source_origin','LOCAL')='LOCAL'
        LEFT JOIN replica_signals rs ON rs.tenant_id=b.tenant_id AND b.signal_id IS NULL
          AND b.canonical_source_id=concat('sig:',rs.center_id::text)
          AND b.policy_config_json->>'source_origin'='REPLICA'
          AND b.policy_config_json->>'origin_installation_id'=rs.origin_installation_id::text
          AND rs.accessible AND rs.status='ACTIVE'
        LEFT JOIN replica_models rm ON rm.tenant_id=b.tenant_id AND b.model_id IS NULL
          AND b.policy_config_json->>'source_origin'='REPLICA'
          AND b.canonical_source_id=concat('mod:',rm.center_id::text,chr(58),b.model_field_path)
        """ + _MODEL_UNITS + """
        WHERE b.tenant_id=:tid AND b.physical_db=:db AND b.physical_subtable=:sub
          AND b.status IN ('ACTIVE','PAUSED')
          AND (CAST(:column AS text) IS NULL OR b.target_column=:column)
    """
    params = {"tid": tenant_id, "db": database, "sub": subtable, "column": column}
    try:
        if hasattr(session, "begin_nested"):
            async with session.begin_nested():
                rows = await fetch_all(session, sql, params)
        else:
            rows = await fetch_all(session, sql, params)
    except SQLAlchemyError:
        # Optional unit metadata must not block reads of the physical history itself.
        return {}

    seen: set[str] = set()
    units: dict[str, str] = {}
    for row in rows:
        target = str(row["target_column"])
        if target in seen:
            units.pop(target, None)
        elif isinstance(row.get("unit"), str) and row["unit"].strip():
            units[target] = row["unit"].strip()
        seen.add(target)
    return units


def _machine_of(r: dict[str, Any], resources: dict[str, dict[str, Any]], signal_res: dict[str, str],
                model_cache: dict[str, str | None]) -> str | None:
    def is_machine(rid: str | None) -> bool:
        return bool(rid) and rid in resources and "machine" in resources[rid]["type_key"].lower()

    for value in _tag_map(r.get("tags_json")).values():
        rid = str(value) if value is not None else None
        if is_machine(rid):
            return rid
    if r.get("model_id"):
        mid = str(r["model_id"])
        if mid not in model_cache:
            rid = str(r["model_resource_id"]) if r.get("model_resource_id") else None
            model_cache[mid] = rid if is_machine(rid) else SB.model_resource_id(r.get("spec_json"), resources, signal_res)
        if model_cache[mid]:
            return model_cache[mid]
    if r.get("signal_resource_id"):
        return str(r["signal_resource_id"])
    return None


def _origin_fields(r: dict[str, Any]) -> dict[str, Any]:
    replica = bool(r.get("replica_model_id") or r.get("replica_signal_id"))
    if not replica and not r.get("origin_installation_id") and not r.get("origin_label"):
        return {}
    origin_id = str(r["origin_installation_id"]) if r.get("origin_installation_id") else None
    origin_label = str(r.get("origin_label") or "") or origin_id
    return {
        "source_origin": "REPLICA" if replica else "LOCAL",
        "read_only": bool(replica),
        "origin_installation_id": origin_id,
        "origin_label": origin_label,
        "provenance": {
            "owner_kind": "EDGE_MIRROR" if replica else "LOCAL",
            "origin_installation_id": origin_id,
            "origin_label": origin_label,
            "effective_mode": "LATEST",
            "note": ("Recorded on Center from a mirrored Edge source. Replicated history follows the "
                     "Edge replication policy (LATEST = latest snapshot only)." if replica else None),
        } if replica else None,
    }


def _item(r: dict[str, Any], machine: dict[str, Any] | None) -> dict[str, Any]:
    db, name, col = r["physical_db"], r["physical_name"], r["target_column"]
    source = (f"mod:{r['model_id']}:{SB.normalize_field_path(r.get('model_field_path'))}" if r.get("model_id")
              else (str(r["signal_id"]) if r.get("signal_id") else None))
    label = r.get("display_name") or name
    item = {
        "kind": "subtable",
        "token": f"subtable:{db}.{name}:{col}",
        "label": label,
        "database": db,
        "subtable": name,
        "stable": r.get("parent_name"),
        "column": col,
        "value_type": r.get("source_data_type"),
        "unit": r.get("unit"),
        "recording": r.get("object_status"),
        "binding_status": r.get("binding_status"),
        "source": source,
        "source_kind": r.get("source_kind"),
        "model_id": str(r["model_id"]) if r.get("model_id") else None,
        "model_name": r.get("model_name"),
        "field_path": SB.normalize_field_path(r.get("model_field_path")) if r.get("model_field_path") else None,
        "signal_id": str(r["signal_id"]) if r.get("signal_id") else None,
        "signal_key": r.get("signal_key"),
        "machine": machine,
    }
    origin = _origin_fields(r)
    if origin:
        item.update(origin)
    return item


async def recorded_items(
    session: AsyncSession, tenant_id: UUID, *, include_policy: bool = False,
) -> list[dict[str, Any]]:
    rows = await _rows(session, tenant_id)
    if not rows:
        return []
    resources = await SB.load_resource_index(session, tenant_id)
    signal_res = await SB.signal_resource_map(session, tenant_id)
    model_cache: dict[str, str | None] = {}
    out = []
    for r in rows:
        rid = _machine_of(r, resources, signal_res, model_cache)
        res = resources.get(rid) if rid else None
        machine = {"id": res["id"], "name": res["name"], "code": res["code"], "type_key": res["type_key"]} if res else None
        item = _item(r, machine)
        if include_policy:
            cfg = _json(r.get("policy_config_json"), {})
            rec = _json(r.get("recording_json"), {})
            item.update(
                mode=cfg.get("mode") or rec.get("mode"),
                interval_ms=cfg.get("interval_ms") or rec.get("interval_ms"),
                raw_inherit=r.get("raw_inherit"),
                raw_changed_at=iso_ms(r["raw_policy_changed_at"]) if r.get("raw_policy_changed_at") else None,
            )
        out.append(item)
    return out


async def _declared_objects(session: AsyncSession, tenant_id: UUID) -> dict[str, list[dict[str, Any]]]:
    """Registered databases / stables / subtables (``storage_objects``), grouped by kind."""
    rows = await fetch_all(
        session,
        """
        SELECT object_type, physical_db, physical_name, parent_name, display_name, status
        FROM storage_objects
        WHERE tenant_id = :tenant_id AND object_type IN ('database', 'stable', 'subtable') AND status <> 'PURGED'
        ORDER BY physical_db, physical_name
        """,
        {"tenant_id": tenant_id},
    )
    out: dict[str, list[dict[str, Any]]] = {"database": [], "stable": [], "subtable": []}
    for r in rows:
        out.setdefault(str(r.get("object_type") or ""), []).append(dict(r))
    return out


def _source_label(row: dict[str, Any]) -> str:
    """What feeds a recorded column: the Data Model field, else the signal key (never a machine)."""
    if row.get("model_id"):
        name = str(row.get("model_name") or "model")
        return f"{name} · {SB.normalize_field_path(row.get('model_field_path'))}"
    if row.get("signal_key"):
        return str(row["signal_key"])
    if row.get("signal_id"):
        return str(row["signal_id"])
    return ""


def _column_entry(row: dict[str, Any]) -> dict[str, Any]:
    """One recorded value column, with the Historian series token the browser plots."""
    db, name, col = str(row["physical_db"]), str(row["physical_name"]), str(row["target_column"])
    entry = {
        "column": col,
        "token": f"subtable:{db}.{name}:{col}",
        "value_type": row.get("source_data_type"),
        "unit": row.get("unit"),
        "source_label": _source_label(row),
        "binding_status": row.get("binding_status"),
    }
    origin = _origin_fields(row)
    if origin:
        entry.update(origin)
    return entry


async def database_tree(session: AsyncSession, tenant_id: UUID, *, include_system: bool = False) -> dict[str, Any]:
    """``database -> stable -> subtable -> bound column`` tree of the recorded storage.

    Built from the storage metadata only (``storage_objects`` + ``storage_bindings``): no TDengine call and
    nothing derived from the Factory Model, so a Data Model or a machine never appears here and the same
    table is listed once. Every column carries its Historian series token
    ``subtable:<db>.<subtable>:<column>``. System tables (``op_*`` / ``ms_*``) are the raw store and are
    hidden unless ``include_system`` is set.
    """
    declared = await _declared_objects(session, tenant_id)
    bindings = await _rows(session, tenant_id)

    columns_of: dict[tuple[str, str], list[dict[str, Any]]] = {}
    binding_of: dict[tuple[str, str], dict[str, Any]] = {}
    for r in bindings:
        key = (str(r["physical_db"]), str(r["physical_name"]))
        columns_of.setdefault(key, []).append(_column_entry(r))
        binding_of.setdefault(key, r)

    dbs: dict[str, dict[str, Any]] = {}

    def database_entry(name: str) -> dict[str, Any]:
        entry = dbs.get(name)
        if entry is None:
            entry = dbs[name] = {
                "database": name,
                "display_name": friendly_system_display_name("database", name),
                "stables": [],
            }
        return entry

    for row in declared["database"]:
        entry = database_entry(str(row["physical_name"]))
        if row.get("display_name"):
            entry["display_name"] = str(row["display_name"])

    stable_display = {
        (str(r["physical_db"]), str(r["physical_name"])): str(r.get("display_name") or "")
        for r in declared["stable"]
    }

    subtables: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in declared["subtable"]:
        db, name = str(row["physical_db"]), str(row["physical_name"])
        subtables[(db, str(row.get("parent_name") or ""), name)] = {
            "subtable": name,
            "display_name": str(row.get("display_name") or name),
            "recording_status": str(row.get("status") or "ACTIVE").upper(),
            "columns": sorted(columns_of.get((db, name), []), key=lambda c: c["column"]),
        }
    for (db, name), columns in columns_of.items():  # recorded but not registered: still visible
        binding = binding_of.get((db, name)) or {}
        key = (db, str(binding.get("parent_name") or ""), name)
        if key not in subtables:
            subtables[key] = {
                "subtable": name,
                "display_name": str(binding.get("display_name") or name),
                "recording_status": str(binding.get("object_status") or "ACTIVE").upper(),
                "columns": sorted(columns, key=lambda c: c["column"]),
            }

    stables: dict[tuple[str, str], dict[str, Any]] = {}
    for (db, stable, _name), sub in sorted(subtables.items()):
        if not include_system and is_system_stable(stable):
            continue
        key = (db, stable)
        entry = stables.get(key)
        if entry is None:
            entry = stables[key] = {
                "stable": stable,
                "display_name": stable_display.get(key) or friendly_system_display_name("stable", stable),
                "is_system": is_system_stable(stable),
                "subtables": [],
            }
        entry["subtables"].append(sub)

    for (db, _stable), entry in stables.items():
        database_entry(db)["stables"].append(entry)

    for entry in dbs.values():
        entry["stables"].sort(key=lambda s: (s["display_name"].lower(), s["stable"]))
        for stable in entry["stables"]:
            stable["subtables"].sort(key=lambda s: (s["display_name"].lower(), s["subtable"]))
    return {"databases": sorted(dbs.values(), key=lambda d: (d["display_name"].lower(), d["database"]))}


def _matches(item: dict[str, Any], q: str) -> bool:
    hay = " ".join(str(v) for v in (
        item["subtable"], item["label"], item["stable"], item["column"], item["field_path"], item["model_name"],
        item["signal_key"], (item["machine"] or {}).get("name"), (item["machine"] or {}).get("code"),
    ) if v).lower()
    return all(part in hay for part in q.lower().split())


async def search_recorded(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    q: str | None = None,
    machine_id: str | None = None,
    stable: str | None = None,
    database: str | None = None,
    page: int = 1,
    page_size: int = 100,
) -> dict[str, Any]:
    """Paged, searchable list of recorded series (every term of ``q`` must match one of: table name,
    display name, supertable, column, field path, model name, signal key, machine name / code).
    ``machines`` counts the filtered items per machine (for the tree badges)."""
    page = max(1, int(page))
    page_size = min(max(1, int(page_size)), MAX_PAGE_SIZE)
    items = await recorded_items(session, tenant_id)
    if q and q.strip():
        items = [i for i in items if _matches(i, q.strip())]
    if machine_id:
        if machine_id == "none":
            items = [i for i in items if not i["machine"]]
        else:
            items = [i for i in items if (i["machine"] or {}).get("id") == machine_id]
    if stable:
        items = [i for i in items if i["stable"] == stable or f"{i['database']}.{i['stable']}" == stable]
    if database:
        items = [i for i in items if i["database"] == database]
    items.sort(key=lambda i: ((i["machine"] or {}).get("name") or "￿", i["subtable"], i["column"]))
    machines: dict[str, dict[str, Any]] = {}
    for i in items:
        m = i["machine"] or {"id": None, "name": None}
        key = m["id"] or "none"
        machines.setdefault(key, {"id": m["id"], "name": m["name"], "count": 0})["count"] += 1
    start = (page - 1) * page_size
    return {
        "items": items[start:start + page_size],
        "total": len(items),
        "page": page,
        "page_size": page_size,
        "has_more": start + page_size < len(items),
        "machines": sorted(machines.values(), key=lambda m: (m["name"] is None, m["name"] or "")),
        "observed_at": iso_ms(utcnow()),
    }


async def direct_signal_targets(
    session: AsyncSession, tenant_id: UUID, signal_ids: list[UUID],
) -> dict[UUID, list[dict[str, Any]]]:
    """Return only direct local recordings. Never infer a signal from a model expression."""
    if not signal_ids:
        return {}
    rows = await fetch_all(session, """
        SELECT b.signal_id, b.physical_db, b.physical_subtable, b.target_column,
               o.display_name, o.status,
               EXISTS (SELECT 1 FROM storage_physical_registry p
                       WHERE p.tenant_id=b.tenant_id AND p.signal_id=b.signal_id
                         AND p.tier='MANAGED' AND p.status IN ('ACTIVE','PAUSED')) AS has_legacy
        FROM storage_bindings b
        JOIN storage_objects o ON o.tenant_id=b.tenant_id AND o.id=b.subtable_id
          AND o.object_type='subtable' AND o.physical_name=b.physical_subtable
          AND o.physical_db=b.physical_db AND o.status IN ('ACTIVE','PAUSED')
        JOIN signal_definitions s ON s.tenant_id=b.tenant_id AND s.id=b.signal_id AND s.status='ACTIVE'
        WHERE b.tenant_id=:tid AND b.source_kind='signal' AND b.status IN ('ACTIVE','PAUSED')
          AND b.signal_id=ANY(CAST(:ids AS uuid[]))
          AND b.canonical_source_id=concat('sig:',s.id::text)
          AND b.policy_config_json->>'source_origin' IS DISTINCT FROM 'REPLICA'
        ORDER BY b.physical_db, b.physical_subtable, b.target_column
    """, {"tid": tenant_id, "ids": signal_ids})
    out: dict[UUID, list[dict[str, Any]]] = {}
    for r in rows:
        db, table, col = r["physical_db"], r["physical_subtable"], r["target_column"]
        out.setdefault(r["signal_id"], []).append({
            "database": db, "subtable": table, "column": col, "token": f"subtable:{db}.{table}:{col}",
            "label": r["display_name"] or table, "recording": r["status"], "has_legacy": r["has_legacy"],
        })
    return out


async def recorded_for_signals(session: AsyncSession, tenant_id: UUID, signal_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    """``signal id -> recorded series`` that store it: bound directly, or through a Data Model field that
    maps exactly that signal (R2-17: "Recorded as other_asset_speed")."""
    wanted = {str(s).lower() for s in signal_ids if s}
    if not wanted:
        return {}
    rows = await _rows(session, tenant_id)
    out: dict[str, list[dict[str, Any]]] = {}
    maps: dict[str, dict[str, str]] = {}
    for r in rows:
        sid = str(r["signal_id"]).lower() if r.get("signal_id") else None
        if sid is None and r.get("model_id"):
            mid = str(r["model_id"])
            if mid not in maps:
                maps[mid] = SB.mapping_signals(r.get("spec_json"))
            sid = maps[mid].get(SB.normalize_field_path(r.get("model_field_path")))
        if sid in wanted:
            out.setdefault(sid, []).append({
                "token": f"subtable:{r['physical_db']}.{r['physical_name']}:{r['target_column']}",
                "label": r.get("display_name") or r["physical_name"], "recording": r.get("object_status"),
            })
    return out
