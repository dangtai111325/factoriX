"""Sampling latency must not accumulate over successive output intervals."""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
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
