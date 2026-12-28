"""Unit tests for PgControlPlane connection health reporting & audit transitions."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

import pytest

from factorix_acquisition.pg_control import PgControlPlane


class _TxCtx:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


class _FakeConn:
    def __init__(self, rows: list[dict[str, Any]], counts: list[dict[str, Any]] | None = None) -> None:
        self._rows = rows
        self._counts = counts or []
        self.executed: list[tuple[str, tuple[Any, ...]]] = []
        self.fetched: list[str] = []

    def transaction(self) -> _TxCtx:
        return _TxCtx()

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        self.fetched.append(sql)
        if "FROM connections" in sql:
            return self._rows
        if "active_bindings" in sql:
            return self._counts
        return []

    async def execute(self, sql: str, *args: Any) -> str:
        self.executed.append((sql.strip(), args))
        return "OK"


class _AcquireCtx:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    async def __aenter__(self) -> _FakeConn:
        return self._conn

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


class _FakePool:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    def acquire(self) -> _AcquireCtx:
        return _AcquireCtx(self._conn)


@pytest.mark.asyncio
async def test_flush_connection_reports_handles_down_before_first_success() -> None:
    cid = uuid4()
    tid = uuid4()
    now = datetime(2026, 11, 10, 12, 0, 0, tzinfo=timezone.utc)
    conn = _FakeConn(
        rows=[
            {
                "id": cid,
                "tenant_id": tid,
                "status": "ACTIVE",
                "health": "UNKNOWN",
                "last_error": None,
                "last_success_at": None,
            }
        ],
        counts=[{"connection_id": cid, "active_bindings": 2}],
    )
    plane = PgControlPlane(_FakePool(conn))  # type: ignore[arg-type]

    updated = await plane.flush_connection_reports(
        {
            str(cid): {
                "state": "DOWN",
                "last_ok_at": None,
                "last_error": "MQTT broker connecting",
            }
        },
        now=now,
    )

    assert updated == 1
    assert any("FOR NO KEY UPDATE" in sql and "FROM connections" in sql for sql in conn.fetched)
    update_calls = [(sql, args) for sql, args in conn.executed if sql.startswith("UPDATE connections")]
    assert len(update_calls) == 1
    _sql, args = update_calls[0]
    assert args[0] == "DEGRADED"
    assert args[1] == "MQTT broker connecting"
    assert args[2] is None
    assert args[3] == cid

    audit_calls = [(sql, args) for sql, args in conn.executed if "CONNECTION_DEGRADED" in sql]
    assert len(audit_calls) == 1

    notify_calls = [(sql, args) for sql, args in conn.executed if "pg_notify('factorix_health_changed'" in sql]
    assert len(notify_calls) == 1
    notify_payload = json.loads(notify_calls[0][1][0])
    assert notify_payload["event"]["health"] == "DEGRADED"
    assert notify_payload["event"]["last_success_at"] is None


@pytest.mark.asyncio
async def test_flush_connection_reports_recovers_from_degraded_to_healthy() -> None:
    cid = uuid4()
    tid = uuid4()
    ok_ts = datetime(2026, 11, 10, 12, 1, 5, 123000, tzinfo=timezone.utc)
    conn = _FakeConn(
        rows=[
            {
                "id": cid,
                "tenant_id": tid,
                "status": "ACTIVE",
                "health": "DEGRADED",
                "last_error": "timeout",
                "last_success_at": None,
            }
        ],
        counts=[{"connection_id": cid, "active_bindings": 3}],
    )
    plane = PgControlPlane(_FakePool(conn))  # type: ignore[arg-type]

    updated = await plane.flush_connection_reports(
        {
            str(cid): {
                "state": "UP",
                "last_ok_at": ok_ts.isoformat(),
                "last_error": None,
            }
        },
        now=ok_ts,
    )

    assert updated == 1
    assert any("FOR NO KEY UPDATE" in sql and "FROM connections" in sql for sql in conn.fetched)
    update_calls = [(sql, args) for sql, args in conn.executed if sql.startswith("UPDATE connections")]
    assert update_calls[0][1][0] == "HEALTHY"
    assert update_calls[0][1][1] is None
    assert update_calls[0][1][2] == ok_ts

    audit_calls = [(sql, args) for sql, args in conn.executed if "CONNECTION_RECOVERED" in sql]
    assert len(audit_calls) == 1

    notify_calls = [(sql, args) for sql, args in conn.executed if "pg_notify('factorix_health_changed'" in sql]
    notify_payload = json.loads(notify_calls[0][1][0])
    assert notify_payload["event"]["health"] == "HEALTHY"
    assert notify_payload["event"]["last_success_at"] == "2026-11-10T12:01:05.123Z"


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [499, 500, 501, 601, 2000])
async def test_flush_reaches_every_valid_id_in_bounded_transactions(count, monkeypatch):
    import factorix_acquisition.pg_control as control

    groups = []

    class PagedConnection(_FakeConn):
        async def fetch(self, sql, *args):
            if "FROM connections" in sql:
                ids = args[0]
                assert 0 < len(ids) <= 500
                groups.append(list(ids))
                return [{"id": cid} for cid in ids]
            return []

    async def apply(conn, rows, reports, bindings, now):
        assert {row["id"] for row in rows} == set(reports)
        return len(rows)

    monkeypatch.setattr(control, "apply_collector_reports", apply)
    plane = PgControlPlane(_FakePool(PagedConnection([])))
    ids = [uuid4() for _ in range(count)]
    reports = {"invalid": {}, **{str(cid): {"state": "UP"} for cid in ids}}
    assert await plane.flush_connection_reports(reports) == count
    assert [cid for group in groups for cid in group] == sorted(ids, key=str)
    assert len(groups) == (count + 499) // 500


@pytest.mark.asyncio
async def test_no_pool_does_not_acknowledge_connection_reports():
    with pytest.raises(RuntimeError, match="pool"):
        await PgControlPlane(None).flush_connection_reports({str(uuid4()): {"state": "UP"}})


def test_large_groups_keep_all_documents_before_duplicate_raw_text() -> None:
    from factorix_acquisition.commissioning import group_samples
    from factorix_acquisition.pg_control import MAX_RESULT_BYTES, _bounded_result

    docs = [{"t": str(i), "text": "đ" * 26_000} for i in range(3)]
    groups = group_samples([(f"topic/{i}", doc, "now") for i, doc in enumerate(docs)])
    encoded = _bounded_result({"samples": groups, "browse": []})
    result = json.loads(encoded)
    assert len(encoded.encode()) <= MAX_RESULT_BYTES
    assert result["truncated"] and result["raw_omitted_groups"] > 0
    assert result["omitted_groups"] == result["omitted_messages"] == result["summary_groups"] == 0
    assert [row["payload"] for row in result["samples"]] == docs
    assert result["samples"][0]["raw"] == groups[0]["raw"]


@pytest.mark.parametrize("extra", [0, 1, 2, 3, 4, 5, 65, 100, 140, 512, 1024])
def test_capture_utf8_boundary_and_summary_before_full_documents(extra: int) -> None:
    from factorix_acquisition.commissioning import group_samples
    from factorix_acquisition.pg_control import MAX_RESULT_BYTES, _bounded_result

    groups = group_samples([(f"chủ đề/{i}", "🍅" * (16_383 - extra), "now") for i in range(4)] * 3)
    encoded = _bounded_result({"samples": groups, "browse": []})
    assert len(encoded.encode()) <= MAX_RESULT_BYTES
    result = json.loads(encoded)
    assert result["omitted_groups"] == 0
    assert result["summary_groups"] == sum(entry["truncated"] for entry in result["samples"])
    if not extra:
        assert result["summary_groups"] == 1
    if extra > 512:
        assert result["summary_groups"] == 0
    assert [(entry["topic"], entry["count"]) for entry in result["samples"]] == [(f"chủ đề/{i}", 3) for i in range(4)]


def test_oversized_topics_count_every_omission_and_single_row_oversized_payload() -> None:
    from factorix_acquisition.commissioning import group_samples
    from factorix_acquisition.pg_control import MAX_RESULT_BYTES, _bounded_result

    long_topics = [(f"{i}/" + "đ" * 31_000, i, "now") for i in range(9)]
    groups = group_samples(long_topics * 2 + [("short", "đ" * 33_000, "now")])
    encoded = _bounded_result({"samples": groups, "browse": []})
    assert len(encoded.encode()) <= MAX_RESULT_BYTES
    result = json.loads(encoded)
    assert result["omitted_groups"] == 5 and result["omitted_messages"] == 10
    assert result["samples"][-1]["topic"] == "short"
    assert result["samples"][-1]["truncated"]
    assert result["summary_groups"] == 1
    assert all("raw" in row for row in result["samples"][:-1])


def test_normal_capture_keeps_order_precise_raw_and_parsed_payload() -> None:
    from factorix_acquisition.commissioning import group_samples
    from factorix_acquisition.pg_control import _bounded_result

    raw = '{"z":0.0,"t":"đ"}'
    groups = group_samples([("test", json.loads(raw), "now", raw)])
    assert json.loads(_bounded_result({"samples": groups, "browse": []})) == {"samples": groups, "browse": []}
