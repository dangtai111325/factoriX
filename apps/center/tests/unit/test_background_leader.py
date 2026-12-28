"""A scheduler generation ends before local re-election. No database used here."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import asyncpg
import pytest

from factorix.transport import app
from factorix.transport.background.leader import BackgroundLeaderLock


class Session:
    def __init__(self, granted=True):
        self.granted = granted
        self.closed = False
        self.acquires = 0
        self.owned = True

    def add_termination_listener(self, callback):
        self.callback = callback

    async def fetchval(self, sql, key):
        if "pg_try_advisory_lock" in sql:
            self.acquires += 1
            return self.granted
        assert "pg_locks" in sql
        return self.owned

    def is_closed(self):
        return self.closed

    def terminate(self):
        self.closed = True
        self.callback(self)

    async def close(self, **kwargs):
        self.terminate()


@pytest.mark.asyncio
async def test_failed_connection_and_lock_contention_do_not_grant_ownership(monkeypatch):
    busy = Session(False)
    success = Session()
    attempts = iter([None, busy, success])

    async def connect(*args, **kwargs):
        session = next(attempts)
        if not session:
            raise OSError()
        return session

    monkeypatch.setattr(asyncpg, "connect", connect)
    lock = BackgroundLeaderLock("postgresql+asyncpg://example.invalid/sqlite_in_db_name")
    assert not await lock.acquire()
    assert not await lock.acquire()
    assert busy.closed
    assert await lock.acquire()
    assert await lock.acquire()
    assert success.acquires == 1
    busy.callback(busy)
    assert lock.acquired
    success.owned = False
    await asyncio.wait_for(lock.wait_lost(interval=0.001), 1)
    assert not lock.acquired
    await lock.release()
    assert success.closed


@pytest.mark.asyncio
async def test_lost_session_stops_all_writers_before_new_generation(monkeypatch):
    first, second = Session(), Session()
    connections = iter([first, second])
    events = []
    resumed = asyncio.Event()

    async def connect(*args, **kwargs):
        return next(connections)

    @asynccontextmanager
    async def generation(application, td, is_leader):
        events.append(("start", is_leader))
        if is_leader and len(events) > 1:
            resumed.set()
        try:
            yield
        finally:
            await asyncio.sleep(0)
            events.append(("stop", is_leader))

    monkeypatch.setattr(asyncpg, "connect", connect)
    monkeypatch.setattr(app, "_background_generation", generation)
    lock = BackgroundLeaderLock("postgresql://example.invalid/test")
    assert await lock.acquire()
    ready = asyncio.Event()
    worker = asyncio.create_task(app._supervise_background(SimpleNamespace(), None, lock, ready, .001))
    try:
        await asyncio.wait_for(ready.wait(), 1)
        first.terminate()
        await asyncio.wait_for(resumed.wait(), 1)
        assert events == [("start", True), ("stop", True), ("start", False), ("stop", False), ("start", True)]
        assert lock.acquired
    finally:
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker
    assert events[-1] == ("stop", True)
    assert second.closed
    assert not lock.acquired
