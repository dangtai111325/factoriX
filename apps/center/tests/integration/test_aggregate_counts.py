"""Quality counters for the legacy aggregate on the migrated PostgreSQL schema."""

from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

import pytest

from apps.center.tests.integration.test_edge_review_integration import _pg, _seed_tenant, _sql
from factorix.application.history.query_service import HistoryQueryService
from factorix.platform.db import ensure_observation_partitions


@pytest.mark.asyncio
async def test_aggregate_observations_counts_and_legacy_omission(monkeypatch):
    tenant, signal = uuid4(), uuid4()
    start = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    service = HistoryQueryService(pg_fallback=True)
    monkeypatch.setattr(service, "provider", lambda _session: None)
    async with _pg() as db:
        await _seed_tenant(db, tenant)
        await ensure_observation_partitions(db, today=start.date())
        for offset, quality, value in [
            (0, "GOOD", 10), (1, "GOOD", 20), (2, "BAD", 80),
            (60, "GOOD", None), (61, "UNCERTAIN", 0), (120, "GOOD", 901),
        ]:
            await _sql(db, """
                INSERT INTO observations
                    (id, tenant_id, resource_id, signal_id, event_uid, event_time, received_time,
                     value_type, value_json, quality, origin, config_revision, provenance_json)
                VALUES
                    (gen_random_uuid(), :tid, gen_random_uuid(), :sid, :event, :stamp, :stamp, 'float64',
                     CAST(:value AS jsonb), :quality, 'TEST', 1, '{}')
            """, tid=tenant, sid=signal, event=str(uuid4()), stamp=start + timedelta(seconds=offset),
                value=json.dumps({"v": value}), quality=quality)
        for fn, expected in {"avg": 15, "count": 2, "sum": 30, "min": 10, "max": 20}.items():
            result = await service.aggregate(
                db, tenant, signal_ids=[signal], start=start, end=start + timedelta(minutes=2),
                bucket_ms=60_000, fn=fn,
            )
            assert result["quality_policy"] == "GOOD_ONLY" and result["empty_buckets"] == "omitted"
            first, = result["buckets"]
            assert first["bucket"] == start and first["value"] == expected
            assert first["observed_count"] == 3 and first["good_quality_count"] == 2
            assert first["used_count"] == first["sample_count"] == first["good_count"] == 2
            assert first["excluded_count"] == 1
            assert result["sample_counts"] == {
                "observed_count": 5, "good_quality_count": 3, "used_count": 2, "excluded_count": 3,
            }
