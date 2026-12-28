"""Sampling latency must not accumulate over successive output intervals."""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from factorix.application.integration_outputs import worker
from factorix.platform.errors import AppError

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_sampling_keeps_its_deadline_over_a_30_second_window():
    deadline = START
    for slot in range(30):
        sampled_at = deadline + timedelta(milliseconds=(slot * 47) % 260)
        deadline = worker._next_read_at(deadline, sampled_at, 1000)
        assert deadline == START + timedelta(seconds=slot + 1)


@pytest.mark.parametrize("late_ms", [500, 975, 1000, 5100, 86_400_000])
def test_missed_deadlines_do_not_generate_catch_up_bursts(late_ms):
    sampled_at = START + timedelta(milliseconds=late_ms)
    deadline = worker._next_read_at(START, sampled_at, 1000)
    assert deadline == sampled_at + timedelta(seconds=1)
    assert worker._next_read_at(deadline, deadline, 1000) == deadline + timedelta(seconds=1)


def test_deadline_policy_scales_to_custom_interval():
    assert worker._next_read_at(START, START + timedelta(seconds=2), 5000) == START + timedelta(seconds=5)
    assert worker._next_read_at(START, START + timedelta(seconds=3), 5000) == START + timedelta(seconds=8)


@pytest.mark.asyncio
async def test_only_due_samples_advance_and_revocation_still_cancels_backlog(monkeypatch):
    class Clock:
        @staticmethod
        def now(tz):
            return START + timedelta(milliseconds=120)

    monkeypatch.setattr(worker, "datetime", Clock)
    writes = AsyncMock()
    read = AsyncMock(side_effect=AppError(403, "OUTPUT_SCOPE_CHANGED", "Access changed."))
    monkeypatch.setattr(worker, "execute", writes)
    monkeypatch.setattr(worker, "read_points", read)
    row = {"id": uuid4(), "next_read_at": START, "interval_ms": 1000}
    await worker._sample(object(), row)
    read.assert_awaited_once()
    assert writes.await_args_list[0].args[2]["deadline"] == START + timedelta(seconds=1)
    assert "ACCESS_CHANGED" in writes.await_args_list[-1].args[1]
    await worker._sample(object(), {**row, "next_read_at": START + timedelta(seconds=1)})
    read.assert_awaited_once()
    assert writes.await_count == 3


@pytest.mark.asyncio
async def test_dispatch_only_starts_due_work_and_wakes_at_next_deadline(monkeypatch):
    first, second, busy = uuid4(), uuid4(), uuid4()
    rows = AsyncMock(return_value=[{"id": first, "wait_s": 0}, {"id": second, "wait_s": 0.23}])
    monkeypatch.setattr(worker, "fetch_all", rows)
    active = {busy: object()}
    run = AsyncMock()
    assert await worker._dispatch(object(), active, run) == 0.23
    await asyncio.gather(active[first])
    run.assert_awaited_once_with(first)
    assert second not in active
    assert rows.await_args.args[2]["busy"] == [busy]
    assert rows.await_args.args[2]["limit"] == worker._MAX_WORKERS - 1
    rows.return_value = []
    assert await worker._dispatch(object(), active, run) == 0.5
    rows.return_value = [{"id": second, "wait_s": 0.0001}]
    assert await worker._dispatch(object(), active, run) == worker._MIN_POLL_SECONDS
    assert second not in active


@pytest.fixture
def scheduler_session(monkeypatch):
    # AsyncSession.begin() returns a context manager synchronously.
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = MagicMock()
    monkeypatch.setattr(worker, "session_factory", lambda: factory)
    purge = AsyncMock()
    monkeypatch.setattr(worker, "_purge", purge)
    yield
    purge.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("during_dispatch", [True, False])
async def test_completed_attempt_wakes_scheduler_even_when_completion_races_dispatch(monkeypatch, during_dispatch, scheduler_session):
    changed, dispatched, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
    output_id = uuid4()
    monkeypatch.setattr(worker, "_POLL_SECONDS", 10)

    async def work(oid, _factory):
        assert oid == output_id
        await changed.wait()
        finished.set()
        return True

    async def dispatch(session, active, run):
        if not dispatched.is_set():
            active[output_id] = asyncio.create_task(run(output_id))
            dispatched.set()
            if during_dispatch:
                await finished.wait()
        else:
            assert output_id not in active
            raise asyncio.CancelledError
        return worker._POLL_SECONDS

    monkeypatch.setattr(worker, "_work", work)
    monkeypatch.setattr(worker, "_dispatch", dispatch)
    task = asyncio.create_task(worker.run_outputs())
    try:
        await asyncio.wait_for(dispatched.wait(), timeout=1)
        if not during_dispatch:
            await asyncio.sleep(0)
        changed.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [True, False])
async def test_no_progress_does_not_spin_scheduler(monkeypatch, failed, scheduler_session):
    output_id = uuid4()
    attempted = asyncio.Event()
    monkeypatch.setattr(worker, "_POLL_SECONDS", 10)

    async def work(oid, _factory):
        attempted.set()
        if failed:
            raise RuntimeError("fixture failure")
        return False

    async def dispatch(session, active, run):
        active[output_id] = asyncio.create_task(run(output_id))
        return worker._POLL_SECONDS

    schedule = AsyncMock(side_effect=dispatch)
    monkeypatch.setattr(worker, "_work", work)
    monkeypatch.setattr(worker, "_dispatch", schedule)
    task = asyncio.create_task(worker.run_outputs())
    try:
        await asyncio.wait_for(attempted.wait(), timeout=1)
        await asyncio.sleep(0.02)
        assert schedule.await_count == 1
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_scheduler_failure_preserves_backoff(monkeypatch, scheduler_session):
    monkeypatch.setattr(worker, "_dispatch", AsyncMock(side_effect=RuntimeError("fixture scheduler error")))
    backoff = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(worker.asyncio, "sleep", backoff)
    with pytest.raises(asyncio.CancelledError):
        await worker.run_outputs()
    worker._dispatch.assert_awaited_once()
    backoff.assert_awaited_once_with(5)


@pytest.mark.parametrize("reason", [
    "HTTP_RETRY", "DNS_UNAVAILABLE", "TRANSPORT_UNAVAILABLE", "BROKER_UNAVAILABLE",
    "BROKER_TIMEOUT", "PUBACK_TIMEOUT",
])
def test_resync_after_retry_exhaustion_requires_full_cooldown(reason):
    output = {"exhausted_at": START, "exhausted_reason": reason}
    assert not worker._resync_due(output, START + timedelta(minutes=5, microseconds=-1))
    assert worker._resync_due(output, START + timedelta(minutes=5))


@pytest.mark.parametrize("reason", [
    "HTTP_REJECTED", "BROKER_REJECTED", "ENDPOINT_DENIED", "TLS_REJECTED", "ACCESS_CHANGED",
    "EXPIRED", None,
])
def test_permanent_failure_or_missing_evidence_never_resyncs(reason):
    assert not worker._resync_due({"exhausted_at": START, "exhausted_reason": reason}, START + timedelta(days=1))
    assert not worker._resync_due({}, START + timedelta(days=1))
