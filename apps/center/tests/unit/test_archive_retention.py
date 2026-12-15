from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from factorix.modules import archive_retention as retention, historian_service
from factorix.platform.settings import Settings
from factorix.transport.background import health_loop

NOW = datetime(2026, 12, 15, tzinfo=timezone.utc)


def test_retention_default_and_bounds(monkeypatch):
    monkeypatch.delenv("FACTORIX_ARCHIVE_RETENTION_DAYS", raising=False)
    assert Settings(_env_file=None).archive_retention_days == 30
    for days in (0, 3651):
        with pytest.raises(ValidationError, match="archive_retention_days"):
            Settings(_env_file=None, archive_retention_days=days)


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled_at", [None, NOW - timedelta(days=30)])
async def test_rollout_floor_is_fail_closed(monkeypatch, enabled_at):
    monkeypatch.setattr(retention, "fetch_one", AsyncMock(return_value={"enabled_at": enabled_at} if enabled_at else None))
    select = AsyncMock()
    monkeypatch.setattr(retention, "fetch_all", select)
    assert not any((await retention.purge_expired_archives(object(), now=NOW)).values())
    select.assert_not_awaited()


@pytest.mark.asyncio
async def test_cutoff_locks_and_model_reference_guards(monkeypatch):
    @asynccontextmanager
    async def savepoint():
        yield

    monkeypatch.setattr(retention, "fetch_one", AsyncMock(return_value={"enabled_at": NOW - timedelta(days=31)}))
    select = AsyncMock(return_value=[])
    monkeypatch.setattr(retention, "fetch_all", select)
    await retention.purge_expired_archives(SimpleNamespace(begin_nested=savepoint), now=NOW)
    assert select.await_count == 6
    sql = {call.args[1].split()[3]: call.args[1] for call in select.await_args_list}
    assert all("FOR UPDATE SKIP LOCKED" in q for q in sql.values())
    assert all(call.args[2]["cutoff"] == NOW - timedelta(days=30) for call in select.await_args_list)
    for table, kind in (("signal_definitions", "signal"), ("resources", "resource")):
        assert f"FROM model_refs r WHERE r.ref_kind = '{kind}'" in sql[table]


@pytest.mark.asyncio
async def test_health_prune_runs_archive_retention(monkeypatch):
    monkeypatch.setattr(health_loop, "utcnow", lambda: NOW)
    monkeypatch.setattr(health_loop, "_settings", lambda: SimpleNamespace(archive_retention_days=42))
    monkeypatch.setattr(health_loop, "_delete_in_batches", AsyncMock(return_value=0))
    monkeypatch.setattr(health_loop.telemetry, "apply_retention_policies", AsyncMock(return_value=0))
    monkeypatch.setattr(historian_service, "purge_expired_export_payloads", AsyncMock(return_value=0))
    purge = AsyncMock(return_value={"resources": 0})
    monkeypatch.setattr(retention, "purge_expired_archives", purge)
    session = object()
    await health_loop._prune(session)
    purge.assert_awaited_once_with(session, now=NOW, retention_days=42)
