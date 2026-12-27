"""Verify contributing sample endpoints independently from averages and window boundaries."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from factorix.modules import historian_service as history
from factorix.modules import historian_sources as sources

START = datetime(2026, 12, 1, tzinfo=timezone.utc)
END = START + timedelta(minutes=1)
SOURCE = sources.SeriesSource("subtable", "subtable:db.flow:val", column="val")


@pytest.mark.asyncio
@pytest.mark.parametrize("resolution", ["auto", "bucket", "raw"])
async def test_mean_never_replaces_sample_endpoints(resolution):
    first, last = START + timedelta(seconds=5), START + timedelta(seconds=45)
    sampled = [{"ts": first, "value": 10}, {"ts": last, "value": 90}]
    aggregate = [{"bucket": START, "avg": 50, "min": 10, "max": 90, "count": 2,
                  "first": 10, "first_ts": first, "last": 90, "last_ts": last}]
    client = SimpleNamespace(query_rows=AsyncMock(side_effect=lambda q: aggregate if "INTERVAL(" in q else sampled))
    info = await history._read_table_series(
        sources.TableSeriesReader(client), SOURCE, db="db", table="flow", value_col="val",
        start_dt=START + timedelta(seconds=1), end_dt=END, epoch=1, resolution=resolution,
        max_points=1 if resolution == "auto" else 10, cursor=None, bucket_ms=60_000,
        record_kind="MANAGED_RECORDED", schema=[("ts", "TIMESTAMP", ""), ("val", "DOUBLE", "")],
    )
    result = history._series_result(SOURCE, info, START, END, "recorded", None)
    stats = result["stats"]
    assert (stats["first"], stats["avg"], stats["last"], stats["count"]) == (10, 50, 90, 2)
    assert stats["first_ts"] == "2026-12-01T00:00:05.000Z"
    assert stats["last_ts"] == "2026-12-01T00:00:45.000Z"
    if resolution != "raw":
        sql = client.query_rows.await_args.args[0]
        assert "LAST(`ts`)" in sql and "FIRST(`ts`)" in sql and "`val` IS NOT NULL" in sql
        assert result["points"][0]["value"] == 50
        assert result["points"][0]["ts"] == "2026-12-01T00:00:01.000Z"


@pytest.mark.parametrize("points,expected", [
    ([], None),
    ([{"ts": START.isoformat(), "value": 50, "count": 2}], None),
    ([{"ts": START.isoformat(), "value": 50, "count": 2, "last": 0}], 0),
])
def test_absent_sample_or_time_never_falls_back_to_bucket(points, expected):
    stats = history._series_result(SOURCE, {"points": points, "downsampled": True}, START, END, "recorded", None)["stats"]
    assert stats["last"] == expected and stats["last_ts"] is None
