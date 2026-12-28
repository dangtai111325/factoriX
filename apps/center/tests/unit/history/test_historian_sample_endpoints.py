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
    assert stats["endpoint_policy"] == "non_null"
    assert stats["first_quality"] is None and stats["last_quality"] is None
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


def _raw(second, value, quality=None):
    point = {"ts": history._iso(START + timedelta(seconds=second)), "value": value}
    if quality is not None:
        point["quality"] = quality
    return point


def _endpoint(stats, side):
    return stats[side], stats[f"{side}_ts"], stats[f"{side}_quality"]


@pytest.mark.parametrize("tail", [_raw(5, 50, "BAD"), _raw(5, None, "GOOD")])
def test_contributors_only_change_endpoints_and_keep_zero_and_uncertain(tail):
    rows = [_raw(1, 90, "BAD"), _raw(2, None, "GOOD"), _raw(3, 0, "GOOD"), _raw(4, 10, "UNCERTAIN"), tail]
    info = {"points": [dict(row) for row in rows], "endpoint_policy": "numeric_contributors"}
    result = history._series_result(SOURCE, info, START, END, "recorded", "ALL")
    stats = result["stats"]
    assert result["points"] == rows
    assert stats["endpoint_policy"] == "numeric_contributors"
    assert _endpoint(stats, "first") == (0, rows[2]["ts"], "GOOD")
    assert _endpoint(stats, "last") == (10, rows[3]["ts"], "UNCERTAIN")
    assert stats["count"] == 5
    assert stats["avg"] == (37.5 if tail["value"] is not None else 33.333333)
    assert (stats["verified_numeric_count"], stats["verified_avg"]) == (1, 0)


@pytest.mark.parametrize("quality", ["BAD", None])
def test_no_contributor_does_not_invent_values_timestamps_or_quality(quality):
    rows = [_raw(1, 8, quality), _raw(2, 0, quality)]
    info = {"points": rows, "endpoint_policy": "numeric_contributors"}
    result = history._series_result(SOURCE, info, START, END, "recorded", None)
    stats = result["stats"]
    assert result["points"] == rows and result["status"] == "OK"
    assert (stats["count"], stats["avg"]) == (2, 4)
    assert _endpoint(stats, "first") == _endpoint(stats, "last") == (None, None, None)


def test_explicit_bad_filter_keeps_selected_rows_including_null_endpoint():
    rows = [_raw(1, 1, "GOOD"), _raw(2, 0, "BAD"), _raw(3, None, "BAD"), _raw(4, 2, "UNCERTAIN")]
    info = {"points": rows, "endpoint_policy": "numeric_contributors"}
    result = history._series_result(SOURCE, info, START, END, "recorded", "BAD")
    stats = result["stats"]
    assert result["points"] == rows[1:3]
    assert stats["endpoint_policy"] == "selected_rows"
    assert _endpoint(stats, "first") == (0, rows[1]["ts"], "BAD")
    assert _endpoint(stats, "last") == (None, rows[2]["ts"], "BAD")
    assert (stats["count"], stats["avg"]) == (2, 0)


def test_numeric_table_without_quality_uses_non_null_samples_only():
    rows = [_raw(1, None), _raw(2, 0), _raw(3, 4), _raw(4, None)]
    info = {"points": rows, "endpoint_policy": "non_null"}
    stats = history._series_result(SOURCE, info, START, END, "recorded", None)["stats"]
    assert stats["endpoint_policy"] == "non_null"
    assert _endpoint(stats, "first") == (0, rows[1]["ts"], None)
    assert _endpoint(stats, "last") == (4, rows[2]["ts"], None)
    assert (stats["count"], stats["avg"]) == (4, 2)


def test_legacy_reader_without_policy_preserves_edge_rows():
    rows = [_raw(1, None, "BAD"), _raw(2, 10, "GOOD"), _raw(3, 0)]
    stats = history._series_result(SOURCE, {"points": rows}, START, END, "recorded", None)["stats"]
    assert stats["endpoint_policy"] == "selected_rows"
    assert _endpoint(stats, "first") == (None, rows[0]["ts"], "BAD")
    assert _endpoint(stats, "last") == (0, rows[-1]["ts"], None)


@pytest.mark.parametrize("first_quality,last_quality", [("UNCERTAIN", "GOOD"), (None, None), ("GOOD", None)])
def test_bucket_uses_only_corresponding_sample_quality(first_quality, last_quality):
    first, last = history._iso(START + timedelta(seconds=2)), history._iso(START + timedelta(seconds=53))
    buckets = [
        history._point(SOURCE, START, 5, None, "AGGREGATE", {
            "count": 2, "first": 0, "first_ts": first, "first_quality": first_quality,
            "last": 10, "last_ts": history._iso(START + timedelta(seconds=8)), "last_quality": "GOOD",
        }),
        history._point(SOURCE, START + timedelta(seconds=30), 25, None, "AGGREGATE", {
            "count": 2, "first": 20, "first_ts": history._iso(START + timedelta(seconds=40)), "first_quality": "UNCERTAIN",
            "last": 30, "last_ts": last, "last_quality": last_quality,
        }),
    ]
    info = {"points": buckets, "downsampled": True, "bucket_ms": 30_000, "endpoint_policy": "numeric_contributors"}
    result = history._series_result(SOURCE, info, START, END, "recorded", None)
    stats = result["stats"]
    assert _endpoint(stats, "first") == (0, first, first_quality)
    assert _endpoint(stats, "last") == (30, last, last_quality)
    assert (stats["count"], stats["avg"]) == (4, 15)
    assert [point["value"] for point in result["points"]] == [5, 25]


@pytest.mark.asyncio
@pytest.mark.parametrize("quality_column", ["quality", "raw_quality"])
async def test_table_bucket_preserves_contributor_quality_from_query_to_stats(quality_column):
    first, last = START + timedelta(seconds=3), START + timedelta(seconds=55)
    client = SimpleNamespace(query_rows=AsyncMock(return_value=[{
        "bucket": START, "avg": 5, "min": 0, "max": 10, "count": 2,
        "first": 0, "first_ts": first, "first_quality": "UNCERTAIN",
        "last": 10, "last_ts": last, "last_quality": "GOOD",
    }]))
    info = await history._read_table_series(
        sources.TableSeriesReader(client), SOURCE, db="db", table="flow", value_col="val",
        start_dt=START, end_dt=END, epoch=1, resolution="bucket", max_points=10, cursor=None,
        bucket_ms=60_000, record_kind="MANAGED_RECORDED",
        schema=[("ts", "TIMESTAMP", ""), ("val", "DOUBLE", ""), (quality_column, "VARCHAR", "")],
    )
    sql = client.query_rows.await_args.args[0]
    assert f"FIRST(`{quality_column}`) AS `first_quality`" in sql
    assert f"LAST(`{quality_column}`) AS `last_quality`" in sql
    assert f"`{quality_column}` IN ('GOOD', 'UNCERTAIN')" in sql
    stats = history._series_result(SOURCE, info, START, END, "recorded", None)["stats"]
    assert stats["endpoint_policy"] == "numeric_contributors"
    assert _endpoint(stats, "first") == (0, history._iso(first), "UNCERTAIN")
    assert _endpoint(stats, "last") == (10, history._iso(last), "GOOD")
