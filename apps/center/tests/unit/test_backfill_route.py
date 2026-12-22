"""Retries read the existing job without running a new page."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.transport.http.routers import sync


@pytest.mark.parametrize("created", [True, False])
async def test_edge_intent_retry_never_advances_another_page(monkeypatch, created):
    session = object()
    origin, tenant, actor, job = (uuid4() for _ in range(4))
    monkeypatch.setattr(sync, "_ids", lambda _: (tenant, actor))
    monkeypatch.setattr(sync, "get_profile", AsyncMock(return_value={"installation_id": origin, "role": "EDGE"}))
    create = AsyncMock(return_value={"id": str(job), "_created": created})
    run = AsyncMock(return_value={"id": str(job)})
    monkeypatch.setattr(sync, "create_backfill_job", create)
    monkeypatch.setattr(sync, "run_backfill_job_on_edge", run)
    monkeypatch.setattr(sync, "_commit_now", AsyncMock())
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    body = sync.BackfillIn(client_request_id="intent-1", from_ts=start, to_ts=start + timedelta(minutes=5))
    result = await sync.sync_backfill_create(body, {}, session)
    assert result == {"id": str(job)}
    assert create.await_args.kwargs["client_request_id"] == "intent-1"
    assert create.await_args.kwargs["local_edge"] is True
    assert run.await_count == int(created)
