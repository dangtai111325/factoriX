"""Historian representation, quality and paging at the API boundary."""
import csv
from datetime import datetime, timedelta, timezone
import io
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.modules import historian_service as history
from factorix.modules import historian_sources as sources

START = datetime(2026, 12, 1, tzinfo=timezone.utc)
END = START + timedelta(minutes=1)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["operational", "recorded", "reconstructed"])
@pytest.mark.parametrize("bound", [True, False])
async def test_model_snapshots_are_raw_only(monkeypatch, mode, bound):
    model = uuid4()
    src = sources.SeriesSource("model_field", f"mod:{model}:flow", model_id=model, field_path="flow",
                               value_type="float64")
    if bound:
        src.table, src.database, src.column = "flows", "plant", "flow"
    snapshot = SimpleNamespace(sampled_at=START, body='{"flow": 42}', errors=[])
    provider = SimpleNamespace(list_snapshots=AsyncMock(return_value=[snapshot]))
    monkeypatch.setattr(history, "get_model_snapshot_provider", lambda: provider)
    read = AsyncMock(return_value={"points": [{"ts": START.isoformat(), "value": 12, "quality": "GOOD"}], "total": 1})
    monkeypatch.setattr(history, "_read_table_series", read)
    ctx = history._SeriesContext(SimpleNamespace(), uuid4(), "tenant", 1, mode, "auto", 100, None, None)
    info = await history._series_info(ctx, src, START, END)
    sr = history._series_result(src, info, START, END, mode, None)
    assert sr["requested_mode"] == mode
    if bound:
        assert sr["effective_mode"] == "recorded"
        assert sr["fidelity"] == "managed_recorded"
        assert sr["points"][0]["value"] == 12
        provider.list_snapshots.assert_not_awaited()
    elif mode == "operational":
        assert sr["fidelity"] == "model_snapshots"
        assert sr["effective_mode"] == mode
        assert sr["points"][0]["quality"] is None
        assert sr["stats"]["verified_avg"] is None
        assert sr["stats"]["verified_numeric_count"] == 0
        provider.list_snapshots.assert_awaited_once()
    else:
        assert sr["status"] == ("UNAVAILABLE" if mode == "reconstructed" else "NO_DATA")
        assert sr["effective_mode"] is None
        assert sr["points"] == []
        assert "Raw" in " ".join(sr["coverage_notes"])
        provider.list_snapshots.assert_not_awaited()
        read.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", ["csv", "json"])
async def test_unavailable_reconstruction_cannot_create_a_snapshot_export(monkeypatch, fmt):
    monkeypatch.setattr(history, "_active_epoch", AsyncMock(return_value=1))
    monkeypatch.setattr(history, "query_historian", AsyncMock(return_value={
        "mode": "reconstructed", "series_list": [{"status": "UNAVAILABLE", "fidelity": "not_recorded"}]}))
    persist = AsyncMock()
    monkeypatch.setattr(history, "execute", persist)
    with pytest.raises(history.AppError) as failure:
        await history.create_export_job(None, uuid4(), uuid4(), {"mode": "reconstructed", "format": fmt})
    assert failure.value.code == "HISTORY_MODE_UNAVAILABLE"
    persist.assert_not_awaited()


def test_verified_average_excludes_bad_unknown_and_non_numeric_samples():
    points = [{"ts": (START + timedelta(seconds=i)).isoformat(), "value": value, "quality": quality}
              for i, (value, quality) in enumerate([(0, "GOOD"), (10, "GOOD"), (100, None), (20, "BAD"),
                                                      (30, "UNCERTAIN"), ("0012", "GOOD"), (None, "GOOD")])]
    src = sources.SeriesSource("model_field", "mod:demo:flow")
    stats = history._series_result(src, {"points": points}, START, END, "operational", None)["stats"]
    assert stats["verified_avg"] == 5
    assert stats["verified_numeric_count"] == 2
    assert stats["avg"] == 32


@pytest.mark.asyncio
@pytest.mark.parametrize("page_size", [1, 2, 1000])
@pytest.mark.parametrize("composite", [False, True])
async def test_raw_pages_retain_microseconds_and_composite_key_order(page_size, composite):
    # Exercise the actual WHERE/ORDER/LIMIT/OFFSET with an in-memory SQL engine. No TDengine available here.
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE readings (ts TEXT, item TEXT, val INTEGER)")
    times = [123000, 123456, 123789, 125000]
    if composite:
        times[2:2] = [123456, 123456, 123456]
    rows = [((START + timedelta(microseconds=us)).isoformat(timespec="microseconds"), str(i), 10 * i)
            for i, us in enumerate(times)]
    db.executemany("INSERT INTO readings VALUES (?, ?, ?)", reversed(rows))

    async def query(sql):
        return [dict(r) for r in db.execute(sql)]

    reader = sources.TableSeriesReader(SimpleNamespace(query_rows=query))
    schema = [("ts", "TIMESTAMP", ""), ("item", "VARCHAR", "COMPOSITE KEY" if composite else ""), ("val", "INT", "")]
    cursor = None
    collected = []
    try:
        for _ in range(len(rows)):
            info = await history._read_table_series(
                reader, sources.SeriesSource("subtable", "subtable:main.readings:val"),
                db="main", table="readings", value_col="val", start_dt=START, end_dt=END, epoch=1,
                resolution="raw", max_points=page_size, cursor=cursor, bucket_ms=None,
                record_kind="MANAGED_RECORDED", schema=schema,
            )
            assert info["total"] == len(rows)
            collected.extend(info["points"])
            assert bool(info["next_cursor"]) == (len(collected) < len(rows))
            if not info["next_cursor"]:
                break
            assert info["next_cursor"] != cursor
            cursor = info["next_cursor"]
        assert [p["value"] for p in collected] == [r[2] for r in rows]
        assert [sources._utc(p["ts"]).microsecond for p in collected] == times
        assert collected[0]["ts"].endswith(".123Z")
        assert collected[1]["ts"].endswith(".123456Z")
    finally:
        db.close()


@pytest.mark.asyncio
async def test_multiple_series_have_independent_cursors_and_do_not_replay_finished_series(monkeypatch):
    a, b = str(uuid4()), str(uuid4())
    positions = {a: ["2026-12-01T00:00:00.123456Z", "2026-12-01T00:00:00.123789Z"],
                 b: ["2026-12-01T00:00:07.000Z", "2026-12-01T00:00:09.000Z", "2026-12-01T00:00:12.000Z"]}
    monkeypatch.setattr(history, "_enrich_sources", AsyncMock())
    monkeypatch.setattr(history, "_active_epoch", AsyncMock(return_value=1))
    monkeypatch.setattr(history, "enrich_replica_historian_sources", AsyncMock(return_value={}))
    monkeypatch.setattr(history, "replica_grants", AsyncMock(return_value={}))

    async def read(ctx, src, _start, _end):
        times = positions[src.key]
        index = times.index(ctx.cursor) + 1 if ctx.cursor else 0
        sample = times[index]
        return {"points": [{"ts": sample, "value": index, "quality": "GOOD"}],
                "next_cursor": sample if index + 1 < len(times) else None}

    monkeypatch.setattr(history, "_series_info", read)
    payload = {"sources": [a, b], "start": START.isoformat(), "end": END.isoformat(),
               "mode": "operational", "resolution": "raw", "max_points": 1}
    seen = {a: [], b: []}
    tenant = uuid4()
    for _ in range(3):
        answer = await history.query_historian(None, tenant, payload, history_provider=SimpleNamespace(client=None))
        for sr in answer["series_list"]:
            seen[sr["series_key"]].extend(p["ts"] for p in sr["points"])
        payload["cursor"] = answer["next_cursor"]
    assert seen == positions
    assert payload["cursor"] is None
    with pytest.raises(history.AppError, match="cursor"):
        history._cursor_for_series([sources.SeriesSource("signal", k) for k in seen], positions[a][0])


@pytest.mark.parametrize("bad", ["garbage", "2026-12-01T00:00:00.123456Z#1", "2026-12-02T00:00:00Z"])
def test_raw_cursor_rejects_ambiguous_positions(bad):
    with pytest.raises(history.AppError):
        history._raw_position(bad, START, END, None)


@pytest.mark.parametrize("value", [-(2**63), -(2**53 + 1), -(2**53), -(2**53 - 1),
                                    2**53 - 1, 2**53, 2**53 + 1, 2**63 - 1, 2**64 - 1])
def test_large_integers_cross_json_boundary_as_exact_decimal_text(value):
    kind = "BIGINT UNSIGNED" if value >= 2**63 else "BIGINT"
    decoded = sources.decode_value(str(value), kind)
    assert type(decoded) is int and decoded == value
    assert sources.decode_value(value, kind) == value
    pt = history._point(sources.SeriesSource("signal", "speed"), START, decoded, "GOOD", "RAW_OPERATIONAL")
    sr = history._series_result(sources.SeriesSource("signal", "speed"), {"points": [pt]}, START, END, "operational", None)
    expected = str(value) if abs(value) > 2**53 - 1 else value
    assert sr["integer_precision_limited"] is isinstance(expected, str)
    assert sr["points"][0]["value"] == expected
    assert all(sr["stats"][field] == expected for field in ("min", "max", "avg", "first", "last", "verified_avg"))


def test_adjacent_large_counters_and_numeric_identifiers_do_not_become_binary_floats():
    src = sources.SeriesSource("signal", "counter")
    pts = [history._point(src, START + timedelta(seconds=i), 2**53 + i, "GOOD", "RAW_OPERATIONAL") for i in (0, 1)]
    result = history._series_result(src, {"points": pts}, START, END, "operational", None)
    assert result["stats"]["verified_avg"] == "9007199254740992.5"
    assert int(result["stats"]["last"]) - int(result["stats"]["first"]) == 1
    assert sources.decode_value("0012", "VARCHAR") == "0012"
    assert sources.decode_value(float(2**53 + 1), "BIGINT") is None


@pytest.mark.asyncio
async def test_aggregate_endpoints_are_preserved_for_bigint_columns():
    client = SimpleNamespace(query_rows=AsyncMock(return_value=[
        {"bucket": START, "count": 2, "avg": 2**53, "min": str(2**53), "max": str(2**53 + 1),
         "first": str(2**53), "last": str(2**53 + 1), "first_ts": START, "last_ts": START + timedelta(seconds=1)}]))
    src = sources.SeriesSource("subtable", "subtable:db.meter:val")
    info = await history._read_table_series(
        sources.TableSeriesReader(client), src, db="db", table="meter", value_col="val", start_dt=START,
        end_dt=END, epoch=1, resolution="bucket", max_points=1, cursor=None, bucket_ms=60000,
        record_kind="MANAGED_RECORDED", schema=[("ts", "TIMESTAMP", ""), ("val", "BIGINT", "")])
    result = history._series_result(src, info, START, END, "recorded", None)
    assert result["stats"]["last"] == "9007199254740993"
    assert result["points"][0]["max"] == "9007199254740993"
    assert result["integer_precision_limited"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", ["csv", "json"])
async def test_exports_preserve_decimal_text_and_order_close_timestamps(monkeypatch, fmt):
    monkeypatch.setattr(history, "_active_epoch", AsyncMock(return_value=1))
    sr = {"series_key": "counter", "display_name": "Counter", "status": "OK", "points": [
        {"ts": "2026-12-01T00:00:00.123456Z", "value": "9007199254740993"},
        {"ts": "2026-12-01T00:00:00.123Z", "value": "0012"},
    ]}
    monkeypatch.setattr(history, "query_historian", AsyncMock(return_value={"mode": "operational", "series_list": [sr]}))
    persist = AsyncMock()
    monkeypatch.setattr(history, "execute", persist)
    await history.create_export_job(None, uuid4(), uuid4(), {"format": fmt})
    blob = persist.await_args.args[2]["csv_text"]
    rows = json.loads(blob)["rows"] if fmt == "json" else list(csv.DictReader(io.StringIO(blob)))
    assert [r["value"] for r in rows] == ["0012", "9007199254740993"]
    assert (rows[1].get("timestamp") or rows[1]["ts"]).endswith(".123456Z")
    if fmt == "json":
        assert rows[1]["series_key"] == "counter"
