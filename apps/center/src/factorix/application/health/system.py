"""Bounded operator measurements. Never query devices, mutate leases, or sample remote peers."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.fleet.service import PROTOCOL_MAX, PROTOCOL_MIN, _heartbeat_status
from factorix.application.health import broker_depth
from factorix.application.health.health_service import collector_report_state
from factorix.application.integration_metrics import snapshot
from factorix.application.live.latest_api import latest_states
from factorix.application.replication.adapters import load_replica_latest_states
from factorix.application.replication.capture import sync_quota_bytes
from factorix.domain.health import effective_connection_health, heartbeat_fresh
from factorix.modules.common import fetch_all, fetch_one
from factorix.modules.history_repository import get_history_provider
from factorix.modules.live_state import get_pipeline_evidence
from factorix.platform.settings import get_settings
from factorix.platform.tdengine import tenant_database_name

_PROCESS_START = monotonic()
_CGROUP = Path("/sys/fs/cgroup")
_MAX_SIGNALS = 2000
_MAX_CONNECTIONS = 200
_MAX_PEERS = 100
_STORAGE = {
    "managed": ["storage_objects", "storage_record_outbox"],
    "alarm": ["alarm_incidents", "alarm_transitions", "alarm_pending_samples"],
    "audit": ["audit_events"],
    "delivery": ["integration_deliveries", "integration_delivery_attempts"],
    "report": ["report_runs", "report_artifacts"],
    "backlog": ["replication_outbox", "replication_inbox", "replication_capture_intents"],
    "metrics": ["integration_metrics"],
}


def release_label(name: str, value: object) -> str | None:
    pattern = r"[0-9a-f]{7,64}" if name == "FACTORIX_RELEASE_COMMIT" else r"v?\d+\.\d+\.\d+(?:[-+.][A-Za-z0-9.-]{1,48})?"
    return value if isinstance(value, str) and re.fullmatch(pattern, value) else None


def _pressure(used: int | float | None, limit: int | float | None) -> str:
    if used is None or not limit:
        return "UNKNOWN"
    if used * 100 >= limit * 95:
        return "CRITICAL"
    return "WARNING" if used * 100 >= limit * 80 else "NORMAL"


def _limit_file(name: str) -> tuple[str, int | None]:
    """Distinguish an explicit cgroup 'max' from an unreadable limit."""
    try:
        raw = (_CGROUP / name).read_text().strip()
        if raw == "max":
            return "UNLIMITED", None
        limit = int(raw)
        return ("LIMITED", limit) if limit > 0 else ("UNKNOWN", None)
    except (OSError, ValueError):
        return "UNKNOWN", None


def _cpu_sample() -> tuple[int, str, float | None] | None:
    try:
        info = dict(row.split() for row in (_CGROUP / "cpu.stat").read_text().splitlines())
        usage = int(info["usage_usec"])
        if usage < 0:
            return None
    except (OSError, KeyError, ValueError):
        return None
    try:
        quota, period = (_CGROUP / "cpu.max").read_text().split()
        if int(period) <= 0:
            raise ValueError
        if quota == "max":
            return usage, "UNLIMITED", None
        cores = int(quota) / int(period)
        if cores > 0:
            return usage, "LIMITED", cores
    except (OSError, ValueError, ZeroDivisionError):
        pass
    return usage, "UNKNOWN", None


def disk_stats(data_dir: str) -> dict | None:
    if not data_dir:
        return None
    try:
        usage = shutil.disk_usage(data_dir)
    except OSError:
        return None
    return {"total": usage.total, "used": usage.used, "free": usage.free,
            "pressure": _pressure(usage.used, usage.total)}


async def host_stats(data_dir: str) -> dict:
    """Read the data filesystem and cgroup counters without assuming host capacity."""
    ram = cpu = None
    disk = disk_stats(data_dir)
    try:
        used = int((_CGROUP / "memory.current").read_text())
        if used < 0:
            raise ValueError
        limit_state, capacity = _limit_file("memory.max")
        ram = {"used": used, "limit": capacity, "limit_state": limit_state, "pressure": _pressure(used, capacity)}
    except (OSError, ValueError):
        pass
    start = monotonic()
    first = _cpu_sample()
    if first:
        await asyncio.sleep(.1)
        last = _cpu_sample()
        elapsed = monotonic() - start
        if last and elapsed > 0 and first[0] <= last[0] and first[1:] == last[1:]:
            used_cores = (last[0] - first[0]) / elapsed / 1_000_000
            limit_state, cores = first[1:]
            percent = round(used_cores * 100 / cores, 1) if cores else None
            cpu = {"used_cores": round(used_cores, 3), "limit_cores": cores, "limit_state": limit_state,
                   "pressure": _pressure(used_cores, cores), "percent": percent}
    return {"cpu_percent": cpu["percent"] if cpu else None, "cpu": cpu, "memory": ram, "disk": disk,
            "process_uptime_s": int(monotonic() - _PROCESS_START)}


async def _historian(tenant: UUID) -> dict:
    client = getattr(get_history_provider(), "client", None)
    if not client:
        return {"state": "UNKNOWN", "bytes": None}
    try:
        async with asyncio.timeout(2):
            if await client.ping():
                db = tenant_database_name(tenant, prefix=client.config.db_prefix)
                return {"state": "HEALTHY", "bytes": await client.measured_disk_bytes(db)}
            return {"state": "DEGRADED", "bytes": None}
    except (TimeoutError, OSError, RuntimeError, ValueError):
        return {"state": "UNKNOWN", "bytes": None}


def _broker(configured: bool = True) -> dict:
    evidence = broker_depth.latest() if configured else None
    info = {"state": "UNKNOWN", "ready": None, "unacked": None, "dead_letters": None, "oldest_s": None,
            "checked_at": None, "age_s": None, "measurement": "PENDING" if configured else "NOT_CONFIGURED"}
    if not evidence:
        return info
    info.update(checked_at=evidence.get("checked_at"), age_s=evidence["age_s"])
    if evidence["age_s"] > 2 * broker_depth.PROBE_EVERY_S:
        return {**info, "measurement": "STALE"}
    if not evidence["broker_ok"] or evidence.get("refresh_failed"):
        return {**info, "state": "DEGRADED", "measurement": "FAILED"}
    ready, unacked = broker_depth.queue_totals(evidence)
    missing = any(v is None for v in (ready, unacked, evidence["dlq_depth"]))
    if ready and evidence["oldest_age_s"] is None:
        missing = True
    return {**info, "state": "HEALTHY", "ready": ready, "unacked": unacked,
            "dead_letters": evidence["dlq_depth"], "oldest_s": evidence["oldest_age_s"] if ready else None,
            "measurement": "PARTIAL" if missing else "MEASURED"}


async def _collector(session: AsyncSession, tenant: UUID, now: datetime) -> dict:
    workers = await fetch_all(session, """
        SELECT role,health,last_heartbeat,broker_ok,spool_pending,fast_buffered,queues_json
          FROM collector_runtime_status WHERE role IN ('acquisition','ingestion')
          ORDER BY last_heartbeat DESC NULLS LAST LIMIT 20
    """, {})
    states = {}
    rate = pending = None
    for row in workers:
        role = row["role"]
        if role in states:
            continue
        current = heartbeat_fresh(row["last_heartbeat"], now)
        queues = row["queues_json"] or {}
        if not isinstance(queues, dict):
            queues = {}
        info = queues.get("runtime")
        report = collector_report_state(row["last_heartbeat"], info if isinstance(info, dict) else None, now)
        health = row["health"] if row["health"] in {"HEALTHY", "DEGRADED", "DOWN", "ONLINE", "OFFLINE"} else "UNKNOWN"
        states[role] = {"state": health if current else "OFFLINE", "last_heartbeat": row["last_heartbeat"],
                        "report": report.state if role == "acquisition" else None}
        if current and role == "ingestion":
            rates = queues.get("tenant_rates")
            value = rates.get(str(tenant)) if isinstance(rates, dict) else None
            if type(value) is int and value >= 0:
                rate = value
        if current and role == "acquisition" and row["spool_pending"] is not None and row["fast_buffered"] is not None:
            pending = row["spool_pending"] + row["fast_buffered"]
    return {"processes": states, "ingest_per_minute": rate, "pending": pending}


async def _connections(session: AsyncSession, tenant: UUID, collector: dict, now: datetime) -> dict:
    rows = await fetch_all(session, """
        WITH selected AS (
            SELECT id,tenant_id,protocol,status,health,last_success_at,count(*) OVER () AS total
              FROM connections WHERE tenant_id=:tenant AND archived_at IS NULL ORDER BY id LIMIT :limit
        )
        SELECT c.*,count(DISTINCT s.id) AS active_bindings
          FROM selected c LEFT JOIN acquisition_jobs j ON j.connection_id=c.id AND j.enabled
          LEFT JOIN source_fields f ON f.acquisition_job_id=j.id
          LEFT JOIN signal_bindings b ON b.source_field_id=f.id AND b.enabled AND b.valid_to IS NULL
          LEFT JOIN signal_definitions s ON s.id=b.signal_id AND s.tenant_id=c.tenant_id AND s.status='ACTIVE'
         GROUP BY c.id,c.tenant_id,c.protocol,c.status,c.health,c.last_success_at,c.total ORDER BY c.id
    """, {"tenant": tenant, "limit": _MAX_CONNECTIONS})
    evidence = get_pipeline_evidence().pipeline_summary(now)
    acquisition = collector["processes"].get("acquisition", {})
    online = acquisition.get("report") == "REPORTING" and acquisition.get("state") in {"HEALTHY", "ONLINE", "DEGRADED"}
    items = []
    for row in rows[:_MAX_CONNECTIONS]:
        status = effective_connection_health(status=row["status"], health=row["health"],
                                             active_bindings=row["active_bindings"],
                                             edge_health="ONLINE" if online else "OFFLINE")
        lag = evidence.get(str(row["id"]), {}).get("delivery_lag_ms") if online else None
        items.append({"id": row["id"], "protocol": row["protocol"], "state": status,
                      "last_success_at": row["last_success_at"], "live_lag_ms": lag,
                      "active_bindings": row["active_bindings"]})
    total = rows[0]["total"] if rows else 0
    return {"items": items, "total": total, "truncated": total > len(items)}


def _count_freshness(states: Counter, rows: list[dict]) -> None:
    for row in rows:
        value = row.get("freshness")
        states[value if value in {"STALE", "FRESH", "DELAYED", "NO_DATA"} else "UNKNOWN"] += 1


async def _replica_freshness(session: AsyncSession, tenant: UUID) -> dict:
    """Use the same visibility and WAN freshness decisions as the Center signal inspector.

    Limit candidates before projection. A withdrawn grant must disappear, never
    increment UNKNOWN or expose a hidden signal through the measured total.
    """
    candidates = await fetch_all(session, """
        SELECT s.center_id FROM replica_signals s
        JOIN fleet_installations f ON f.tenant_id=s.tenant_id
          AND f.origin_installation_id=s.origin_installation_id
        WHERE s.tenant_id=:tenant AND s.status='ACTIVE' AND s.accessible
          AND f.enrollment_state='CONFIRMED' AND f.revoked_at IS NULL
        ORDER BY s.center_id LIMIT :limit
    """, {"tenant": tenant, "limit": _MAX_SIGNALS + 1})
    ids = [row["center_id"] for row in candidates[:_MAX_SIGNALS]]
    states = Counter()
    at = datetime.now(timezone.utc)
    for index in range(0, len(ids), 200):
        visible = await load_replica_latest_states(session, tenant, ids[index:index + 200], now=at)
        _count_freshness(states, visible)
    return {"sampled": sum(states.values()), "truncated": len(candidates) > _MAX_SIGNALS, "states": dict(states)}


async def _freshness(session: AsyncSession, tenant: UUID) -> dict:
    active = await fetch_all(session, """
        SELECT id FROM signal_definitions WHERE tenant_id=:tenant AND status='ACTIVE'
        ORDER BY id LIMIT :limit
    """, {"tenant": tenant, "limit": _MAX_SIGNALS + 1})
    ids = [row["id"] for row in active[:_MAX_SIGNALS]]
    states = Counter()
    for index in range(0, len(ids), 200):
        rows = await latest_states(session, tenant, ids[index:index + 200])
        _count_freshness(states, rows)
    states["UNKNOWN"] += max(0, len(ids) - sum(states.values()))
    return {"sampled": len(ids), "truncated": len(active) > _MAX_SIGNALS, "states": dict(states)}


async def _peers(session: AsyncSession, tenant: UUID, role: str) -> tuple[list, int]:
    if role == "EDGE":
        rows = await fetch_all(session, """
            SELECT count(*) OVER () AS total,peer_installation_id AS origin_id,last_heartbeat_at AS heartbeat,sync_paused,
                   security_suspended,pending_outbox_bytes AS pending_bytes
              FROM peer_trust WHERE tenant_id=:tenant AND direction='EDGE_TO_CENTER'
                AND state IN ('ACTIVE','ROTATING') AND revoked_at IS NULL
                AND (expires_at IS NULL OR expires_at>now()) ORDER BY peer_installation_id LIMIT :limit
        """, {"tenant": tenant, "limit": _MAX_PEERS})
        quota = sync_quota_bytes()
        return [{
            "origin_id": row["origin_id"], "heartbeat": row["heartbeat"],
            "state": "PAUSED" if row["sync_paused"] or row["security_suspended"] else
                _heartbeat_status(row["heartbeat"], missing="UNKNOWN", active="ONLINE"),
            "pending_bytes": row["pending_bytes"], "quota": quota,
            "pressure": _pressure(row["pending_bytes"], quota),
        } for row in rows], (rows[0]["total"] if rows else 0)
    rows = await fetch_all(session, """
        SELECT count(*) OVER () AS total,f.origin_installation_id AS origin_id, f.last_seen_at AS heartbeat, f.link_status,
               f.last_successful_sync_at, f.desired_paused, f.desired_policy_revision, f.applied_policy_revision,
               f.health_summary_json->'axes'->'sync_health' AS backlog,
               c.applied_revision AS catalog_revision,
               checkpoints.latest_at,checkpoints.history_at
          FROM fleet_installations f LEFT JOIN replica_catalog_state c ON c.tenant_id=f.tenant_id
            AND c.origin_installation_id=f.origin_installation_id AND c.origin_tenant_id=f.origin_tenant_id
          LEFT JOIN LATERAL (
              SELECT max(updated_at) FILTER (WHERE stream_kind IN ('latest_signal','latest_model')) AS latest_at,
                     max(updated_at) FILTER (WHERE stream_kind IN (
                         'signal_operational','signal_recorded','model_snapshot','model_recorded')) AS history_at
                FROM replication_checkpoints
               WHERE tenant_id=f.tenant_id AND peer_installation_id=f.origin_installation_id AND contiguous_applied>0
          ) checkpoints ON true
         WHERE f.tenant_id=:tenant AND f.revoked_at IS NULL AND f.enrollment_state='CONFIRMED'
         ORDER BY f.origin_installation_id LIMIT :limit
    """, {"tenant": tenant, "limit": _MAX_PEERS})
    peers = []
    for row in rows:
        status = row["link_status"] if row["link_status"] in {"ONLINE", "OFFLINE", "PAUSED", "AUTH_ERROR",
            "INCOMPATIBLE", "REVOKED", "PAIRING", "UNPAIRED"} else "UNKNOWN"
        state = _heartbeat_status(row["heartbeat"], missing="UNKNOWN", active=status)
        backlog = row["backlog"] if state == "ONLINE" and isinstance(row["backlog"], dict) else {}
        pending = backlog.get("pending_bytes")
        peers.append({"origin_id": row["origin_id"], "heartbeat": row["heartbeat"],
                      "state": "PAUSED" if row["desired_paused"] else state,
                      "pending_bytes": pending if type(pending) is int and pending >= 0 else None,
                      "catalog_revision": row["catalog_revision"], "desired_revision": row["desired_policy_revision"],
                      "applied_revision": row["applied_policy_revision"], "latest_at": row["latest_at"],
                      "history_at": row["history_at"], "last_sync_at": row["last_successful_sync_at"]})
    return peers, (rows[0]["total"] if rows else 0)


async def _storage(session: AsyncSession) -> dict:
    rows = await fetch_all(session, """
        SELECT relname,pg_total_relation_size(oid) AS bytes FROM pg_class
        WHERE relnamespace='public'::regnamespace AND relname=ANY(:names)
    """, {"names": [name for tables in _STORAGE.values() for name in tables]})
    sizes = {row["relname"]: row["bytes"] for row in rows}
    groups = {group: sum(sizes[name] for name in tables) if all(name in sizes for name in tables) else None
              for group, tables in _STORAGE.items()}
    return groups


async def system_health(session: AsyncSession, tenant: UUID, minutes: int) -> dict:
    settings = get_settings()
    # Perform bounded service probes before the first database read.
    host, historian = await asyncio.gather(host_stats(settings.data_dir), _historian(tenant))
    identity = await fetch_one(session, """
        SELECT installation_id,role,pg_database_size(current_database()) AS database_bytes
          FROM installation_profile WHERE singleton_id=1
    """, {})
    now = datetime.now(timezone.utc)
    collector = await _collector(session, tenant, now)
    connections = await _connections(session, tenant, collector, now)
    freshness = await _freshness(session, tenant)
    replicas = await _replica_freshness(session, tenant) if identity["role"] == "CENTER" else None
    peers, peer_total = await _peers(session, tenant, identity["role"])
    groups = await _storage(session)
    integration = await snapshot(session, tenant, identity["installation_id"], minutes)
    alarm = await fetch_one(session, """
        SELECT count(*) AS enabled,min(next_due) AS next_due FROM alarm_rules WHERE tenant_id=:tenant AND enabled
    """, {"tenant": tenant})
    alarm["state"] = "IDLE" if not alarm["enabled"] else (
        "DELAYED" if alarm["next_due"] and (now - alarm["next_due"]).total_seconds() > 5 else "SCHEDULED")
    return {
        "at": now, "installation_id": identity["installation_id"], "role": identity["role"],
        "version": release_label("FACTORIX_RELEASE_VERSION", os.getenv("FACTORIX_RELEASE_VERSION")),
        "build": release_label("FACTORIX_RELEASE_COMMIT", os.getenv("FACTORIX_RELEASE_COMMIT")),
        "protocol": [PROTOCOL_MIN, PROTOCOL_MAX], "host": host,
        "postgres": {"state": "HEALTHY", "bytes": identity["database_bytes"]},
        "historian": historian, "broker": _broker(bool(getattr(settings, "rabbitmq_url", ""))), "collector": collector, "connections": connections,
        "freshness": freshness, "replica_freshness": replicas, "peers": peers, "peer_total": peer_total, "alarm": alarm,
        "storage": {"postgres_groups": groups, "retention_days": {"delivery": 7, "metrics": 7}},
        "integration": integration,
    }
