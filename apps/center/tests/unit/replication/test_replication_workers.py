"""Scheduling contracts: slow replication cannot delay other replication lanes."""
from __future__ import annotations

import asyncio

import pytest

from factorix.transport.background import health_loop


@pytest.mark.asyncio
async def test_replication_workers_are_independent_and_cancel_cleanly(monkeypatch):
    entered = asyncio.Event()
    fast_cycle = asyncio.Event()
    names = []

    async def run_step(name, step):
        assert callable(step)
        names.append(name)
        if name == "replication-sender":
            entered.set()
            await asyncio.Future()
        elif name == "replication-materializer":
            await entered.wait()
            fast_cycle.set()

    monkeypatch.setattr(health_loop, "_run_step", run_step)
    from factorix.transport.background import live_worker
    live_entered = asyncio.Event()

    async def live():
        live_entered.set()
        await asyncio.Future()

    monkeypatch.setattr(live_worker, "run_edge_live_worker", live)
    tasks = health_loop.start_replication_workers()
    try:
        await asyncio.wait_for(fast_cycle.wait(), timeout=1)
        assert len(tasks) == len(set(t.get_name() for t in tasks)) == 9
        await asyncio.wait_for(live_entered.wait(), timeout=1)
        assert "replication-live" in {t.get_name() for t in tasks}
        assert "replication-catalog" in names
        assert "fleet-heartbeat" in names
        assert "replication-acks" in names
        assert not tasks[0].done()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert all(task.cancelled() for task in tasks)
