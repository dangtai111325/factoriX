"""Tenant-scoped rule sources and bounded reads of live owner evidence."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from factorix.application.data_api.model_contracts import _body
from factorix.application.live.latest_api import latest_states
from factorix.application.health.health_service import collector_report_state
from factorix.domain.health import effective_connection_health, heartbeat_fresh
from factorix.domain.signal_state import canonical_stale_after_ms
from factorix.modules.common import fetch_all
from factorix.modules.model_field_units import LOCAL_FIELD_UNIT
from factorix.modules.storage_bindings import extract_field

from .contracts import Sample


_SOURCES = """
    SELECT s.id,'signal'::text AS source_kind,s.display_name AS label,r.name || ' / ' || s.display_name AS path,
           s.data_type,s.unit FROM signal_definitions s JOIN resources r ON r.tenant_id=s.tenant_id AND r.id=s.resource_id
     WHERE s.tenant_id=:tenant AND s.status='ACTIVE' AND r.status='ACTIVE' AND r.archived_at IS NULL
    UNION ALL SELECT i.point_id,'model_field',i.field_path,g.display_name || ' / ' || i.field_path,i.data_type,""" + LOCAL_FIELD_UNIT + """ AS unit
      FROM integration_model_fields i JOIN output_groups g ON g.id=i.model_id AND g.tenant_id=i.tenant_id
     WHERE i.tenant_id=:tenant AND i.active AND NOT i.replica AND i.schema_revision=g.version AND g.status='ACTIVE'
    UNION ALL SELECT c.id,'connection',c.name,c.name,'string',NULL FROM connections c
     WHERE c.tenant_id=:tenant AND c.status='ACTIVE' AND c.archived_at IS NULL
    UNION ALL SELECT f.id,'edge',f.label,f.label,'string',NULL FROM fleet_installations f
     WHERE f.tenant_id=:tenant AND f.enrollment_state='CONFIRMED' AND f.revoked_at IS NULL AND :role='CENTER'
    UNION ALL SELECT CAST(:installation AS uuid),'system','Collector','System / Collector','string',NULL
"""


async def catalog(session, tenant, installation, role, *, kind=None, q="", after=None, limit=50, source_id=None):
    return await fetch_all(
        session,
        "SELECT *, CAST(:installation AS uuid) AS origin_id FROM ("
        + _SOURCES
        + """) sources
        WHERE (CAST(:kind AS text) IS NULL OR source_kind=:kind) AND (CAST(:id AS uuid) IS NULL OR id=:id)
          AND (CAST(:after AS uuid) IS NULL OR id>:after) AND (:q='' OR strpos(lower(path),lower(:q))>0)
        ORDER BY id LIMIT :limit""",
        dict(
            tenant=tenant, installation=installation, role=role, kind=kind, id=source_id, q=q, after=after, limit=limit
        ),
    )


def valid_source(rule, source):
    if rule.condition in {"HIGH", "HIGH_HIGH", "LOW", "LOW_LOW"}:
        return source["data_type"] in {"int32", "int64", "integer", "float32", "float64", "number"}
    if rule.condition == "BOOLEAN":
        return source["data_type"] in {"bool", "boolean"}
    if rule.condition == "STATE":
        return source["data_type"] in {"string", "enum", "text"}
    return True


async def readings(session, tenant, rules, now):
    required = {}
    for rule in rules:
        required.setdefault(rule["source_kind"], set()).add(rule["source_id"])
    result = {}
    collector = {}
    if required.keys() & {"connection", "system"}:
        rows = await fetch_all(session, """SELECT health,last_heartbeat,queues_json
            FROM collector_runtime_status WHERE role='acquisition'
            ORDER BY last_heartbeat DESC NULLS LAST LIMIT 1""", {})
        collector = rows[0] if rows else {}
    for kind, ids in required.items():
        params = {"tenant": tenant, "ids": list(ids)}
        if kind == "signal":
            for row in await latest_states(session, tenant, list(ids)):
                if row.get("origin") != "LIVE":
                    continue
                stamp = row.get("last_acquired_at") or row.get("received_time")
                acquired = datetime.fromisoformat(stamp.replace("Z", "+00:00")) if isinstance(stamp, str) else stamp
                if acquired is None or acquired.tzinfo is None or acquired > now:
                    continue
                value = row.get("value_json")
                if isinstance(value, dict) and "v" in value:
                    value = value["v"]
                if not isinstance(value, (bool, int, float, str)):
                    value = None
                sid = UUID(str(row["signal_id"]))
                quality = row.get("source_quality") or row.get("quality")
                freshness = row.get("freshness")
                result[kind, sid] = Sample(
                    at=now,
                    value=value,
                    quality=quality if quality in {"GOOD", "BAD", "UNCERTAIN", "STALE"} else "UNKNOWN",
                    freshness=freshness if freshness in {"FRESH", "DELAYED", "STALE", "NO_DATA"} else "UNKNOWN",
                )
        elif kind == "model_field":
            rows = await fetch_all(
                session,
                """SELECT i.point_id,i.field_path,g.version,g.state,g.sample_ms,
                       m.sampled_at,m.evaluation_id,m.evaluation_epoch,m.schema_revision,m.body_text,m.field_outcomes,
                       COALESCE(e.active_epoch,1) AS epoch
                FROM integration_model_fields i JOIN output_groups g ON g.id=i.model_id AND g.tenant_id=i.tenant_id
                LEFT JOIN model_state m ON m.group_id=g.id AND m.tenant_id=g.tenant_id
                LEFT JOIN telemetry_generations e ON e.tenant_id=g.tenant_id
                WHERE i.tenant_id=:tenant AND i.active AND NOT i.replica AND i.point_id=ANY(CAST(:ids AS uuid[]))
                  AND i.schema_revision=g.version AND g.status='ACTIVE'""",
                params,
            )
            for row in rows:
                proof = (
                    row["evaluation_id"]
                    and row["evaluation_epoch"] == row["epoch"]
                    and row["schema_revision"] == row["version"]
                )
                value = None
                quality = "UNKNOWN"
                freshness = "NO_DATA"
                if proof and row["sampled_at"] and row["sampled_at"] <= now:
                    found, value = extract_field(_body(row["body_text"]), row["field_path"])
                    outcome = (row["field_outcomes"] or {}).get(row["field_path"], {})
                    quality = "GOOD" if found and outcome.get("quality") == "GOOD" else "BAD"
                    age = (now - row["sampled_at"]).total_seconds() * 1000
                    freshness = (
                        "FRESH"
                        if row["state"] == "RUNNING" and 0 <= age <= canonical_stale_after_ms(row["sample_ms"])
                        else "STALE"
                    )
                if not isinstance(value, (bool, int, float, str)):
                    value = None
                result[kind, row["point_id"]] = Sample(at=now, value=value, quality=quality, freshness=freshness)
        elif kind == "edge":
            from factorix.application.fleet.service import HEARTBEAT_OFFLINE_AFTER_S

            rows = await fetch_all(session, """SELECT id, link_status, last_seen_at FROM fleet_installations
                WHERE tenant_id=:tenant AND enrollment_state='CONFIRMED' AND revoked_at IS NULL
                  AND id=ANY(CAST(:ids AS uuid[]))""", params)
            for row in rows:
                status = row["link_status"]
                if status == "ONLINE":
                    seen = row["last_seen_at"]
                    if seen and seen > now:
                        status = "UNKNOWN"
                    elif not seen or (now - seen).total_seconds() > HEARTBEAT_OFFLINE_AFTER_S:
                        status = "OFFLINE"
                result[kind, row["id"]] = Sample(at=now, value=status, quality="GOOD", freshness="FRESH")
        elif kind == "connection":
            rows = await fetch_all(session, """SELECT c.id, c.status, c.health,
                    EXISTS (SELECT FROM signal_bindings b JOIN source_fields f ON f.id=b.source_field_id
                            JOIN acquisition_jobs j ON j.id=f.acquisition_job_id
                            JOIN signal_definitions s ON s.id=b.signal_id AND s.tenant_id=c.tenant_id AND s.status='ACTIVE'
                            WHERE j.connection_id=c.id AND j.enabled AND b.enabled AND b.valid_to IS NULL) AS bound
                FROM connections c WHERE c.tenant_id=:tenant AND c.status='ACTIVE'
                  AND c.archived_at IS NULL AND c.id=ANY(CAST(:ids AS uuid[]))""", params)
            heartbeat = collector.get("last_heartbeat")
            runtime = (collector.get("queues_json") or {}).get("runtime")
            online = (heartbeat and heartbeat <= now and collector.get("health") in {"HEALTHY", "ONLINE", "DEGRADED", "ACTIVE"}
                      and collector_report_state(heartbeat, runtime, now).current)
            for row in rows:
                status = effective_connection_health(status=row["status"], health=row["health"],
                    active_bindings=int(row["bound"]), edge_health="ONLINE" if online else "UNKNOWN")
                known = status in {"HEALTHY", "DEGRADED"}
                result[kind, row["id"]] = Sample(at=now, value=status, quality="GOOD" if known else "UNKNOWN",
                    freshness="FRESH" if known else "UNKNOWN")
        elif kind == "system":
            beat = collector.get("last_heartbeat")
            health = "UNKNOWN"
            freshness = "NO_DATA"
            quality = "UNKNOWN"
            if beat and beat <= now:
                freshness = "FRESH" if heartbeat_fresh(beat, now) else "STALE"
                health = str(collector.get("health") or "UNKNOWN").upper()
                if health in {"DOWN", "OFFLINE", "DEGRADED", "UNHEALTHY"}:
                    quality = "BAD"
                elif health in {"HEALTHY", "ONLINE", "ACTIVE"}:
                    quality = "GOOD"
            for sid in ids:
                result[kind, sid] = Sample(at=now, value=health, quality=quality, freshness=freshness)
    # Attach only a proven direct acquisition dependency. A model with competing
    # upstream causes remains ungrouped; a coincident failure is insufficient.
    affected = {sid for (kind,sid),sample in result.items() if kind=="signal" and sample.freshness=="STALE"}
    affected_fields = {sid for (kind,sid),sample in result.items() if kind=="model_field" and sample.quality=="BAD"}
    if affected or affected_fields:
        edges=await fetch_all(session,"""WITH targets AS (
            SELECT unnest(CAST(:ids AS uuid[])) AS point_id,'signal'::text AS kind
            UNION ALL SELECT unnest(CAST(:fields AS uuid[])),'model_field'
        ), inputs AS (
            SELECT point_id,kind,point_id AS signal_id FROM targets WHERE kind='signal'
            UNION ALL SELECT t.point_id,t.kind,r.ref_id FROM targets t JOIN integration_model_fields i ON i.point_id=t.point_id
             AND i.tenant_id=:tenant JOIN model_refs r ON r.tenant_id=i.tenant_id AND r.model_id=i.model_id AND r.ref_kind='signal'
             WHERE t.kind='model_field'
        ) SELECT x.point_id,x.kind,(array_agg(c.id))[1] AS cause,(array_agg(c.name))[1] AS label
            FROM inputs x LEFT JOIN signal_bindings b ON b.signal_id=x.signal_id AND b.enabled
            LEFT JOIN source_fields f ON f.id=b.source_field_id LEFT JOIN acquisition_jobs j ON j.id=f.acquisition_job_id
            LEFT JOIN connections c ON c.id=j.connection_id AND c.tenant_id=:tenant AND c.status='ACTIVE'
            GROUP BY x.point_id,x.kind HAVING count(*)=count(c.id) AND count(DISTINCT c.id)=1
             AND bool_and(c.health IN ('DOWN','OFFLINE','DEGRADED') AND c.last_error IS NOT NULL)""",
            {"tenant":tenant,"ids":list(affected),"fields":list(affected_fields)})
        for edge in edges:
            key=edge["kind"],edge["point_id"]
            result[key]=result[key].model_copy(update={"cause_id":edge["cause"],"cause_label":edge["label"]})
    return result
