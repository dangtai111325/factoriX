"""Bound Historian allocation without changing the default multi-series chart resolution."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.modules import historian_service as history
from factorix.modules import historian_sources as sources
from factorix.platform.errors import AppError
from factorix.transport.http.routers.storage.historian import _json_response

START = datetime(2026, 12, 28, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_chart_explicit_width_checked_before_catalog_or_storage(monkeypatch):
    catalog = AsyncMock()
    monkeypatch.setattr(history, "_enrich_sources", catalog)
    query = {"sources": [str(uuid4())], "start": START, "end": START + timedelta(days=1),
             "resolution": "bucket", "bucket_ms": 1000, "_max_points_cap": 1_000_000, "max_points": 500_000}
    with pytest.raises(AppError) as exc:
        await history.query_historian(None, uuid4(), query)
    assert exc.value.code == "HISTORY_TOO_LARGE" and "86,400" in exc.value.message
    sources.check_buckets(START, query["end"], exc.value.extra["suggested_bucket_ms"])
    with pytest.raises(AppError, match="integer"):
        await history.query_historian(None, uuid4(), {**query, "bucket_ms": "invalid"})
    catalog.assert_not_awaited()


@pytest.mark.asyncio
async def test_partial_buckets_use_the_actual_half_open_span_and_sql_lookahead():
    client = SimpleNamespace(query_rows=AsyncMock(return_value=[]))
    reader = sources.TableSeriesReader(client)
    end = START + timedelta(seconds=5000)
    args = ("db", "meter", "ts", "val", None, START + timedelta(microseconds=1))
    await reader.buckets(*args, end, True, 1, 1000)
    assert "LIMIT 5001" in client.query_rows.await_args.args[0]
    with pytest.raises(AppError, match="5,001"):
        await reader.buckets(*args, end + timedelta(microseconds=1), True, 1, 1000)
    assert client.query_rows.await_count == 1


@pytest.mark.asyncio
async def test_chart_internal_limit_cannot_be_overridden_and_default_comparison_still_works(monkeypatch):
    ids = [str(uuid4()) for _ in range(20)]
    monkeypatch.setattr(history, "_enrich_sources", AsyncMock())
    monkeypatch.setattr(history, "_active_epoch", AsyncMock(return_value=1))
    monkeypatch.setattr(history, "enrich_replica_historian_sources", AsyncMock(return_value={}))
    monkeypatch.setattr(history, "replica_grants", AsyncMock(return_value={}))
    read = AsyncMock(side_effect=lambda *_args: {"points": []})
    monkeypatch.setattr(history, "_series_info", read)

    async def query(**params):
        return await history.query_historian(None, uuid4(), {"sources": ids, **params},
                                             history_provider=SimpleNamespace(client=None))

    single = await query(max_points=1_000_000, _max_points_cap=1_000_000, resolution="raw")
    assert single["max_points"] == 5_000 and read.await_args.args[0].max_points == 5_000
    both = await query(compare_offset="1d", resolution="auto")
    assert len(both["series_list"]) == len(both["compare"]["series_list"]) == 20
    assert both["max_points"] == 1_500
    with pytest.raises(AppError, match="comparison"):
        await query(compare_offset="1d", max_points=5_000)


def test_chart_json_cap_counts_utf8_bytes(monkeypatch):
    encoded = _json_response({"value": "Độ"})
    monkeypatch.setattr(history, "MAX_CHART_BYTES", len(encoded.body))
    assert _json_response({"value": "Độ"}).body == encoded.body
    with pytest.raises(AppError, match="32 MiB"):
        _json_response({"value": "ĐộC"})


@pytest.mark.asyncio
@pytest.mark.parametrize(("code", "name", "expected"), [
    ("EQ-7", "EQ 7", "EQ-7 · speed"),
    (None, "EQ 7", "EQ 7 · speed"),
    (None, None, "speed"),
])
async def test_local_signal_label_uses_picker_code_without_overwriting_name(monkeypatch, code, name, expected):
    signal = uuid4()
    catalog = AsyncMock(return_value=[{"id": signal, "key": "speed", "resource_code": code, "resource_name": name}])
    monkeypatch.setattr(history, "fetch_all", catalog)
    src = sources.SeriesSource("signal", str(signal), signal_id=signal)
    await history._enrich_sources(None, uuid4(), [src])
    assert "r.code AS resource_code" in catalog.await_args.args[1]
    series = history._series_result(src, {"points": []}, START, START + timedelta(minutes=1), "operational", None)
    assert series["display_name"] == series["stats"]["display_name"] == expected
    assert series["resource_name"] == name


@pytest.mark.asyncio
@pytest.mark.parametrize("resolution", ["bucket", "auto", "raw"])
async def test_filtered_history_reads_raw_pages_even_with_a_bucket_and_comparison(monkeypatch, resolution):
    monkeypatch.setattr(history, "_enrich_sources", AsyncMock())
    monkeypatch.setattr(history, "_active_epoch", AsyncMock(return_value=1))
    monkeypatch.setattr(history, "enrich_replica_historian_sources", AsyncMock(return_value={}))
    monkeypatch.setattr(history, "replica_grants", AsyncMock(return_value={}))

    async def read(ctx, src, start, end):
        assert ctx.resolution == "raw" and ctx.bucket_ms is None and ctx.max_points == 3
        points = [
            {"ts": (start + timedelta(seconds=i)).isoformat(), "value": value, "quality": quality}
            for i, (value, quality) in enumerate([(10, "GOOD"), (90, "GOOD"), (999, "BAD")])
        ]
        return {"points": points, "total": len(points)}

    monkeypatch.setattr(history, "_series_info", read)
    result = await history.query_historian(None, uuid4(), {
        "sources": [str(uuid4())], "start": START, "end": START + timedelta(minutes=1),
        "bucket_ms": 60_000, "max_points": 3, "quality_filter": "good",
        "resolution": resolution, "compare_offset": "1d",
    }, history_provider=SimpleNamespace(client=None))
    assert result["resolution"] == "raw" and result["bucket_ms"] is None
    for window in (result, result["compare"]):
        stats = window["stats"][0]
        assert (stats["count"], stats["avg"], stats["last"]) == (2, 50, 90)


def test_filtered_empty_page_preserves_cursor_and_warns_before_reporting_no_data():
    signal = uuid4()
    src = sources.SeriesSource("signal", str(signal), signal_id=signal)
    info = {"points": [{"ts": START.isoformat(), "value": 9, "quality": "BAD"}],
            "next_cursor": START.isoformat(), "total": 2}
    result = history._series_result(src, info, START, START + timedelta(minutes=1), "operational", "GOOD")
    assert result["points"] == [] and result["status"] == "PARTIAL"
    assert result["next_cursor"] == START.isoformat()
    assert result["stats"]["last"] is None and result["coverage_notes"]
