"""Signal/cancellation control tests for the standalone Acquisition entrypoint helper."""
from __future__ import annotations

import asyncio

import pytest

from factorix_acquisition import __main__ as acq_main
from factorix_acquisition.publisher import AcquisitionDrainIncomplete


class _CapturedSignals:
    def __init__(self, loop: asyncio.AbstractEventLoop, monkeypatch: pytest.MonkeyPatch) -> None:
        self.handlers: dict[int, object] = {}
        self.removed: list[int] = []
        monkeypatch.setattr(loop, "add_signal_handler", self._add)
        monkeypatch.setattr(loop, "remove_signal_handler", self._remove)

    def _add(self, sig: int, callback: object, *args: object) -> None:
        self.handlers[sig] = callback

    def _remove(self, sig: int) -> bool:
        self.removed.append(sig)
        return sig in self.handlers

    def request_stop(self) -> None:
        assert self.handlers
        for callback in list(self.handlers.values()):
            callback()  # type: ignore[operator]


@pytest.mark.asyncio
async def test_run_until_stopped_suppresses_requested_cancel_and_ignores_repeated_signals(monkeypatch) -> None:
    loop = asyncio.get_running_loop()
    captured = _CapturedSignals(loop, monkeypatch)
    started = asyncio.Event()

    class StuckRuntime:
        cancel_count = 0
        cancelling_seen = 0

        async def run(self) -> None:
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancel_count += 1
                current = asyncio.current_task()
                self.cancelling_seen = current.cancelling() if current is not None else -1
                await asyncio.sleep(0)
                raise

    runtime = StuckRuntime()
    task = asyncio.create_task(acq_main._run_until_stopped(runtime))  # type: ignore[arg-type]
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        captured.request_stop()
        captured.request_stop()
        captured.request_stop()
        await asyncio.wait_for(task, timeout=1)
        assert task.cancelled() is False
        assert runtime.cancel_count == 1
        assert runtime.cancelling_seen == 1
        assert set(captured.removed) == set(captured.handlers)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_run_until_stopped_propagates_drain_failure_after_requested_stop(monkeypatch) -> None:
    loop = asyncio.get_running_loop()
    captured = _CapturedSignals(loop, monkeypatch)
    started = asyncio.Event()

    class DrainFailureRuntime:
        async def run(self) -> None:
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                raise AcquisitionDrainIncomplete(ram_buffered=2, inflight_flushes=0) from None

    task = asyncio.create_task(acq_main._run_until_stopped(DrainFailureRuntime()))  # type: ignore[arg-type]
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        captured.request_stop()
        with pytest.raises(AcquisitionDrainIncomplete) as caught:
            await asyncio.wait_for(task, timeout=1)
        assert caught.value.ram_buffered == 2 and caught.value.inflight_flushes == 0
        assert set(captured.removed) == set(captured.handlers)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_run_until_stopped_rethrows_unrequested_external_cancellation(monkeypatch) -> None:
    loop = asyncio.get_running_loop()
    captured = _CapturedSignals(loop, monkeypatch)
    started = asyncio.Event()

    class RunningRuntime:
        cancel_count = 0

        async def run(self) -> None:
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancel_count += 1
                raise

    runtime = RunningRuntime()
    task = asyncio.create_task(acq_main._run_until_stopped(runtime))  # type: ignore[arg-type]
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1)
        assert runtime.cancel_count == 1
        assert set(captured.removed) == set(captured.handlers)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
