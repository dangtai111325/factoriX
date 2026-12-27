"""A failed LEGACY catalog check is never a successful rollback authorization."""
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.replication import legacy_preflight


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["missing", "connect", "query", "close"])
async def test_legacy_preflight_fails_closed_without_exposing_driver_details(monkeypatch, capsys, failure):
    tenant = uuid4()
    sentinel = "fixture-private"
    driver = AsyncMock()
    connect = AsyncMock(return_value=driver)
    inspect = AsyncMock(return_value={"type": "summary", "status": "NO_BLOCKER_FOUND"})
    monkeypatch.setattr(legacy_preflight, "resolve_database_url", lambda: None if failure == "missing" else sentinel)
    monkeypatch.setattr(legacy_preflight.asyncpg, "connect", connect)
    monkeypatch.setattr(legacy_preflight, "inspect_catalog", inspect)
    if failure == "connect":
        connect.side_effect = RuntimeError(sentinel)
    if failure == "query":
        inspect.side_effect = RuntimeError(sentinel)
    if failure == "close":
        driver.close.side_effect = RuntimeError(sentinel)
    assert await legacy_preflight.run(tenant) == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"type": "summary", "status": "UNAVAILABLE", "tenant_id": str(tenant)}
    assert sentinel not in captured.err
    if failure == "missing":
        connect.assert_not_awaited()
    else:
        assert connect.await_args.kwargs["server_settings"]["default_transaction_read_only"] == "on"
    if failure in {"query", "close"}:
        driver.close.assert_awaited_once()
