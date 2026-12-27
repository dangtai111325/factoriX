"""Unit tests for TDEngineClient config, VGROUPS DDL, timeouts, probe isolation, and disk probe SQL."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import threading
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.platform.tdengine import SubtableWriteItem, TDEngineClient, TDEngineConfig, TDEngineError


class _FakeCursor:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.description: list[tuple[str, ...]] = []
        self._rows: list[tuple[Any, ...]] = []

    def execute(self, sql: str) -> None:
        cols, rows = self._handler(sql)
        self.description = [(c,) for c in cols]
        self._rows = rows

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def close(self) -> None:
        return None


class _FakeConn:
    def __init__(self, sql_log: list[str], handler: Any) -> None:
        self.sql_log = sql_log
        self.handler = handler
        self.closed = False

    def execute(self, sql: str) -> int:
        self.sql_log.append(sql)
        return 0

    def cursor(self) -> _FakeCursor:
        def _wrapped(sql: str) -> tuple[list[str], list[tuple[Any, ...]]]:
            self.sql_log.append(sql)
            return self.handler(sql)

        return _FakeCursor(_wrapped)

    def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_retryable_batch_write_does_not_fan_out_to_single_row_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TDEngineClient(TDEngineConfig(dsn="ws://localhost:6041", batch_chunk_rows=2))
    execute = AsyncMock(side_effect=[0, TDEngineError("TIMEOUT", "Connection timed out", retryable=True)])
    monkeypatch.setattr(client, "execute_sql", execute)
    try:
        items = [
            SubtableWriteItem(str(i), "sensors", "motor", ("north",), ("ts", "val"), (i, 1.0))
            for i in range(7)
        ]
        result = await client.write_batch("plant", items)
        assert execute.await_count == 2
        assert result.succeeded_ids == ("0", "1")
        assert [failure.item_id for failure in result.failures] == ["2", "3", "4", "5", "6"]
        assert all(failure.retryable for failure in result.failures)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_ensure_tenant_database_emits_vgroups_1_by_default_and_honors_override() -> None:
    sql_log: list[str] = []
    client = TDEngineClient(TDEngineConfig(dsn="ws://root:taosdata@127.0.0.1:6041"))
    fake = _FakeConn(sql_log, lambda _s: ([], []))
    client._get_conn = lambda: fake  # type: ignore[method-assign]
    try:
        tid = uuid4()
        await client.ensure_tenant_database(tid)
        assert "VGROUPS 1" in sql_log[-1]

        await client.ensure_tenant_database(tid, vgroups=3)
        assert "VGROUPS 3" in sql_log[-1]

        with pytest.raises(TDEngineError) as bad_vg:
            await client.ensure_tenant_database(tid, vgroups=0)
        assert bad_vg.value.code == "INVALID_VGROUPS"
    finally:
        await client.close()

    sql_log2: list[str] = []
    client_none = TDEngineClient(TDEngineConfig(dsn="ws://root:taosdata@127.0.0.1:6041", default_vgroups=None))
    fake2 = _FakeConn(sql_log2, lambda _s: ([], []))
    client_none._get_conn = lambda: fake2  # type: ignore[method-assign]
    try:
        await client_none.ensure_tenant_database(uuid4())
        assert "VGROUPS" not in sql_log2[-1]
    finally:
        await client_none.close()


@pytest.mark.asyncio
async def test_health_probe_avoids_coalesce_and_runs_on_separate_probe_executor() -> None:
    sql_log: list[str] = []
    probe_threads: list[str] = []
    release_main = threading.Event()
    main_entered = threading.Event()

    def _handler(sql: str) -> tuple[list[str], list[tuple[Any, ...]]]:
        probe_threads.append(threading.current_thread().name)
        assert "COALESCE" not in sql.upper()
        if "SERVER_VERSION" in sql:
            return ["ver", "now_ts"], [("3.3.6.13", datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc))]
        if "ins_cluster" in sql:
            return ["edition"], [("community",)]
        if "ins_dnodes" in sql:
            return ["status"], [("ready",)]
        if "ins_databases" in sql:
            return ["cnt"], [(2,)]
        if "ins_disk_usage" in sql:
            # ``raw_data`` (uncompressed logical size) and ``cache_rdb`` (in-memory buffer) are not disk
            # usage: the probe must ignore them, otherwise the reported size is ~100x too large.
            return (
                ["wal", "data1", "data2", "data3", "cache_rdb", "table_meta", "ss", "raw_data"],
                [(10, 20, None, 0, 5, 1, 0, 999999), (0, 4, None, None, None, None, None, 500000)],
            )
        raise AssertionError(f"Unexpected probe SQL: {sql}")

    client = TDEngineClient(TDEngineConfig(dsn="ws://root:taosdata@127.0.0.1:6041", max_workers=1, probe_timeout_s=2.0))
    fake = _FakeConn(sql_log, _handler)
    client._get_conn = lambda: fake  # type: ignore[method-assign]
    try:
        def _blocking_write(_conn: Any) -> int:
            main_entered.set()
            release_main.wait(timeout=2.0)
            return 1

        # Occupy all 1 workers on main _executor; health_probe must still succeed on _probe_executor!
        busy_task = asyncio.create_task(client._run_in_pool(_blocking_write, timeout_s=5.0, use_probe_pool=False))
        await asyncio.to_thread(main_entered.wait, 1.0)

        health = await asyncio.wait_for(client.health_probe(), timeout=4.0)
        assert health.reachable is True
        assert health.disk_used_bytes == (10 + 20 + 1 + 4) * 1024
        assert health.tenant_db_count == 2
        assert probe_threads and all(name.startswith("fx-td-probe") for name in probe_threads)

        release_main.set()
        assert await busy_task == 1
    finally:
        release_main.set()
        await client.close()


@pytest.mark.asyncio
async def test_execute_sql_timeout_raises_retryable_tdengine_error() -> None:
    gate = threading.Event()

    class _SlowConn:
        def execute(self, _sql: str) -> int:
            gate.wait(timeout=2.0)
            return 0

        def close(self) -> None:
            return None

    client = TDEngineClient(TDEngineConfig(dsn="ws://root:taosdata@127.0.0.1:6041", query_timeout_s=0.1, ddl_timeout_s=0.1))
    slow = _SlowConn()
    client._get_conn = lambda: slow  # type: ignore[method-assign]
    try:
        assert client._effective_timeout("INSERT INTO t VALUES (now, 1)", None) == pytest.approx(1.0)
        assert client._effective_timeout("INSERT INTO t VALUES (now, 1)", 0.2) == pytest.approx(0.5)
        assert client._effective_timeout("CREATE DATABASE x", None) == pytest.approx(1.0)
        with pytest.raises(TDEngineError) as exc:
            await client.execute_sql("SELECT 1", timeout_s=0.5)
        assert exc.value.code == "TDENGINE_TIMEOUT"
        assert exc.value.retryable is True
    finally:
        gate.set()
        await client.close()


def test_errors_are_classified_by_type_and_native_code_before_message_text() -> None:
    from factorix.platform.tdengine import _is_retryable_error, parse_native_code, td_error_is_schema_missing

    class QueryError(Exception):
        pass

    assert parse_native_code("[0x2603] Table does not exist") == 0x2603
    assert td_error_is_schema_missing("[0x2603] Table does not exist")
    assert td_error_is_schema_missing("[0x0388] Database not exist")
    # A deterministic parser error is permanent even if its text mentions "connection" / "closed".
    assert not td_error_is_schema_missing("[0x2600] syntax error near 'not exist'")
    assert _is_retryable_error(QueryError("[0x2600] syntax error near 'connection closed'")) is False
    # Transport / transient server states are retryable.
    assert _is_retryable_error(QueryError("[0xE001] Internal error: WebSocket IO error")) is True
    assert _is_retryable_error(QueryError("[0x0396] Database in creating status")) is True
    assert _is_retryable_error(ConnectionResetError()) is True
    # Code-less errors keep the legacy heuristics.
    assert _is_retryable_error(QueryError("websocket closed")) is True
    err = TDEngineError("TDENGINE_QUERY_FAILED", "[0x2603] Table does not exist")
    assert err.native_code == 0x2603 and err.schema_missing


@pytest.mark.asyncio
async def test_permanent_chunk_failure_is_isolated_by_bisection_not_row_by_row(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TDEngineClient(TDEngineConfig(dsn="ws://localhost:6041", batch_chunk_rows=1000))
    statements: list[str] = []

    async def execute(sql: str, **_kw: Any) -> int:
        statements.append(sql)
        if "'bad'" in sql:
            raise TDEngineError("TDENGINE_QUERY_FAILED", "[0x2600] syntax error", retryable=False)
        return 0

    monkeypatch.setattr(client, "execute_sql", execute)
    try:
        items = [
            SubtableWriteItem(str(i), "sensors", f"motor{i % 4}", ("north",), ("ts", "val"), (i, "bad" if i == 37 else "ok"))
            for i in range(64)
        ]
        result = await client.write_batch("plant", items)
        assert [failure.item_id for failure in result.failures] == ["37"]
        assert not result.failures[0].retryable
        assert sorted(result.succeeded_ids, key=int) == [str(i) for i in range(64) if i != 37]
        assert len(statements) <= 2 * 6 + 2  # 1 + 2*log2(64) + 1 statements instead of 64 single-row INSERTs
        assert statements[0].count("USING") == 4  # one header per subtable, rows grouped
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_operational_fast_values_render_identically_to_generic_literals(monkeypatch: pytest.MonkeyPatch) -> None:
    import dataclasses

    client = TDEngineClient(TDEngineConfig(dsn="ws://localhost:6041"))
    captured: list[Any] = []

    async def write_batch(database: str, items: Any) -> Any:
        captured.extend(items)
        return None

    monkeypatch.setattr(client, "write_batch", write_batch)
    now = datetime(2026, 11, 18, 1, 2, 3, 456789, tzinfo=timezone.utc)
    base = {"signal_id": uuid4(), "resource_id": uuid4(), "connection_id": uuid4(), "event_time": now, "acquired_at": now}
    records = [
        {**base, "event_uid": "a", "value_type": "float64", "value": -0.0, "source_time": now, "raw_quality": "GOOD", "unit": "°C", "source_seq": 7},
        {**base, "event_uid": "b", "value_type": "int64", "value": 2**62, "reason_code": "X'Y", "origin": "LIVE", "config_revision": 3, "data_epoch": 2},
        {**base, "event_uid": "c", "value_type": "bool", "value": True, "raw_quality": "UNCERTAIN"},
        {**base, "event_uid": "d", "value_type": "string", "value": r"it's \ fine", "source_seq": None},
        {**base, "event_uid": "e", "value_type": "json", "value": {"k": [1, "ü"]}, "raw_quality": "BAD"},
        {**base, "event_uid": "f", "value_type": "float64", "value": None, "raw_quality": "BAD"},
    ]
    try:
        await client.write_operational_observations(uuid4(), records)
        assert len(captured) == len(records)
        for item in captured:
            assert item.values_sql is not None
            generic = client._format_values_tuple(dataclasses.replace(item, values_sql=None))
            assert item.values_sql == generic
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_operational_non_finite_value_fails_only_its_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """NaN / Infinity has no TDengine DOUBLE literal: that row is reported NON_FINITE_FLOAT, the batch is written."""
    client = TDEngineClient(TDEngineConfig(dsn="ws://localhost:6041"))
    statements: list[str] = []

    async def execute(sql: str, **_kw: Any) -> int:
        statements.append(sql)
        return 0

    monkeypatch.setattr(client, "execute_sql", execute)
    now = datetime(2026, 11, 18, 1, 2, 3, tzinfo=timezone.utc)
    base = {"signal_id": uuid4(), "resource_id": uuid4(), "connection_id": uuid4(), "value_type": "float64"}
    records = [
        {**base, "event_uid": "ok-1", "value": 1.0, "event_time": now},
        {**base, "event_uid": "nan", "value": float("nan"), "raw_quality": "BAD", "event_time": now.replace(second=4)},
        {**base, "event_uid": "inf", "value": float("-inf"), "raw_quality": "BAD", "event_time": now.replace(second=5)},
        {**base, "event_uid": "ok-2", "value": 2.0, "event_time": now.replace(second=6)},
    ]
    try:
        result = await client.write_operational_observations(uuid4(), records)
        assert result.succeeded_ids == ("ok-1", "ok-2")
        assert [(f.item_id, f.code, f.retryable) for f in result.failures] == [
            ("nan", "NON_FINITE_FLOAT", False),
            ("inf", "NON_FINITE_FLOAT", False),
        ]
        assert len(statements) == 1
        assert "'ok-1'" in statements[0] and "'ok-2'" in statements[0]
        assert "'nan'" not in statements[0] and "'inf'" not in statements[0]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_ping_is_one_cheap_query_and_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TDEngineClient(TDEngineConfig(dsn="ws://localhost:6041"))
    seen: list[tuple[str, bool]] = []

    async def query_rows(sql: str, **kw: Any) -> list[dict[str, Any]]:
        seen.append((sql, bool(kw.get("use_probe_pool"))))
        return [{"ver": "3.4.3.9"}]

    monkeypatch.setattr(client, "query_rows", query_rows)
    try:
        assert await client.ping() is True
        # Liveness must not run the heavy metadata probe (ins_disk_usage etc.).
        assert seen == [("SELECT SERVER_VERSION() AS ver", True)]

        async def broken(sql: str, **kw: Any) -> list[dict[str, Any]]:
            raise TDEngineError("TDENGINE_TIMEOUT", "timed out", retryable=True)

        monkeypatch.setattr(client, "query_rows", broken)
        assert await client.ping() is False
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_measured_disk_bytes_scopes_tenant_and_distinguishes_unknown(monkeypatch):
    client = TDEngineClient(TDEngineConfig(dsn="ws://localhost:6041"))
    rows = [{"db_name": "fx_t_test", "wal": 99, "wal_size": 3, "data1": 4, "raw_data": 999, "cache_rdb": 50}]

    async def query(sql, **kwargs):
        assert sql.endswith(" WHERE db_name = 'fx_t_test'")
        assert kwargs == {"use_probe_pool": True}
        return rows

    monkeypatch.setattr(client, "query_rows", query)
    try:
        assert await client.measured_disk_bytes("fx_t_test") == 7 * 1024
        rows[:] = [{"db_name": "fx_t_other", "data1": 200}]
        assert await client.measured_disk_bytes("fx_t_test") is None
        rows[:] = [{"db_name": "fx_t_test", "data1": 0}]
        assert await client.measured_disk_bytes("fx_t_test") == 0
        rows[:] = [{"db_name": "fx_t_test", "raw_data": 100}]
        assert await client.measured_disk_bytes("fx_t_test") is None
        rows.clear()
        assert await client.measured_disk_bytes("fx_t_test") is None
    finally:
        await client.close()


def test_managed_timestamps_are_utc_and_independent_of_database_precision():
    from dataclasses import replace
    from datetime import timedelta

    timestamp = datetime(2026, 12, 21, 23, 43, 15, 123456, tzinfo=timezone(timedelta(hours=7)))
    row = SubtableWriteItem(
        "row", "analog_samples", "asset", (), ("ts", "source_timestamp", "value", "reason"),
        (timestamp, timestamp, 3.5, None), ("timestamp", "timestamp", "float64", "string"),
        use_iso_timestamps=True,
    )
    client = TDEngineClient("ws://localhost:6041")
    literal = "'2026-12-21T16:43:15.123456+00:00'"
    assert client._format_values_tuple(row) == f"({literal}, {literal}, 3.5, NULL)"
    system = client._format_values_tuple(replace(row, use_iso_timestamps=False))
    assert str(int(timestamp.timestamp() * 1_000_000)) in system


@pytest.mark.asyncio
@pytest.mark.parametrize("tag,value", [("north", "温度" * 88), ("温" * 60, "x" * 400)], ids=["value", "tag"])
async def test_chunk_budget_counts_utf8_bytes_in_tags_and_values(
    monkeypatch: pytest.MonkeyPatch, tag: str, value: str
) -> None:
    client = TDEngineClient(TDEngineConfig(dsn="ws://localhost:6041", max_sql_bytes=1024))
    execute = AsyncMock(return_value=0)
    monkeypatch.setattr(client, "execute_sql", execute)
    try:
        items = [
            SubtableWriteItem(str(i), "sensors", "motor", (tag,), ("ts", "val"), (i, value))
            for i in range(3)
        ]
        result = await client.write_batch("plant", items)
        assert not result.failures
        assert result.succeeded_ids == ("0", "1", "2")
        sizes = [len(call.args[0].encode("utf-8")) for call in execute.await_args_list]
        assert max(sizes) <= 1024, sizes
        assert len(sizes) == 3
    finally:
        await client.close()
