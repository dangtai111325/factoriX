from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.replication import live_fence
from factorix.platform.errors import AppError


@pytest.mark.asyncio
@pytest.mark.parametrize("granted", [True, False])
async def test_live_fence_uses_one_connection_and_closes_it(monkeypatch, granted):
    conn = SimpleNamespace(scalar=AsyncMock(return_value=granted), commit=AsyncMock())
    closed = []

    @asynccontextmanager
    async def connect():
        try:
            yield conn
        finally:
            closed.append(True)

    monkeypatch.setattr(live_fence, "_engine", lambda: SimpleNamespace(connect=connect))
    tenant, origin = uuid4(), uuid4()
    key = live_fence._lock_key(tenant, origin)
    assert key != live_fence._lock_key(tenant, uuid4())
    if granted:
        async with live_fence.live_peer_fence(tenant, origin) as active:
            assert active is conn
            conn.commit.assert_awaited_once()  # No transaction held across the socket wait.
            assert closed == []
    else:
        with pytest.raises(AppError) as exc:
            async with live_fence.live_peer_fence(tenant, origin):
                pytest.fail("A second writer must not enter")
        assert exc.value.code == "LIVE_PEER_BUSY"
    assert conn.scalar.await_args.args[1] == {"key": key}
    assert closed == [True]


@pytest.mark.parametrize("closed, invalidated", [(True, False), (False, True)])
def test_lost_live_session_cannot_reconnect_implicitly(closed, invalidated):
    with pytest.raises(AppError) as exc:
        live_fence.require_live_fence(SimpleNamespace(closed=closed, invalidated=invalidated))
    assert exc.value.code == "LIVE_FENCE_LOST"
