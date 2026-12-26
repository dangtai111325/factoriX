"""No network, collector or production data required."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.health import system
from factorix.platform.errors import AppError
from factorix.transport.http.routers import system_health as routes


@pytest.mark.asyncio
async def test_unknowns_and_resource_pressure(tmp_path, monkeypatch):
    root = tmp_path / "cgroup"
    root.mkdir()
    monkeypatch.setattr(system, "_CGROUP", root)
    status = await system.host_stats("")
    assert status["cpu_percent"] is None and status["disk"] is None and status["memory"] is None
    (root / "memory.current").write_text("810")
    (root / "memory.max").write_text("1000")
    assert (await system.host_stats(""))["memory"]["pressure"] == "WARNING"
    (root / "memory.max").write_text("max")
    memory = (await system.host_stats(""))["memory"]
    assert memory["pressure"] == "UNKNOWN" and memory["limit_state"] == "UNLIMITED"
    (root / "memory.max").unlink()
    memory = (await system.host_stats(""))["memory"]
    assert memory["used"] == 810 and memory["limit_state"] == "UNKNOWN"
    assert system._pressure(950, 1000) == "CRITICAL"
    assert system._pressure(0, 1000) == "NORMAL"


@pytest.mark.asyncio
async def test_stale_broker_and_unavailable_historian_are_unknown(monkeypatch):
    monkeypatch.setattr(system.broker_depth, "latest", lambda: {"age_s": 500, "broker_ok": True})
    assert system._broker()["state"] == "UNKNOWN" and system._broker()["ready"] is None
    monkeypatch.setattr(system, "get_history_provider", lambda: None)
    assert await system._historian(uuid4()) == {"state": "UNKNOWN", "bytes": None}
    client = SimpleNamespace(ping=AsyncMock(side_effect=TimeoutError()))
    monkeypatch.setattr(system, "get_history_provider", lambda: SimpleNamespace(client=client))
    assert (await system._historian(uuid4()))["state"] == "UNKNOWN"


@pytest.mark.asyncio
async def test_diagnostics_allowlist_and_admin_audit(monkeypatch):
    now = datetime.now(timezone.utc)
    secret = "fixture-private-credential"
    actor, tenant, installation = uuid4(), uuid4(), uuid4()
    principal = {"role": "ADMINISTRATOR", "is_admin": True, "tenant_id": tenant, "admin_id": actor}
    source = {"at": now, "installation_id": installation, "role": "EDGE", "version": "1.0.0", "build": None,
              "protocol": [1, 1], "host": {"memory": None, "disk": {"used": 2, "path": secret}},
              "postgres": {"state": "HEALTHY", "bytes": 7}, "historian": {"state": secret},
              "broker": {"state": "HEALTHY", "error": secret},
              "collector": {"processes": {"ingestion": {"state": "HEALTHY", "diagnostic": secret}}},
              "connections": {"items": [{"state": "HEALTHY", "name": secret, "last_success_at": secret}]},
              "peers": [{"origin_id": secret, "state": secret, "peer_endpoint": secret}],
              "alarm": {"state": "IDLE", "note": secret}, "storage": {"postgres_groups": {}},
              "freshness": {"states": {secret: 1}, "truncated": False},
              "integration": {"window_start": now, "generated_at": now, "window_minutes": 15,
                              "channels": [{"channel": "api", "category": "other", "anonymous": False, "url": secret}],
                              "outputs": [{"state": "ACTIVE", "last_error": secret, "endpoint": secret}]}}
    audit = AsyncMock()
    probe = AsyncMock(return_value=source)
    monkeypatch.setattr(routes, "audit", audit)
    monkeypatch.setattr(routes, "system_health", probe)
    with pytest.raises(AppError):
        await routes.diagnostics(routes.Window(minutes=15), {**principal, "role": "OPERATOR"}, object())
    probe.assert_not_awaited()
    response = await routes.diagnostics(routes.Window(minutes=15), principal, object())
    assert secret.encode() not in response.body
    assert response.headers["cache-control"] == "private, no-store"
    assert audit.await_args.kwargs["actor_id"] == actor and audit.await_args.kwargs["tenant_id"] == tenant
    assert audit.await_args.kwargs["event_type"] == "SYSTEM_DIAGNOSTICS_DOWNLOADED"
    assert secret not in repr(audit.await_args_list)

@pytest.mark.asyncio
async def test_cpu_quota_is_not_host_capacity(tmp_path, monkeypatch):
    root = tmp_path / "cgroup"
    root.mkdir()
    monkeypatch.setattr(system, "_CGROUP", root)
    (root / "cpu.stat").write_text("usage_usec 100000\n")
    (root / "cpu.max").write_text("max 100000")
    result = await system.host_stats("")
    assert result["cpu"]["limit_state"] == "UNLIMITED"
    assert result["cpu"]["limit_cores"] is None and result["cpu_percent"] is None
    assert result["cpu"]["pressure"] == "UNKNOWN"
    (root / "cpu.max").write_text("50000 100000")
    result = await system.host_stats("")
    assert result["cpu"]["limit_state"] == "LIMITED" and result["cpu"]["limit_cores"] == 0.5
    assert result["cpu_percent"] == 0
    (root / "cpu.max").unlink()
    result = await system.host_stats("")
    assert result["cpu"]["limit_state"] == "UNKNOWN" and result["cpu_percent"] is None
    assert result["cpu"]["pressure"] == "UNKNOWN"
