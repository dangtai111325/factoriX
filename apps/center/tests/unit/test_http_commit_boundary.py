"""A committed transaction must be visible before an HTTP success can be observed."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from factorix.transport.http import deps
from factorix.transport.http.routers import auth


@pytest.mark.asyncio
@pytest.mark.parametrize("commit_fails", [False, True])
async def test_login_commits_before_sending_a_session(monkeypatch: pytest.MonkeyPatch, commit_fails: bool) -> None:
    events = []

    async def commit():
        events.append("commit")
        if commit_fails:
            raise RuntimeError("Database refused commit")

    @asynccontextmanager
    async def session():
        rollback = AsyncMock(side_effect=lambda: events.append("rollback"))
        yield SimpleNamespace(commit=commit, rollback=rollback, info={})

    monkeypatch.setattr(deps, "session_factory", lambda: session)
    monkeypatch.setattr(deps, "flush", AsyncMock(side_effect=lambda _: events.append("flush")))
    monkeypatch.setattr(auth, "_settings", lambda: None)
    monkeypatch.setattr(auth, "login_admin", AsyncMock(return_value={"session_token": "test", "csrf_token": "test"}))
    monkeypatch.setattr(auth.identity, "_cookies", lambda response, *_: response.set_cookie("test", "test"))
    app = FastAPI()
    app.post("/login")(auth.login)

    async def observe(scope, receive, send):
        async def record(message):
            if message["type"] == "http.response.start":
                events.append(message["status"])
            await send(message)

        await app(scope, receive, record)

    transport = ASGITransport(app=observe, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/login", json={"login": "demo", "password": "synthetic-test-only"})

    if commit_fails:
        assert events == ["commit", "rollback", 500]
        assert "set-cookie" not in response.headers
    else:
        assert events == ["commit", "flush", 200]
        assert "test" in response.cookies
