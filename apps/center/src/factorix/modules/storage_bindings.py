"""Unified Source Discovery and Binding Validation Service.

Provides a unified discovery layer across:
1. Factory Hierarchy (resources -> signals & data model fields)
2. Data Collector (connections -> raw signals)
3. Data Models (output groups / models -> rule & computed fields)

Also validates source-to-column mappings, data type conversions, and
Row Assembly Policies (INDEPENDENT_EVENTS, LATEST_AS_OF_TRIGGER, TIME_BUCKET, EXACT_TIMESTAMP).
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.replication.read_access import replica_grants
from factorix.modules.common import fetch_all, fetch_one, utcnow
from factorix.modules.model_field_units import strict_units

logger = logging.getLogger(__name__)

# Supported Row Assembly Policies
ROW_ASSEMBLY_POLICIES = frozenset({
    "INDEPENDENT_EVENTS",
    "LATEST_AS_OF_TRIGGER",
    "TIME_BUCKET",
    "EXACT_TIMESTAMP",
})

# Type compatibility matrix: source_type -> set of compatible TDengine column types
TYPE_COMPATIBILITY_MAP: dict[str, set[str]] = {
    "float64": {"DOUBLE", "FLOAT", "INT", "BIGINT", "SMALLINT", "TINYINT", "VARCHAR", "NCHAR"},
    "int64": {"BIGINT", "INT", "SMALLINT", "TINYINT", "DOUBLE", "FLOAT", "VARCHAR", "NCHAR"},
    "bool": {"BOOL", "TINYINT", "INT", "VARCHAR", "NCHAR"},
    "string": {"VARCHAR", "NCHAR", "BINARY"},
    "enum": {"VARCHAR", "NCHAR", "BINARY", "INT", "TINYINT"},
    "json": {"JSON", "VARCHAR", "NCHAR", "VARBINARY"},
    "timestamp": {"TIMESTAMP", "BIGINT", "VARCHAR", "NCHAR"},
}

# Data type aliases reported by collectors, Data Models and Edge mirrors -> canonical source type.
SOURCE_TYPE_ALIASES: dict[str, str] = {
    "float32": "float64", "double": "float64", "real": "float64", "float": "float64", "number": "float64",
    "int32": "int64", "int": "int64", "integer": "int64", "bigint": "int64", "smallint": "int64",
    "boolean": "bool", "text": "string", "str": "string", "varchar": "string", "char": "string",
    "datetime": "timestamp", "date": "timestamp", "object": "json", "array": "json",
}


def normalize_source_type(source_type: Any) -> str:
    """Canonical lower-case source type (aliases such as float32/double/boolean/text resolved)."""
    raw = str(source_type or "").strip().lower()
    return SOURCE_TYPE_ALIASES.get(raw, raw)


async def _safe_fetch_all(session: AsyncSession, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    """Read mirrored/replica tables without aborting an active transaction on partial schemas."""
    if not isinstance(session, AsyncSession):
        return []
    try:
        async with session.begin_nested():
            res = await session.execute(text(sql), params)
            return [dict(r) for r in res.mappings().all()]
    except SQLAlchemyError:
        return []


@dataclass
class SourceReference:
    kind: Literal["signal", "model_field", "resource_context"]
    id: str
    name: str
    display_name: str
    data_type: str
    unit: str | None = None
    status: str = "ACTIVE"
    resource_id: str | None = None
    resource_name: str | None = None
    connection_id: str | None = None
    connection_name: str | None = None
    protocol: str | None = None
    model_id: str | None = None
    field_path: str | None = None
    expected_interval_ms: int | None = None


class StorageBindingService:
    """Discovers sources and validates bindings to physical TDengine columns."""

    async def list_sources(
        self,
        session: AsyncSession,
        tenant_id: UUID,
        view: Literal["hierarchy", "collector", "models"] = "hierarchy",
        search: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Unified endpoint returning source items based on the requested perspective."""
        if view == "hierarchy":
            return await self._get_hierarchy_view(session, tenant_id, search, limit)
        elif view == "collector":
            return await self._get_collector_view(session, tenant_id, search, limit)
        elif view == "models":
            return await self._get_models_view(session, tenant_id, search, limit)
        else:
            return {"items": [], "total": 0, "view": view}

    # ------------------------------------------------------------------
    # Perspective 1: Factory Hierarchy
    # ------------------------------------------------------------------

    async def _get_hierarchy_view(
        self,
        session: AsyncSession,
        tenant_id: UUID,
        search: str | None,
        limit: int,
    ) -> dict[str, Any]:
        """Resources organized in a tree or flat resource list with their signals/models."""
        from factorix.application.live.freshness_service import freshness_service
        from factorix.application.replication.adapters import _effective_link

        page_limit = max(1, min(500, limit))
        leaf_limit = page_limit * 10
        params = {"tid": tenant_id, "needle": (search or "").strip().lower(), "n": leaf_limit + 1}
        local_query = """
            SELECT s.id,s.resource_id,s.key,s.display_name,s.data_type,s.unit,s.status,s.expected_interval_ms,
                   l.quality,l.last_acquired_at,r.name AS resource_name,r.code AS resource_code,
                   r.parent_id,r.site_id,rt.key AS type_key
            FROM signal_definitions s
            LEFT JOIN resources r ON r.id=s.resource_id AND r.tenant_id=s.tenant_id AND r.archived_at IS NULL AND r.status='ACTIVE'
            LEFT JOIN resource_types rt ON rt.id=r.type_id
            LEFT JOIN latest_signal_state l ON l.tenant_id=s.tenant_id AND l.signal_id=s.id
            WHERE s.tenant_id=:tid AND s.status='ACTIVE' AND (s.resource_id IS NULL OR r.id IS NOT NULL)
              AND strpos(lower(concat_ws(' ',s.key,s.display_name,s.data_type,s.unit,r.name,r.code)),:needle)>0
            """
        local = await fetch_all(session, local_query + " ORDER BY s.key,s.id LIMIT :n", params)
        mirror_query = """
            SELECT rs.center_id AS id,rs.mapped_resource_id AS resource_id,rs.key,rs.display_name,rs.data_type,rs.unit,
                   rs.status,rs.expected_interval_ms,rs.origin_installation_id,fi.label AS origin_label,fi.link_status,fi.last_seen_at,
                   rl.source_quality AS quality,rl.event_time AS last_acquired_at,
                   rr.name AS resource_name,rr.code AS resource_code,rr.type_key,rr.mapped_parent_id AS parent_id
            FROM replica_signals rs
            JOIN fleet_installations fi ON fi.tenant_id=rs.tenant_id AND fi.origin_installation_id=rs.origin_installation_id
              AND fi.enrollment_state='CONFIRMED' AND fi.revoked_at IS NULL
            JOIN replica_identity_map im ON im.tenant_id=rs.tenant_id AND im.center_id=rs.center_id
              AND im.origin_installation_id=rs.origin_installation_id AND im.origin_id=rs.origin_id
              AND im.origin_tenant_id=fi.origin_tenant_id AND im.kind='signal'
            LEFT JOIN replica_resources rr ON rr.tenant_id=rs.tenant_id AND rr.center_id=rs.mapped_resource_id
              AND rr.origin_installation_id=rs.origin_installation_id AND rr.accessible AND rr.status='ACTIVE'
              AND EXISTS (SELECT 1 FROM replica_identity_map rm WHERE rm.tenant_id=rr.tenant_id AND rm.center_id=rr.center_id
                AND rm.origin_installation_id=rr.origin_installation_id AND rm.origin_id=rr.origin_id
                AND rm.origin_tenant_id=fi.origin_tenant_id AND rm.kind='resource')
            LEFT JOIN replica_latest rl ON rl.tenant_id=rs.tenant_id AND rl.mapped_source_id=rs.center_id
              AND rl.representation='signal' AND rl.origin_installation_id=rs.origin_installation_id AND rl.origin_tenant_id=fi.origin_tenant_id
            WHERE rs.tenant_id=:tid AND rs.accessible AND rs.status='ACTIVE' AND (rs.mapped_resource_id IS NULL OR rr.center_id IS NOT NULL)
              AND strpos(lower(concat_ws(' ',rs.key,rs.display_name,rs.data_type,rs.unit,rr.name,rr.code,fi.label)),:needle)>0
            """
        mirrors = await fetch_all(session, mirror_query + " ORDER BY rs.key,rs.center_id LIMIT :n", params)
        grants = await replica_grants(session, tenant_id, [row["id"] for row in mirrors])
        mirrors = [row for row in mirrors if grants.get(row["id"])]
        selected = sorted([*local, *mirrors], key=lambda r: (str(r["key"]), str(r["id"])))
        truncated = len(selected) > leaf_limit
        selected = selected[:leaf_limit]
        ids = [r["id"] for r in selected]
        bound_rows = await fetch_all(session, """
            SELECT signal_id,canonical_source_id,policy_config_json,physical_db,physical_subtable,target_column
            FROM storage_bindings WHERE tenant_id=:tid AND status='ACTIVE' AND source_kind='signal'
              AND (signal_id=ANY(CAST(:ids AS uuid[])) OR (signal_id IS NULL AND canonical_source_id=ANY(CAST(:canonical AS text[]))))
            ORDER BY physical_db,physical_subtable,target_column
        """, {"tid": tenant_id, "ids": ids, "canonical": [f"sig:{sid}" for sid in ids]}) if ids else []
        owners = {}
        for row in bound_rows:
            cfg = row.get("policy_config_json") or {}
            if isinstance(cfg, str):
                cfg = json.loads(cfg)
            replica = cfg.get("source_origin") == "REPLICA"
            if bool(row.get("signal_id")) == replica:
                continue
            sid = str(row.get("signal_id") or row["canonical_source_id"].removeprefix("sig:"))
            owner = (sid, cfg.get("origin_installation_id") if replica else None)
            owners.setdefault(owner, {"database": row["physical_db"], "subtable": row["physical_subtable"], "column": row["target_column"]})
        groups = {}
        leaves = []
        now = utcnow()
        for row in selected:
            sid = str(row["id"])
            rid = str(row["resource_id"]) if row.get("resource_id") else None
            origin = str(row["origin_installation_id"]) if row.get("origin_installation_id") else None
            label = row.get("origin_label") or ""
            link = _effective_link(row, now=now) if origin else None
            name = row.get("resource_name") or "Unassigned"
            fresh = freshness_service().classify(signal_id=row["id"], last_acquired_at=row.get("last_acquired_at"),
                                               now=now, expected_interval_ms=row.get("expected_interval_ms"))
            if origin and link != "ONLINE" and row.get("last_acquired_at") is not None:
                fresh = "STALE"
            item = {
                "kind": "signal", "id": f"sig:{sid}", "canonical_id": f"sig:{sid}", "signal_id": sid,
                "tenant_id": str(tenant_id), "key": row["key"], "name": row["display_name"],
                "display_name": f"{label} · {name} / {row['key']}" if origin else f"{name} / {row['key']}",
                "data_type": row["data_type"], "unit": row.get("unit"), "status": row["status"],
                "quality": row.get("quality") or "UNKNOWN", "freshness": fresh, "resource_id": rid,
                "resource_name": name, "expected_interval_ms": row.get("expected_interval_ms"),
                "origin_installation_id": origin, "origin_label": label, "link_status": link,
                "replicated": bool(origin), "read_only": bool(origin), "bound_to": owners.get((sid, origin)),
            }
            item["display_path"] = item["display_name"]
            item["path"] = f"{name} / {row['key']}"
            if origin:
                item["provenance"] = {"owner_kind": "EDGE_MIRROR", "origin_installation_id": origin,
                                      "origin_label": label, "link_status": link, "effective_mode": "LATEST"}
            leaves.append(item)
            key = rid or f"unassigned:{origin or 'local'}"
            group = groups.setdefault(key, {
                "id": key, "name": name, "code": row.get("resource_code") or "",
                "site_id": str(row["site_id"]) if row.get("site_id") else None,
                "parent_id": str(row["parent_id"]) if row.get("parent_id") else None,
                "type_key": row.get("type_key") or "resource", "signals": [], "signals_count": 0,
                "origin_label": label, "origin_installation_id": origin, "read_only": bool(origin), "replicated": bool(origin),
            })
            group["signals"].append(item)
            group["signals_count"] += 1
        local_resource_query = """
            SELECT r.id,r.name,r.code,r.parent_id,r.site_id,rt.key AS type_key,1 AS marker
            FROM resources r JOIN resource_types rt ON rt.id=r.type_id
            WHERE r.tenant_id=:tid AND r.archived_at IS NULL AND r.status='ACTIVE'
              AND strpos(lower(concat_ws(' ',r.name,r.code)),:needle)>0
            """
        local_resources = await fetch_all(session, local_resource_query + " ORDER BY r.name,r.id LIMIT :groups", {**params,"groups":page_limit+1})
        mirror_resource_query = """
            SELECT rr.center_id AS id,rr.name,rr.code,rr.mapped_parent_id AS parent_id,rr.type_key,
                   rr.origin_installation_id,fi.label AS origin_label,1 AS marker
            FROM replica_resources rr JOIN fleet_installations fi ON fi.tenant_id=rr.tenant_id AND fi.origin_installation_id=rr.origin_installation_id
            JOIN replica_identity_map im ON im.tenant_id=rr.tenant_id AND im.center_id=rr.center_id
              AND im.origin_installation_id=rr.origin_installation_id AND im.origin_tenant_id=fi.origin_tenant_id AND im.kind='resource' AND im.origin_id=rr.origin_id
            WHERE rr.tenant_id=:tid AND rr.status='ACTIVE' AND rr.accessible AND fi.enrollment_state='CONFIRMED' AND fi.revoked_at IS NULL
              AND strpos(lower(concat_ws(' ',rr.name,rr.code,fi.label)),:needle)>0
            """
        mirror_resources = await fetch_all(session, mirror_resource_query + " ORDER BY rr.name,rr.center_id LIMIT :groups", {**params,"groups":page_limit+1})
        for row in [*local_resources,*mirror_resources]:
            rid=str(row['id'])
            origin=str(row['origin_installation_id']) if row.get('origin_installation_id') else None
            groups.setdefault(rid,{"id":rid,"name":row['name'],"code":row['code'],"type_key":row['type_key'],"parent_id":str(row['parent_id']) if row.get('parent_id') else None,"site_id":str(row['site_id']) if row.get('site_id') else None,"signals":[],"signals_count":0,"origin_installation_id":origin,"origin_label":row.get('origin_label'),"read_only":bool(origin),"replicated":bool(origin)})
        count_row = await fetch_one(session, f"""
            WITH local_matches AS ({local_query}), mirror_matches AS ({mirror_query}),
                 local_resources AS ({local_resource_query}), mirror_resources AS ({mirror_resource_query})
            SELECT count(*) AS total FROM (
                SELECT coalesce(resource_id::text, 'unassigned:local') AS id FROM local_matches
                UNION SELECT coalesce(resource_id::text, concat('unassigned:',origin_installation_id::text)) FROM mirror_matches
                UNION SELECT id::text FROM local_resources
                UNION SELECT id::text FROM mirror_resources
            ) AS matching_resource_ids
        """, params)
        total = int(count_row["total"] if count_row else 0)
        resources = list(groups.values())
        context, context_truncated = await self._hierarchy_context(session, tenant_id, resources)
        for resource in resources:
            path = context.get(resource['id'])
            if path:
                resource.update(parent_id=path['parent_id'], name=path['name'])
        emitted = {r["id"] for r in resources[:page_limit]}
        ancestors = [row for rid, row in context.items() if rid not in emitted]
        return {"view": "hierarchy", "items": resources[:page_limit], "groups": resources[:page_limit],
                "sources": leaves, "leaves": leaves, "total": total, "ancestors": ancestors[:5000],
                "truncated": truncated or total > page_limit or context_truncated or len(ancestors)>5000}

    async def _hierarchy_context(self, session, tenant_id, resources):
        """Resolve only selected owners and their ancestor closure (depth 16, bounded context)."""
        from factorix.application.replication.mounts import _project_origin_mount_rows

        local_ids = [UUID(r['id']) for r in resources if not r['id'].startswith('unassigned:') and not r.get('replicated')]
        mirror_ids = [UUID(r['id']) for r in resources if not r['id'].startswith('unassigned:') and r.get('replicated')]
        context = {}
        truncated = False
        if mirror_ids:
            rows = await fetch_all(session, """
                WITH RECURSIVE chain AS (
                    SELECT rr.center_id,rr.mapped_parent_id,rr.origin_installation_id,1 AS depth,ARRAY[rr.center_id] AS seen
                    FROM replica_resources rr WHERE rr.tenant_id=:tid AND rr.center_id=ANY(CAST(:ids AS uuid[]))
                    UNION ALL
                    SELECT rr.center_id,rr.mapped_parent_id,rr.origin_installation_id,c.depth+1,c.seen||rr.center_id
                    FROM chain c JOIN replica_resources rr ON rr.center_id=c.mapped_parent_id AND rr.tenant_id=:tid
                      AND rr.origin_installation_id=c.origin_installation_id AND rr.accessible AND rr.status='ACTIVE'
                    WHERE c.depth<17 AND NOT rr.center_id=ANY(c.seen)
                )
                SELECT DISTINCT rr.center_id,rr.origin_id,rr.mapped_parent_id,rr.mapped_type_id,rr.type_key,rr.code,rr.name,
                    rr.description,rr.status,rr.revision,rr.origin_installation_id,fi.id AS fleet_installation_id,
                    fi.label AS edge_label,fi.link_status,fi.last_seen_at
                FROM chain c JOIN replica_resources rr ON rr.center_id=c.center_id AND rr.tenant_id=:tid
                JOIN fleet_installations fi ON fi.tenant_id=rr.tenant_id AND fi.origin_installation_id=rr.origin_installation_id
                JOIN replica_identity_map im ON im.tenant_id=rr.tenant_id AND im.center_id=rr.center_id AND im.origin_id=rr.origin_id
                   AND im.origin_installation_id=rr.origin_installation_id AND im.origin_tenant_id=fi.origin_tenant_id AND im.kind='resource'
                WHERE rr.accessible AND rr.status='ACTIVE' AND fi.enrollment_state='CONFIRMED' AND fi.revoked_at IS NULL
                ORDER BY rr.center_id LIMIT 10001
            """, {"tid":tenant_id,"ids":mirror_ids})
            truncated = len(rows)>10000
            rows=rows[:10000]
            mounts=await fetch_all(session,"""
                SELECT em.id AS mount_id,em.fleet_installation_id,em.origin_installation_id,em.origin_root_id,em.center_parent_id,
                       em.alias AS mount_alias,fi.label AS edge_label,fi.link_status,fi.last_seen_at,
                       cp.id AS center_parent_exists,cp.site_id AS center_parent_site_id,cp.path_code AS center_parent_path_code,cp.name AS center_parent_name
                FROM edge_mounts em JOIN fleet_installations fi ON fi.id=em.fleet_installation_id AND fi.tenant_id=em.tenant_id AND fi.origin_installation_id=em.origin_installation_id
                LEFT JOIN resources cp ON cp.id=em.center_parent_id AND cp.tenant_id=em.tenant_id AND cp.archived_at IS NULL AND cp.status='ACTIVE'
                WHERE em.tenant_id=:tid AND em.status='ACTIVE' AND fi.enrollment_state='CONFIRMED' AND fi.revoked_at IS NULL
                  AND em.origin_installation_id=ANY(CAST(:origins AS uuid[]))
            """,{"tid":tenant_id,"origins":list({r['origin_installation_id'] for r in rows})})
            for row in rows:
                rid=str(row['center_id'])
                context[rid]={"id":rid,"name":f"{row['edge_label']} · {row['name']}","code":row['code'],"type_key":row['type_key'],"parent_id":str(row['mapped_parent_id']) if row['mapped_parent_id'] else None,"read_only":True,"replicated":True,"origin_label":row['edge_label']}
            for mount in mounts:
                scoped=[r for r in rows if r['origin_installation_id']==mount['origin_installation_id']]
                projected,_=_project_origin_mount_rows(mount,scoped,{}, {},now=utcnow())
                for row in projected:
                    context[row['id']]['parent_id']=row['parent_id']
                if projected and mount.get('center_parent_exists'):
                    local_ids.append(mount['center_parent_id'])
        if local_ids:
            rows=await fetch_all(session,"""
                WITH RECURSIVE chain AS (
                    SELECT id,parent_id,1 AS depth,ARRAY[id] AS seen FROM resources WHERE tenant_id=:tid AND id=ANY(CAST(:ids AS uuid[])) AND archived_at IS NULL AND status='ACTIVE'
                    UNION ALL
                    SELECT r.id,r.parent_id,c.depth+1,c.seen||r.id FROM chain c JOIN resources r ON r.id=c.parent_id AND r.tenant_id=:tid
                    WHERE c.depth<17 AND NOT r.id=ANY(c.seen) AND r.archived_at IS NULL AND r.status='ACTIVE'
                )
                SELECT DISTINCT r.id,r.parent_id,r.name,r.code,rt.key AS type_key FROM chain c JOIN resources r ON r.id=c.id AND r.tenant_id=:tid
                JOIN resource_types rt ON rt.id=r.type_id ORDER BY r.id LIMIT 10001
            """,{"tid":tenant_id,"ids":local_ids})
            truncated=truncated or len(rows)>10000
            for row in rows[:10000]:
                rid=str(row['id']);context[rid]={**row,"id":rid,"parent_id":str(row['parent_id']) if row['parent_id'] else None}
        return context,truncated

    # ------------------------------------------------------------------
    # Perspective 2: Data Collector (Connections -> Signals)
    # ------------------------------------------------------------------

    async def _get_collector_view(
        self,
        session: AsyncSession,
        tenant_id: UUID,
        search: str | None,
        limit: int,
    ) -> dict[str, Any]:
        """Connections and raw active signals with protocol and adapter details."""
        conn_rows = await fetch_all(
            session,
            """
            SELECT id, name, protocol, status
            FROM connections
            WHERE tenant_id = :tenant_id
            ORDER BY name
            """,
            {"tenant_id": tenant_id},
        )

        sig_rows = await fetch_all(
            session,
            """
            SELECT s.id, s.key, s.data_type, s.unit, s.status, s.expected_interval_ms,
                   j.connection_id, c.name AS connection_name, c.protocol,
                   l.quality, l.last_acquired_at
            FROM signal_definitions s
            LEFT JOIN signal_bindings b ON b.signal_id = s.id AND b.valid_to IS NULL
            LEFT JOIN source_fields sf ON sf.id = b.source_field_id
            LEFT JOIN acquisition_jobs j ON j.id = sf.acquisition_job_id
            LEFT JOIN connections c ON c.id = j.connection_id
            LEFT JOIN latest_signal_state l ON l.tenant_id = s.tenant_id AND l.signal_id = s.id
            WHERE s.tenant_id = :tenant_id AND s.status = 'ACTIVE'
            ORDER BY s.key
            """,
            {"tenant_id": tenant_id},
        )

        now = utcnow()
        flat_leaves: list[dict[str, Any]] = []
        signals_by_conn: dict[str, list[dict[str, Any]]] = {}
        for s in sig_rows:
            cid = str(s["connection_id"]) if s.get("connection_id") else "unassigned"
            c_name = str(s.get("connection_name") or "Unassigned Connections")
            sig_id = str(s["id"])
            can_id = f"sig:{sig_id}"
            raw_qual = str(s.get("quality") or "UNKNOWN").upper()
            last_acq = s.get("last_acquired_at")
            exp_intv_ms = int(s.get("expected_interval_ms") or 1000)
            if last_acq is not None:
                diff_s = (now - last_acq).total_seconds()
                fresh = "FRESH" if diff_s <= max(exp_intv_ms * 3 / 1000.0, 15.0) else "STALE"
            else:
                fresh = "UNKNOWN"
            item = {
                "kind": "signal",
                "id": can_id,
                "canonical_id": can_id,
                "signal_id": sig_id,
                "tenant_id": str(tenant_id),
                "key": str(s["key"]),
                "name": str(s["key"]),
                "display_name": f"{c_name} / {s['key']}",
                "display_path": f"Connections / {c_name} / {s['key']}",
                "path": f"Connections / {c_name} / {s['key']}",
                "data_type": str(s["data_type"]),
                "unit": s.get("unit"),
                "status": str(s["status"]),
                "quality": raw_qual,
                "freshness": fresh,
                "connection_id": cid,
                "connection_name": c_name,
                "protocol": str(s["protocol"]),
                "expected_interval_ms": s.get("expected_interval_ms"),
            }
            if not search or search.lower() in item["name"].lower() or search.lower() in str(s["protocol"]).lower():
                signals_by_conn.setdefault(cid, []).append(item)
                flat_leaves.append(item)

        connections: list[dict[str, Any]] = []
        for c in conn_rows:
            cid = str(c["id"])
            signals = signals_by_conn.get(cid, [])
            if search and not signals and search.lower() not in str(c["name"]).lower():
                continue
            connections.append({
                "id": cid,
                "name": str(c["name"]),
                "protocol": str(c["protocol"]),
                "status": str(c["status"]),
                "connection_type": str(c.get("protocol") or "connection"),
                "signals": signals,
                "signals_count": len(signals),
            })

        if "unassigned" in signals_by_conn and signals_by_conn["unassigned"]:
            unassigned_signals = signals_by_conn["unassigned"]
            if not search or any(search.lower() in s["name"].lower() for s in unassigned_signals):
                connections.append({
                    "id": "unassigned",
                    "name": "Unassigned Signals",
                    "protocol": "other",
                    "status": "ACTIVE",
                    "connection_type": "other",
                    "signals": unassigned_signals,
                    "signals_count": len(unassigned_signals),
                })

        return {
            "view": "collector",
            "items": connections[:limit],
            "groups": connections[:limit],
            "sources": flat_leaves[:limit * 10],
            "leaves": flat_leaves[:limit * 10],
            "total": len(connections),
        }

    # ------------------------------------------------------------------
    # Perspective 3: Data Models
    # ------------------------------------------------------------------

    async def _get_models_view(
        self,
        session: AsyncSession,
        tenant_id: UUID,
        search: str | None,
        limit: int,
    ) -> dict[str, Any]:
        """Data Models (groups) with their bindable **field leaves** and Factory Model context.

        Every leaf carries ``kind='model_field'``, ``model_id`` and ``field_path`` (JSON-pointer path
        without the leading ``/``), the declared value type and the last value of the latest body,
        so the subtable wizard binds a field, never a whole model (P0-1 / G-02 / G-04). Each group
        carries the machine it belongs to and that machine's ancestors (line, zone, ...) so tag
        values such as ``machine_ref`` / ``line_ref`` / ``zone_ref`` are picked, not pasted.
        """
        rows = await fetch_all(
            session,
            """
            SELECT m.id, m.display_name, m.description, m.key, m.status, m.state, m.kind, m.version, m.sample_ms,
                   m.spec_json, m.resource_id, s.sampled_at, s.error_count, s.body_text
            FROM output_groups m
            LEFT JOIN model_state s ON s.group_id = m.id
            WHERE m.tenant_id = :tenant_id AND m.status = 'ACTIVE'
            ORDER BY m.display_name
            """,
            {"tenant_id": tenant_id},
        )
        resources = await load_resource_index(session, tenant_id)
        bound = await bound_model_fields(session, tenant_id)
        signal_resources = await signal_resource_map(session, tenant_id)
        signal_types = {
            str(s["id"]).lower(): str(s.get("data_type") or "") for s in await fetch_all(
                session, "SELECT id, data_type FROM signal_definitions WHERE tenant_id = :tenant_id", {"tenant_id": tenant_id})
        }
        now = utcnow()
        needle = (search or "").strip().lower()
        flat_leaves: list[dict[str, Any]] = []
        models: list[dict[str, Any]] = []
        for r in rows:
            mid = str(r["id"])
            dname = str(r["display_name"])
            sample_t = r.get("sampled_at")
            if sample_t is not None:
                diff_s = (now - sample_t).total_seconds()
                m_fresh = "FRESH" if diff_s <= max(3.0 * (r.get("sample_ms") or 1000) / 1000.0, 15.0) else "STALE"
                m_qual = "BAD" if int(r.get("error_count") or 0) else "GOOD"
            else:
                m_fresh = "UNKNOWN"
                m_qual = "UNKNOWN"
            body: Any = None
            if r.get("body_text"):
                try:
                    body = json.loads(str(r["body_text"]))
                except ValueError:
                    body = None
            context = resource_context(
                resources, r.get("resource_id") or model_resource_id(r.get("spec_json"), resources, signal_resources)
            )
            machine = context["resource"]
            field_items = []
            mapped = mapping_signals(r.get("spec_json"))
            for leaf in model_leaf_fields(r.get("spec_json"), include_generated=True):
                f_path = leaf["path"]
                found, last_value = extract_field(body, f_path) if body is not None else (False, None)
                inferred, type_source = infer_value_type(
                    leaf["value_type"], signal_types.get(mapped.get(f_path, "")), bool(found), last_value)
                can_id = f"mod:{mid}:{f_path}"
                owner = bound.get((mid, f_path))
                leaf_item = {
                    "kind": "model_field",
                    "source_kind": "model_field",
                    "id": can_id,
                    "canonical_id": can_id,
                    "model_id": mid,
                    "model_name": dname,
                    "model_kind": str(r.get("kind") or "STATE"),
                    "model_revision": int(r.get("version") or 1),
                    "field_path": f_path,
                    "key": leaf["key"],
                    "name": f_path,
                    "display_name": f"{dname} \u00b7 {f_path}",
                    "display_path": f"Data Models / {dname} / {f_path}",
                    "path": f"Data Models / {dname} / {f_path}",
                    "data_type": leaf["data_type"],
                    "value_type": leaf["value_type"],
                    # R2-14: what the bulk wizard defaults to for "auto" fields (type + target column).
                    "inferred_type": inferred,
                    "type_source": type_source,
                    "suggested_column": suggest_value_column(inferred, TEMPLATE_VALUE_COLUMNS) if inferred else None,
                    "field_mode": leaf["mode"],
                    "is_timestamp": leaf["is_timestamp"],
                    "unit": leaf.get("unit"),
                    "status": "ACTIVE",
                    "quality": m_qual,
                    "freshness": m_fresh,
                    "last_value": last_value if found else None,
                    "has_last_value": bool(found),
                    "resource_id": machine["id"] if machine else None,
                    "resource_name": machine["name"] if machine else None,
                    "resource_code": machine["code"] if machine else None,
                    "bound_to": owner,
                }
                hay = f"{f_path} {dname} {machine['code'] if machine else ''}".lower()
                if not needle or needle in hay:
                    field_items.append(leaf_item)
                    flat_leaves.append(leaf_item)

            if not needle or field_items or needle in dname.lower():
                models.append({
                    "id": mid,
                    "kind": "model",
                    "selectable": False,
                    "name": dname,
                    "display_name": dname,
                    "description": str(r.get("description") or ""),
                    "key": str(r.get("key") or ""),
                    "model_kind": str(r.get("kind") or "STATE"),
                    "status": str(r["status"]),
                    "state": str(r.get("state") or ""),
                    "sample_ms": int(r.get("sample_ms") or 0),
                    "model_revision": int(r.get("version") or 1),
                    "resource": machine,
                    "ancestors": context["ancestors"],
                    "fields": field_items,
                    "signals": field_items,
                    "fields_count": len(field_items),
                    "signals_count": len(field_items),
                    "freshness": m_fresh,
                    "quality": m_qual,
                })

        return {
            "view": "models",
            "items": models[:limit],
            "groups": models[:limit],
            "sources": flat_leaves,
            "leaves": flat_leaves,
            "total": len(models),
            "leaf_total": len(flat_leaves),
            # Every Data Model exactly once, independent of the resource grouping (same shape as the
            # Dashboard source catalog): the picker never needs a machine to list a model's fields.
            "models": [
                independent_model(
                    model_id=m["id"], display_name=m["display_name"], description=m.get("description"),
                    state=m.get("state"), sample_ms=m.get("sample_ms"),
                    fields=[
                        independent_model_field(
                            model_id=m["id"], field_path=f["field_path"], label=f["display_name"],
                            value_type=f["value_type"], field_mode=f["field_mode"], unit=f["unit"],
                            last_value=f["last_value"], quality=f["quality"], state=m.get("state"),
                        ) for f in m["fields"]
                    ],
                ) for m in models
            ],
        }

    # ------------------------------------------------------------------
    # Validation & Row Assembly
    # ------------------------------------------------------------------

    def validate_binding(
        self,
        source_kind: str,
        source_type: str,
        target_column_type: str,
    ) -> tuple[bool, str | None]:
        """Validate if a source data type can be cleanly written to target TDengine type."""
        s_norm = normalize_source_type(source_type)
        t_norm = target_column_type.upper().split("(")[0].strip()

        compat_targets = TYPE_COMPATIBILITY_MAP.get(s_norm, {"VARCHAR", "NCHAR"})
        if t_norm not in compat_targets:
            return False, f"Source type '{source_type}' is incompatible with column type '{target_column_type}'"
        return True, None

    def validate_row_assembly(
        self,
        policy: str,
        policy_config: dict[str, Any] | None = None,
    ) -> tuple[bool, str | None]:
        """Validate a Row Assembly Policy for multi-source subtables."""
        pol = policy.upper()
        if pol not in ROW_ASSEMBLY_POLICIES:
            return False, f"Unknown policy '{policy}'. Must be one of: {sorted(ROW_ASSEMBLY_POLICIES)}"

        cfg = policy_config or {}
        if pol == "LATEST_AS_OF_TRIGGER":
            max_age = cfg.get("max_age_seconds") or cfg.get("max_age_ms")
            if not max_age or float(max_age) <= 0:
                return False, "LATEST_AS_OF_TRIGGER requires a positive max_age_seconds setting"
        elif pol == "TIME_BUCKET":
            bucket = cfg.get("time_bucket_seconds") or cfg.get("bucket_ms")
            if not bucket or float(bucket) <= 0:
                return False, "TIME_BUCKET requires a positive time_bucket_seconds setting (e.g. 1, 5, 10, 30, 60)"

        return True, None


# ----------------------------------------------------------------------
# Model field leaves, body extraction and Factory Model context (shared with the writer)
# ----------------------------------------------------------------------

_VALUE_TYPE_TO_DATA_TYPE = {
    "float": "float64", "int": "int64", "string": "string", "bool": "bool",
    "timestamp": "timestamp", "json": "json", "auto": "auto",
}
_TIMESTAMP_KEYS = frozenset({"source_timestamp", "publish_timestamp"})


def model_field_token(model_id: Any, field_path: Any) -> str:
    """Historian series token of a Data Model field (``mod:<model id>:<field path>``)."""
    return f"mod:{model_id}:{normalize_field_path(field_path)}"


def independent_model(*, model_id: Any, display_name: Any, fields: list[dict[str, Any]], description: Any = None,
                      state: Any = None, sample_ms: Any = None) -> dict[str, Any]:
    """One Data Model of the *independent* listing (no resource, no machine): the shape shared by the
    Storage source picker (``view=models``) and the Dashboard source catalog."""
    return {
        "id": str(model_id),
        "display_name": str(display_name or model_id),
        "description": str(description or ""),
        "state": None if state is None else str(state),
        "sample_ms": int(sample_ms) if sample_ms else None,
        "fields": list(fields),
    }


def independent_model_field(*, model_id: Any, field_path: Any, label: Any = None, value_type: Any = None,
                            field_mode: Any = None, unit: Any = None, last_value: Any = None, quality: Any = None,
                            state: Any = None) -> dict[str, Any]:
    """One field of an independent Data Model listing (same keys on every endpoint)."""
    return {
        "id": model_field_token(model_id, field_path),
        "label": str(label or field_path),
        "field_path": normalize_field_path(field_path),
        "value_type": value_type,
        "field_mode": field_mode,
        "unit": unit,
        "last_value": last_value,
        "quality": quality,
        "state": None if state is None else str(state),
    }


def _spec_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _path_text(parts: list[Any]) -> str:
    return "/".join(str(p).replace("~", "~0").replace("/", "~1") for p in parts)


def split_field_path(path: str) -> list[str]:
    """``"electrical/voltage_1"`` (or ``"/electrical/voltage_1"``) -> ``["electrical", "voltage_1"]``."""
    text = str(path or "").strip()
    if text.startswith("/"):
        text = text[1:]
    if not text:
        return []
    return [p.replace("~1", "/").replace("~0", "~") for p in text.split("/")]


def normalize_field_path(path: Any) -> str:
    return _path_text(split_field_path(str(path or "")))


def _declared_unit(node: dict[str, Any]) -> dict[str, str]:
    # Retain explicit field metadata. A dashboard's display unit cannot define a model unit.
    unit = node.get("unit")
    return {"unit": unit} if isinstance(unit, str) and unit.strip() else {}


def model_leaf_fields(spec_raw: Any, *, include_generated: bool = False) -> list[dict[str, Any]]:
    """Every field leaf of a Data Model v2 spec (objects/arrays are containers, never bindable)."""
    from factorix.domain.body import iter_fields

    spec = _spec_dict(spec_raw)
    units = strict_units(spec)
    out: list[dict[str, Any]] = []
    if isinstance(spec.get("root"), dict):
        for parts, node in iter_fields(spec):
            vtype = str(node.get("value_type") or "auto")
            path = _path_text(list(parts))
            key = str(parts[-1]) if parts else path
            out.append({
                "path": path,
                "key": key,
                "value_type": vtype,
                "data_type": _VALUE_TYPE_TO_DATA_TYPE.get(vtype, "auto"),
                "mode": str(node.get("mode") or ""),
                **_declared_unit(node),
                "is_timestamp": vtype == "timestamp" or (len(parts) == 1 and key in _TIMESTAMP_KEYS),
            })
    else:
        for f in spec.get("fields") or []:  # legacy flat spec
            if isinstance(f, dict):
                path = normalize_field_path(f.get("key") or f.get("path") or f.get("name") or "")
                if path:
                    vtype = str(f.get("value_type") or f.get("type") or "auto")
                    out.append({"path": path, "key": path.split("/")[-1], "value_type": vtype,
                                "data_type": _VALUE_TYPE_TO_DATA_TYPE.get(vtype, vtype), "mode": "",
                                "is_timestamp": path in _TIMESTAMP_KEYS, **_declared_unit(f)})
    if units:
        for leaf in out:
            if leaf["path"] in units:
                leaf["unit"] = units[leaf["path"]]
        # Only local readers opt in. A filtered export or replica must never gain fields.
        if include_generated:
            present = {leaf["path"] for leaf in out}
            for path, unit in units.items():
                if path not in present:
                    out.append({"path": path, "key": path, "value_type": "float", "data_type": "float64",
                                "mode": "calculated", "is_timestamp": False, "unit": unit})
    return out


def extract_field(body: Any, path: str) -> tuple[bool, Any]:
    """``(found, value)`` of a field in an evaluated body. Missing (not sampled) is not null."""
    node: Any = body
    for part in split_field_path(path):
        if isinstance(node, dict):
            if part not in node:
                return False, None
            node = node[part]
        elif isinstance(node, list):
            try:
                idx = int(part)
            except ValueError:
                return False, None
            if idx < 0 or idx >= len(node):
                return False, None
            node = node[idx]
        else:
            return False, None
    return True, node


async def load_resource_index(session: AsyncSession, tenant_id: UUID) -> dict[str, dict[str, Any]]:
    rows = await fetch_all(
        session,
        """
        SELECT r.id, r.parent_id, r.name, r.code, rt.key AS type_key
        FROM resources r JOIN resource_types rt ON rt.id = r.type_id
        WHERE r.tenant_id = :tenant_id
        """,
        {"tenant_id": tenant_id},
    )
    out = {
        str(r["id"]): {
            "id": str(r["id"]),
            "parent_id": str(r["parent_id"]) if r.get("parent_id") else None,
            "name": str(r.get("name") or ""),
            "code": str(r.get("code") or ""),
            "type_key": str(r.get("type_key") or ""),
        }
        for r in rows
    }
    replica_rows = await _safe_fetch_all(
        session,
        """
        SELECT rr.center_id AS id, rr.mapped_parent_id AS parent_id, rr.name, rr.code, rr.type_key,
               rr.origin_installation_id, fi.label AS origin_label, fi.link_status, fi.last_seen_at
        FROM replica_resources rr
        JOIN fleet_installations fi
          ON fi.tenant_id = rr.tenant_id AND fi.origin_installation_id = rr.origin_installation_id
        WHERE rr.tenant_id = :tenant_id AND rr.accessible = TRUE AND rr.status = 'ACTIVE'
          AND fi.enrollment_state <> 'REVOKED'
        """,
        {"tenant_id": tenant_id},
    )
    for r in replica_rows:
        rid = str(r["id"])
        if rid in out:
            continue
        link = str(r.get("link_status") or "OFFLINE").upper()
        last = r.get("last_seen_at")
        if link not in {"REVOKED", "AUTH_ERROR", "INCOMPATIBLE", "PAIRING", "UNPAIRED"} and last is not None:
            try:
                if (utcnow() - last).total_seconds() > 20:
                    link = "OFFLINE"
            except TypeError:
                pass
        out[rid] = {
            "id": rid,
            "parent_id": str(r["parent_id"]) if r.get("parent_id") else None,
            "name": str(r.get("name") or ""),
            "code": str(r.get("code") or ""),
            "type_key": str(r.get("type_key") or ""),
            "read_only": True,
            "origin_installation_id": str(r["origin_installation_id"]) if r.get("origin_installation_id") else None,
            "origin_label": str(r.get("origin_label") or ""),
            "link_status": link,
        }
    return out


def resource_context(index: dict[str, dict[str, Any]], resource_id: Any) -> dict[str, Any]:
    """The resource a model belongs to and its ancestors (nearest first), for tag pickers."""
    rid = str(resource_id) if resource_id else None
    res = index.get(rid) if rid else None
    ancestors: list[dict[str, Any]] = []
    seen: set[str] = set()
    cur = index.get(res["parent_id"]) if res and res.get("parent_id") else None
    while cur is not None and cur["id"] not in seen and len(ancestors) < 16:
        seen.add(cur["id"])
        ancestors.append({k: cur[k] for k in ("id", "name", "code", "type_key")})
        cur = index.get(cur["parent_id"]) if cur.get("parent_id") else None
    resource = {k: res[k] for k in ("id", "name", "code", "type_key")} if res else None
    return {"resource": resource, "ancestors": ancestors}


async def replica_recorded_targets(session: AsyncSession, tenant_id: UUID, canonical_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    """Return currently permitted Center-managed targets for explicit canonical mirror sources."""
    if not canonical_ids:
        return {}
    rows = await fetch_all(session, """
        SELECT im.center_id, sb.model_field_path, sb.canonical_source_id, sb.physical_db, sb.physical_subtable, sb.target_column,
               so.display_name, so.status AS object_status, sb.policy_config_json
        FROM storage_bindings sb
        JOIN storage_objects so ON so.tenant_id=sb.tenant_id AND so.object_type='subtable'
          AND so.physical_db=sb.physical_db AND so.physical_name=sb.physical_subtable
          AND so.status IN ('ACTIVE','PAUSED')
        JOIN replica_identity_map im ON im.tenant_id=sb.tenant_id
          AND im.origin_installation_id::text=sb.policy_config_json->>'origin_installation_id'
        JOIN fleet_installations fi ON fi.tenant_id=im.tenant_id AND fi.origin_installation_id=im.origin_installation_id
          AND fi.origin_tenant_id=im.origin_tenant_id AND fi.enrollment_state='CONFIRMED' AND fi.revoked_at IS NULL
        WHERE sb.tenant_id=:tid AND sb.canonical_source_id=ANY(CAST(:keys AS text[]))
          AND sb.signal_id IS NULL AND sb.model_id IS NULL AND sb.status IN ('ACTIVE','PAUSED')
          AND sb.policy_config_json->>'source_origin'='REPLICA'
          AND ((im.kind='signal' AND sb.canonical_source_id=concat('sig:',im.center_id::text)
                AND EXISTS(SELECT 1 FROM replica_signals rs WHERE rs.tenant_id=im.tenant_id AND rs.center_id=im.center_id
                  AND rs.origin_installation_id=im.origin_installation_id AND rs.origin_id=im.origin_id AND rs.accessible AND rs.status='ACTIVE'))
            OR (im.kind='model' AND sb.canonical_source_id=concat('mod:',im.center_id::text,chr(58),sb.model_field_path)
                AND EXISTS(SELECT 1 FROM replica_models rm WHERE rm.tenant_id=im.tenant_id AND rm.center_id=im.center_id
                  AND rm.origin_installation_id=im.origin_installation_id AND rm.origin_id=im.origin_id AND rm.accessible AND rm.status='ACTIVE'
                  AND EXISTS(SELECT 1 FROM jsonb_array_elements(rm.fields_json) f WHERE f->>'path'=sb.model_field_path))))
        ORDER BY sb.physical_db,sb.physical_subtable,sb.target_column
    """, {"tid":tenant_id,"keys":canonical_ids})
    grants = await replica_grants(session, tenant_id, [row["center_id"] for row in rows])
    out: dict[str,list[dict[str,Any]]] = {}
    for row in rows:
        grant = grants.get(row["center_id"])
        if not grant or not grant.allows(row["model_field_path"] or None):
            continue
        db,table,column=row['physical_db'],row['physical_subtable'],row['target_column']
        out.setdefault(row['canonical_source_id'],[]).append({
            "token":f"subtable:{db}.{table}:{column}","database":db,"subtable":table,"column":column,
            "label":row.get('display_name') or table,"recording":row['object_status'],
        })
    return out


async def visible_recording_rows(
    session: AsyncSession, tenant_id: UUID, rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Check each physical target against current grants before exposing mirror metadata."""
    mirrors = {r["canonical_source_id"] for r in rows if r.get("source_origin") == "REPLICA"}
    if not mirrors:
        return rows
    targets = await replica_recorded_targets(session, tenant_id, list(mirrors))
    allowed = {
        (ref, target["database"], target["subtable"], target["column"])
        for ref, columns in targets.items() for target in columns
    }
    return [
        r for r in rows if r.get("source_origin") != "REPLICA" or (
            r["canonical_source_id"], r["physical_db"], r["physical_name"], r["target_column"]
        ) in allowed
    ]


async def bound_model_fields(session: AsyncSession, tenant_id: UUID) -> dict[tuple[str, str], dict[str, Any]]:
    """Active owners of model fields: ``(model_id, field_path) -> {database, subtable, column}``."""
    rows = await fetch_all(
        session,
        """
        SELECT model_id, model_field_path, physical_db, physical_subtable, target_column, false AS mirror
        FROM storage_bindings
        WHERE tenant_id = :tenant_id AND status = 'ACTIVE' AND source_kind = 'model_field'
          AND model_id IS NOT NULL
        UNION ALL
        SELECT rm.center_id, sb.model_field_path, sb.physical_db, sb.physical_subtable, sb.target_column, true AS mirror
        FROM storage_bindings sb JOIN replica_models rm ON rm.tenant_id=sb.tenant_id
          AND sb.canonical_source_id=concat('mod:', rm.center_id::text, chr(58), sb.model_field_path)
          AND sb.policy_config_json->>'origin_installation_id'=rm.origin_installation_id::text
        JOIN fleet_installations fi ON fi.tenant_id=rm.tenant_id AND fi.origin_installation_id=rm.origin_installation_id
        JOIN replica_identity_map im ON im.tenant_id=rm.tenant_id AND im.center_id=rm.center_id
          AND im.origin_installation_id=rm.origin_installation_id AND im.origin_id=rm.origin_id
          AND im.origin_tenant_id=fi.origin_tenant_id AND im.kind='model'
        WHERE sb.tenant_id=:tenant_id AND sb.status='ACTIVE' AND sb.source_kind='model_field'
          AND sb.model_id IS NULL AND sb.policy_config_json->>'source_origin'='REPLICA'
          AND rm.accessible AND rm.status='ACTIVE' AND fi.enrollment_state='CONFIRMED' AND fi.revoked_at IS NULL
        """,
        {"tenant_id": tenant_id},
    )
    out: dict[tuple[str, str], dict[str, Any]] = {}
    grants = await replica_grants(session, tenant_id, [r["model_id"] for r in rows if r.get("mirror")])
    for r in rows:
        if r.get("mirror"):
            grant = grants.get(r["model_id"])
            if not grant or not grant.allows(r["model_field_path"]):
                continue
        out[(str(r["model_id"]), normalize_field_path(r.get("model_field_path")))] = {
            "database": r["physical_db"],
            "subtable": r["physical_subtable"],
            "column": r["target_column"],
        }
    return out


#: Data Model value type -> TDengine column base types it can be written to without loss.
MODEL_TYPE_COMPATIBILITY: dict[str, set[str]] = {
    "float": {"DOUBLE", "FLOAT"},
    "int": {"BIGINT", "INT", "SMALLINT", "TINYINT", "DOUBLE"},
    "bool": {"BOOL", "TINYINT", "INT", "BIGINT"},
    "string": {"VARCHAR", "NCHAR", "BINARY"},
    "timestamp": {"TIMESTAMP", "VARCHAR", "NCHAR"},
    "json": {"VARCHAR", "NCHAR"},
    # "auto" fields (rules without an explicit type) produce whatever the rule returns: allow the
    # usual value columns; the writer rejects a value that does not fit at write time (visible error).
    "auto": {"DOUBLE", "FLOAT", "BIGINT", "INT", "SMALLINT", "TINYINT", "BOOL", "VARCHAR", "NCHAR", "BINARY"},
}


def signal_data_type_to_value_type(data_type: Any) -> str:
    """Signal data type -> Data Model value type (public alias used by the source resolver)."""
    return _SIGNAL_TO_VALUE_TYPE.get(str(data_type or "").lower(), "auto")


def model_type_compatible(value_type: str, column_type: str) -> bool:
    base = str(column_type or "").upper().split("(")[0].strip()
    return base in MODEL_TYPE_COMPATIBILITY.get(str(value_type or "auto").lower(), set())


def suggest_value_column(value_type: str, columns: list[str]) -> str | None:
    """Typed value column suggestion (guide F3): float->value_f64, int->value_i64, string->value_text."""
    prefs = {
        "float": ["value_f64", "value_double", "value"],
        "int": ["value_i64", "value_int", "value_f64", "value"],
        "bool": ["value_bool", "value_i64", "value"],
        "string": ["value_text", "value_str", "value"],
        "timestamp": ["value_text"],
        "json": ["value_text", "value_json"],
        "auto": ["value_f64", "value_i64", "value_text", "value"],
    }.get(str(value_type or "auto").lower(), [])
    for cand in prefs:
        if cand in columns:
            return cand
    return None


#: Signal data type -> Data Model value type (for "auto" fields that map one signal).
_SIGNAL_TO_VALUE_TYPE = {"float64": "float", "float32": "float", "double": "float", "int64": "int", "int32": "int",
                         "int": "int", "bool": "bool", "boolean": "bool", "string": "string", "enum": "string",
                         "json": "json", "text": "string"}
#: Typed value columns of the per-field template (guide F3), used for the default target column.
TEMPLATE_VALUE_COLUMNS = ["value_f64", "value_i64", "value_text"]


def mapping_signals(spec_raw: Any) -> dict[str, str]:
    """``field path -> signal id`` (lower case) of the ``mapping`` fields of a Data Model spec."""
    from factorix.domain.body import iter_fields

    spec = _spec_dict(spec_raw)
    out: dict[str, str] = {}
    if not isinstance(spec.get("root"), dict):
        return out
    for parts, node in iter_fields(spec):
        if node.get("mode") == "mapping":
            sid = (node.get("ref") or {}).get("signal_id")
            if sid:
                out[_path_text(list(parts))] = str(sid).lower()
    return out


def infer_value_type(declared: str, signal_type: str | None, has_value: bool, value: Any) -> tuple[str | None, str | None]:
    """``(value type, source)`` of a field for binding defaults (R2-14). Declared types win; an ``auto``
    field takes the type of the signal it maps, else the type of its live value. ``(None, None)`` when
    nothing is known (no guessing)."""
    if declared and declared != "auto":
        return declared, "declared"
    if signal_type and _SIGNAL_TO_VALUE_TYPE.get(str(signal_type).lower()):
        return _SIGNAL_TO_VALUE_TYPE[str(signal_type).lower()], "signal"
    if has_value and value is not None:
        if isinstance(value, bool):
            return "bool", "live_value"
        if isinstance(value, int):
            return "int", "live_value"
        if isinstance(value, float):
            return "float", "live_value"
        if isinstance(value, str):
            return "string", "live_value"
        return "json", "live_value"
    return None, None


async def signal_resource_map(session: AsyncSession, tenant_id: UUID) -> dict[str, str]:
    """signal id (lower-case) -> resource id, for every signal of the tenant (local + mirrored Edge)."""
    rows = await fetch_all(
        session,
        "SELECT id, resource_id FROM signal_definitions WHERE tenant_id = :tenant_id AND resource_id IS NOT NULL",
        {"tenant_id": tenant_id},
    )
    out = {str(r["id"]).lower(): str(r["resource_id"]) for r in rows}
    replica_rows = await _safe_fetch_all(
        session,
        "SELECT center_id, mapped_resource_id FROM replica_signals "
        "WHERE tenant_id = :tenant_id AND mapped_resource_id IS NOT NULL AND accessible = TRUE",
        {"tenant_id": tenant_id},
    )
    grants = await replica_grants(session, tenant_id, [r["center_id"] for r in replica_rows])
    for r in replica_rows:
        if not grants.get(r["center_id"]):
            continue
        out.setdefault(str(r["center_id"]).lower(), str(r["mapped_resource_id"]))
    return out


def model_resource_id(
    spec_raw: Any, resources: dict[str, dict[str, Any]], signal_resources: dict[str, str]
) -> str | None:
    """The machine a Data Model belongs to when ``output_groups.resource_id`` is not set (v2 models).

    Evidence, strongest first: resources referenced by the model's rules (``{{res:<id>}}``, e.g. the
    ``machine_name`` / ``line_name`` context fields), then the resources owning the mapped signals.
    The most frequent resource wins; a resource whose type key contains ``machine`` is preferred.
    Returns None when the model references nothing (no guessing).
    """
    from collections import Counter

    from factorix.domain.body import spec_refs

    spec = _spec_dict(spec_raw)
    if not isinstance(spec.get("root"), dict):
        return None
    signals, refs = spec_refs(spec)
    counts: Counter[str] = Counter(str(r) for r in refs if str(r) in resources)
    if not counts:
        counts = Counter(signal_resources[s] for s in signals if s in signal_resources and signal_resources[s] in resources)
    if not counts:
        return None
    machines = [rid for rid, _n in counts.most_common() if "machine" in resources[rid]["type_key"].lower()]
    return machines[0] if machines else counts.most_common(1)[0][0]
