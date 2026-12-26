"""REST load shedding should preserve the live lane and release every lease."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest
from starlette.requests import Request

from factorix.application.integration_access.contracts import Principal
from factorix.platform.errors import AppError
from factorix.transport.http.data_api_v1 import admission as module


def test_reissued_key_cannot_bypass_active_history_limit():
    principal = Principal(uuid4(), uuid4(), uuid4(), uuid4(), 1)
    gate = module.Admission()
    with gate.client(principal, "history"):
        with pytest.raises(AppError) as blocked:
            with gate.client(replace(principal, key_id=uuid4()), "history"):
                pytest.fail("second history read admitted")
        assert blocked.value.status == 429
        with gate.client(principal, "latest"), gate.client(replace(principal, application_id=uuid4()), "history"):
            pass
    with gate.client(principal, "history"):
        pass


def test_bounded_buckets_expire_without_resetting_recent_budgets(monkeypatch):
    monkeypatch.setattr(module, "MAX_CLIENTS", 1)
    principal = Principal(uuid4(), uuid4(), uuid4(), uuid4(), 1)
    clock = [0]
    gate = module.Admission(lambda: clock[0])
    with gate.client(principal, "latest"):
        clock[0] += 61
        with pytest.raises(AppError) as err, gate.client(principal, "history"):
            pytest.fail("active bucket evicted")
        assert err.value.status == 503
    with gate.client(principal, "history"):
        assert len(gate.clients) == 1


@pytest.mark.asyncio
async def test_chunked_reader_stops_at_byte_boundary():
    chunks = iter([b"a" * module.MAX_BYTES, b"x"])

    async def receive():
        return {"type": "http.request", "body": next(chunks), "more_body": True}

    with pytest.raises(AppError) as err:
        await module.bounded_body(Request({"type": "http", "headers": []}, receive))
    assert err.value.status == 413


@pytest.mark.asyncio
async def test_disconnect_cancels_provider_and_releases_admission(monkeypatch):
    gate = module.Admission()
    monkeypatch.setattr(module, "admission", gate)
    provider_started = asyncio.Event()
    released = asyncio.Event()
    first = True

    async def receive():
        nonlocal first
        if first:
            first = False
            return {"type": "http.request", "body": b"", "more_body": False}
        await provider_started.wait()
        return {"type": "http.disconnect"}

    async def provider(scope, replay, send):
        assert (await replay())["body"] == b""
        try:
            provider_started.set()
            await asyncio.Event().wait()
        finally:
            released.set()

    guard = module.ReadGuard(provider, None)
    scope = {"type": "http", "method": "GET", "path": "/points/a/history", "headers": []}
    await asyncio.wait_for(guard(scope, receive, None), 2)
    assert released.is_set() and gate.active["history"] == 0
