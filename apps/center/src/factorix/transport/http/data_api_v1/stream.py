"""External Latest stream. Never forward internal hub frames or hold a DB session across sends."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import WebSocket, WebSocketDisconnect
from pydantic import Field, TypeAdapter, ValidationError, model_validator
from sqlalchemy.exc import SQLAlchemyError

from factorix.application import live_trace
from factorix.application.data_api.contracts_v1 import Contract, LatestBatchRequest, LatestValue
from factorix.application.integration_access import Principal
from factorix.application.integration_access.postgres import access_for_key, revalidate_stream
from factorix.application.integration_access.service import token_key_id
from factorix.platform.after_commit import listen, unlisten
from factorix.platform.db import session_factory
from factorix.platform.errors import AppError
from factorix.platform.settings import get_settings
from factorix.transport.http.integration_transport import require_protected_transport
from factorix.transport.hub import origin_allowed

STREAM_LIMITS = {
    "stream_groups": 4, "stream_points_per_group": 50, "stream_points": 100,
    "stream_frame_bytes": 262144, "stream_request_bytes": 8192,
    "stream_min_interval_ms": 1000, "stream_max_interval_ms": 60000,
    "stream_connections_per_app": 2, "stream_connections_per_process": 12,
}
_HEARTBEAT = 5.0
_SEND_TIMEOUT = 3.0
_POLL_INTERVAL = 1.0
# Only overlap work already needed for a dirty group. Never advance a send.
_MAX_READ_LEAD = 0.05
_MAX_COMMANDS = 8
_ID = Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")]


class _Subscribe(Contract):
    action: Literal["subscribe"]
    request_id: _ID
    point_ids: list[str] = Field(min_length=1, max_length=STREAM_LIMITS["stream_points_per_group"])
    min_interval_ms: int = Field(
        default=1000, strict=True, ge=STREAM_LIMITS["stream_min_interval_ms"],
        le=STREAM_LIMITS["stream_max_interval_ms"],
    )

    @model_validator(mode="after")
    def validate_ids(self):
        if self.request_id.startswith("fx_app_") or len(set(self.point_ids)) != len(self.point_ids):
            raise ValueError("Invalid subscription identifier.")
        if any(len(item) != 36 or str(UUID(item)) != item for item in self.point_ids):
            raise ValueError("Expected canonical point IDs.")
        return self


class _Unsubscribe(Contract):
    action: Literal["unsubscribe"]
    request_id: _ID
    subscription_id: UUID


class _Ping(Contract):
    action: Literal["ping"]


_COMMAND = TypeAdapter(Annotated[_Subscribe | _Unsubscribe | _Ping, Field(discriminator="action")])


class _Close(Exception):
    def __init__(self, code: int):
        self.code = code


def _parse(message: dict) -> _Subscribe | _Unsubscribe | _Ping:
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message.get("code", 1000))
    raw = message.get("text")
    if not isinstance(raw, str):
        raise _Close(1003)
    if len(raw.encode("utf-8")) > STREAM_LIMITS["stream_request_bytes"]:
        raise _Close(1009)
    command = _COMMAND.validate_json(raw)
    if not isinstance(command, _Ping) and command.request_id.startswith("fx_app_"):
        raise _Close(1008)
    return command


async def _authenticate(socket: WebSocket) -> Principal:
    require_protected_transport(socket)
    if socket.query_params or len(socket.headers.getlist("authorization")) != 1:
        raise _Close(4401)
    if len(socket.headers.getlist("origin")) > 1 or not origin_allowed(
        socket.headers.get("origin"), socket.headers.get("host"), [get_settings().web_origin],
    ):
        raise _Close(4403)
    header = socket.headers["authorization"]
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise _Close(4401)
    async with session_factory()() as session:
        access = await access_for_key(session, token_key_id(token))
        principal = await access.authenticate(token)
        app = await access.revalidate(principal)
        if "values.read" not in app.scope.permissions:
            raise _Close(4403)
        await session.commit()
        return principal


async def _read(principal: Principal, ids: list[str]) -> dict[str, LatestValue]:
    """The public HTTP and WSS paths use the same visibility, sample and freshness decisions."""
    from factorix.application.data_api.points import PointReader

    async with session_factory()() as session:
        if not ids:
            await revalidate_stream(session, principal)
            return {}
        access = await access_for_key(session, principal.key_id)
        # PointReader revalidates on both sides of its authorized projection.
        result = await PointReader(session, access).latest(principal, LatestBatchRequest(point_ids=ids))
        return {item.point_id: item for item in result.items if item.status == "OK"}


def _newer(previous: LatestValue, current: LatestValue) -> bool:
    if previous.origin_id != current.origin_id or previous.epoch != current.epoch:
        raise _Close(4403)
    if previous.acquired_at and (not current.acquired_at or current.acquired_at < previous.acquired_at):
        return False
    # The sender sequence restarts when an Edge process restarts. Use it as
    # a tie-breaker only, never to veto a newer committed acquisition.
    if (current.acquired_at == previous.acquired_at and previous.version is not None
            and current.version is not None and current.version < previous.version):
        return False
    # Calibration alone is not a reading. A resulting freshness change still emits a delta.
    volatile = {"served_at", "age_ms", "clock_error_ms"}
    return previous.model_dump(exclude=volatile) != current.model_dump(exclude=volatile)


@dataclass
class _Group:
    command: _Subscribe
    id: UUID = field(default_factory=uuid4)
    sequence: int = 0
    due: float = 0.0
    samples: dict[str, LatestValue] = field(default_factory=dict)
    dirty: bool = True
    read_lead: float = 0.0

    @property
    def read_at(self) -> float:
        return self.due - self.read_lead


@dataclass
class _RefreshTiming:
    """Per-refresh durations and counts only. Never include client data or a clock timestamp."""

    groups: int
    points: int
    due_late_us: int
    frames: int = 0
    items: int = 0
    joins: int = 0
    joined: int = 0
    in_flight: int = 0
    read_us: int = 0
    diff_us: int = 0
    auth_us: int = 0
    send_us: int = 0
    total_us: int = 0

    def emit(self) -> None:
        try:
            line = json.dumps(vars(self), separators=(",", ":"))
            sys.stdout.write("FACTORIX_WSS_TIMING_V1 " + line + "\n")
            sys.stdout.flush()
        except Exception:
            # An unavailable diagnostic sink must never interrupt delivery or close a socket.
            pass


@dataclass
class _ReadFlight:
    task: asyncio.Task[dict[str, LatestValue]]
    waiting: int = 0
    joins: int = 0


# Only overlap identical reads on one event loop. No completed result is cached.
_flights: dict[tuple[asyncio.AbstractEventLoop, Principal, tuple[str, ...]], _ReadFlight] = {}


async def _shared_read(
    principal: Principal, ids: list[str], groups: list[_Group], timing: _RefreshTiming | None = None,
) -> dict[str, LatestValue]:
    key = (asyncio.get_running_loop(), principal, tuple(sorted(ids)))
    flight = _flights.get(key)
    if flight is None or flight.task.done():
        flight = _ReadFlight(asyncio.create_task(_read(principal, ids)))
        _flights[key] = flight
    else:
        # A commit could precede registration of a late joiner but follow the
        # original query. Keep one trailing refresh even without another wake.
        for group in groups:
            group.dirty = True
        if timing is not None:
            flight.joins += 1
            timing.joined = 1
    if timing is not None:
        timing.in_flight = sum(loop is key[0] and not active.task.done()
                               for (loop, _, _), active in _flights.items())
    flight.waiting += 1
    try:
        result = await asyncio.shield(flight.task)
        if timing is not None:
            timing.joins = flight.joins
        return result
    finally:
        flight.waiting -= 1
        if not flight.waiting:
            if _flights.get(key) is flight:
                del _flights[key]
            if not flight.task.done():
                flight.task.cancel()
                await asyncio.gather(flight.task, return_exceptions=True)


class _Connection:
    def __init__(self, socket: WebSocket, principal: Principal):
        self.socket = socket
        self.principal = principal
        self.groups: dict[UUID, _Group] = {}
        self.next_heartbeat = time.monotonic() + _HEARTBEAT
        self.next_check = time.monotonic()
        self.woken = asyncio.Event()
        self.last_command = 0.0
        self.command_count = 0

    def wake(self, changed: set[str] | None) -> None:
        for group in self.groups.values():
            if changed is None or changed.intersection(group.command.point_ids):
                if not group.dirty:
                    group.dirty = True
                    self.woken.set()

    async def send(self, frame: dict) -> None:
        text = json.dumps(frame, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(text.encode()) > STREAM_LIMITS["stream_frame_bytes"]:
            raise _Close(1009)
        try:
            await asyncio.wait_for(self.socket.send_text(text), timeout=_SEND_TIMEOUT)
        except TimeoutError:
            raise _Close(1013) from None

    async def error(self, request_id: str, code: str) -> None:
        await self.send({"type": "error", "request_id": request_id, "code": code})

    async def _subscribe(self, command: _Subscribe) -> None:
        points = set(command.point_ids)
        for group in self.groups.values():
            if group.command.request_id == command.request_id and group.command != command:
                await self.error(command.request_id, "REQUEST_CONFLICT")
                return
            if set(command.point_ids) == set(group.command.point_ids) and command.min_interval_ms == group.command.min_interval_ms:
                await self.send({"type": "subscribed", "request_id": command.request_id, "subscription_id": str(group.id),
                                 "sequence": group.sequence})
                return
            points.update(group.command.point_ids)
        if len(self.groups) >= STREAM_LIMITS["stream_groups"] or len(points) > STREAM_LIMITS["stream_points"]:
            await self.error(command.request_id, "SUBSCRIPTION_LIMIT")
            return

        # Register before the first read. Commit events arriving during it keep the group dirty.
        group = _Group(command)
        self.groups[group.id] = group
        await self.refresh([group])

    async def command(self, command: _Subscribe | _Unsubscribe | _Ping) -> None:
        now = time.monotonic()
        if now - self.last_command >= 1.0:
            self.last_command = now
            self.command_count = 0
        self.command_count += 1
        if self.command_count > _MAX_COMMANDS:
            raise _Close(1008)
        await _read(self.principal, [])
        if isinstance(command, _Ping):
            await self.send({"type": "pong", "server_time": datetime.now(timezone.utc).isoformat()})
        elif isinstance(command, _Unsubscribe):
            self.groups.pop(command.subscription_id, None)
            await self.send({"type": "unsubscribed", "request_id": command.request_id,
                             "subscription_id": str(command.subscription_id)})
        else:
            await self._subscribe(command)

    async def refresh(self, groups: list[_Group]) -> None:
        trace = live_trace.ENABLED
        started = time.monotonic_ns() if trace else 0
        ids = list(dict.fromkeys(sid for group in groups for sid in group.command.point_ids))
        timing = None
        if trace:
            late = max((started / 1e9 - group.due for group in groups if group.due), default=0.0)
            timing = _RefreshTiming(len(groups), len(ids), int(max(0.0, late) * 1e6))
        for group in groups:
            group.dirty = False
        read_start = time.monotonic()
        samples = await _shared_read(self.principal, ids, groups, timing)
        read_duration = time.monotonic() - read_start
        if timing is not None:
            timing.read_us = int(read_duration * 1e6)
        for group in groups:
            # Only read time contributes to the estimate. Socket backpressure
            # and the time spent waiting for a grant check cannot inflate it.
            group.read_lead = min(_MAX_READ_LEAD, read_duration * 0.8)
            command = group.command
            if any(sid not in samples for sid in command.point_ids):
                self.groups.pop(group.id, None)
                await self.error(command.request_id, "NOT_AVAILABLE")
                continue
            if timing is not None:
                phase = time.monotonic_ns()
            pending = {
                sid: samples[sid] for sid in command.point_ids
                if sid not in group.samples or _newer(group.samples[sid], samples[sid])
            }
            if timing is not None:
                timing.diff_us += (time.monotonic_ns() - phase) // 1000
            if not pending:
                # A late join or a health-only wake must not start a busy loop.
                group.due = time.monotonic() + min(_POLL_INTERVAL, command.min_interval_ms / 1000)
                continue
            # A faster read must not reduce the advertised interval. Recheck
            # credentials *after* the wait, including revocations during the read.
            remaining = group.due - time.monotonic()
            if remaining > 0:
                await asyncio.sleep(remaining)
            if timing is not None:
                phase = time.monotonic_ns()
            await _read(self.principal, [])
            group.due = time.monotonic() + command.min_interval_ms / 1000
            if timing is not None:
                now = time.monotonic_ns()
                timing.auth_us += (now - phase) // 1000
                phase = now
            await self.send({
                "type": "snapshot" if not group.sequence else "delta", "request_id": command.request_id,
                "subscription_id": str(group.id), "sequence": group.sequence + 1,
                "items": [item.model_dump(mode="json", exclude={"status"}) for item in pending.values()],
            })
            if timing is not None:
                timing.send_us += (time.monotonic_ns() - phase) // 1000
                timing.frames += 1
                timing.items += len(pending)
            group.samples.update(pending)
            group.sequence += 1
        if timing is not None:
            timing.total_us = (time.monotonic_ns() - started) // 1000
            timing.emit()

    def timeout(self, now: float) -> float:
        deadlines = [self.next_check, self.next_heartbeat]
        deadlines.extend(g.read_at for g in self.groups.values() if g.dirty)
        return max(0.0, min(deadlines) - now)

    async def tick(self) -> None:
        now = time.monotonic()
        heartbeat = now >= self.next_heartbeat
        if heartbeat:
            self.wake(None)
        due = [group for group in self.groups.values() if now >= group.read_at and group.dirty]
        if due:
            await self.refresh(due)
        elif now >= self.next_check or heartbeat:
            await _read(self.principal, [])
        else:
            return
        self.next_check = now + _POLL_INTERVAL
        if heartbeat:
            self.next_heartbeat = now + _HEARTBEAT
            await self.send({"type": "heartbeat", "server_time": datetime.now(timezone.utc).isoformat()})

    async def run(self) -> None:
        incoming = asyncio.create_task(self.socket.receive())
        notification = asyncio.create_task(self.woken.wait())
        try:
            while True:
                ready, _ = await asyncio.wait(
                    {incoming, notification}, timeout=self.timeout(time.monotonic()),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if notification in ready:
                    self.woken.clear()
                    notification = asyncio.create_task(self.woken.wait())
                if incoming in ready:
                    try:
                        command = _parse(incoming.result())
                    except ValidationError:
                        raise _Close(1008) from None
                    await self.command(command)
                    incoming = asyncio.create_task(self.socket.receive())
                await self.tick()
        finally:
            incoming.cancel()
            notification.cancel()
            await asyncio.gather(incoming, notification, return_exceptions=True)
            self.groups.clear()


_active: set[_Connection] = set()


def wake_points(tenant: str, points: set[str] | None = None) -> None:
    """Wake subscriptions from the local commit hook or the cross-process PG bridge."""
    for connection in tuple(_active):
        if str(connection.principal.tenant_id) == str(tenant):
            connection.wake(points)


def wake_events(events: list[dict]) -> None:
    """Bounded wake flags only. No samples, socket writes or DB queries in the commit path."""
    for connection in tuple(_active):
        tenant = str(connection.principal.tenant_id)
        ids = set()
        for event in events:
            if str(event.get("tenant_id")) != tenant:
                continue
            if event.get("kind") in {"catalog_changed", "model_body", "resync"}:
                connection.wake(None)
                break
            if event.get("kind") == "latest":
                payload = event.get("payload")
                sid = event.get("signal_id") or (payload.get("signal_id") if isinstance(payload, dict) else None)
                if sid:
                    ids.add(str(sid))
        if ids:
            connection.wake(ids)


async def _committed(events: list[dict]) -> None:
    wake_events(events)


async def integration_stream(socket: WebSocket) -> None:
    connection = None
    try:
        principal = await _authenticate(socket)
        socket.state.integration_principal = principal
        if len(_active) >= STREAM_LIMITS["stream_connections_per_process"] or sum(
            item.principal.application_id == principal.application_id for item in _active
        ) >= STREAM_LIMITS["stream_connections_per_app"]:
            raise _Close(1013)
        connection = _Connection(socket, principal)
        _active.add(connection)
        listen(_committed)
        await socket.accept()
        await connection.run()
    except WebSocketDisconnect:
        return
    except _Close as exc:
        await socket.close(code=exc.code)
    except AppError as exc:
        await socket.close(code={401: 4401, 403: 4403}.get(exc.status, 1011))
    except (OSError, RuntimeError, ValueError, SQLAlchemyError):
        await socket.close(code=1011)
    finally:
        if connection:
            _active.discard(connection)
            if not _active:
                unlisten(_committed)
