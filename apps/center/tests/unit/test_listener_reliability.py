"""Each HTTP worker owns its stream hub. Only the leader may schedule writers."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.transport import app
from factorix.transport.background import notify_bridge as bridge
from factorix.transport.hub import Channel


async def test_https_worker_starts_listener_without_starting_writers(monkeypatch):
    cfg = SimpleNamespace(tdengine_dsn=None, database_url="postgresql://local", run_background_workers=False)
    monkeypatch.setattr(app, "_settings", lambda: cfg)
    listening = asyncio.Event()
    stopped = asyncio.Event()

    async def listen(*, is_leader):
        assert not is_leader
        listening.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(app, "_pg_notify_bridge_loop", listen)
    application = SimpleNamespace(state=SimpleNamespace())
    async with app.lifespan(application):
        await asyncio.sleep(0)
        assert listening.is_set()
        assert not application.state.is_background_leader
        assert {task.get_name() for task in application.state.background_tasks} == {
            "stream-heartbeat", "pg-notify-bridge"
        }
    assert stopped.is_set()


async def test_socket_overflow_resync_survives_another_eviction():
    frames = []

    async def send(frame):
        frames.append(frame)
        channel.closed = True

    channel = Channel(send, "t", max_pending=1)
    for sid in ("a", "b", "c"):
        channel.offer({"type": "latest", "signal_id": sid})
    assert channel.pending == 1
    await asyncio.wait_for(channel.run(), 1)
    assert channel.dropped == 2
    assert frames == [{"type": "batch", "messages": [
        {"type": "latest", "signal_id": "c"},
        {"type": "resync", "reason": "stream_overflow"},
    ]}]


@pytest.mark.parametrize("leader,subscriber", [(False, False), (False, True), (True, False)])
async def test_listener_routes_latest_without_duplicate_replication(monkeypatch, leader, subscriber):
    from factorix.transport.background import live_worker
    tenant, signal = str(uuid4()), str(uuid4())
    channel = Channel(AsyncMock(), tenant)
    channel.signals.add(signal)
    monkeypatch.setattr(bridge, "hub", SimpleNamespace(channels=[channel] if subscriber else []))
    dirty = []
    monkeypatch.setattr(live_worker, "note_committed_ids", lambda *args: dirty.append(args))
    queue = asyncio.Queue(maxsize=1)
    bridge._queue_latest(queue, (tenant, [signal]), is_leader=leader)
    assert dirty == ([(tenant, "signal", [signal])] if leader else [])
    assert queue.qsize() == int(leader or subscriber)
    if subscriber:
        assert queue.get_nowait() == (tenant, [signal])
        bridge._queue_latest(queue, (tenant, [str(uuid4()), signal]), is_leader=leader)
        bridge._queue_latest(queue, (tenant, [signal]), is_leader=leader)
        assert queue.get_nowait() == (tenant, [signal])
        assert channel.drain() == [{"type": "resync", "reason": "notify_overflow"}]


async def test_first_commit_after_idle_dispatches_before_burst_timer(monkeypatch):
    queue = asyncio.Queue()
    calls = []
    tenant = str(uuid4())
    first, second = str(uuid4()), str(uuid4())

    async def dispatch(tid, signals):
        calls.append((tid, signals))
        if len(calls) == 1:
            queue.put_nowait((tenant, [second]))
            queue.put_nowait((tenant, [second]))

    async def sleep(delay):
        assert 0 < delay <= 5
        calls.append("burst limit")

    monkeypatch.setattr(bridge, "_notify_coalesce_delay_s", lambda: 5)
    monkeypatch.setattr(bridge, "asyncio", SimpleNamespace(sleep=sleep, CancelledError=asyncio.CancelledError))
    monkeypatch.setattr(bridge, "_dispatch_latest_ids", dispatch)
    queue.put_nowait((tenant, [first]))
    task = asyncio.create_task(bridge._latest_ids_worker(queue))
    try:
        await asyncio.sleep(0)
        assert calls == [(tenant, [first]), "burst limit", (tenant, [second])]
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
