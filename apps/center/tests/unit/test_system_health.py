"""No network, collector or production data required."""

import json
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
    source["connections"].update(total=201, truncated=True)
    source["peer_total"] = 102
    source["integration"]["outputs"] *= 203
    source["integration"]["channels"].append({"channel": secret, "category": secret})
    download = await routes.diagnostics(routes.Window(minutes=15), principal, object())
    assert download.status_code == 200
    bundle = json.loads(download.body)
    assert secret not in repr(bundle)
    assert bundle["outputs_truncated"] and len(bundle["outputs"]) == 200
    for group, expected in {"connections": (1, 201), "peers": (1, 102), "channels": (1, 2), "outputs": (200, 203)}.items():
        scope = bundle["coverage"][group]
        assert (scope["returned"], scope["total"]) == expected
        assert scope["truncated"] and scope["scope"]
    assert routes._coverage("tenant", 0, 0) == {"scope": "tenant", "total": 0, "returned": 0, "truncated": False}
    assert routes._coverage("tenant", 0, secret)["total"] is None
    source.update(role=secret, version=secret, build=secret, protocol=[1, secret], at=secret)
    source["integration"].update(window_start=secret, generated_at=secret, window_minutes=secret)
    source["host"]["disk"]["free"] = float("inf")
    rejected = await routes.diagnostics(routes.Window(minutes=15), principal, object())
    assert secret.encode() not in rejected.body
    assert b'"role":"UNKNOWN"' in rejected.body and b'"protocol":null' in rejected.body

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


def test_report_capacity_follows_the_same_disk_pressure_as_system_health(monkeypatch):
    from factorix.application.reports import worker

    monkeypatch.setattr(worker, "get_settings", lambda: SimpleNamespace(data_dir="/fixture"))
    for used, expected in ((799, "NORMAL"), (800, "WARNING"), (949, "WARNING"), (950, "CRITICAL")):
        monkeypatch.setattr(system.shutil, "disk_usage", lambda _: SimpleNamespace(total=1000, used=used, free=1000-used))
        assert system.disk_stats("/fixture")["pressure"] == expected
        if expected == "CRITICAL":
            with pytest.raises(AppError) as error:
                worker.check_capacity()
            assert error.value.code == "REPORT_STORAGE_CRITICAL"
        else:
            worker.check_capacity()
    monkeypatch.setattr(system.shutil, "disk_usage", lambda _: (_ for _ in ()).throw(OSError()))
    assert system.disk_stats("/fixture") is None
    worker.check_capacity()


def test_console_release_version_is_separate_from_the_public_contract():
    import os
    from factorix.transport.app import app, public_api

    assert app.version == (system.release_label("FACTORIX_RELEASE_VERSION", os.getenv("FACTORIX_RELEASE_VERSION"))
                           or "1.1.2")
    assert public_api.version == "1.0.0"
    assert system.release_label("FACTORIX_RELEASE_VERSION", "1.1.0-rc.1") == "1.1.0-rc.1"
    assert system.release_label("FACTORIX_RELEASE_VERSION", "https://fixture.invalid/secret") is None
