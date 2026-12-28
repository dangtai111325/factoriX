"""Report scheduling and immutable artifact retention have separate transactions."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import SQLAlchemyError

from factorix.application.reports import worker


@pytest.mark.asyncio
async def test_cleanup_failure_does_not_rollback_schedule_or_retry_each_idle_poll(monkeypatch):
    events = []

    @asynccontextmanager
    async def transaction():
        try:
            yield None
        except BaseException:
            events.append("rollback")
            raise
        else:
            events.append("commit")

    async def due(*args):
        events.append("schedule")

    async def expire(*args):
        events.append("cleanup")
        raise SQLAlchemyError("synthetic lock timeout")

    ticks = iter([1, 1, 4, 7])
    clock = SimpleNamespace(time=lambda: next(ticks))
    runtime = SimpleNamespace(get_running_loop=lambda: clock, sleep=AsyncMock())
    monkeypatch.setattr(worker, "asyncio", runtime)
    monkeypatch.setattr(worker, "session_factory", lambda: SimpleNamespace(begin=transaction))
    monkeypatch.setattr(worker, "run_due", due)
    monkeypatch.setattr(worker, "_expire_artifacts", expire)
    monkeypatch.setattr(worker, "process", AsyncMock(side_effect=[False, False, asyncio.CancelledError()]))
    with pytest.raises(asyncio.CancelledError):
        await worker.run_reports()
    assert events == ["schedule", "commit", "cleanup", "rollback", "schedule", "commit", "schedule", "commit"]
