"""Bound REST load per appliance process, including unauthenticated requests.

History and catalog reads have independent budgets from Latest. Quotas follow
the application, so issuing a second key cannot expand its budget.
"""

from __future__ import annotations

import asyncio
import math
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Lock
from time import monotonic

from starlette.requests import ClientDisconnect, Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from factorix.platform.errors import AppError

MAX_BYTES = 64 * 1024
BODY_SECONDS = 5
MAX_CLIENTS = 4096


@dataclass(frozen=True)
class Budget:
    rate: int
    burst: int
    concurrent: int
    total: int
    seconds: int


BUDGETS = {
    "latest": Budget(20, 40, 4, 8, 5),
    "catalog": Budget(10, 20, 3, 5, 8),
    "history": Budget(2, 4, 1, 2, 15),
}


def limits() -> dict[str, int]:
    result = {"body_bytes_max": MAX_BYTES}
    for lane, budget in BUDGETS.items():
        for key, value in vars(budget).items():
            result[f"{lane}_{key}"] = value
    return result


def lane_for(path: str) -> str:
    if "history" in path.split("/"):
        return "history"
    return "latest" if path.endswith("/latest") else "catalog"


def busy() -> AppError:
    return AppError(503, "SERVER_BUSY", "Retry after a short delay.", retryable=True, extra={"retry_after_seconds": 1})


@dataclass
class Bucket:
    updated: float
    tokens: float
    active: int = 0


class Admission:
    def __init__(self, clock=monotonic):
        self.clock = clock
        self.lock = Lock()
        self.clients = OrderedDict()
        self.active = dict.fromkeys(BUDGETS, 0)

    @contextmanager
    def server(self, lane):
        with self.lock:
            if self.active[lane] >= BUDGETS[lane].total:
                raise busy()
            self.active[lane] += 1
        try:
            yield
        finally:
            with self.lock:
                self.active[lane] -= 1

    @contextmanager
    def client(self, principal, lane):
        key = (principal.tenant_id, principal.application_id, lane)
        budget = BUDGETS[lane]
        with self.lock:
            now = self.clock()
            if key not in self.clients and len(self.clients) >= MAX_CLIENTS:
                # Never evict an active bucket or reset the quota of a recent caller.
                for old, entry in self.clients.items():
                    if now - entry.updated < 60:
                        raise busy()
                    if not entry.active:
                        del self.clients[old]
                        break
                else:
                    raise busy()
            bucket = self.clients.setdefault(key, Bucket(now, budget.burst))
            self.clients.move_to_end(key)
            bucket.tokens = min(budget.burst, bucket.tokens + (now - bucket.updated) * budget.rate)
            bucket.updated = now
            if bucket.tokens < 1 or bucket.active >= budget.concurrent:
                delay = max(1, math.ceil((1 - bucket.tokens) / budget.rate))
                raise AppError(
                    429,
                    "RATE_LIMITED",
                    "Application read limit reached.",
                    retryable=True,
                    extra={"retry_after_seconds": delay},
                )
            bucket.tokens -= 1
            bucket.active += 1
        try:
            yield
        finally:
            with self.lock:
                bucket.active -= 1


admission = Admission()


async def bounded_body(request: Request) -> bytes:
    too_large = AppError(413, "REQUEST_TOO_LARGE", "Request exceeds the advertised byte limit.")
    length = request.headers.get("content-length")
    if length is not None and (not length.isdecimal() or len(length) > 10 or int(length) > MAX_BYTES):
        raise too_large
    data = bytearray()
    async with asyncio.timeout(BODY_SECONDS):
        async for chunk in request.stream():
            if len(chunk) + len(data) > MAX_BYTES:
                raise too_large
            data.extend(chunk)
    return bytes(data)


class ReadGuard:
    """Read at most one bounded body before parsing. Cancel work on client disconnect."""

    def __init__(self, app: ASGIApp, error_response):
        self.app = app
        self.error_response = error_response

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope, receive)
        path = scope["path"].removeprefix(scope.get("root_path", ""))
        lane = lane_for(path)
        started = False

        async def guarded_send(message: Message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            body = await bounded_body(request)
            if body and request.method != "POST":
                raise AppError(422, "INVALID_REQUEST", "A request body is not permitted here.")
            with admission.server(lane):
                async with asyncio.timeout(BUDGETS[lane].seconds):
                    return await self.dispatch(scope, receive, guarded_send, body)
        except ClientDisconnect:
            return
        except TimeoutError:
            if started:
                raise
            error = AppError(
                503, "READ_TIMEOUT", "The request timed out.", retryable=True, extra={"retry_after_seconds": 1}
            )
        except AppError as exc:
            if started:
                raise
            error = exc
        await self.error_response(request, error)(scope, receive, send)

    async def dispatch(self, scope, receive, send, body):
        delivered = False
        disconnected = asyncio.Event()

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def watch():
            while (await receive())["type"] != "http.disconnect":
                pass
            disconnected.set()

        handler = asyncio.create_task(self.app(scope, replay, send))
        monitor = asyncio.create_task(watch())
        try:
            done, _ = await asyncio.wait((handler, monitor), return_when=asyncio.FIRST_COMPLETED)
            if handler in done:
                await handler
            else:
                await monitor
        finally:
            for task in (handler, monitor):
                task.cancel()
            await asyncio.gather(handler, monitor, return_exceptions=True)
