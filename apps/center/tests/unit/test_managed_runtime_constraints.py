"""Managed runtime constraints: controlled audit prune, no runtime DDL partitions, fail-closed behavior."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from factorix.application.ingestion.latest_state import _LatestStateStore
from factorix.modules import common as C
from factorix.platform import db as DB
from factorix.transport.background import health_loop

NOW = datetime(2026, 12, 15, tzinfo=timezone.utc)


class _Result:
    def __init__(self, value=None):
        self.value = value

    def scalar(self):
        return self.value


class _FakeSession:
    def __init__(self, existing: list[object] | None = None):
        self.existing = list(existing or [])
        self.sql: list[str] = []
        self.commits = 0

    async def execute(self, stmt, _params=None):
        sql = str(stmt)
        self.sql.append(sql)
        if sql.startswith("SELECT to_regclass"):
            return _Result(self.existing.pop(0) if self.existing else None)
        return _Result(None)

    async def commit(self):
        self.commits += 1


class _FakeConn:
    def __init__(self, exists: bool):
        self.exists = exists
        self.sql: list[str] = []

    async def fetchval(self, sql, *_args):
        self.sql.append(sql)
        return self.exists

    async def fetch(self, sql, *_args):
        self.sql.append(sql)
        return []

    async def execute(self, sql, *_args):
        self.sql.append(sql)


@pytest.mark.asyncio
async def test_managed_audit_prune_uses_controlled_function_without_raw_delete(monkeypatch) -> None:
    monkeypatch.setenv("FACTORIX_SECURITY_PROFILE", "managed")
    calls: list[tuple[str, dict[str, object]]] = []

    async def fake_fetch_one(_session, sql, params):
        calls.append((sql, params))
        return {"deleted": 0}

    delete_batches = AsyncMock(return_value=99)
    monkeypatch.setattr(health_loop, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(health_loop, "_delete_in_batches", delete_batches)
    session = SimpleNamespace(commit=AsyncMock())
    assert await health_loop._prune_audit_noise(session, cutoff=NOW, batch=5000) == 0
    assert len(calls) == 1
    assert "public.factorix_prune_audit_noise" in calls[0][0]
    assert "DELETE FROM audit_events" not in calls[0][0]
    assert calls[0][1]["batch"] == 5000
    session.commit.assert_awaited_once()
    delete_batches.assert_not_awaited()


@pytest.mark.asyncio
async def test_managed_audit_prune_is_bounded_and_batched(monkeypatch) -> None:
    monkeypatch.setenv("FACTORIX_SECURITY_PROFILE", "managed")
    responses = iter([{"deleted": 2}, {"deleted": 2}, {"deleted": 1}, {"deleted": 0}])

    async def fake_fetch_one(_session, _sql, _params):
        return next(responses)

    monkeypatch.setattr(health_loop, "fetch_one", fake_fetch_one)
    session = SimpleNamespace(commit=AsyncMock())
    total = await health_loop._prune_audit_noise(session, cutoff=NOW, batch=2)
    assert total == 5
    assert session.commit.await_count == 3


@pytest.mark.asyncio
async def test_legacy_audit_prune_keeps_bounded_delete_path(monkeypatch) -> None:
    monkeypatch.setenv("FACTORIX_SECURITY_PROFILE", "legacy")
    delete_batches = AsyncMock(return_value=7)
    monkeypatch.setattr(health_loop, "_delete_in_batches", delete_batches)
    assert await health_loop._prune_audit_noise(object(), cutoff=NOW, batch=5000) == 7
    delete_batches.assert_awaited_once()
    assert "DELETE FROM audit_events" in delete_batches.await_args.args[1]


@pytest.mark.asyncio
async def test_create_partitions_for_managed_fails_closed_without_ddl(monkeypatch) -> None:
    monkeypatch.setenv("FACTORIX_SECURITY_PROFILE", "managed")
    C._KNOWN_PARTITIONS.clear()
    session = _FakeSession([None, None, None])
    with pytest.raises(RuntimeError, match="managed maintenance job"):
        await C.create_partitions_for(session, NOW)  # type: ignore[arg-type]
    assert not any("CREATE TABLE" in sql for sql in session.sql)
    assert sum("SELECT to_regclass" in sql for sql in session.sql) == 1


@pytest.mark.asyncio
async def test_create_partitions_for_managed_accepts_preprovisioned_partitions(monkeypatch) -> None:
    monkeypatch.setenv("FACTORIX_SECURITY_PROFILE", "managed")
    C._KNOWN_PARTITIONS.clear()
    session = _FakeSession([object(), object(), object()])
    await C.create_partitions_for(session, NOW)  # type: ignore[arg-type]
    assert not any("CREATE TABLE" in sql for sql in session.sql)


@pytest.mark.asyncio
async def test_ensure_observation_partitions_managed_fails_closed_and_never_creates(monkeypatch) -> None:
    monkeypatch.setenv("FACTORIX_SECURITY_PROFILE", "managed")
    session = _FakeSession([None, None, None])
    with pytest.raises(RuntimeError, match="managed maintenance job"):
        await DB.ensure_observation_partitions(session, today=NOW.date())  # type: ignore[arg-type]
    assert not any("CREATE TABLE" in sql for sql in session.sql)

    existing = _FakeSession([object(), object(), object()])
    assert await DB.ensure_observation_partitions(existing, today=NOW.date()) == []
    assert not any("CREATE TABLE" in sql for sql in existing.sql)


@pytest.mark.asyncio
async def test_latest_state_shadow_insert_managed_fails_closed_when_partition_missing(monkeypatch) -> None:
    monkeypatch.setenv("FACTORIX_SECURITY_PROFILE", "managed")
    store = object.__new__(_LatestStateStore)
    conn = _FakeConn(exists=False)
    rows = [{"event_time": NOW, "event_uid": "e1", "connection_id": None}]
    with pytest.raises(RuntimeError, match="managed maintenance job"):
        await store._insert_shadow_pg(conn, "00000000-0000-0000-0000-000000000001", rows, NOW)  # type: ignore[arg-type]
    assert not any("CREATE TABLE" in sql for sql in conn.sql)
    assert any("to_regclass" in sql for sql in conn.sql)