"""Unit tests for TDengineHistoryRepository & TDengineModelSnapshotProvider (S09)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from factorix.modules.history_repository import (
    TDengineHistoryRepository,
    TDengineModelSnapshotProvider,
    _format_cursor,
    _parse_cursor,
)
from factorix.modules.providers import ModelSnapshotRecord
from factorix.platform.errors import AppError
from factorix.platform.tdengine import (
    TDEngineConfig,
    TDEngineError,
    TDEngineHealth,
    tenant_database_name,
)

T0 = datetime(2026, 11, 10, 10, 0, 0, tzinfo=timezone.utc)
TENANT = uuid4()
SIG_F = uuid4()
SIG_S = uuid4()
GROUP_1 = uuid4()


def _fake_client() -> Any:
    cfg = TDEngineConfig(dsn="ws://root:taosdata@127.0.0.1:16041", db_prefix="fx_t_")
    client = AsyncMock()
    client.config = cfg
    client.query_rows = AsyncMock(return_value=[])
    client.execute_sql = AsyncMock(return_value=0)
    client.list_subtables = AsyncMock(return_value=[f"op_float64_{SIG_F.hex}", f"op_string_{SIG_S.hex}"])
    client.write_batch = AsyncMock()
    client.ensure_operational_schema = AsyncMock(return_value=f"fx_t_{TENANT.hex}")
    client.health_probe = AsyncMock(
        return_value=TDEngineHealth(
            reachable=True,
            server_version="3.3.6.13",
            edition="OSS",
            server_now_utc=T0,
            dnode_status="ready",
            tenant_db_count=1,
            disk_used_bytes=2_048_576,
        )
    )
    return client


def test_cursor_round_trip_preserves_microseconds_and_rejects_bad_input() -> None:
    ts = T0 + timedelta(microseconds=4321)
    pt_id = str(uuid4())
    cur = _format_cursor(ts, pt_id)
    parsed = _parse_cursor(cur)
    assert parsed is not None
    assert parsed[1] == pt_id
    with pytest.raises(AppError) as err:
        _parse_cursor("not-a-timestamp|not-a-uuid")
    assert err.value.code == "INVALID_CURSOR"


async def test_snapshot_provider_marks_oversized_body_and_bounds_errors_safely() -> None:
    client = _fake_client()
    from factorix.platform.tdengine import BatchWriteResult

    client.write_batch.return_value = BatchWriteResult(succeeded_ids=("ok",), failures=())
    provider = TDengineModelSnapshotProvider(client)

    big_body = json.dumps({"label": "x" * 60_000})
    big_errors = [{"path": f"/f{i}", "code": "ERR", "message": "m" * 300} for i in range(40)]
    rec = ModelSnapshotRecord(
        group_id=GROUP_1,
        sampled_at=T0,
        body=big_body,
        errors=big_errors,
        error_count=len(big_errors),
        data_epoch=2,
    )
    await provider.append_snapshot(TENANT, rec)

    client.write_batch.assert_awaited_once()
    items = client.write_batch.call_args.args[1]
    assert len(items) == 1
    body_val = items[0].values[1]
    errors_val = items[0].values[2]
    assert body_val == "{}"
    assert items[0].values[3] == len(big_errors) + 1
    assert big_errors[0]["code"] == "ERR"  # do not mutate live diagnostics
    assert len(errors_val.encode("utf-8")) <= 7_800
    decoded = json.loads(errors_val)
    assert decoded[0]["code"] == "SNAPSHOT_BODY_TOO_LARGE"
    assert decoded[-1]["code"] == "TRUNCATED"


async def test_snapshot_provider_missing_table_returns_empty_and_prune_deletes_tail() -> None:
    client = _fake_client()
    client.query_rows.side_effect = [
        TDEngineError("TDENGINE_QUERY_FAILED", "Table does not exist"),
        [{"ts": T0 + timedelta(seconds=5)}, {"ts": T0 + timedelta(seconds=4)}, {"ts": T0 + timedelta(seconds=3)}, {"ts": T0 + timedelta(seconds=2)}],
    ]
    client.execute_sql.return_value = 7
    provider = TDengineModelSnapshotProvider(client)

    assert await provider.list_snapshots(TENANT, GROUP_1, limit=20) == []
    deleted = await provider.prune_snapshots(TENANT, [GROUP_1], keep=3)
    assert deleted == 7
    sql_del = client.execute_sql.call_args.args[0]
    assert "DELETE FROM" in sql_del and "WHERE `ts` <=" in sql_del


async def test_history_repository_operational_zero_and_pagination() -> None:
    client = _fake_client()
    client.query_rows.return_value = [
        {
            "ts": T0 + timedelta(seconds=1),
            "val": 0.0,
            "acquired_at": T0 + timedelta(seconds=1),
            "source_time": T0 + timedelta(seconds=1),
            "raw_quality": "GOOD",
            "reason_code": None,
            "origin": "LIVE",
            "unit": "Cel",
            "event_uid": "u1",
            "config_rev": 1,
            "data_epoch": 2,
            "record_kind": "RAW_OPERATIONAL",
        },
        {
            "ts": T0 + timedelta(seconds=2),
            "val": 12.5,
            "acquired_at": T0 + timedelta(seconds=2),
            "source_time": None,
            "raw_quality": "GOOD",
            "reason_code": None,
            "origin": "LIVE",
            "unit": "Cel",
            "event_uid": "u2",
            "config_rev": 1,
            "data_epoch": 2,
            "record_kind": "RAW_OPERATIONAL",
        },
    ]
    repo = TDengineHistoryRepository(client)
    page = await repo.query_raw(
        TENANT,
        signal_id=SIG_F,
        start=T0,
        end=T0 + timedelta(minutes=5),
        limit=1,
        mode="operational",
        value_type="float64",
        active_epoch=2,
    )
    assert len(page.items) == 1
    assert page.items[0].value == 0.0
    assert isinstance(page.items[0].value, float)
    assert page.next_cursor is not None
    assert page.fidelity == "operational_full"
    sql = client.query_rows.call_args.args[0]
    assert "`data_epoch` >= 2" in sql


async def test_history_repository_reconstructed_pre_seed_and_gap_truncation() -> None:
    client = _fake_client()
    repo = TDengineHistoryRepository(client)
    # Mock a Managed binding without a live PG session
    repo._managed_binding = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "td_database": f"fx_t_{TENANT.hex}",
            "td_stable": "ds_test",
            "td_subtable": "md_sub1",
            "dataset_id": uuid4(),
            "field_key": "temp",
            "value_type": "float64",
            "registry_status": "ACTIVE",
            "dataset_status": "RUNNING",
            "design_status": "RUNNING",
            "recording_mode": "ON_CHANGE",
            "policy_json": {"mode": "ON_CHANGE"},
            "expected_interval_ms": 1000,  # canonical stale_after_ms = 12000ms
        }
    )
    start = T0 + timedelta(minutes=1)
    end = T0 + timedelta(minutes=2)

    # First query: managed rows inside [start, end) with a 30s gap after start+5s and a BAD sample at +50s
    # Second query: pre-window seed 4s before `start` (within 12s stale_after_ms!)
    client.query_rows.side_effect = [
        [
            {
                "ts": start + timedelta(seconds=5),
                "val": 45.0,
                "acquired_at": start + timedelta(seconds=5),
                "source_time": start + timedelta(seconds=5),
                "raw_quality": "GOOD",
                "reason_code": None,
                "event_uid": "e1",
                "data_epoch": 1,
                "record_kind": "MANAGED_RECORDED",
            },
            {
                "ts": start + timedelta(seconds=35),
                "val": 47.0,
                "acquired_at": start + timedelta(seconds=35),
                "source_time": start + timedelta(seconds=35),
                "raw_quality": "GOOD",
                "reason_code": None,
                "event_uid": "e2",
                "data_epoch": 1,
                "record_kind": "MANAGED_RECORDED",
            },
            {
                "ts": start + timedelta(seconds=40),
                "val": None,
                "acquired_at": start + timedelta(seconds=40),
                "source_time": None,
                "raw_quality": "BAD",
                "reason_code": "COMM_TIMEOUT",
                "event_uid": "e3",
                "data_epoch": 1,
                "record_kind": "MANAGED_RECORDED",
            },
        ],
        [
            {
                "ts": start - timedelta(seconds=4),
                "val": 44.0,
                "acquired_at": start - timedelta(seconds=4),
                "source_time": start - timedelta(seconds=4),
                "raw_quality": "GOOD",
                "reason_code": None,
                "event_uid": "pre0",
                "data_epoch": 1,
                "record_kind": "MANAGED_RECORDED",
            }
        ],
    ]
    page = await repo.query_raw(
        TENANT,
        signal_id=SIG_F,
        start=start,
        end=end,
        limit=100,
        mode="reconstructed",
        value_type="float64",
        active_epoch=1,
    )
    assert page.fidelity == "reconstructed"
    # Expected timeline:
    # 1. Pre-window carry-in virtual point at `start` (val=44.0, reason=RECONSTRUCTED_PRE_WINDOW_SEED)
    # 2. e1 at +5s (val=45.0)
    # 3. Gap truncation at +17s (start+5s + 12s, val=None, quality=STALE)
    # 4. e2 at +35s (val=47.0)
    # 5. e3 at +40s (val=None, quality=BAD) -- does NOT insert trailing STALE after BAD!
    assert len(page.items) == 5
    assert page.items[0].virtual is True and page.items[0].value == 44.0 and page.items[0].event_time == start
    assert page.items[1].virtual is False and page.items[1].value == 45.0
    assert page.items[2].virtual is True and page.items[2].quality == "STALE" and page.items[2].value is None
    assert page.items[2].event_time == start + timedelta(seconds=17)
    assert page.items[3].value == 47.0
    assert page.items[4].quality == "BAD" and page.items[4].value is None


async def test_aggregate_excludes_non_numeric_and_uses_good_filter() -> None:
    client = _fake_client()
    repo = TDengineHistoryRepository(client)
    repo._signal_meta_map = AsyncMock(  # type: ignore[method-assign]
        return_value={
            SIG_F: {"id": SIG_F, "data_type": "float64"},
            SIG_S: {"id": SIG_S, "data_type": "string"},
        }
    )
    client.query_rows.return_value = [
        {"bucket": T0, "value": 25.5, "sample_count": 4, "observed_count": 6, "good_quality_count": 5},
    ]
    buckets = await repo.aggregate(
        TENANT,
        signal_ids=[SIG_F, SIG_S],
        start=T0,
        end=T0 + timedelta(minutes=5),
        bucket_ms=60_000,
        fn="avg",
        active_epoch=1,
    )
    assert len(buckets) == 1
    assert buckets[0].signal_id == SIG_F
    assert buckets[0].value == 25.5
    assert buckets[0].good_count == buckets[0].sample_count == 4
    assert buckets[0].observed_count == 6 and buckets[0].good_quality_count == 5
    sql = client.query_rows.call_args.args[0]
    assert "COUNT(*) AS `observed_count`" in sql and "AVG(CASE WHEN" in sql
    assert "`raw_quality` = 'GOOD' AND `val` IS NOT NULL" in sql
    assert "INTERVAL(60000a) FILL(NONE)" in sql


async def test_storage_overview_metrics_uses_first_last_and_probes_disk() -> None:
    client = _fake_client()
    client.measured_disk_bytes = AsyncMock(return_value=2_048_576)
    per_stable = {
        "op_float64": {"cnt": 100, "oldest": T0, "newest": T0 + timedelta(minutes=10)},
        "op_int64": {"cnt": 25, "oldest": T0 - timedelta(minutes=5), "newest": T0 + timedelta(minutes=2)},
        "op_bool": {"cnt": 0, "oldest": None, "newest": None},
        "op_json": {"cnt": 5, "oldest": T0, "newest": T0 + timedelta(minutes=1)},
    }

    async def query(sql, **_kw):
        stable = sql.split(".`")[1].split("`")[0]
        if stable == "op_string":
            raise TDEngineError("TDENGINE_QUERY_FAILED", "Table does not exist")
        alias = sql.split(" AS `")[1].split("`")[0]
        return [{alias: per_stable[stable][alias]}]

    client.query_rows.side_effect = query
    repo = TDengineHistoryRepository(client)
    metrics = await repo.storage_overview_metrics(TENANT, active_epoch=2)
    assert metrics["observations"] == 130
    assert metrics["oldest"] == T0 - timedelta(minutes=5)
    assert metrics["newest"] == T0 + timedelta(minutes=10)
    assert metrics["disk_bytes"] == 2_048_576
    client.measured_disk_bytes.assert_awaited_once_with(tenant_database_name(TENANT, prefix=client.config.db_prefix))
    assert metrics["approximate"] is False
    queried_sql = [call.args[0] for call in client.query_rows.call_args_list]
    for st in ("op_float64", "op_int64", "op_bool", "op_string", "op_json"):
        assert any(f".`{st}`" in sql for sql in queried_sql)
    # Metadata-only shapes: COUNT, FIRST and LAST never share one SELECT (that forces a full scan).
    assert all(sum(f in sql for f in ("COUNT(*)", "FIRST(", "LAST(")) == 1 for sql in queried_sql)
    assert all("`data_epoch` >= 2" in sql for sql in queried_sql)

    client.query_rows.reset_mock()
    await repo.storage_overview_metrics(TENANT, active_epoch=1)
    assert not any("data_epoch" in call.args[0] for call in client.query_rows.call_args_list)


async def test_hourly_ingestion_24h_aggregates_buckets_across_stables() -> None:
    client = _fake_client()
    h9 = datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)
    h10 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    hourly = {
        "op_float64": [{"bucket_start": h10, "cnt": 6}, {"bucket_start": h9, "cnt": 1}],
        "op_int64": [{"bucket_start": h10, "cnt": 2}],
    }

    async def query(sql, **_kw):
        stable = sql.split(".`")[1].split("`")[0]
        if "INTERVAL(3600000a)" in sql:
            return [dict(row) for row in hourly.get(stable, [])]
        alias = sql.split(" AS `")[1].split("`")[0]
        return [{alias: 0}]

    client.query_rows.side_effect = query
    repo = TDengineHistoryRepository(client)
    points = await repo._hourly_ingestion_24h("fx_t", active_epoch=1)
    assert [p["hour"] for p in points] == ["09:00", "10:00"]  # chronological, one point per hour
    assert [p["count"] for p in points] == [1, 8]  # summed across every operational STable
    assert all(p["ts"].endswith("Z") for p in points)
    hourly_sql = [c.args[0] for c in client.query_rows.call_args_list if "INTERVAL(3600000a)" in c.args[0]]
    assert hourly_sql and all("`ts` >=" in sql for sql in hourly_sql)


async def test_hourly_ingestion_24h_never_breaks_storage_totals() -> None:
    client = _fake_client()

    async def boom(sql, **_kw):
        raise RuntimeError("TDengine went away")

    client.query_rows.side_effect = boom
    repo = TDengineHistoryRepository(client)
    assert await repo._hourly_ingestion_24h("fx_t") == []


async def test_history_repository_recorded_reads_model_field_physical_table() -> None:
    """A model-field Managed recording has no dataset row (``output_groups.resource_id`` is NULL),
    so the recorded lane must fall back to the binding's own physical table/column."""
    client = _fake_client()
    repo = TDengineHistoryRepository(client)
    repo._managed_binding = AsyncMock(return_value=None)  # type: ignore[method-assign]
    repo._model_field_binding = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "td_database": f"fx_t_{TENANT.hex}",
            "td_subtable": "condition_unit_01_ambient_temp",
            "field_key": "value_f64",
            "model_field_path": "ambient_temp",
            "value_type": "float64",
            "expected_interval_ms": 1000,
            "recording_mode": "ON_CHANGE",
        }
    )
    client.query_rows.return_value = [
        {
            "ts": T0 + timedelta(seconds=3),
            "val": 30.87,
            "source_timestamp": T0 + timedelta(seconds=3),
            "publish_timestamp": T0 + timedelta(seconds=4),
            "quality": "GOOD",
            "quality_reason": None,
            "is_null": False,
            "data_epoch": 1,
            "event_key": "ev-1",
        },
        {
            "ts": T0 + timedelta(seconds=6),
            "val": None,
            "source_timestamp": None,
            "publish_timestamp": T0 + timedelta(seconds=7),
            "quality": "BAD",
            "quality_reason": "COMM_TIMEOUT",
            "is_null": True,
            "data_epoch": 1,
            "event_key": "ev-2",
        },
    ]

    page = await repo.query_raw(
        TENANT,
        signal_id=SIG_F,
        start=T0,
        end=T0 + timedelta(minutes=5),
        limit=100,
        mode="recorded",
        value_type="float64",
        active_epoch=1,
    )

    assert page.fidelity == "managed_recorded"
    assert len(page.items) == 1  # the null-state transition carries no reading
    assert page.items[0].value == 30.87
    assert page.items[0].quality == "GOOD"
    assert page.items[0].record_kind == "MANAGED_RECORDED"
    sql = client.query_rows.call_args.args[0]
    assert "`condition_unit_01_ambient_temp`" in sql
    assert "`value_f64` AS `val`" in sql
    assert "`is_null`" in sql
    assert page.coverage_notes and "condition_unit_01_ambient_temp" in page.coverage_notes[0]


async def test_history_repository_recorded_newest_reads_from_window_end() -> None:
    """``order=newest`` must read back from the end of the window (the operational lane does), not
    replay the oldest rows, and must not hand out a forward cursor for that first page."""
    client = _fake_client()
    repo = TDengineHistoryRepository(client)
    repo._managed_binding = AsyncMock(return_value=None)  # type: ignore[method-assign]
    repo._model_field_binding = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "td_database": f"fx_t_{TENANT.hex}",
            "td_subtable": "condition_unit_01_ambient_temp",
            "field_key": "value_f64",
            "model_field_path": "ambient_temp",
            "value_type": "float64",
            "expected_interval_ms": 1000,
            "recording_mode": "ON_CHANGE",
        }
    )
    client.query_rows.return_value = [
        {
            "ts": T0 + timedelta(minutes=4),
            "val": 31.0,
            "source_timestamp": T0 + timedelta(minutes=4),
            "publish_timestamp": T0 + timedelta(minutes=4),
            "quality": "GOOD",
            "quality_reason": None,
            "is_null": False,
            "data_epoch": 1,
            "event_key": "ev-newest",
        },
        {
            "ts": T0 + timedelta(minutes=2),
            "val": 29.0,
            "source_timestamp": T0 + timedelta(minutes=2),
            "publish_timestamp": T0 + timedelta(minutes=2),
            "quality": "GOOD",
            "quality_reason": None,
            "is_null": False,
            "data_epoch": 1,
            "event_key": "ev-oldest",
        },
        {
            "ts": T0 + timedelta(minutes=3),
            "val": 30.0,
            "source_timestamp": T0 + timedelta(minutes=3),
            "publish_timestamp": T0 + timedelta(minutes=3),
            "quality": "GOOD",
            "quality_reason": None,
            "is_null": False,
            "data_epoch": 1,
            "event_key": "ev-older",
        },
    ]

    page = await repo.query_raw(
        TENANT,
        signal_id=SIG_F,
        start=T0,
        end=T0 + timedelta(minutes=5),
        limit=2,
        mode="recorded",
        value_type="float64",
        active_epoch=1,
        order="newest",
    )

    sql = client.query_rows.call_args.args[0]
    assert "ORDER BY `ts` DESC" in sql
    assert "LIMIT 11" in sql  # (limit + 1) + 8 rows fetched, newest first
    assert [p.value for p in page.items] == [30.0, 31.0]  # newest two, returned ascending
    assert page.next_cursor is None
    assert any("most recent" in note for note in page.coverage_notes)


@pytest.mark.parametrize("budget", [46_999, 47_000, 47_001, 47_002, 47_003, 47_004, 47_005])
async def test_snapshot_preserves_order_and_utf8_or_rejects_entire_document(budget: int) -> None:
    client = _fake_client()
    client.write_batch.return_value.failures = ()
    provider = TDengineModelSnapshotProvider(client)
    prefix = '{ "z":0, "a":"Độ '
    suffix = '🧪"}'
    body = prefix + "x" * (budget - len((prefix + suffix).encode())) + suffix
    rec = ModelSnapshotRecord(GROUP_1, T0, body, [], 0)
    await provider.append_snapshot(TENANT, rec)
    _, stored, errors, count, _ = client.write_batch.call_args.args[1][0].values
    if budget <= 47_000:
        assert (stored, errors, count) == (body, "[]", 0)
    else:
        assert (stored, count) == ("{}", 1)
        assert json.loads(errors)[0]["code"] == "SNAPSHOT_BODY_TOO_LARGE"


@pytest.mark.parametrize("body", [
    "", "{", '{"v":1,', '{"v":0} bad', '{"v":NaN}', '{"v":Infinity}', '{"v":1e309}',
    '{"v":"\ud800"}', r'{"v":"\ud800"}', 'null', '[]', '[' * 3000,
])
async def test_malformed_snapshot_never_becomes_valid_history_or_exposes_raw_text(body: str) -> None:
    client = _fake_client()
    client.write_batch.return_value.failures = ()
    provider = TDengineModelSnapshotProvider(client)
    await provider.append_snapshot(TENANT, ModelSnapshotRecord(GROUP_1, T0, body, [], 0))
    _, stored, errors, count, _ = client.write_batch.call_args.args[1][0].values
    assert stored == "{}" and count == 1
    assert json.loads(errors)[0]["code"] == "SNAPSHOT_BODY_INVALID"
    client.query_rows.return_value = [dict(ts=T0, body_text=body, errors_json="[]", error_count=0)]
    (legacy,) = await provider.list_snapshots(TENANT, GROUP_1)
    assert legacy.body == "{}" and legacy.error_count == 1
    assert legacy.errors == json.loads(errors)


async def test_legacy_read_does_not_reapply_write_limit_or_accept_malformed_errors() -> None:
    client = _fake_client()
    provider = TDengineModelSnapshotProvider(client)
    original = json.dumps({"old": "z" * 47_100})
    client.query_rows.return_value = [
        dict(ts=T0, body_text=original, errors_json="[]", error_count=0),
        dict(ts=T0, body_text='{"v":0}', errors_json='[{"path":', error_count=0),
        dict(ts=T0, body_text="{}", errors_json='[{"code":"ERR"}]', error_count=0),
        dict(ts=T0, body_text="{}", errors_json="[]", error_count=7),
    ]
    old, invalid, missing_count, reported = await provider.list_snapshots(TENANT, GROUP_1)
    assert old.body == original and old.error_count == 0
    assert invalid.error_count == 1 and invalid.errors[0]["code"] == "SNAPSHOT_ERRORS_INVALID"
    assert missing_count.error_count == 1
    assert reported.error_count == 7


@pytest.mark.parametrize("budget", [7799, 7800, 7801])
async def test_snapshot_error_boundary_uses_bytes_and_keeps_count(budget: int) -> None:
    client = _fake_client()
    client.write_batch.return_value.failures = ()
    provider = TDengineModelSnapshotProvider(client)
    errors = [{"code": "ERR", "path": "/v", "message": "🌡️"}]
    size = len(json.dumps(errors, ensure_ascii=False, separators=(",", ":")).encode())
    errors[0]["message"] += "x" * (budget - size)
    await provider.append_snapshot(TENANT, ModelSnapshotRecord(GROUP_1, T0, '{"v":0}', errors, 7))
    _, stored, diagnostic, count, _ = client.write_batch.call_args.args[1][0].values
    assert stored == '{"v":0}' and count == 7 and len(diagnostic.encode()) <= 7800
    if budget <= 7800:
        assert json.loads(diagnostic) == errors
    else:
        assert json.loads(diagnostic)[0]["code"] == "TRUNCATED"


async def test_malformed_diagnostic_cannot_hide_body_failure_or_stop_healthy_sibling() -> None:
    client = _fake_client()
    client.write_batch.return_value.failures = ()
    provider = TDengineModelSnapshotProvider(client)
    bad = ModelSnapshotRecord(GROUP_1, T0, '{"v":1}'.ljust(47000) + '0', [{"value": float("nan")}], 0)
    good = ModelSnapshotRecord(uuid4(), T0, '{"v":0}', [], 0)
    await provider.append_snapshots_batch(TENANT, [bad, good])
    failed, healthy = client.write_batch.call_args.args[1]
    assert failed.values[1] == "{}" and failed.values[3] == 2
    assert [e["code"] for e in json.loads(failed.values[2])] == [
        "SNAPSHOT_BODY_TOO_LARGE", "SNAPSHOT_ERRORS_INVALID",
    ]
    assert healthy.values[1:4] == ('{"v":0}', "[]", 0)
