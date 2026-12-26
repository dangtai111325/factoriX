"""External stream contract at acquisition and independent-client boundaries."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from factorix.application.data_api.contracts_v1 import LatestValue
from factorix.application.integration_access import Principal
from factorix.domain.signal_state import canonical_stale_after_ms, evaluate_signal_state
from factorix.transport.http.data_api_v1 import stream

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


class Reading:
    def __init__(self):
        self.origin = str(uuid4())
        self.point = str(uuid4())
        self.acquired = self.now = START

    async def read(self, principal, ids):
        assert principal.installation_id == UUID(self.origin)
        if not ids:
            return {}
        assert ids == [self.point]
        state = evaluate_signal_state(has_observation=True, raw_quality="GOOD", raw_value=80,
                                      event_time=self.acquired, last_acquired_at=self.acquired,
                                      expected_interval_ms=1000, now=self.now)
        item = LatestValue.from_observation(point_id=self.point,origin_id=self.origin,value=80,unit="°C",
                                             state=state,acquired_at=self.acquired,served_at=self.now,
                                             last_change_at=START,clock_comparable=True,epoch=1)
        return {self.point:item}

    def subscribe(self):
        return stream._Subscribe(action="subscribe",request_id="reading",point_ids=[self.point])


def fixture(monkeypatch):
    source = Reading()
    principal = Principal(application_id=uuid4(), key_id=uuid4(), tenant_id=uuid4(),
                          installation_id=UUID(source.origin), scope_revision=1)
    monkeypatch.setattr(stream, "_read", source.read)
    return source, principal


def frames(socket):
    return [json.loads(call.args[0]) for call in socket.send_text.await_args_list]


@pytest.mark.asyncio
async def test_constant_value_ten_minutes_then_acquisition_stops_while_socket_replies(monkeypatch):
    source, principal = fixture(monkeypatch)
    socket = SimpleNamespace(send_text=AsyncMock())
    conn = stream._Connection(socket,principal)
    await conn.command(source.subscribe())
    group = next(iter(conn.groups.values()))
    for seconds in range(10,601,10):
        source.acquired = source.now = START + timedelta(seconds=seconds)
        await conn.refresh([group])
    observations = frames(socket)
    assert [f["sequence"] for f in observations] == list(range(1,62))
    assert all(f["items"][0]["freshness"] == "FRESH" and f["items"][0]["usable"] for f in observations)
    assert {f["items"][0]["value"] for f in observations} == {80}
    source.now = source.acquired + timedelta(milliseconds=canonical_stale_after_ms(1000)+1)
    await conn.command(stream._Ping(action="ping"))
    await conn.refresh([group])
    pong, stale = frames(socket)[-2:]
    assert pong["type"] == "pong" and stale["type"] == "delta"
    item = stale["items"][0]
    assert item["freshness"] == "STALE" and not item["usable"] and item["value"] == 80
    assert item["acquired_at"] == observations[-1]["items"][0]["acquired_at"]


@pytest.mark.asyncio
async def test_slow_snapshot_cannot_delay_other_client_or_remove_its_subscription(monkeypatch):
    source, principal = fixture(monkeypatch)
    blocked, release = asyncio.Event(), asyncio.Event()

    async def slow_send(_):
        blocked.set()
        await release.wait()

    slow = stream._Connection(SimpleNamespace(send_text=slow_send),principal)
    socket = SimpleNamespace(send_text=AsyncMock())
    normal = stream._Connection(socket,principal)
    first = asyncio.create_task(slow.command(source.subscribe()))
    try:
        await asyncio.wait_for(blocked.wait(),1)
        await asyncio.wait_for(normal.command(source.subscribe()),1)
        assert not first.done()
        source.acquired = source.now = START + timedelta(seconds=1)
        await normal.refresh(list(normal.groups.values()))
        assert [f["type"] for f in frames(socket)] == ["snapshot","delta"]
        slow_group = next(iter(slow.groups))
        release.set()
        await first
        await slow.command(stream._Unsubscribe(action="unsubscribe",request_id="stop",subscription_id=slow_group))
        assert not slow.groups and len(normal.groups) == 1
        source.acquired = source.now = START + timedelta(seconds=2)
        await normal.refresh(list(normal.groups.values()))
        assert frames(socket)[-1]["sequence"] == 3
    finally:
        release.set()
        await asyncio.gather(first,return_exceptions=True)
