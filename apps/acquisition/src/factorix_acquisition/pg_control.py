"""PostgreSQL direct commissioning claim/report and connection/runtime health reporter."""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

import asyncpg

from factorix.application.health.health_service import apply_collector_reports
from factorix_acquisition.config_provider import _table_exists, json_val

logger = logging.getLogger(__name__)
REPORT_BATCH_SIZE = 500


def _command_result(body: dict[str, Any]) -> dict[str, Any]:
    samples = body.get("samples")
    result: dict[str, Any] = dict(samples) if isinstance(samples, dict) else {"samples": samples or []}
    result.pop("meta", None)
    for key, rows_key, limit in (("browse", "items", 500), ("preview", "rows", 25)):
        value = body.get(key)
        if isinstance(value, dict) and isinstance(value.get(rows_key), (list, tuple)):
            rows = value[rows_key]
            result[key] = {**value, rows_key: list(rows[:limit]), "truncated": bool(value.get("truncated") or len(rows) > limit)}
        elif value is not None:
            result[key] = value
    return result


MAX_RESULT_BYTES = 256 * 1024


def _compact(value: Any) -> str:
    return json.dumps(value, default=str, ensure_ascii=False, separators=(",", ":"))


def _byte_size(value: Any) -> int:
    return len(_compact(value).encode("utf-8"))


def _capture_result(groups: list[dict[str, Any]]) -> str:
    # Reserve a topic/count/time summary for every group first. Then prefer
    # complete documents over duplicate raw text. Keep source order throughout.
    result: dict[str, Any] = {
        "samples": [], "browse": [], "truncated": True,
        "omitted_groups": len(groups), "omitted_messages": sum(group["count"] for group in groups),
        "summary_groups": len(groups), "raw_omitted_groups": len(groups),
    }
    # These counters start at their largest possible values. Each row is
    # charged one byte for a comma, including the first (slightly conservative).
    remaining = MAX_RESULT_BYTES - _byte_size(result)
    rows: list[dict[str, Any]] = result["samples"]
    included: list[dict[str, Any]] = []
    sizes: list[int] = []
    for group in groups:
        summary = {key: group.get(key) for key in ("topic", "count", "received_at")}
        summary["truncated"] = True
        size = _byte_size(summary)
        if size + 1 > remaining:
            continue
        remaining -= size + 1
        rows.append(summary)
        sizes.append(size)
        included.append(group)
        result["omitted_groups"] -= 1
        result["omitted_messages"] -= group["count"]

    def upgrade(index: int, candidate: dict[str, Any]) -> None:
        nonlocal remaining
        size = _byte_size(candidate)
        if size - sizes[index] <= remaining:
            remaining -= size - sizes[index]
            sizes[index] = size
            rows[index] = candidate

    for index, group in enumerate(included):
        if not group.get("truncated"):
            upgrade(index, {key: value for key, value in group.items() if key != "raw"})
    for index, group in enumerate(included):
        if group.get("truncated") or not rows[index]["truncated"]:
            upgrade(index, group)

    result["summary_groups"] = sum(bool(row["truncated"]) for row in rows)
    result["raw_omitted_groups"] = sum(not row["truncated"] and "raw" not in row for row in rows)
    if not (result["summary_groups"] or result["omitted_groups"] or result["raw_omitted_groups"]):
        return _compact({"samples": rows, "browse": []})
    return _compact(result)


def _bounded_result(body: dict[str, Any]) -> str:
    result = _command_result(body)
    groups = body.get("samples")
    if isinstance(groups, list) and groups and not result.get("browse") and all(
        isinstance(group, dict) and {"topic", "count", "truncated", "payload"} <= group.keys() for group in groups
    ):
        return _capture_result(groups)
    encoded = json.dumps(result, default=str, ensure_ascii=True)
    if len(encoded) <= MAX_RESULT_BYTES:
        return encoded
    return json.dumps({"truncated": True})


class PgControlPlane:
    """Direct PostgreSQL handler for commissioning jobs, connection health, and worker heartbeats."""

    def __init__(self, pool: asyncpg.Pool | None, instance_id: str = "local-acquisition-1") -> None:
        self.pool = pool
        self.instance_id = instance_id
        self._has_runtime_table: bool | None = None
        self._has_edge_table: bool | None = None

    def set_pool(self, pool: asyncpg.Pool | None) -> None:
        self.pool = pool
        self._has_runtime_table = None
        self._has_edge_table = None

    async def claim_commissioning_jobs(self, *, limit: int = 4) -> list[dict[str, Any]]:
        if self.pool is None or limit <= 0:
            return []
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                WITH picked AS (
                    SELECT j.id
                    FROM commissioning_jobs j
                    WHERE j.status = 'PENDING'
                      AND COALESCE((j.samples_json->'meta'->>'deadline_at')::timestamptz,
                                   j.started_at + interval '30 seconds') > clock_timestamp()
                    ORDER BY j.started_at NULLS LAST, j.id
                    LIMIT $1
                    FOR NO KEY UPDATE OF j SKIP LOCKED
                )
                UPDATE commissioning_jobs j
                SET status = 'RUNNING', started_at = now()
                FROM picked, connections c
                WHERE j.id = picked.id AND c.id = j.connection_id
                RETURNING j.id, j.connection_id, j.stages_json, j.samples_json, j.started_at,
                          clock_timestamp() AS db_now,
                          COALESCE((j.samples_json->'meta'->>'deadline_at')::timestamptz,
                                   j.started_at + interval '30 seconds') AS deadline_at,
                          c.protocol, c.config_json, c.endpoint_redacted, c.secret_ref, c.tenant_id, c.version AS connection_version
                """,
                int(limit),
            )
        jobs: list[dict[str, Any]] = []
        for row in rows:
            samples_json = json_val(row["samples_json"]) or {}
            meta = samples_json.get("meta") if isinstance(samples_json, dict) else {}
            if not isinstance(meta, dict):
                meta = {}
            override = meta.get("config_override")
            config = override if isinstance(override, dict) and override else (json_val(row["config_json"]) or {})
            protocol = str(row["protocol"])
            jobs.append(
                {
                    "id": str(row["id"]),
                    "connection_id": str(row["connection_id"]),
                    "tenant_id": str(row["tenant_id"]),
                    "stages_json": json_val(row["stages_json"]) or [],
                    "protocol": protocol,
                    "config_json": config,
                    "endpoint_redacted": row["endpoint_redacted"],
                    "secret_ref": str(row["secret_ref"]) if row["secret_ref"] else None,
                    "command_type": meta.get("command_type") or "COMMISSION",
                    "_claimed_at": row["started_at"],
                    "_deadline": time.monotonic() + (row["deadline_at"] - row["db_now"]).total_seconds(),
                    "mode": meta.get("mode") or "FULL",
                    "fields": meta.get("fields") or [],
                    "test_path": meta.get("test_path"),
                    "approved_post_version": meta.get("approved_post_version"),
                    "connection_version": row["connection_version"],
                    "topic_filter": meta.get("topic_filter"),
                    "topics": meta.get("topics") or [],
                    "path": meta.get("path") or (meta.get("topic_filter") if protocol == "http" else None),
                    "seconds": meta.get("seconds"),
                    "max_messages": meta.get("max_messages"),
                    "browse_node": meta.get("browse_node"),
                    **{key: meta[key] for key in ("source_config", "preview_limit", "browse_filter", "browse_limit") if key in meta},
                }
            )
        return jobs

    async def finish_commissioning(self, job_id: str, body: dict[str, Any]) -> None:
        if self.pool is None:
            raise RuntimeError("PostgreSQL pool is not available to report commissioning result.")
        status = str(body.get("status") or "FAILED").upper()
        if status not in {"PASSED", "FAILED", "CANCELLED"}:
            status = "FAILED"
        stages_json = json.dumps(body.get("stages") or [], default=str)
        samples_json = _bounded_result(body)
        error_code = body.get("error_code")
        diagnostic = str(body.get("diagnostic") or "")[:1000]
        uid = UUID(str(job_id))
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE commissioning_jobs
                SET status = $1,
                    stages_json = $2::jsonb,
                    completed_at = now(),
                    error_code = $3,
                    diagnostic = $4,
                    samples_json = $5::jsonb
                WHERE id = $6 AND status = 'RUNNING' AND started_at = $7::timestamptz
                  AND COALESCE((samples_json->'meta'->>'deadline_at')::timestamptz,
                               started_at + interval '30 seconds') > clock_timestamp()
                """,
                status,
                stages_json,
                error_code,
                diagnostic,
                samples_json,
                uid,
                body.get("_claimed_at"),
            )

    async def flush_connection_reports(self, reports: dict[str, dict[str, Any]], *, now: datetime | None = None) -> int:
        if not reports:
            return 0
        if self.pool is None:
            raise RuntimeError("PostgreSQL pool is not connected.")
        by_id: dict[UUID, dict[str, Any]] = {}
        for key, report in reports.items():
            if not isinstance(report, dict):
                continue
            try:
                by_id[UUID(str(key))] = report
            except ValueError:
                continue
        if not by_id:
            return 0
        current_now = now or datetime.now(timezone.utc)
        ids = sorted(by_id.keys(), key=str)
        updated = 0
        async with self.pool.acquire() as conn:
            for start in range(0, len(ids), REPORT_BATCH_SIZE):
                batch = ids[start : start + REPORT_BATCH_SIZE]
                async with conn.transaction():
                    # Never queue behind a long row lock (an operator editing the connection): the next
                    # heartbeat brings fresher evidence anyway.
                    await conn.execute("SET LOCAL lock_timeout = '2s'")
                    rows = await conn.fetch(
                        """
                        SELECT id, tenant_id, status, health, last_error, last_success_at
                        FROM connections
                        WHERE id = ANY($1::uuid[])
                        ORDER BY id
                        FOR NO KEY UPDATE
                        """,
                        batch,
                    )
                    if not rows:
                        continue
                    counts = await conn.fetch(
                        """
                        SELECT j.connection_id, count(DISTINCT b.signal_id) AS active_bindings
                        FROM acquisition_jobs j
                        JOIN source_fields f ON f.acquisition_job_id = j.id
                        JOIN signal_bindings b ON b.source_field_id = f.id
                        JOIN signal_definitions s ON s.id = b.signal_id
                        WHERE j.connection_id = ANY($1::uuid[]) AND b.enabled = TRUE AND b.valid_to IS NULL AND s.status = 'ACTIVE'
                        GROUP BY j.connection_id
                        """,
                        [r["id"] for r in rows],
                    )
                    bindings = {str(r["connection_id"]): int(r["active_bindings"] or 0) for r in counts}
                    # The single writer of connections.health (R2-E C2): acquisition submits its report.
                    updated += await apply_collector_reports(conn, rows, {key: by_id[key] for key in batch}, bindings, current_now)
        return updated

    async def record_heartbeat(
        self,
        *,
        health: str,
        software_version: str,
        spool_pending: int,
        fast_buffered: int,
        queues: dict[str, Any],
        revision: int,
        broker_ok: bool,
        config_in_sync: bool = True,
        diagnostic: str | None = None,
        now: datetime | None = None,
    ) -> None:
        if self.pool is None:
            return
        current_now = now or datetime.now(timezone.utc)
        norm_health = health.upper() if health.upper() in {"HEALTHY", "DEGRADED", "ACTIVE"} else "DEGRADED"
        async with self.pool.acquire() as conn:
            if self._has_runtime_table is None:
                self._has_runtime_table = await _table_exists(conn, "public.collector_runtime_status")
            if self._has_runtime_table:
                await conn.execute(
                    """
                    INSERT INTO collector_runtime_status (
                        instance_id, role, health, software_version, config_revision,
                        spool_pending, fast_buffered, broker_ok, queues_json, diagnostic,
                        last_heartbeat, updated_at
                    ) VALUES ($1, 'acquisition', $2, $3, $4, $5, $6, $7, $8::jsonb, $9, $10, $10)
                    ON CONFLICT (instance_id) DO UPDATE SET
                        health = EXCLUDED.health,
                        software_version = EXCLUDED.software_version,
                        config_revision = EXCLUDED.config_revision,
                        spool_pending = EXCLUDED.spool_pending,
                        fast_buffered = EXCLUDED.fast_buffered,
                        broker_ok = EXCLUDED.broker_ok,
                        queues_json = EXCLUDED.queues_json,
                        diagnostic = EXCLUDED.diagnostic,
                        last_heartbeat = EXCLUDED.last_heartbeat,
                        updated_at = EXCLUDED.updated_at
                    """,
                    self.instance_id,
                    norm_health,
                    software_version[:40],
                    int(revision),
                    max(0, int(spool_pending)),
                    max(0, int(fast_buffered)),
                    bool(broker_ok),
                    json.dumps(queues, default=str),
                    (diagnostic or "")[:500] or None,
                    current_now,
                )
