"""External WebSocket protocol, in-process subscriptions and resource bounds."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import WebSocket
from pydantic import ValidationError

from factorix.application.data_api.contracts_v1 import LatestValue
from factorix.application.integration_access import Principal
from factorix.platform.errors import AppError
from factorix.transport.http.data_api_v1 import stream as live
from factorix.transport.http.integration_transport import require_protected_transport

NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)
SID = str(uuid4())
OTHER = str(uuid4())
P = Principal(uuid4(), uuid4(), uuid4(), uuid4(), 1)


def value(version=1, *, quality="GOOD", freshness="FRESH", point_id=SID):
    return LatestValue(
        point_id=point_id, origin_id=str(P.installation_id), sample_id=str(version), epoch=1,
        value=80.0, unit="C", quality=quality, freshness=freshness, source_time=None,
        acquired_at=NOW + timedelta(seconds=version), served_at=NOW + timedelta(seconds=version + 1),
        age_basis="acquired_at", age_ms=1000, usable=freshness == "FRESH", reason=None, version=version,
    )


def subscribe(request_id="c1", points=None):
    return live._Subscribe(action="subscribe", request_id=request_id, point_ids=points or [SID])


def socket(scheme="wss", host="example.test", peer="192.0.2.1", headers=(), query=b""):
    return WebSocket({
        "type": "websocket", "scheme": scheme, "path": "/stream", "query_string": query,
        "headers": [(b"host", host.encode()), *headers], "client": (peer, 1234), "server": (host, 8443),
    }, AsyncMock(), AsyncMock())


def frames(connection):
    return [json.loads(call.args[0]) for call in connection.socket.send_text.await_args_list]


@pytest.fixture
def connection(monkeypatch):
    values = {SID: value()}
    read = AsyncMock(side_effect=lambda principal, ids: {sid: values[sid] for sid in ids if sid in values})
    monkeypatch.setattr(live, "_read", read)
    result = live._Connection(SimpleNamespace(send_text=AsyncMock()), P)
    return result, values


def test_transport_and_frame_bounds(monkeypatch):
    monkeypatch.delenv("FACTORIX_INTEGRATION_LOOPBACK_RELAYS", raising=False)
    require_protected_transport(socket())
    require_protected_transport(socket("ws", "localhost", "127.0.0.1"))
    with pytest.raises(AppError):
        require_protected_transport(socket("ws", "localhost"))
    with pytest.raises(AppError):
        require_protected_transport(socket("https"))
    for message, code in (({"bytes": b"binary"}, 1003), ({"text": "A" * 8193}, 1009)):
        with pytest.raises(live._Close) as error:
            live._parse({"type": "websocket.receive", **message})
        assert error.value.code == code
    for item in ({"point_ids": [SID, SID]}, {"point_ids": [SID] * 51}, {"min_interval_ms": 0}, {"token": "hidden"}):
        with pytest.raises(ValidationError):
            live._parse({"type": "websocket.receive", "text": json.dumps({**subscribe().model_dump(), **item})})


@pytest.mark.asyncio
async def test_only_header_credentials_before_accept(monkeypatch):
    access = AsyncMock()
    monkeypatch.setattr(live, "access_for_key", access)
    for incoming in (
        socket(headers=[(b"cookie", b"fx_session=browser")]),
        socket(headers=[(b"authorization", b"Bearer invalid")], query=b"x=y"),
        socket(headers=[(b"authorization", b"Bearer one"), (b"authorization", b"Bearer two")]),
        socket(headers=[(b"authorization", b"Bearer one"), (b"origin", b"https://other.invalid")]),
    ):
        await live.integration_stream(incoming)
        await_args = incoming._send.await_args.args[0]
        assert await_args["type"] == "websocket.close" and await_args["code"] in {4401, 4403}
    access.assert_not_awaited()


@pytest.mark.asyncio
async def test_subscribe_duplicate_unsubscribe_and_isolated_errors(connection):
    stream, _ = connection
    await stream.command(subscribe())
    await stream.command(subscribe())
    await stream.command(subscribe("c2", [OTHER]))
    assert [frame["type"] for frame in frames(stream)] == ["snapshot", "subscribed", "error"]
    sid = frames(stream)[0]["subscription_id"]
    assert frames(stream)[1]["subscription_id"] == sid
    assert frames(stream)[2]["code"] == "NOT_AVAILABLE"
    assert len(stream.groups) == 1
    await stream.command(live._Unsubscribe(action="unsubscribe", request_id="c3", subscription_id=sid))
    assert not stream.groups
    assert frames(stream)[-1]["type"] == "unsubscribed"


@pytest.mark.asyncio
async def test_commit_during_snapshot_is_not_lost_and_delta_only_advances(connection, monkeypatch):
    stream, values = connection
    original = live._read

    async def read(principal, ids):
        result = await original(principal, ids)
        if ids:
            stream.wake({SID})
        return result

    monkeypatch.setattr(live, "_read", read)
    await stream.command(subscribe())
    group = next(iter(stream.groups.values()))
    assert group.dirty
    values[SID] = value(3)
    await stream.refresh([group])
    values[SID] = value(2)
    await stream.refresh([group])
    values[SID] = value(3, freshness="STALE")
    await stream.refresh([group])
    values[SID] = value(3, freshness="STALE").model_copy(update={"age_ms": 9999})
    await stream.refresh([group])
    messages = frames(stream)
    assert [frame["sequence"] for frame in messages] == [1, 2, 3]
    assert [frame["items"][0]["version"] for frame in messages] == [1, 3, 3]
    assert messages[-1]["items"][0]["freshness"] == "STALE"


@pytest.mark.asyncio
async def test_revocation_during_delivery_prevents_queued_value(connection, monkeypatch):
    stream, values = connection
    await stream.command(subscribe())
    values[SID] = value(2)
    group = next(iter(stream.groups.values()))
    monkeypatch.setattr(live, "_read", AsyncMock(side_effect=[values, AppError(401, "INVALID", "revoked")]))
    with pytest.raises(AppError):
        await stream.refresh([group])
    assert len(frames(stream)) == 1
    assert frames(stream)[0]["items"][0]["version"] == 1


@pytest.mark.asyncio
async def test_listener_scopes_tenant_and_source_and_cleans_up(connection, monkeypatch):
    stream, _ = connection
    await stream.command(subscribe())
    group = next(iter(stream.groups.values()))
    monkeypatch.setattr(live, "_active", {stream})
    await live._committed([{"kind": "latest", "tenant_id": str(uuid4()), "signal_id": SID}])
    assert not group.dirty
    await live._committed([{"kind": "latest", "tenant_id": str(P.tenant_id), "signal_id": OTHER}])
    assert not group.dirty
    await live._committed([{"kind": "latest", "tenant_id": str(P.tenant_id), "signal_id": SID}])
    assert group.dirty


@pytest.mark.asyncio
async def test_slow_writer_and_large_response_are_bounded(connection, monkeypatch):
    stream, _ = connection
    monkeypatch.setattr(live, "_SEND_TIMEOUT", 0.01)

    async def slow_send(text):
        await asyncio.sleep(10)

    stream.socket.send_text = slow_send
    with pytest.raises(live._Close) as error:
        await stream.send({"type": "snapshot"})
    assert error.value.code == 1013
    with pytest.raises(live._Close) as error:
        await stream.send({"oversize": "x" * live.STREAM_LIMITS["stream_frame_bytes"]})
    assert error.value.code == 1009


@pytest.mark.asyncio
async def test_connection_cleanup_on_malformed_frame(monkeypatch):
    incoming = SimpleNamespace(
        state=SimpleNamespace(),
        accept=AsyncMock(), close=AsyncMock(), receive=AsyncMock(return_value={"type": "websocket.receive", "text": "bad"}),
    )
    monkeypatch.setattr(live, "_authenticate", AsyncMock(return_value=P))
    await live.integration_stream(incoming)
    incoming.close.assert_awaited_once_with(code=1008)
    assert not live._active



@pytest.mark.asyncio
async def test_cross_process_notification_wakes_only_external_subscriptions(connection, monkeypatch):
    from factorix.transport.background import notify_bridge
    from factorix_core.contracts.notify import LatestIdsV2

    stream, _ = connection
    await stream.command(subscribe())
    group = next(iter(stream.groups.values()))
    monkeypatch.setattr(live, "_active", {stream})
    monkeypatch.setattr(notify_bridge, "hub", SimpleNamespace(channels=set()))
    queue = asyncio.Queue()
    notify_bridge._queue_latest(queue, LatestIdsV2(tenant_id=str(P.tenant_id), signal_ids=(SID,)), is_leader=False)
    assert group.dirty
    assert queue.empty()  # No external subscriber is added to the native hub.


def test_sender_restart_never_freezes_a_subscription_or_replays_an_older_sample():
    before = value(197)
    after = value(1).model_copy(update={"acquired_at": before.acquired_at + timedelta(seconds=1)})
    assert live._newer(before, after)
    assert not live._newer(after, before)
    assert not live._newer(before, value(1).model_copy(update={"acquired_at": before.acquired_at}))
    assert not live._newer(after, after.model_copy(update={"clock_error_ms": 110}))


@pytest.mark.asyncio
async def test_same_principal_shares_only_inflight_selects_and_keeps_late_join_dirty(monkeypatch):
    from dataclasses import replace

    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def blocked(principal, ids):
        calls.append(principal)
        started.set()
        await release.wait()
        return {SID: value()}

    monkeypatch.setattr(live, "_read", blocked)
    group = live._Group(subscribe(), dirty=False)
    first = asyncio.create_task(live._shared_read(P, [SID], []))
    await started.wait()
    late = asyncio.create_task(live._shared_read(P, [SID], [group]))
    other = replace(P, scope_revision=P.scope_revision + 1)
    separate = asyncio.create_task(live._shared_read(other, [SID], []))
    await asyncio.sleep(0)
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    release.set()
    assert (await late)[SID] == (await separate)[SID]
    assert calls == [P, other] and group.dirty
    assert not live._flights
    await live._shared_read(P, [SID], [])
    assert calls == [P, other, P]


@pytest.mark.asyncio
async def test_wake_uses_send_deadline_even_if_next_permission_poll_is_later(connection):
    stream, values = connection
    await stream.command(subscribe())
    group, = stream.groups.values()
    stream.next_check = group.due + 0.75
    stream.next_heartbeat = group.due + 2
    stream.wake({OTHER})
    assert not stream.woken.is_set()
    stream.wake({SID})
    assert stream.woken.is_set()
    assert stream.timeout(group.read_at - 0.1) == pytest.approx(0.1)
    await stream.tick()
    assert len(frames(stream)) == 1
    values[SID] = value(2)
    group.due = 0
    await stream.tick()
    assert frames(stream)[-1]["sequence"] == 2


_TIMING_PREFIX = "FACTORIX_WSS_TIMING_V1 "
_TIMING_FIELDS = {
    "groups", "points", "frames", "items", "joins", "joined", "in_flight",
    "due_late_us", "read_us", "diff_us", "auth_us", "send_us", "total_us",
}


def timing_records(capsys):
    lines = capsys.readouterr().out.splitlines()
    return [json.loads(line.removeprefix(_TIMING_PREFIX)) for line in lines if line.startswith(_TIMING_PREFIX)]


@pytest.mark.asyncio
async def test_refresh_timing_is_opt_in_and_contains_only_bounded_counts_and_durations(
    connection, monkeypatch, capsys,
):
    stream, values = connection
    monkeypatch.setattr(live.live_trace, "ENABLED", False)
    await stream.command(subscribe())
    assert timing_records(capsys) == []
    monkeypatch.setattr(live.live_trace, "ENABLED", True)
    group, = stream.groups.values()
    group.due = live.time.monotonic() - 0.05
    await stream.refresh([group])
    values[SID] = value(2)
    await stream.refresh([group])
    idle, delta = timing_records(capsys)
    for record in (idle, delta):
        assert set(record) == _TIMING_FIELDS
        assert all(type(value) is int and value >= 0 for value in record.values())
        assert (record["groups"], record["points"], record["in_flight"]) == (1, 1, 1)
        assert (record["joined"], record["joins"]) == (0, 0)
        assert record["total_us"] >= sum(record[k] for k in ("read_us", "diff_us", "auth_us", "send_us"))
    assert idle["due_late_us"] >= 49_000
    assert (idle["frames"], idle["items"], idle["auth_us"], idle["send_us"]) == (0, 0, 0, 0)
    assert (delta["frames"], delta["items"]) == (1, 1)
    assert [frame["sequence"] for frame in frames(stream)] == [1, 2]


@pytest.mark.asyncio
async def test_refresh_timing_counts_only_actual_inflight_joins(monkeypatch, capsys):
    monkeypatch.setattr(live.live_trace, "ENABLED", True)
    started, release = asyncio.Event(), asyncio.Event()

    async def blocked(principal, ids):
        if not ids:
            return {}
        started.set()
        await release.wait()
        return {SID: value()}

    monkeypatch.setattr(live, "_read", blocked)
    clients = [live._Connection(SimpleNamespace(send_text=AsyncMock()), P) for _ in range(2)]
    groups = [live._Group(subscribe()) for _ in clients]
    first = asyncio.create_task(clients[0].refresh([groups[0]]))
    await started.wait()
    late = asyncio.create_task(clients[1].refresh([groups[1]]))
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(first, late)
    records = sorted(timing_records(capsys), key=lambda row: row["joined"])
    assert [row["joined"] for row in records] == [0, 1]
    assert all(row["joins"] == 1 and row["in_flight"] == 1 for row in records)
    assert all(row["due_late_us"] == 0 for row in records)
    assert groups[1].dirty and not live._flights
    assert all(frames(client)[0]["type"] == "snapshot" for client in clients)


@pytest.mark.asyncio
async def test_refresh_timing_failure_cannot_break_delivery(connection, monkeypatch):
    stream, values = connection
    monkeypatch.setattr(live.live_trace, "ENABLED", True)

    def broken(*args):
        raise OSError("diagnostic sink unavailable")

    monkeypatch.setattr(live, "sys", SimpleNamespace(stdout=SimpleNamespace(write=broken)))
    await stream.command(subscribe())
    group, = stream.groups.values()
    values[SID] = value(2)
    await stream.refresh([group])
    assert [frame["sequence"] for frame in frames(stream)] == [1, 2]
    assert group.sequence == 2 and not live._flights


@pytest.mark.asyncio
@pytest.mark.parametrize("revoke", [False, True])
async def test_refresh_leads_with_read_but_never_advances_send_or_reuses_authorization(connection, monkeypatch, revoke):
    stream, values = connection
    clock = SimpleNamespace(now=10.0)
    monkeypatch.setattr(live, "time", SimpleNamespace(
        monotonic=lambda: clock.now, monotonic_ns=lambda: int(clock.now * 1e9),
    ))
    await stream.command(subscribe())
    group, = stream.groups.values()
    group.read_lead = live._MAX_READ_LEAD
    due = group.due
    values[SID] = value(2)
    order = []

    async def read(principal, ids):
        order.append(("project" if ids else "authorize", clock.now))
        if not ids and revoke:
            raise AppError(401, "INVALID", "revoked")
        return values if ids else {}

    async def wait(delay):
        assert 0 < delay <= live._MAX_READ_LEAD + 1e-9
        clock.now += delay

    monkeypatch.setattr(live, "_read", read)
    monkeypatch.setattr(live.asyncio, "sleep", wait)
    stream.wake({SID})
    clock.now = group.read_at
    if revoke:
        with pytest.raises(AppError):
            await stream.tick()
        assert len(frames(stream)) == 1
    else:
        await stream.tick()
        assert len(frames(stream)) == 2
        assert group.due >= due + 1
    assert order == [("project", due - live._MAX_READ_LEAD), ("authorize", due)]
