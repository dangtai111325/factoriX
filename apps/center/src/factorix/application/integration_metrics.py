"""Bounded integration telemetry. Observations are diagnostic and never gate the data path."""

from __future__ import annotations

import asyncio
import logging
from bisect import bisect_left
from collections import Counter
from datetime import datetime, timedelta, timezone
from time import monotonic
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.modules.common import execute, fetch_all
from factorix.platform.db import session_factory

logger = logging.getLogger(__name__)
BOUNDS_MS = (10, 50, 100, 250, 500, 1000, 2000, 5000, 10000)
_MAX_BUCKETS = 512
_MAX_ROWS = 64
_PERIOD = 15
_RETENTION = 7


class Bucket:
    def __init__(self):
        self.succeeded = self.failed = self.retries = self.bytes_sent = 0
        self.histogram = [0] * (len(BOUNDS_MS) + 1)

    def record(self, success: bool, size: int, elapsed_ms: float, retry: bool) -> None:
        self.succeeded += int(success)
        self.failed += int(not success)
        self.retries += int(retry)
        self.bytes_sent += size
        self.histogram[bisect_left(BOUNDS_MS, elapsed_ms)] += 1


class Metrics:
    def __init__(self):
        self.buckets = {}
        self.missing = 0
        self.active_sockets: Counter[tuple[UUID, UUID]] = Counter()

    def socket(self, principal, change: int) -> None:
        if principal:
            key = (principal.tenant_id, principal.installation_id)
            self.active_sockets[key] += change
            if not self.active_sockets[key]:
                del self.active_sockets[key]

    def record(self, principal, channel: str, category: str, success: bool, size: int, elapsed_ms: float,
               retry: bool = False) -> None:
        tenant = principal.tenant_id if principal else None
        installation = principal.installation_id if principal else None
        bucket = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        key = (tenant, installation, bucket, channel, category)
        if key not in self.buckets:
            if len(self.buckets) >= _MAX_BUCKETS:
                self.missing += 1
                return
            self.buckets[key] = Bucket()
        self.buckets[key].record(success, size, elapsed_ms, retry)

    def take(self) -> list:
        items = list(self.buckets.items())[:_MAX_ROWS]
        for key, _ in items:
            self.buckets.pop(key)
        return items

    async def flush(self, session: AsyncSession, items: list) -> int:
        if not items:
            return 0
        for (tenant, installation, bucket, channel, category), row in items:
            await execute(session, """
                INSERT INTO integration_metrics AS m (
                        tenant_id,installation_id,bucket,channel,category,succeeded,failed,retries,bytes_sent,histogram
                    ) VALUES (
                        :tenant,COALESCE(CAST(:installation AS uuid),(SELECT installation_id FROM installation_profile
                          WHERE singleton_id=1)),:bucket,:channel,:category,:succeeded,:failed,:retries,:bytes_sent,:histogram
                    )
                    ON CONFLICT (tenant_id,installation_id,bucket,channel,category) DO UPDATE SET
                        succeeded=m.succeeded+EXCLUDED.succeeded,failed=m.failed+EXCLUDED.failed,
                        retries=m.retries+EXCLUDED.retries,bytes_sent=m.bytes_sent+EXCLUDED.bytes_sent,
                        histogram=ARRAY(SELECT x+y FROM unnest(m.histogram,EXCLUDED.histogram) AS b(x,y))
                """, {"tenant": tenant, "installation": installation, "bucket": bucket, "channel": channel,
                      "category": category, "succeeded": row.succeeded, "failed": row.failed, "retries": row.retries,
                      "bytes_sent": row.bytes_sent, "histogram": row.histogram})
        return len(items)


metrics = Metrics()


async def run_metrics(*, leader: bool) -> None:
    factory = session_factory()
    purge_due = 0.0
    while True:
        await asyncio.sleep(_PERIOD)
        if not metrics.buckets and (not leader or monotonic() < purge_due):
            continue
        items = metrics.take()
        try:
            async with factory() as session, session.begin():
                await metrics.flush(session, items)
                if leader and monotonic() >= purge_due:
                    await execute(session, """
                        DELETE FROM integration_metrics WHERE bucket < now() - interval '1 day' * :days
                    """, {"days": _RETENTION})
                    purge_due = monotonic() + 3600
        except Exception:
            # Unknown commit outcome: avoid counting the same samples twice.
            metrics.missing += sum(row.succeeded + row.failed for _, row in items)
            logger.warning("Integration metrics are incomplete.")


def percentile_upper(histogram: list[int], percentile: int) -> int | None:
    """Nearest-rank upper bound, or None for an empty/overflow bucket."""
    if not 1 <= percentile <= 100:
        raise ValueError("percentile must be between 1 and 100")
    target = (percentile * sum(histogram) + 99) // 100
    if target:
        for upper, count in zip(BOUNDS_MS, histogram):
            target -= count
            if target <= 0:
                return upper
    return None


def _p95(histogram: list[int]) -> int | None:
    return percentile_upper(histogram, 95)


async def delivery_activity(session: AsyncSession, tenant: UUID, installation: UUID,
                            start: datetime, end: datetime) -> list[dict]:
    """Count durable attempts in the same window as traffic buckets.

    An event may target multiple outputs. Count its ID once per channel, each
    delivery once per channel, and each attempt separately. Retries are identified
    against the full delivery history, including attempts before the window.
    """
    params = {"tenant": tenant, "installation": installation, "start": start, "end": end}
    # One statement gives counts and latency bins the same PostgreSQL snapshot,
    # even while another worker finishes or inserts an attempt.
    cases = " ".join(f"WHEN extract(epoch FROM (a.finished_at-a.started_at))*1000 <= {bound} THEN {index}"
                     for index, bound in enumerate(BOUNDS_MS))
    rows = await fetch_all(session, """
        WITH activity AS MATERIALIZED (
            SELECT o.kind AS channel, d.event_id, d.id AS delivery_id, a.status, a.reason,
                   EXISTS (SELECT 1 FROM integration_delivery_attempts prior
                     WHERE prior.delivery_id=a.delivery_id
                       AND (prior.started_at,prior.id)<(a.started_at,a.id)) AS retry,
                   CASE WHEN a.finished_at IS NULL OR a.finished_at<a.started_at THEN NULL
                        ELSE CASE """ + cases + f""" ELSE {len(BOUNDS_MS)} END END AS bin
              FROM integration_outputs o
              JOIN integration_deliveries d ON d.tenant_id=o.tenant_id AND d.output_id=o.id
              JOIN integration_delivery_attempts a ON a.delivery_id=d.id
             WHERE o.tenant_id=:tenant AND o.installation_id=:installation
               AND a.started_at>=:start AND a.started_at<:end
        ), totals AS (
            SELECT channel, count(DISTINCT event_id) AS unique_events,
                   count(DISTINCT delivery_id) AS deliveries, count(*) AS attempts,
                   count(*) FILTER (WHERE retry) AS retries,
                   count(*) FILTER (WHERE status='SUCCESS' AND reason IS DISTINCT FROM 'BEST_EFFORT') AS succeeded,
                   count(*) FILTER (WHERE status='SUCCESS' AND reason='BEST_EFFORT') AS best_effort,
                   count(*) FILTER (WHERE status IN ('RETRY','FAILED')) AS failed,
                   count(*) FILTER (WHERE status='CANCELLED') AS cancelled,
                   count(*) FILTER (WHERE status='SENDING') AS in_flight
              FROM activity GROUP BY channel
        ), bins AS (
            SELECT channel,bin,count(*) AS n FROM activity WHERE bin IS NOT NULL GROUP BY channel,bin
        ), hist AS (
            SELECT channel,jsonb_object_agg(bin::text,n) AS counts FROM bins GROUP BY channel
        )
        SELECT totals.*,hist.counts FROM totals LEFT JOIN hist USING(channel) ORDER BY channel
    """, params)
    groups = {}
    for row in rows:
        group = dict(row)
        bins = group.pop("counts") or {}
        histogram = [0] * (len(BOUNDS_MS) + 1)
        for index, count in bins.items():
            histogram[int(index)] = count
        group["histogram"] = histogram
        groups[group["channel"]] = group
    for group in groups.values():
        group["p95_upper_ms"] = _p95(group["histogram"])
        group["timed_attempts"] = sum(group["histogram"])
    return list(groups.values())


async def snapshot(session: AsyncSession, tenant: UUID, installation: UUID, minutes: int) -> dict:
    now = datetime.now(timezone.utc)
    from_time = now.replace(second=0, microsecond=0) - timedelta(minutes=minutes - 1)
    params = {"tenant": tenant, "installation": installation, "start": from_time}
    rows = await fetch_all(session, """
        SELECT tenant_id,channel,category,bucket,succeeded,failed,retries,bytes_sent,histogram
          FROM integration_metrics WHERE installation_id=:installation
           AND (tenant_id=:tenant OR tenant_id IS NULL) AND bucket>=:start AND bucket<=now()
          ORDER BY bucket,channel,category
    """, params)
    grouped = {}
    for row in rows:
        anonymous = row["tenant_id"] is None
        group = grouped.setdefault((row["channel"], row["category"], anonymous), {
            "anonymous": anonymous, "channel": row["channel"], "category": row["category"], "succeeded": 0, "failed": 0, "retries": 0,
            "bytes_sent": 0, "histogram": [0] * (len(BOUNDS_MS) + 1), "observed_minutes": 0,
        })
        for name in ("succeeded", "failed", "retries", "bytes_sent"):
            group[name] += row[name]
        group["observed_minutes"] += 1
        group["histogram"] = [x + y for x, y in zip(group["histogram"], row["histogram"])]
    for group in grouped.values():
        group["p95_upper_ms"] = _p95(group["histogram"])
    outputs = await fetch_all(session, """
        SELECT o.id,o.kind,o.state,o.last_success_at,o.last_error,
               count(*) FILTER (WHERE d.status IN ('PENDING','SENDING')) AS pending,
               count(*) FILTER (WHERE d.status='FAILED') AS failed,
               min(d.created_at) FILTER (WHERE d.status IN ('PENDING','SENDING')) AS oldest_pending_at
          FROM integration_outputs o LEFT JOIN integration_deliveries d
            ON o.id=d.output_id AND o.tenant_id=d.tenant_id AND d.status IN ('PENDING','SENDING','FAILED')
         WHERE o.tenant_id=:tenant AND o.installation_id=:installation
         GROUP BY o.id ORDER BY o.id
    """, params)
    activity = await delivery_activity(session, tenant, installation, from_time, now)
    return {"generated_at": now, "window_start": from_time, "window_end": now,
            "window_basis": "UTC_MINUTE_BUCKETS_INCLUDING_CURRENT", "window_minutes": minutes,
            "delivery_activity": activity,
            "retention_days": _RETENTION, "bounds_ms": BOUNDS_MS, "channels": list(grouped.values()),
            "outputs": outputs, "unrecorded_local": metrics.missing,
            "local_open_sockets": metrics.active_sockets[tenant, installation]}
