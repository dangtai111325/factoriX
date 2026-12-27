"""The alarm history must follow the same directory visibility as audit."""
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.transport.http.routers import alarms


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["ADMINISTRATOR", "OPERATOR", "ENGINEER", "VIEWER", None])
async def test_alarm_actor_labels_are_administrator_only(monkeypatch, role):
    principal = {"role": role, "permissions": [], "tenant_id": uuid4(), "admin_id": uuid4()}
    monkeypatch.setattr(alarms.service, "profile", AsyncMock(return_value={"role": "EDGE", "installation_id": uuid4()}))
    timeline = AsyncMock(return_value={"items": [], "next_cursor": None})
    monkeypatch.setattr(alarms.views, "timeline", timeline)
    ctx = await alarms.context(principal, object())
    await alarms.history(ctx)
    assert timeline.await_args.kwargs["actor_labels"] is (role == "ADMINISTRATOR")
