"""Each HTTP worker owns its stream hub. Only the leader may schedule writers."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.transport import app
from factorix.transport.background import notify_bridge as bridge
from factorix.transport.hub import Channel
from factorix_core.contracts.notify import LatestIdsV2


async def test_https_worker_starts_only_local_metrics_and_listener_tasks(monkeypatch):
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

    from factorix.application import integration_metrics

    metrics_started = asyncio.Event()

    async def local_metrics(*, leader):
        assert not leader
        metrics_started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(integration_metrics, "run_metrics", local_metrics)
    monkeypatch.setattr(app, "_pg_notify_bridge_loop", listen)
    application = SimpleNamespace(state=SimpleNamespace())
    async with app.lifespan(application):
        await asyncio.sleep(0)
        assert listening.is_set() and metrics_started.is_set()
        assert not application.state.is_background_leader
        assert {task.get_name() for task in application.state.background_tasks} == {
            "stream-heartbeat", "pg-notify-bridge", "integration-metrics"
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
    bridge._queue_latest(queue, LatestIdsV2(tenant, (signal,)), is_leader=leader)
    assert dirty == ([(tenant, "signal", [signal])] if leader else [])
    assert queue.qsize() == int(leader or subscriber)
    if subscriber:
        assert queue.get_nowait() == LatestIdsV2(tenant, (signal,))
        bridge._queue_latest(queue, LatestIdsV2(tenant, (str(uuid4()), signal)), is_leader=leader)
        bridge._queue_latest(queue, LatestIdsV2(tenant, (signal,)), is_leader=leader)
        assert queue.get_nowait() == LatestIdsV2(tenant, (signal,))
        assert channel.drain() == [{"type": "resync", "reason": "notify_overflow"}]


async def test_first_commit_after_idle_dispatches_before_burst_timer(monkeypatch):
    queue = asyncio.Queue()
    calls = []
    tenant = str(uuid4())
    first, second = str(uuid4()), str(uuid4())

    async def dispatch(tid, signals, *, replica):
        assert not replica
        calls.append((tid, signals))
        if len(calls) == 1:
            queue.put_nowait(LatestIdsV2(tenant, (second,)))
            queue.put_nowait(LatestIdsV2(tenant, (second,)))

    async def sleep(delay):
        assert 0 < delay <= 5
        calls.append("burst limit")

    monkeypatch.setattr(bridge, "_notify_coalesce_delay_s", lambda: 5)
    monkeypatch.setattr(bridge, "asyncio", SimpleNamespace(sleep=sleep, CancelledError=asyncio.CancelledError))
    monkeypatch.setattr(bridge, "_dispatch_latest_ids", dispatch)
    queue.put_nowait(LatestIdsV2(tenant, (first,)))
    task = asyncio.create_task(bridge._latest_ids_worker(queue))
    try:
        await asyncio.sleep(0)
        assert calls == [(tenant, [first]), "burst limit", (tenant, [second])]
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

async def test_mirror_notifications_are_coalesced_separately_and_never_exported(monkeypatch):
    from factorix.transport.background import live_worker

    tenant, other, signal = str(uuid4()), str(uuid4()), str(uuid4())
    queue = asyncio.Queue()
    dirty = []
    calls = []
    done = asyncio.Event()

    async def dispatch(tid, ids, *, replica):
        calls.append((tid, ids, replica))
        if len(calls) == 3:
            done.set()

    monkeypatch.setattr(live_worker, "note_committed_ids", lambda *args: dirty.append(args))
    monkeypatch.setattr(bridge, "_dispatch_latest_ids", dispatch)
    mirror = LatestIdsV2(tenant, (signal,), replica=True)
    local = LatestIdsV2(tenant, (signal,))
    for msg in (mirror, local, mirror, LatestIdsV2(other, (signal,), replica=True)):
        bridge._queue_latest(queue, msg, is_leader=True)
    assert dirty == [(tenant, "signal", [signal])]
    task = asyncio.create_task(bridge._latest_ids_worker(queue))
    try:
        await asyncio.wait_for(done.wait(), 1)
        assert calls == [(tenant, [signal], True), (tenant, [signal], False), (other, [signal], True)]
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_passive_mirror_keeps_only_subscriptions_and_never_falls_back_on_revocation(monkeypatch):
    from contextlib import asynccontextmanager

    tenant, subscribed, ignored = uuid4(), uuid4(), uuid4()
    channel = Channel(AsyncMock(), str(tenant))
    channel.signals.add(str(subscribed))
    monkeypatch.setattr(bridge.hub, "channels", {channel})
    queue = asyncio.Queue()
    request = LatestIdsV2(str(tenant), (str(subscribed), str(ignored)), replica=True)
    bridge._queue_latest(queue, request, is_leader=False)
    filtered = queue.get_nowait()
    assert filtered.signal_ids == (str(subscribed),)
    assert filtered.replica

    @asynccontextmanager
    async def session():
        yield connection

    connection = object()
    mirror = AsyncMock(return_value=[])
    local = AsyncMock()
    monkeypatch.setattr(bridge, "session_factory", lambda: session)
    monkeypatch.setattr(bridge, "load_replica_latest_states", mirror)
    monkeypatch.setattr(bridge.telemetry, "latest_states", local)
    await bridge._dispatch_latest_ids(str(tenant), list(filtered.signal_ids), replica=filtered.replica)
    mirror.assert_awaited_once_with(connection, tenant, [subscribed], include_trace=True)
    local.assert_not_awaited()
    assert channel.pending == 0
