"""Installation overview. Moved verbatim from ``factorix.transport.app`` (R2-E B2, move-only).

The commercial overview adds read-only summaries (``resources_summary``,
``infrastructure_health``, ``storage_growth`` and ``reliability_summary``). Every one of them is
additive: the original response keys keep their meaning, and each extra query is wrapped so a
partial or older schema never breaks the endpoint.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Depends
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.installation import get_profile
from factorix.application.replication.adapters import center_fleet_overview
from factorix.modules import collect, telemetry
from factorix.modules.live_state import extract_runtime_health
from factorix.domain.health import collector_status, data_collection_status, heartbeat_fresh
from factorix.modules.common import fetch_all, fetch_one, iso_ms, utcnow

from factorix.transport.http.routing import RouteTable

from factorix.transport.http.deps import _ids, _settings, admin, db_session

router = RouteTable()

_INCIDENT_EVENTS = ("CONNECTION_DEGRADED", "CONNECTION_RECOVERED")
_INCIDENT_LIMIT = 10
_DEGRADED_LIMIT = 10


def _as_datetime(value: Any) -> datetime | None:
    """Best-effort datetime from a driver value (``datetime``, ISO text or nothing)."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def _as_json(value: Any) -> dict[str, Any]:
    """Driver value of a jsonb column as a dict (dict, JSON text or NULL)."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _growth_per_day(observations: int, oldest: Any, newest: Any) -> int:
    """Average observations per day over the recorded span (0 when the span is unusable)."""
    if observations <= 0:
        return 0
    start, end = _as_datetime(oldest), _as_datetime(newest)
    if start is None or end is None:
        return 0
    seconds = (end - start).total_seconds()
    if seconds <= 0:
        return 0
    return int(round(observations / (seconds / 86400.0)))


def _growth_bytes_per_day(disk_bytes: int, oldest: Any, newest: Any) -> int:
    """Average bytes per day written over the recorded span (0 when the span is unusable)."""
    if disk_bytes <= 0:
        return 0
    start, end = _as_datetime(oldest), _as_datetime(newest)
    if start is None or end is None:
        return 0
    seconds = (end - start).total_seconds()
    if seconds <= 0:
        return 0
    return int(round(disk_bytes / (seconds / 86400.0)))


async def _resources_summary(session: AsyncSession, tenant_id: Any) -> dict[str, Any]:
    """Resource totals, how many of them carry signals, and the per-type breakdown.

    ``total`` counts this installation's own non-archived resources (the same rows
    ``GET /api/v1/resources`` lists); mirrored Edge resources are reported by ``fleet_summary``.
    """
    summary: dict[str, Any] = {"total": 0, "with_signals": 0, "by_type": []}
    try:
        row = await fetch_one(
            session,
            "SELECT count(*) AS count FROM resources WHERE tenant_id = :tenant_id AND archived_at IS NULL",
            {"tenant_id": tenant_id},
        )
        summary["total"] = int(row["count"]) if row and row.get("count") is not None else 0
    except Exception:  # noqa: BLE001 - optional summary: never break the overview
        summary["total"] = 0
    try:
        row = await fetch_one(
            session,
            """
            SELECT count(DISTINCT s.resource_id) AS count
            FROM signal_definitions s
            JOIN resources r ON r.id = s.resource_id
            WHERE s.tenant_id = :tenant_id
              AND s.status <> 'ARCHIVED'
              AND r.archived_at IS NULL
            """,
            {"tenant_id": tenant_id},
        )
        summary["with_signals"] = int(row["count"]) if row and row.get("count") is not None else 0
    except Exception:  # noqa: BLE001
        summary["with_signals"] = 0
    try:
        rows = await fetch_all(
            session,
            """
            SELECT t.key AS key, t.name AS name, count(*) AS count
            FROM resources r
            JOIN resource_types t ON t.id = r.type_id
            WHERE r.tenant_id = :tenant_id AND r.archived_at IS NULL
            GROUP BY t.key, t.name
            ORDER BY count(*) DESC, t.name
            """,
            {"tenant_id": tenant_id},
        )
        summary["by_type"] = [
            {
                "key": str(item.get("key") or ""),
                "name": str(item.get("name") or item.get("key") or ""),
                "count": int(item.get("count") or 0),
            }
            for item in rows
            if str(item.get("key") or "")
        ]
    except Exception:  # noqa: BLE001
        summary["by_type"] = []
    return summary


async def _metadata_db_bytes(session: AsyncSession) -> int | None:
    """On-disk size of the control-plane PostgreSQL database (catalog, bindings, dashboards).

    Read inside a savepoint so a server without ``pg_database_size`` (or a mocked session) simply
    reports ``None`` and the Overview keeps showing the historian size alone.
    """
    if not hasattr(session, "begin_nested"):
        return None
    try:
        async with session.begin_nested():
            row = await fetch_one(session, "SELECT pg_database_size(current_database()) AS bytes", {})
        if row and row.get("bytes") is not None:
            return int(row["bytes"])
    except Exception:  # noqa: BLE001 - optional: never break the overview
        return None
    return None


async def _recording_counts(session: AsyncSession, tenant_id: Any) -> dict[str, int]:
    """Recording state of the storage model and the pending/failed writer outbox.

    Databases created before the storage-model migrations do not have these tables: the savepoint
    is rolled back and the caller keeps zeros.
    """
    counts = {
        "recording_active": 0,
        "recording_paused": 0,
        "recording_error": 0,
        "outbox_pending": 0,
        "outbox_failed": 0,
    }
    if not hasattr(session, "begin_nested"):
        return counts
    try:
        async with session.begin_nested():
            rows = await fetch_all(
                session,
                """
                SELECT status, count(*) AS count
                FROM storage_objects
                WHERE tenant_id = :tenant_id AND object_type = 'subtable'
                GROUP BY status
                """,
                {"tenant_id": tenant_id},
            )
            by_status = {str(row.get("status") or "").upper(): int(row.get("count") or 0) for row in rows}
            counts["recording_active"] = by_status.get("ACTIVE", 0)
            counts["recording_paused"] = by_status.get("PAUSED", 0)
            counts["recording_error"] = by_status.get("ERROR", 0)
            outbox = await fetch_all(
                session,
                """
                SELECT status, count(*) AS count
                FROM storage_record_outbox
                WHERE tenant_id = :tenant_id AND status IN ('PENDING', 'FAILED')
                GROUP BY status
                """,
                {"tenant_id": tenant_id},
            )
            outbox_counts = {str(row.get("status") or "").upper(): int(row.get("count") or 0) for row in outbox}
            counts["outbox_pending"] = outbox_counts.get("PENDING", 0)
            counts["outbox_failed"] = outbox_counts.get("FAILED", 0)
    except Exception:  # noqa: BLE001 - optional on older or mocked databases
        return counts
    return counts


def _degraded_connections(connection_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    degraded: list[dict[str, Any]] = []
    for item in connection_items:
        if str(item.get("effective_health") or item.get("health") or "").upper() != "DEGRADED":
            continue
        degraded.append(
            {
                "id": str(item.get("id") or ""),
                "name": str(item.get("name") or ""),
                "protocol": str(item.get("protocol") or ""),
                "last_error": item.get("last_error") or None,
                "last_success_at": iso_ms(item.get("last_success_at")),
            }
        )
        if len(degraded) >= _DEGRADED_LIMIT:
            break
    return degraded


async def _reliability_summary(
    session: AsyncSession,
    tenant_id: Any,
    connection_items: list[dict[str, Any]],
    now: datetime,
) -> dict[str, Any]:
    """Disconnects, recoveries, failed writes and incidents from ``audit_events``.

    Only columns every migration has are read (tenant_id, event_type, entity_type, entity_id,
    after_json, occurred_at); a database without the table keeps zeros and an empty list.
    """
    summary: dict[str, Any] = {
        "disconnects_24h": 0,
        "disconnects_7d": 0,
        "recoveries_24h": 0,
        "failed_writes_24h": 0,
        "degraded_connections": _degraded_connections(connection_items),
        "recent_incidents": [],
    }
    params = {
        "tenant_id": tenant_id,
        "day_ago": now - timedelta(hours=24),
        "week_ago": now - timedelta(days=7),
        "degraded": _INCIDENT_EVENTS[0],
        "recovered": _INCIDENT_EVENTS[1],
    }
    try:
        counts = await fetch_one(
            session,
            """
            SELECT
                count(*) FILTER (WHERE event_type = :degraded AND occurred_at >= :day_ago) AS disconnects_24h,
                count(*) FILTER (WHERE event_type = :recovered AND occurred_at >= :day_ago) AS recoveries_24h,
                count(*) FILTER (WHERE event_type = :degraded AND occurred_at >= :week_ago) AS disconnects_7d,
                count(*) FILTER (
                    WHERE occurred_at >= :day_ago
                      AND (event_type LIKE '%FAIL%' OR event_type LIKE '%ERROR%' OR event_type LIKE '%REJECT%')
                ) AS failed_writes_24h
            FROM audit_events
            WHERE tenant_id = :tenant_id AND occurred_at >= :week_ago
            """,
            params,
        )
        if counts:
            summary["disconnects_24h"] = int(counts.get("disconnects_24h") or 0)
            summary["recoveries_24h"] = int(counts.get("recoveries_24h") or 0)
            summary["disconnects_7d"] = int(counts.get("disconnects_7d") or 0)
            summary["failed_writes_24h"] = int(counts.get("failed_writes_24h") or 0)
    except Exception:  # noqa: BLE001 - older test databases have no audit_events table
        pass
    try:
        rows = await fetch_all(
            session,
            """
            SELECT event_type, entity_type, entity_id, after_json, occurred_at
            FROM audit_events
            WHERE tenant_id = :tenant_id AND event_type IN (:degraded, :recovered)
            ORDER BY occurred_at DESC
            LIMIT :incident_limit
            """,
            {**params, "incident_limit": _INCIDENT_LIMIT},
        )
        incidents: list[dict[str, Any]] = []
        for row in rows:
            after = _as_json(row.get("after_json"))
            entity_id = row.get("entity_id")
            detail = after.get("last_error") or after.get("health")
            incidents.append(
                {
                    "event_type": str(row.get("event_type") or ""),
                    "occurred_at": iso_ms(row.get("occurred_at")),
                    "entity_id": str(entity_id) if entity_id is not None else None,
                    "detail": str(detail) if detail else None,
                }
            )
        summary["recent_incidents"] = incidents
    except Exception:  # noqa: BLE001
        summary["recent_incidents"] = []
    return summary


@router.get("/api/v1/overview")
async def overview(principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    now = utcnow()
    resources_count = await fetch_one(session, "SELECT count(*) AS count FROM resources WHERE tenant_id = :tenant_id AND archived_at IS NULL", {"tenant_id": tenant_id})
    machines = await fetch_one(session, "SELECT count(*) AS count FROM resources r JOIN resource_types t ON t.id = r.type_id WHERE r.tenant_id = :tenant_id AND t.key = 'machine' AND r.archived_at IS NULL", {"tenant_id": tenant_id})
    edges: list[dict[str, Any]] = []
    connection_items = await collect.list_connections(session, tenant_id, protocol=None, site_id=None, status=None)
    connection_states = [str(item["effective_health"]) for item in connection_items]
    health_counts: dict[str, int] = {}
    for state in connection_states:
        health_counts[state] = health_counts.get(state, 0) + 1
    online_edges = 0
    overall_collector_status = "IDLE"
    runtime_rows: list[dict[str, Any]] = []
    try:
        async with session.begin_nested():
            runtime_rows = await fetch_all(
                session,
                """
                SELECT instance_id, role, health, broker_ok, queues_json, last_heartbeat
                FROM collector_runtime_status
                ORDER BY last_heartbeat DESC
                """,
                {},
            )
    except SQLAlchemyError:
        runtime_rows = []
    cfg = _settings()
    _col_on, ov_broker_ok, ov_storage_ok = extract_runtime_health(
        runtime_rows, now=now, tdengine_configured=bool(cfg.tdengine_dsn)
    )
    if cfg.collector_mode == "acquisition" or (not edges and runtime_rows):
        acq_rows = [row for row in runtime_rows if row.get("role") == "acquisition"]
        if acq_rows:
            acq_states: list[str] = []
            for row in acq_rows:
                health_raw = str(row.get("health") or "").upper()
                if not heartbeat_fresh(row.get("last_heartbeat"), now) or health_raw in {"OFFLINE", "DOWN"}:
                    acq_states.append("OFFLINE")
                elif health_raw == "DEGRADED" or not bool(row.get("broker_ok", True)):
                    acq_states.append("DEGRADED")
                else:
                    acq_states.append("ONLINE")
            computed = collector_status(acq_states)
            ing_rows = [row for row in runtime_rows if row.get("role") == "ingestion"]
            if computed == "ONLINE" and (ing_rows or cfg.tdengine_dsn):
                ing_healthy = any(
                    heartbeat_fresh(row.get("last_heartbeat"), now)
                    and str(row.get("health") or "").upper() not in {"OFFLINE", "DOWN"}
                    and bool(row.get("broker_ok", True))
                    for row in ing_rows
                )
                if not ing_healthy:
                    computed = "DEGRADED"
            overall_collector_status = computed
        elif cfg.collector_mode == "acquisition" and not edges:
            overall_collector_status = "OFFLINE" if connection_items else "NONE"
    storage = await telemetry.storage_overview(session, tenant_id)
    metadata_db_bytes = await _metadata_db_bytes(session)
    last_obs = await fetch_one(session, "SELECT max(received_time) AS last_at FROM latest_signal_state WHERE tenant_id = :tenant_id", {"tenant_id": tenant_id})
    recent_errors = [
        {"id": item["id"], "name": item["name"], "last_error": item["last_error"], "health": item["health"], "effective_health": item["effective_health"]}
        for item in connection_items
        if item.get("last_error") and item["effective_health"] in {"DEGRADED", "HEALTHY"}
    ][:8]

    local_resources = int(resources_count["count"]) if resources_count else 0
    local_machines = int(machines["count"]) if machines else 0
    fleet_summary: dict[str, Any] | None = None
    prof = await get_profile(session) if isinstance(session, AsyncSession) else None
    is_center = bool(prof and str(prof.get("role") or "").upper() == "CENTER")
    if is_center or isinstance(session, AsyncSession):
        summary = await center_fleet_overview(session, tenant_id)
        if is_center or summary["total"] > 0:
            fleet_summary = summary
            edges = summary["edges"]
            online_edges = summary["online"]
            if summary["mirrored_resources"] > 0:
                local_resources += summary["mirrored_resources"]

    broker_health = "HEALTHY" if ov_broker_ok is True else ("DEGRADED" if ov_broker_ok is False else "UNKNOWN")
    storage_health = "HEALTHY" if ov_storage_ok is True else ("DEGRADED" if ov_storage_ok is False else "UNKNOWN")
    ingest_per_minute = int(storage.get("ingest_per_minute") or 0)

    # ---- commercial summaries (additive, each query schema-safe) ----
    resources_summary = await _resources_summary(session, tenant_id)
    recording = await _recording_counts(session, tenant_id)
    observations = int(storage.get("observations") or 0)
    historian_bytes = storage.get("disk_bytes")
    metadata_bytes = metadata_db_bytes
    total_bytes = historian_bytes + metadata_bytes if historian_bytes is not None and metadata_bytes is not None else None
    storage_growth = {
        "total_observations": observations,
        # Total on-disk footprint of the installation: time-series store + control-plane database.
        "disk_bytes": total_bytes,
        "measured_at": iso_ms(storage.get("measured_at")),
        "approximate": bool(storage.get("approximate")),
        "historian_bytes": historian_bytes,
        "metadata_bytes": metadata_bytes,
        "oldest_at": iso_ms(storage.get("oldest")),
        "newest_at": iso_ms(storage.get("newest")),
        "growth_per_day": _growth_per_day(observations, storage.get("oldest"), storage.get("newest")),
        "growth_bytes_per_day": _growth_bytes_per_day(historian_bytes or 0, storage.get("oldest"), storage.get("newest")),
        "recording_active": recording["recording_active"],
        "recording_paused": recording["recording_paused"],
        "recording_error": recording["recording_error"],
        "outbox_pending": recording["outbox_pending"],
        "outbox_failed": recording["outbox_failed"],
        "hourly_ingestion_24h": list(storage.get("hourly_ingestion_24h") or []),
    }
    infrastructure_health = {
        "collector_status": overall_collector_status,
        "broker_health": broker_health,
        "storage_health": storage_health,
        "ingest_per_minute": ingest_per_minute,
        "backlog_messages": int(storage.get("backlog") or 0),
        "quarantine_count": int(storage.get("quarantine") or 0),
    }
    reliability_summary = await _reliability_summary(session, tenant_id, connection_items, now)

    return {
        "resources": local_resources,
        "machines": local_machines,
        "active_connections": sum(1 for item in connection_items if item.get("status") == "ACTIVE"),
        "connections_online": health_counts.get("HEALTHY", 0),
        "connections_idle": health_counts.get("IDLE", 0),
        "connections_degraded": health_counts.get("DEGRADED", 0),
        "connections_paused": health_counts.get("PAUSED", 0),
        # Connections expected to deliver data: idle (no signals) and paused ones never make the
        # overview "Attention needed" (R3-CN-03); data_collection_status applies the same rule.
        "connections_working": sum(count for state, count in health_counts.items() if state not in {"IDLE", "PAUSED", "ARCHIVED"}),
        "connections_total": len(connection_items),
        "healthy_edges": online_edges,
        "edges_online": online_edges,
        "edges_total": len(edges),
        "fleet_summary": fleet_summary,
        "collector_status": overall_collector_status,
        "broker_health": broker_health,
        "storage_health": storage_health,
        "data_collection_status": data_collection_status(connection_states),
        "last_data_at": iso_ms(last_obs["last_at"]) if last_obs else None,
        "ingest_per_minute": storage["ingest_per_minute"],
        "messages_per_min": storage["ingest_per_minute"],
        "generated_at": iso_ms(now),
        "edges": edges,
        "connection_health": [{"health": state, "count": count} for state, count in sorted(health_counts.items())],
        "recent_errors": recent_errors,
        "resources_summary": resources_summary,
        "infrastructure_health": infrastructure_health,
        "storage_growth": storage_growth,
        "reliability_summary": reliability_summary,
    }
