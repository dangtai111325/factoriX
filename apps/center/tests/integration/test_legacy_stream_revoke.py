"""S03: a previously opened native stream must revalidate at outbound delivery.

Uses the same opt-in disposable managed PostgreSQL guard as the managed
integration suite. The socket and session lookup are real. Only synthetic
identities and messages are used.
"""
from __future__ import annotations

import asyncio
import os
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.websockets import WebSocketDisconnect

from factorix.modules.identity import execute_logout
from factorix.platform.security import hash_token
from factorix.transport.ws import stream as stream_mod
from test_managed_postgres_grants import _assert_disposable_targets

pytestmark = pytest.mark.skipif(
    os.environ.get("FACTORIX_MANAGED_TEST_DB") != "1",
    reason="requires the guarded disposable managed PostgreSQL database",
)


def test_open_stream_revalidates_revoked_session_before_outbound_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    _assert_disposable_targets()
    from factorix.platform.settings import get_settings
    import factorix.platform.db as db_module

    tenant_id, admin_id, session_id = uuid4(), uuid4(), uuid4()
    suffix = uuid4().hex[:12]
    token = f"synthetic-stream-{suffix}"
    csrf = f"synthetic-csrf-{suffix}"
    dsn = os.environ["FACTORIX_DATABASE_URL"]

    async def prepare() -> None:
        engine = create_async_engine(dsn)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                await session.execute(text(
                    "INSERT INTO tenants (id, code, display_name, status, created_at) "
                    "VALUES (:id, :code, 'Synthetic stream', 'ACTIVE', now())"
                ), {"id": tenant_id, "code": f"stream-{suffix}"})
                await session.execute(text(
                    "INSERT INTO admin_accounts "
                    "(id, tenant_id, login, email, password_hash, locale, timezone, full_name, role, created_at) "
                    "VALUES (:id, :tenant, :login, :email, 'synthetic-unused-hash', "
                    "'en', 'UTC', 'Synthetic stream', 'ADMINISTRATOR', now())"
                ), {"id": admin_id, "tenant": tenant_id, "login": f"stream{suffix}",
                    "email": f"stream{suffix}@example.com"})
                await session.execute(text(
                    "INSERT INTO sessions (id, admin_id, token_hash, csrf_hash, expires_at, created_at) "
                    "VALUES (:id, :admin, :token, :csrf, now() + interval '1 hour', now())"
                ), {"id": session_id, "admin": admin_id, "token": hash_token(token), "csrf": hash_token(csrf)})
                await session.commit()
        finally:
            await engine.dispose()

    async def revoke() -> None:
        engine = create_async_engine(dsn)
        try:
            async with async_sessionmaker(engine)() as session:
                await execute_logout(session, session_id)
                await session.commit()
        finally:
            await engine.dispose()

    async def offer(sequence: int) -> None:
        channels = [channel for channel in stream_mod.hub.channels
                    if channel.principal and str(channel.principal.get("admin_id")) == str(admin_id)]
        assert len(channels) == 1
        channels[0].offer({"type": "latest", "signal_id": str(uuid4()), "value": sequence})

    async def close_stream_engine() -> None:
        if db_module._engine is not None:
            await db_module._engine.dispose()

    monkeypatch.setenv("FACTORIX_WEB_ORIGIN", "http://localhost:8080")
    monkeypatch.setattr(db_module, "_engine", None)
    monkeypatch.setattr(db_module, "_session_factory", None)
    get_settings.cache_clear()
    asyncio.run(prepare())
    app = FastAPI()
    stream_mod.router.register(app)
    try:
        with TestClient(app, base_url="http://localhost:8080") as client:
            headers = {"cookie": f"{stream_mod.SESSION_COOKIE}={token}", "origin": "http://localhost:8080"}
            with client.websocket_connect("/stream", headers=headers) as socket:
                assert client.portal is not None
                # The handshake precedes session lookup. Wait for an authenticated response.
                socket.send_json({"op": "ping"})
                assert socket.receive_json()["type"] == "pong"
                client.portal.call(offer, 1)
                assert socket.receive_json()["value"] == 1

                # Commit revocation on a separate connection while the socket stays open.
                asyncio.run(revoke())
                client.portal.call(offer, 2)
                with pytest.raises(WebSocketDisconnect) as closed:
                    socket.receive_json()
                assert closed.value.code == 4401
            assert client.portal is not None
            client.portal.call(close_stream_engine)
    finally:
        get_settings.cache_clear()
