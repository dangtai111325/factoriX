"""Installation overview. Moved verbatim from ``factorix.transport.app`` (R2-E B2, move-only).

The commercial overview adds read-only summaries (``resources_summary``,
``infrastructure_health``, ``storage_growth`` and ``reliability_summary``). Every one of them is
additive: the original response keys keep their meaning, and each extra query is wrapped so a
partial or older schema never breaks the endpoint.
"""

from __future__ import annotations

import asyncio
import json
import math
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Depends
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.health import broker_depth
from factorix.application.installation import get_profile
from factorix.application.replication.adapters import center_fleet_overview, list_replica_connections
from factorix.modules import collect, telemetry
from factorix.modules.history_repository import get_history_provider
from factorix.modules.live_state import extract_runtime_health
from factorix.domain.health import collector_status, data_collection_status, heartbeat_fresh
from factorix.modules.common import fetch_all, fetch_one, iso_ms, utcnow

from factorix.transport.http.routing import RouteTable

from factorix.transport.http.deps import _ids, _settings, admin, db_session

router = RouteTable()

_INCIDENT_EVENTS = ("CONNECTION_DEGRADED", "CONNECTION_RECOVERED")
_INCIDENT_LIMIT = 10
_DEGRADED_LIMIT = 10
_QUARANTINE_WINDOW_DAYS = 30
_QUARANTINE_CATEGORIES = (
    "TDENGINE_REJECTED",
    "MANAGED_TDENGINE_REJECTED",
    "OWNERSHIP_SCOPE_MISMATCH",
    "EPOCH",
    "INVALID_PAYLOAD",
    "OTHER",
)
_LATENCY_SAMPLE_CAP = 5000


def _opt_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return round(number, 2)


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
    """Unified resource totals (local Center + active-mounted Edge mirrors) and type breakdown."""
    summary: dict[str, Any] = {
        "total": 0,
        "local_total": 0,
        "mirrored_total": 0,
        "with_signals": 0,
        "by_type": [],
    }
    local_total = 0
    try:
        row = await fetch_one(
            session,
            "SELECT count(*) AS count FROM resources WHERE tenant_id = :tenant_id AND archived_at IS NULL",
            {"tenant_id": tenant_id},
        )
        local_total = int(row["count"]) if row and row.get("count") is not None else 0
    except Exception:  # noqa: BLE001 - optional summary: never break the overview
        local_total = 0
    summary["local_total"] = local_total

    mirrored_rows: list[dict[str, Any]] = []
    try:
        from factorix.application.replication.mounts import load_mounted_resource_rows

        mirrored_rows = await load_mounted_resource_rows(session, tenant_id)
    except Exception:  # noqa: BLE001 - mirrored hierarchy is optional
        mirrored_rows = []
    summary["mirrored_total"] = len(mirrored_rows)
    summary["total"] = local_total + len(mirrored_rows)

    with_signals = 0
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
        with_signals = int(row["count"]) if row and row.get("count") is not None else 0
    except Exception:  # noqa: BLE001
        with_signals = 0
    if mirrored_rows:
        mirrored_ids = [str(item["id"]) for item in mirrored_rows if item.get("id")]
        try:
            row = await fetch_one(
                session,
                """
                SELECT count(DISTINCT rs.mapped_resource_id) AS count
                FROM replica_signals rs
                JOIN fleet_installations fi
                  ON fi.tenant_id = rs.tenant_id AND fi.origin_installation_id = rs.origin_installation_id
                WHERE rs.tenant_id = :tenant_id
                  AND rs.status = 'ACTIVE'
                  AND rs.accessible = TRUE
                  AND fi.enrollment_state <> 'REVOKED'
                  AND rs.mapped_resource_id = ANY(CAST(:ids AS uuid[]))
                """,
                {"tenant_id": tenant_id, "ids": mirrored_ids},
            )
            with_signals += int(row["count"]) if row and row.get("count") is not None else 0
        except Exception:  # noqa: BLE001
            pass
    summary["with_signals"] = with_signals

    by_type: dict[str, dict[str, Any]] = {}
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
        for item in rows:
            key = str(item.get("key") or "")
            if not key:
                continue
            by_type[key] = {
                "key": key,
                "name": str(item.get("name") or key),
                "count": int(item.get("count") or 0),
            }
    except Exception:  # noqa: BLE001
        by_type = {}
    for item in mirrored_rows:
        key = str(item.get("type_key") or "").lower()
        if not key:
            continue
        entry = by_type.get(key)
        if entry is None:
            by_type[key] = {
                "key": key,
                "name": str(item.get("type_name") or key),
                "count": 1,
            }
        else:
            entry["count"] = int(entry["count"]) + 1
    summary["by_type"] = sorted(by_type.values(), key=lambda entry: (-int(entry["count"]), str(entry["name"])))
    return summary


async def _quarantine_diagnostics(session: AsyncSession, tenant_id: Any, now: datetime) -> dict[str, Any]:
    """Bounded tenant-scoped aggregate of ingestion quarantine categories.

    Never selects or returns raw reason text or payloads. When the table/query is unavailable,
    every count is None (unknown) instead of misleading zeros.
    """
    categories: dict[str, dict[str, Any]] = {
        category: {"category": category, "total": 0, "last_24h": 0, "latest_at": None}
        for category in _QUARANTINE_CATEGORIES
    }
    available = False
    window_start = now - timedelta(days=_QUARANTINE_WINDOW_DAYS)
    day_ago = now - timedelta(hours=24)
    try:
        sql = """
            SELECT
                CASE
                    WHEN LOWER(COALESCE(reason, '')) LIKE 'managed_tdengine_rejected%' THEN 'MANAGED_TDENGINE_REJECTED'
                    WHEN LOWER(COALESCE(reason, '')) LIKE 'tdengine_rejected%' THEN 'TDENGINE_REJECTED'
                    WHEN LOWER(COALESCE(reason, '')) LIKE '%scope%'
                      OR LOWER(COALESCE(reason, '')) LIKE '%not bound%'
                      OR LOWER(COALESCE(reason, '')) LIKE '%tenant_mismatch%'
                      OR LOWER(COALESCE(reason, '')) LIKE '%ownership%'
                      OR LOWER(COALESCE(reason, '')) LIKE '%enrolled edge%' THEN 'OWNERSHIP_SCOPE_MISMATCH'
                    WHEN LOWER(COALESCE(reason, '')) LIKE '%epoch%' THEN 'EPOCH'
                    WHEN LOWER(COALESCE(reason, '')) LIKE '%invalid%'
                      OR LOWER(COALESCE(reason, '')) LIKE '%oversize%'
                      OR LOWER(COALESCE(reason, '')) LIKE '%calculated%'
                      OR LOWER(COALESCE(reason, '')) LIKE '%validation%'
                      OR LOWER(COALESCE(reason, '')) LIKE '%malformed%' THEN 'INVALID_PAYLOAD'
                    ELSE 'OTHER'
                END AS category,
                COUNT(*) AS total,
                SUM(CASE WHEN received_time >= :day_ago THEN 1 ELSE 0 END) AS last_24h,
                MAX(received_time) AS latest_at
            FROM observation_quarantine
            WHERE tenant_id = :tenant_id
              AND received_time >= :window_start
            GROUP BY 1
        """
        params = {"tenant_id": tenant_id, "day_ago": day_ago, "window_start": window_start}
        if hasattr(session, "begin_nested"):
            async with session.begin_nested():
                rows = await fetch_all(session, sql, params)
        else:
            rows = await fetch_all(session, sql, params)
        available = True
    except Exception:  # noqa: BLE001 - optional diagnostics: report unknown on failure
        rows = []
        available = False
    if available:
        for row in rows:
            category = str(row.get("category") or "OTHER")
            if category not in categories:
                category = "OTHER"
            entry = categories[category]
            entry["total"] = int(entry["total"]) + int(row.get("total") or 0)
            entry["last_24h"] = int(entry["last_24h"]) + int(row.get("last_24h") or 0)
            latest = _as_datetime(row.get("latest_at"))
            if latest is not None:
                prev = _as_datetime(entry.get("latest_at"))
                if prev is None or latest > prev:
                    entry["latest_at"] = iso_ms(latest)
        total = sum(int(item["total"]) for item in categories.values())
        last_24h = sum(int(item["last_24h"]) for item in categories.values())
        latest_values = [d for d in (_as_datetime(item.get("latest_at")) for item in categories.values()) if d is not None]
        latest_at = iso_ms(max(latest_values)) if latest_values else None
    else:
        for item in categories.values():
            item["total"] = None
            item["last_24h"] = None
            item["latest_at"] = None
        total = None
        last_24h = None
        latest_at = None
    return {
        "available": available,
        "window_days": _QUARANTINE_WINDOW_DAYS,
        "sampled_at": iso_ms(now),
        "total": total,
        "last_24h": last_24h,
        "latest_at": latest_at,
        "categories": categories,
        "category_order": list(_QUARANTINE_CATEGORIES),
        "note": "Aggregate counts only; raw quarantine reasons and payloads are not exposed.",
    }


async def _replica_latency_evidence(session: AsyncSession, tenant_id: Any, now: datetime) -> dict[str, Any]:
    """Bounded latency evidence over the latest replica_latest snapshot (no raw histories)."""
    base: dict[str, Any] = {
        "available": False,
        "scope": "replica_latest_latest_snapshot",
        "sample_limit": _LATENCY_SAMPLE_CAP,
        "sample_count": None,
        "sampled_at": iso_ms(now),
        "note": "Latest replica_latest snapshot aggregate; not a history query and not an end-to-end UI P95.",
    }
    try:
        sql = """
            WITH sample AS (
                SELECT rl.source_time, rl.event_time, rl.edge_received_time,
                       rl.center_received_at, rl.center_applied_at, rl.updated_at
                FROM replica_latest rl
                JOIN replica_signals rs
                  ON rs.tenant_id = rl.tenant_id
                 AND rs.center_id = rl.mapped_source_id
                 AND rs.origin_installation_id = rl.origin_installation_id
                JOIN fleet_installations fi
                  ON fi.tenant_id = rl.tenant_id
                 AND fi.origin_installation_id = rl.origin_installation_id
                WHERE rl.tenant_id = :tid
                  AND rl.representation = 'signal'
                  AND rs.status = 'ACTIVE'
                  AND rs.accessible = TRUE
                  AND fi.enrollment_state <> 'REVOKED'
                ORDER BY rl.center_applied_at DESC
                LIMIT :cap
            )
            SELECT
                COUNT(*) AS sample_count,
                COUNT(source_time) AS source_time_count,
                COUNT(*) FILTER (WHERE source_time IS NULL AND event_time IS NOT NULL) AS event_fallback_count,
                COUNT(edge_received_time) AS edge_received_time_count,
                COUNT(COALESCE(source_time, event_time)) AS age_count,
                MAX(center_applied_at) AS latest_center_applied_at,
                MAX(source_time) AS latest_source_time,
                MAX(event_time) AS latest_event_time,
                MAX(edge_received_time) AS latest_edge_received_time,
                MAX(updated_at) AS latest_updated_at,
                percentile_cont(0.5) WITHIN GROUP (
                    ORDER BY (CAST(EXTRACT(EPOCH FROM (center_applied_at - source_time)) AS double precision) * 1000.0)
                ) FILTER (WHERE source_time IS NOT NULL) AS applied_from_source_p50_ms,
                percentile_cont(0.95) WITHIN GROUP (
                    ORDER BY (CAST(EXTRACT(EPOCH FROM (center_applied_at - source_time)) AS double precision) * 1000.0)
                ) FILTER (WHERE source_time IS NOT NULL) AS applied_from_source_p95_ms,
                percentile_cont(0.5) WITHIN GROUP (
                    ORDER BY (CAST(EXTRACT(EPOCH FROM (center_applied_at - event_time)) AS double precision) * 1000.0)
                ) FILTER (WHERE source_time IS NULL AND event_time IS NOT NULL) AS applied_from_event_fallback_p50_ms,
                percentile_cont(0.95) WITHIN GROUP (
                    ORDER BY (CAST(EXTRACT(EPOCH FROM (center_applied_at - event_time)) AS double precision) * 1000.0)
                ) FILTER (WHERE source_time IS NULL AND event_time IS NOT NULL) AS applied_from_event_fallback_p95_ms,
                percentile_cont(0.5) WITHIN GROUP (
                    ORDER BY (CAST(EXTRACT(EPOCH FROM (center_applied_at - edge_received_time)) AS double precision) * 1000.0)
                ) FILTER (WHERE edge_received_time IS NOT NULL) AS edge_to_applied_p50_ms,
                percentile_cont(0.95) WITHIN GROUP (
                    ORDER BY (CAST(EXTRACT(EPOCH FROM (center_applied_at - edge_received_time)) AS double precision) * 1000.0)
                ) FILTER (WHERE edge_received_time IS NOT NULL) AS edge_to_applied_p95_ms,
                percentile_cont(0.5) WITHIN GROUP (
                    ORDER BY (CAST(EXTRACT(EPOCH FROM (CAST(:now AS timestamptz) - COALESCE(source_time, event_time))) AS double precision) * 1000.0)
                ) FILTER (WHERE COALESCE(source_time, event_time) IS NOT NULL) AS age_p50_ms,
                percentile_cont(0.95) WITHIN GROUP (
                    ORDER BY (CAST(EXTRACT(EPOCH FROM (CAST(:now AS timestamptz) - COALESCE(source_time, event_time))) AS double precision) * 1000.0)
                ) FILTER (WHERE COALESCE(source_time, event_time) IS NOT NULL) AS age_p95_ms,
                MAX(CAST(EXTRACT(EPOCH FROM (CAST(:now AS timestamptz) - COALESCE(source_time, event_time))) AS double precision) * 1000.0)
                    FILTER (WHERE COALESCE(source_time, event_time) IS NOT NULL) AS age_max_ms
            FROM sample
        """
        params = {"tid": tenant_id, "cap": _LATENCY_SAMPLE_CAP, "now": now}
        if hasattr(session, "begin_nested"):
            async with session.begin_nested():
                row = await fetch_one(session, sql, params)
        else:
            row = await fetch_one(session, sql, params)
        if row is None:
            return base
        sample_count = int(row.get("sample_count") or 0)
        return {
            **base,
            "available": True,
            "sample_count": sample_count,
            "sample_at_cap": sample_count >= _LATENCY_SAMPLE_CAP,
            "source_basis": {
                "source_time_count": int(row.get("source_time_count") or 0),
                "event_time_fallback_count": int(row.get("event_fallback_count") or 0),
                "applied_from_source": {
                    "count": int(row.get("source_time_count") or 0),
                    "p50_ms": _opt_float(row.get("applied_from_source_p50_ms")),
                    "p95_ms": _opt_float(row.get("applied_from_source_p95_ms")),
                },
                "applied_from_event_fallback": {
                    "count": int(row.get("event_fallback_count") or 0),
                    "p50_ms": _opt_float(row.get("applied_from_event_fallback_p50_ms")),
                    "p95_ms": _opt_float(row.get("applied_from_event_fallback_p95_ms")),
                },
            },
            "edge_received_to_center_applied": {
                "count": int(row.get("edge_received_time_count") or 0),
                "p50_ms": _opt_float(row.get("edge_to_applied_p50_ms")),
                "p95_ms": _opt_float(row.get("edge_to_applied_p95_ms")),
            },
            "age_now_to_source_or_event": {
                "count": int(row.get("age_count") or 0),
                "p50_ms": _opt_float(row.get("age_p50_ms")),
                "p95_ms": _opt_float(row.get("age_p95_ms")),
                "max_ms": _opt_float(row.get("age_max_ms")),
            },
            "latest": {
                "source_time": iso_ms(row.get("latest_source_time")),
                "event_time": iso_ms(row.get("latest_event_time")),
                "edge_received_time": iso_ms(row.get("latest_edge_received_time")),
                "center_applied_at": iso_ms(row.get("latest_center_applied_at")),
                "updated_at": iso_ms(row.get("latest_updated_at")),
            },
        }
    except Exception:  # noqa: BLE001 - optional evidence: report unavailable on older/partial schemas
        return base


async def _local_latency_evidence(session: AsyncSession, tenant_id: Any, now: datetime) -> dict[str, Any]:
    """Bounded local latest ingestion latency from latest_signal_state (no raw histories)."""
    base: dict[str, Any] = {
        "available": False,
        "scope": "local_latest_signal_state_snapshot",
        "sample_limit": _LATENCY_SAMPLE_CAP,
        "sample_count": None,
        "sampled_at": iso_ms(now),
        "note": "Latest local latest_signal_state snapshot aggregate; not a history query.",
    }

    def _run(with_ingested: bool):
        ingested_cols = ""
        ingested_metrics = ""
        if with_ingested:
            ingested_cols = ", l.ingested_at"
            ingested_metrics = """
                COUNT(ingested_at) AS ingested_count,
                percentile_cont(0.5) WITHIN GROUP (
                    ORDER BY (CAST(EXTRACT(EPOCH FROM (ingested_at - received_time)) AS double precision) * 1000.0)
                ) FILTER (WHERE ingested_at IS NOT NULL) AS persist_p50_ms,
                percentile_cont(0.95) WITHIN GROUP (
                    ORDER BY (CAST(EXTRACT(EPOCH FROM (ingested_at - received_time)) AS double precision) * 1000.0)
                ) FILTER (WHERE ingested_at IS NOT NULL) AS persist_p95_ms,
                MAX(ingested_at) AS latest_ingested_at,
            """
        return f"""
            WITH sample AS (
                SELECT l.source_time, l.event_time, l.received_time, l.last_acquired_at{ingested_cols}
                FROM latest_signal_state l
                JOIN signal_definitions s
                  ON s.id = l.signal_id AND s.tenant_id = l.tenant_id
                WHERE l.tenant_id = :tid
                  AND s.status <> 'ARCHIVED'
                ORDER BY COALESCE(l.last_acquired_at, l.received_time, l.event_time) DESC
                LIMIT :cap
            )
            SELECT
                COUNT(*) AS sample_count,
                COUNT(source_time) AS source_time_count,
                COUNT(*) FILTER (WHERE source_time IS NULL AND event_time IS NOT NULL) AS event_fallback_count,
                COUNT(received_time) AS received_time_count,
                COUNT(last_acquired_at) AS acquired_count,
                COUNT(COALESCE(source_time, event_time)) AS age_count,
                MAX(received_time) AS latest_received_time,
                MAX(source_time) AS latest_source_time,
                MAX(event_time) AS latest_event_time,
                MAX(last_acquired_at) AS latest_last_acquired_at,
                percentile_cont(0.5) WITHIN GROUP (
                    ORDER BY (CAST(EXTRACT(EPOCH FROM (received_time - source_time)) AS double precision) * 1000.0)
                ) FILTER (WHERE source_time IS NOT NULL) AS received_from_source_p50_ms,
                percentile_cont(0.95) WITHIN GROUP (
                    ORDER BY (CAST(EXTRACT(EPOCH FROM (received_time - source_time)) AS double precision) * 1000.0)
                ) FILTER (WHERE source_time IS NOT NULL) AS received_from_source_p95_ms,
                percentile_cont(0.5) WITHIN GROUP (
                    ORDER BY (CAST(EXTRACT(EPOCH FROM (received_time - event_time)) AS double precision) * 1000.0)
                ) FILTER (WHERE source_time IS NULL AND event_time IS NOT NULL) AS received_from_event_fallback_p50_ms,
                percentile_cont(0.95) WITHIN GROUP (
                    ORDER BY (CAST(EXTRACT(EPOCH FROM (received_time - event_time)) AS double precision) * 1000.0)
                ) FILTER (WHERE source_time IS NULL AND event_time IS NOT NULL) AS received_from_event_fallback_p95_ms,
                percentile_cont(0.5) WITHIN GROUP (
                    ORDER BY (CAST(EXTRACT(EPOCH FROM (received_time - last_acquired_at)) AS double precision) * 1000.0)
                ) FILTER (WHERE last_acquired_at IS NOT NULL) AS acquired_to_received_p50_ms,
                percentile_cont(0.95) WITHIN GROUP (
                    ORDER BY (CAST(EXTRACT(EPOCH FROM (received_time - last_acquired_at)) AS double precision) * 1000.0)
                ) FILTER (WHERE last_acquired_at IS NOT NULL) AS acquired_to_received_p95_ms,
                {ingested_metrics}
                percentile_cont(0.5) WITHIN GROUP (
                    ORDER BY (CAST(EXTRACT(EPOCH FROM (CAST(:now AS timestamptz) - COALESCE(source_time, event_time))) AS double precision) * 1000.0)
                ) FILTER (WHERE COALESCE(source_time, event_time) IS NOT NULL) AS age_p50_ms,
                percentile_cont(0.95) WITHIN GROUP (
                    ORDER BY (CAST(EXTRACT(EPOCH FROM (CAST(:now AS timestamptz) - COALESCE(source_time, event_time))) AS double precision) * 1000.0)
                ) FILTER (WHERE COALESCE(source_time, event_time) IS NOT NULL) AS age_p95_ms,
                MAX(CAST(EXTRACT(EPOCH FROM (CAST(:now AS timestamptz) - COALESCE(source_time, event_time))) AS double precision) * 1000.0)
                    FILTER (WHERE COALESCE(source_time, event_time) IS NOT NULL) AS age_max_ms
            FROM sample
        """

    async def _query(with_ingested: bool):
        sql = _run(with_ingested)
        params = {"tid": tenant_id, "cap": _LATENCY_SAMPLE_CAP, "now": now}
        if hasattr(session, "begin_nested"):
            async with session.begin_nested():
                return await fetch_one(session, sql, params)
        return await fetch_one(session, sql, params)

    try:
        row = await _query(True)
        ingested_available = True
    except Exception:  # noqa: BLE001 - older schemas lack ingested_at
        ingested_available = False
        try:
            row = await _query(False)
        except Exception:  # noqa: BLE001
            return base
    if row is None:
        return base
    sample_count = int(row.get("sample_count") or 0)
    return {
        **base,
        "available": True,
        "ingested_at_available": ingested_available,
        "sample_count": sample_count,
        "sample_at_cap": sample_count >= _LATENCY_SAMPLE_CAP,
        "source_basis": {
            "source_time_count": int(row.get("source_time_count") or 0),
            "event_time_fallback_count": int(row.get("event_fallback_count") or 0),
            "received_from_source": {
                "count": int(row.get("source_time_count") or 0),
                "p50_ms": _opt_float(row.get("received_from_source_p50_ms")),
                "p95_ms": _opt_float(row.get("received_from_source_p95_ms")),
            },
            "received_from_event_fallback": {
                "count": int(row.get("event_fallback_count") or 0),
                "p50_ms": _opt_float(row.get("received_from_event_fallback_p50_ms")),
                "p95_ms": _opt_float(row.get("received_from_event_fallback_p95_ms")),
            },
        },
        "acquired_to_received": {
            "count": int(row.get("acquired_count") or 0),
            "p50_ms": _opt_float(row.get("acquired_to_received_p50_ms")),
            "p95_ms": _opt_float(row.get("acquired_to_received_p95_ms")),
        },
        "received_to_persisted": {
            "count": int(row.get("ingested_count") or 0) if ingested_available else None,
            "p50_ms": _opt_float(row.get("persist_p50_ms")) if ingested_available else None,
            "p95_ms": _opt_float(row.get("persist_p95_ms")) if ingested_available else None,
        },
        "age_now_to_source_or_event": {
            "count": int(row.get("age_count") or 0),
            "p50_ms": _opt_float(row.get("age_p50_ms")),
            "p95_ms": _opt_float(row.get("age_p95_ms")),
            "max_ms": _opt_float(row.get("age_max_ms")),
        },
        "latest": {
            "source_time": iso_ms(row.get("latest_source_time")),
            "event_time": iso_ms(row.get("latest_event_time")),
            "received_time": iso_ms(row.get("latest_received_time")),
            "last_acquired_at": iso_ms(row.get("latest_last_acquired_at")),
            "ingested_at": iso_ms(row.get("latest_ingested_at")) if ingested_available else None,
        },
    }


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
        # The current heartbeat can report a degraded count for the whole origin, but cannot
        # identify an individual mirrored connection. Do not show stale catalog names as live failures.
        if item.get("mirrored"):
            continue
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
    quarantine_diagnostics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Disconnects, recoveries, historian write rejects and incidents.

    ``failed_writes_24h`` counts real historian quarantine rejects
    (``TDENGINE_REJECTED`` / ``MANAGED_TDENGINE_REJECTED`` last 24 h), never audit-event
    name heuristics; it is ``None`` when quarantine diagnostics are unavailable.
    """
    summary: dict[str, Any] = {
        "disconnects_24h": 0,
        "disconnects_7d": 0,
        "recoveries_24h": 0,
        "failed_writes_24h": None,
        "failed_writes_source": "observation_quarantine:TDENGINE_REJECTED+MANAGED_TDENGINE_REJECTED:24h",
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
                count(*) FILTER (WHERE event_type = :degraded AND occurred_at >= :week_ago) AS disconnects_7d
            FROM audit_events
            WHERE tenant_id = :tenant_id AND occurred_at >= :week_ago
            """,
            params,
        )
        if counts:
            summary["disconnects_24h"] = int(counts.get("disconnects_24h") or 0)
            summary["recoveries_24h"] = int(counts.get("recoveries_24h") or 0)
            summary["disconnects_7d"] = int(counts.get("disconnects_7d") or 0)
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
    if quarantine_diagnostics and quarantine_diagnostics.get("available"):
        categories = quarantine_diagnostics.get("categories") or {}
        summary["failed_writes_24h"] = sum(
            int((categories.get(category) or {}).get("last_24h") or 0)
            for category in ("TDENGINE_REJECTED", "MANAGED_TDENGINE_REJECTED")
        )
    else:
        summary["failed_writes_24h"] = None
    return summary


async def _center_storage_health(tdengine_configured: bool) -> bool | None:
    # Center has no local ingestion worker. Probe its actual local historian on the read-only
    # probe pool, instead of assuming worker absence means TDengine failed.
    if not tdengine_configured:
        return None
    try:
        provider = get_history_provider()
        client = getattr(provider, "client", None)
        return bool(await asyncio.wait_for(client.ping(), timeout=2.0)) if client else False
    except Exception:  # noqa: BLE001 - storage status must not fail the entire overview
        return False


def _overview_connection_states(
    connection_items: list[dict[str, Any]], fleet_summary: dict[str, Any] | None,
) -> list[str]:
    """Local effective states plus measured per-origin OT health for fully visible mirrors."""
    states: list[str] = []
    mirrors: dict[str, list[dict[str, Any]]] = {}
    for item in connection_items:
        if item.get("mirrored"):
            mirrors.setdefault(str(item.get("origin_installation_id") or ""), []).append(item)
        else:
            states.append(str(item["effective_health"]))
    edges = {
        str(edge["origin_installation_id"]): edge
        for edge in (fleet_summary or {}).get("edges", [])
        if edge.get("origin_installation_id")
    }
    for origin, items in mirrors.items():
        inactive = []
        working = 0
        for item in items:
            status = str(item.get("status") or "").upper()
            health = str(item.get("effective_health") or "").upper()
            if status in {"PAUSED", "ARCHIVED"}:
                inactive.append(status)
            elif health == "IDLE":
                inactive.append("IDLE")
            else:
                working += 1
        states.extend(inactive)
        edge = edges.get(origin) or {}
        summary = edge.get("health_summary") or {}
        axes = summary.get("axes") if isinstance(summary, dict) else None
        ot = axes.get("ot_connection_health") if isinstance(axes, dict) else None
        counts = tuple(ot.get(key) for key in ("total", "healthy", "degraded")) if isinstance(ot, dict) else ()
        visible = len(items) - inactive.count("ARCHIVED")
        # The heartbeat describes the entire origin, so only use that aggregate when its
        # non-archived catalog count exactly matches the readable mirror set. Never assign
        # aggregate health to individual connections or include hidden connections.
        if (
            edge.get("link_status") == "ONLINE"
            and len(counts) == 3
            and all(type(n) is int and n >= 0 for n in counts)
            and counts[0] == visible
            and counts[1] + counts[2] <= working
        ):
            _, healthy, degraded = counts
            states.extend(["HEALTHY"] * healthy)
            states.extend(["DEGRADED"] * degraded)
            states.extend(["UNKNOWN"] * (working - healthy - degraded))
        else:
            # A mirror's catalog health is a historical snapshot, not a current OT report.
            # If the origin is offline or only partly visible, its working count is unknown.
            states.extend(["UNKNOWN"] * working)
    return states


@router.get("/api/v1/overview")
async def overview(principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function")) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    now = utcnow()
    resources_count = await fetch_one(session, "SELECT count(*) AS count FROM resources WHERE tenant_id = :tenant_id AND archived_at IS NULL", {"tenant_id": tenant_id})
    machines = await fetch_one(session, "SELECT count(*) AS count FROM resources r JOIN resource_types t ON t.id = r.type_id WHERE r.tenant_id = :tenant_id AND t.key = 'machine' AND r.archived_at IS NULL", {"tenant_id": tenant_id})
    edges: list[dict[str, Any]] = []
    connection_items = await collect.list_connections(session, tenant_id, protocol=None, site_id=None, status=None)
    try:
        # Unified counts include readable active-mounted Edge mirrors (read-only attribution fields).
        connection_items = list(connection_items) + list(await list_replica_connections(session, tenant_id))
    except Exception:  # noqa: BLE001 - replica tables are optional on base/older databases
        connection_items = list(connection_items)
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

    if is_center:
        overall_collector_status = "NONE"
        ov_storage_ok = await _center_storage_health(bool(cfg.tdengine_dsn))
    connection_states = _overview_connection_states(connection_items, fleet_summary)
    health_counts: dict[str, int] = {}
    for state in connection_states:
        health_counts[state] = health_counts.get(state, 0) + 1

    broker_health = "HEALTHY" if ov_broker_ok is True else ("DEGRADED" if ov_broker_ok is False else "UNKNOWN")
    storage_health = "HEALTHY" if ov_storage_ok is True else ("DEGRADED" if ov_storage_ok is False else "UNKNOWN")
    ingest_per_minute = int(storage.get("ingest_per_minute") or 0)

    # ---- commercial summaries (additive, each query schema-safe) ----
    quarantine_diagnostics = await _quarantine_diagnostics(session, tenant_id, now)
    replica_latency = await _replica_latency_evidence(session, tenant_id, now)
    local_latency = await _local_latency_evidence(session, tenant_id, now)
    latency_evidence = {
        "sampled_at": iso_ms(now),
        "replica_latest": replica_latency,
        "local_latest": local_latency,
        "note": "Bounded snapshot aggregates; not raw history queries and not end-to-end UI latency.",
    }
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
    # The storage overview's backlog counts collector-buffered observations, not RabbitMQ
    # messages. Use the current broker probe for the queue metric (both live and ingest lanes).
    backlog_messages, unacked_messages = broker_depth.queue_totals()
    infrastructure_health = {
        "collector_status": overall_collector_status,
        "broker_health": broker_health,
        "storage_health": storage_health,
        "ingest_per_minute": ingest_per_minute,
        "backlog_messages": backlog_messages,
        "unacked_messages": unacked_messages,
        "quarantine_count": int(storage.get("quarantine") or 0),
        "quarantine_diagnostics": quarantine_diagnostics,
    }
    reliability_summary = await _reliability_summary(
        session, tenant_id, connection_items, now, quarantine_diagnostics=quarantine_diagnostics
    )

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
        "quarantine_diagnostics": quarantine_diagnostics,
        "latency_evidence": latency_evidence,
    }
