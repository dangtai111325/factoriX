"""Asyncio helpers."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Awaitable, TypeVar

T = TypeVar("T")


async def bounded(awaitable: Awaitable[T], timeout: float | None) -> T:
    """Await with a deadline; raises ``TimeoutError`` (= ``asyncio.TimeoutError``).

    Uses ``asyncio.timeout`` rather than ``asyncio.wait_for``: ``wait_for`` can
    swallow a cancellation that arrives as the inner await completes, leaving a
    stopped acquisition task running.
    """
    async with asyncio.timeout(timeout):
        return await awaitable


@asynccontextmanager
async def locked_transport(lock: asyncio.Lock, discard: Callable[[], None]) -> AsyncIterator[None]:
    """Invalidate interrupted I/O before releasing ownership, never while waiting.

    The caller wraps this context in the overall deadline so queueing for a
    busy transport still counts against the operation budget.
    """
    async with lock:
        try:
            yield
        except (asyncio.CancelledError, TimeoutError):
            discard()
            raise
