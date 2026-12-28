"""Bound work before touching either history store. Never return a truncated aggregate."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from factorix.application.data_api.history import _bucket
from factorix.application.data_api.history_contracts import HistoryPoint
from factorix.application.history import query_service
from factorix.modules.history_budget import MAX_BYTES, MAX_ROWS, bounded_aggregate, validate_aggregate
from factorix.modules.history_repository import TDengineHistoryRepository
from factorix.modules.providers import HistoricalBucket
from factorix.platform.errors import AppError


START = datetime(2026, 12, 28, tzinfo=timezone.utc)
IDS = [uuid4() for _ in range(20)]


@pytest.mark.asyncio
async def test_reject_large_aggregate_before_pg_or_td_reads(monkeypatch):
    service = query_service.HistoryQueryService(pg_fallback=True)
    db_read = AsyncMock()
    provider = Mock()
    monkeypatch.setattr(service, "provider", provider)
    monkeypatch.setattr(query_service, "fetch_all", db_read)
    client = AsyncMock()
    repo = TDengineHistoryRepository(client)
    req = dict(signal_ids=IDS, start=START, end=START + timedelta(days=1), bucket_ms=1000, fn="avg")
    with pytest.raises(AppError) as err:
        await service.aggregate(None, uuid4(), **req)
    assert err.value.code == "HISTORY_TOO_LARGE" and err.value.status == 422
    assert "1,728,000" in err.value.message
    validate_aggregate(**{**req, "bucket_ms": err.value.extra["suggested_bucket_ms"]})
    with pytest.raises(AppError) as direct:
        await repo.aggregate(uuid4(), **req)
    assert direct.value.code == err.value.code
    provider.assert_not_called()
    db_read.assert_not_awaited()
    client.query_rows.assert_not_awaited()


def test_exact_half_open_budget_allows_boundary_but_not_an_extra_microsecond():
    shifted = START.astimezone(timezone(timedelta(hours=7)))
    end = START + timedelta(seconds=250)
    validate_aggregate(IDS, shifted, end, 1000, "sum")
    validate_aggregate(IDS, shifted + timedelta(microseconds=1), end, 1000, "sum")
    with pytest.raises(AppError) as err:
        validate_aggregate(IDS, shifted + timedelta(microseconds=1), end + timedelta(microseconds=1), 1000, "sum")
    assert "5,020" in err.value.message
    validate_aggregate(IDS[:1] * 20, START, START + timedelta(seconds=MAX_ROWS), 1000, "count")
    for invalid_ids, days in ((IDS, 32), (IDS + [uuid4()], 1)):
        with pytest.raises(AppError):
            validate_aggregate(invalid_ids, START, START + timedelta(days=days), 86_400_000, "max")


def test_response_size_and_provider_overrun_fail_closed():
    end = START + timedelta(seconds=1)
    for oversized in ([None] * (MAX_ROWS + 1), ["x" * MAX_BYTES]):
        with pytest.raises(AppError) as err:
            bounded_aggregate({"buckets": oversized}, IDS, START, end, 1000)
        assert err.value.code == "HISTORY_TOO_LARGE"
        assert err.value.extra["suggested_bucket_ms"] > 1000


@pytest.mark.asyncio
async def test_td_legacy_and_data_api_denominators_keep_distinct_quality_policies(monkeypatch):
    service = query_service.HistoryQueryService(pg_fallback=False)
    provider = Mock()
    provider.aggregate = AsyncMock(return_value=[
        HistoricalBucket(IDS[0], START, 15, good_count=2, sample_count=2, observed_count=3, good_quality_count=2),
        HistoricalBucket(IDS[0], START + timedelta(minutes=1), None, good_count=0, sample_count=0,
                         observed_count=2, good_quality_count=1),
    ])
    monkeypatch.setattr(service, "provider", lambda _session: provider)
    monkeypatch.setattr(query_service, "active_epoch", AsyncMock(return_value=1))
    legacy = await service.aggregate(
        None, uuid4(), signal_ids=IDS[:1], start=START, end=START + timedelta(minutes=2),
        bucket_ms=60_000, fn="avg",
    )
    first, = legacy["buckets"]
    assert first["value"] == 15 and first["sample_count"] == first["good_count"] == 2
    assert first["observed_count"] == 3 and first["used_count"] == 2 and first["excluded_count"] == 1
    assert legacy["sample_counts"] == {
        "observed_count": 5, "good_quality_count": 3, "used_count": 2, "excluded_count": 3,
    }

    mixed = [
        HistoryPoint(id=str(i), timestamp=START + timedelta(seconds=i), source_time=None,
                     value=v, quality=q, unit=None)
        for i, (v, q) in enumerate([(10, "GOOD"), (20, "GOOD"), (80, "BAD")])
    ]
    external = _bucket(mixed, START, START + timedelta(minutes=1), None, "avg")
    assert external.sample_count == 3 and external.good_count == 2
    assert external.value is None and external.status == "INCOMPLETE"
    assert set(external.model_dump()) == {"start", "end", "value", "quality", "status",
                                          "sample_count", "good_count", "gaps"}
