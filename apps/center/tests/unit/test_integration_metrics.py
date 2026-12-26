"""Operational metrics are bounded, scoped to external routes and never retain event values."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.integration_metrics import Metrics, _p95, percentile_upper
from factorix.transport.http import integration_metrics as transport


def test_bucket_bounds_and_histogram_percentile():
    buffer = Metrics()
    for index in range(600):
        owner = SimpleNamespace(tenant_id=uuid4(), installation_id=uuid4())
        buffer.record(owner, "api", "latest", index % 2 == 0, 12, 50)
    assert len(buffer.buckets) == 512 and buffer.missing == 88
    assert len(buffer.take()) == 64
    assert _p95([0] * 10) is None
    assert _p95([15, 0, 0, 0, 1, 0, 0, 0, 0, 0]) == 500
    assert _p95([0] * 9 + [1]) is None


@pytest.mark.asyncio
async def test_categorization_and_send_counts_never_retain_data(monkeypatch):
    buffer = Metrics()
    monkeypatch.setattr(transport, "metrics", buffer)
    owner = SimpleNamespace(tenant_id=uuid4(), installation_id=uuid4())
    token = "synthetic-private-id"

    async def app(scope, receive, send):
        scope["state"] = {"integration_principal": owner}
        await send({"type": "http.response.start", "status": 200})
        await send({"type": "http.response.body", "body": token.encode()})
        await send({"type": "http.response.body", "body": b"ok"})

    middleware = transport.IntegrationMetrics(app)
    for path in ("/api/v1/integrations/applications", "/api/integration/v1/points/" + token + "/latest"):
        await middleware({"type": "http", "path": path}, AsyncMock(), AsyncMock())
    [(key, bucket)] = buffer.take()
    assert key[:2] == (owner.tenant_id, owner.installation_id)
    assert key[-2:] == ("api", "latest") and token not in repr(key)
    assert bucket.succeeded == 1 and bucket.bytes_sent == len(token) + 2


@pytest.mark.asyncio
async def test_websocket_failed_frame_and_session_count_without_user_payload(monkeypatch):
    buffer = Metrics()
    monkeypatch.setattr(transport, "metrics", buffer)

    owner = SimpleNamespace(tenant_id=uuid4(), installation_id=uuid4())

    async def app(scope, receive, send):
        scope["state"] = {"integration_principal": owner}
        await send({"type": "websocket.accept"})
        assert buffer.active_sockets[owner.tenant_id, owner.installation_id] == 1
        await send({"type": "websocket.send", "text": "é"})
        await send({"type": "websocket.send", "text": "unsent"})

    send = AsyncMock(side_effect=[None, None, TimeoutError()])
    with pytest.raises(TimeoutError):
        await transport.IntegrationMetrics(app)({"type": "websocket", "path": "/api/integration/v1/stream"},
                                                AsyncMock(), send)
    rows = {key[-1]: value for key, value in buffer.take()}
    assert rows["frame"].succeeded == 1 and rows["frame"].failed == 1
    assert rows["frame"].bytes_sent == 2
    assert rows["session"].failed == 1
    assert not buffer.active_sockets



def test_percentile_nearest_rank_inclusive_bounds_and_overflow():
    assert percentile_upper([95, 0, 0, 0, 0, 0, 0, 0, 0, 5], 95) == 10
    assert percentile_upper([94, 0, 0, 0, 0, 0, 0, 0, 0, 6], 95) is None
    assert percentile_upper([0] * 10, 99) is None
    assert percentile_upper([1, 1, 1, 0, 0, 0, 0, 0, 0, 0], 99) == 100
    with pytest.raises(ValueError):
        percentile_upper([1], 0)



@pytest.mark.asyncio
async def test_three_websocket_sessions_and_failed_rest_count_separately(monkeypatch):
    buffer = Metrics()
    monkeypatch.setattr(transport, "metrics", buffer)
    owner = SimpleNamespace(tenant_id=uuid4(), installation_id=uuid4())

    async def app(scope, receive, send):
        scope["state"] = {"integration_principal": owner}
        if scope["type"] == "websocket":
            await send({"type": "websocket.accept"})
            await send({"type": "websocket.send", "text": "frame"})
            await send({"type": "websocket.close", "code": 1000})
        else:
            await send({"type": "http.response.start", "status": 503})
            await send({"type": "http.response.body", "body": b"error"})

    middleware = transport.IntegrationMetrics(app)
    for _ in range(3):
        await middleware({"type": "websocket", "path": "/api/integration/v1/stream"}, AsyncMock(), AsyncMock())
    await middleware({"type": "http", "path": "/api/integration/v1/points"}, AsyncMock(), AsyncMock())
    buckets = {key[-2:]: value for key, value in buffer.take()}
    assert buckets["wss", "frame"].succeeded == 3
    assert buckets["wss", "session"].succeeded == 3
    assert buckets["api", "catalog"].failed == 1
    assert not buffer.active_sockets
