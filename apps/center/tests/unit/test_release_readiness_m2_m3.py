"""Unit tests for Release 1.0 M2 & M3 hardening: auth bootstrap semantics, C-05 publish settings,
multi-tenant Telemetry Reset isolation/recovery, expired export payload purge, STR-CAP-01, STO-18,
and friendly TDengine system display names."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from factorix.application.reset import broker_purge, constants as reset_constants, telemetry_reset as reset_stages
from factorix.application.reset.service import TelemetryResetService
from factorix.modules import historian_service, storage_objects, storage_topology
from factorix.platform import broker as broker_mod
from factorix.platform.errors import AppError
from factorix.platform.settings import BrokerSettings, Settings, get_settings
from factorix.transport import app as app_mod


def test_c05_broker_settings_and_no_os_environ_in_broker(monkeypatch: pytest.MonkeyPatch) -> None:
    broker_src = Path(broker_mod.__file__).read_text(encoding="utf-8")
    assert "os.environ" not in broker_src

    monkeypatch.setenv("FACTORIX_RABBITMQ_URL", "amqp://user:pass@127.0.0.1:5672/")
    monkeypatch.setenv("FACTORIX_PUBLISH_ENVELOPE", "  SINGLE ")
    monkeypatch.setenv("FACTORIX_PUBLISH_BATCH_MAX_OBS", "123")
    monkeypatch.setenv("FACTORIX_PUBLISH_BATCH_MAX_BYTES", "65536")

    bs = BrokerSettings()
    assert bs.publish_envelope == "single"
    assert bs.publish_batch_max_obs == 123
    assert bs.publish_batch_max_bytes == 65536

    cfg = broker_mod.BrokerConfig.from_settings(bs)
    assert cfg.envelope_mode == "single"
    assert cfg.batch_max_obs == 123
    assert cfg.batch_max_bytes == 65536

    get_settings.cache_clear()
    try:
        s = get_settings()
        assert s.publish_envelope == "single"
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_auth_status_bootstrap_enabled_false_when_admin_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = Settings.model_construct(
        environment="production",
        database_url="postgresql+asyncpg://test:test@localhost:5432/factorix_test",
        data_key="MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
        bootstrap_token="super-secret-setup-code-32-chars",
        appliance=True,
    )
    monkeypatch.setattr(app_mod, "settings", cfg)

    async def _existing_admin(*_a, **_kw):
        return {"id": str(uuid4())}

    async def _no_admin(*_a, **_kw):
        return None

    async def _fake_session():
        yield SimpleNamespace()

    app_mod.app.dependency_overrides[app_mod.db_session] = _fake_session
    try:
        async with AsyncClient(transport=ASGITransport(app=app_mod.app), base_url="http://test") as client:
            monkeypatch.setattr("factorix.transport.http.routers.auth.fetch_one", _existing_admin)
            r1 = await client.get("/api/v1/auth/status")
            assert r1.status_code == 200
            body1 = r1.json()
            assert body1["admin_exists"] is True
            assert body1["bootstrap_enabled"] is False
            assert body1["setup_code_required"] is True

            monkeypatch.setattr("factorix.transport.http.routers.auth.fetch_one", _no_admin)
            r2 = await client.get("/api/v1/auth/status")
            assert r2.status_code == 200
            body2 = r2.json()
            assert body2["admin_exists"] is False
            assert body2["bootstrap_enabled"] is True
            assert body2["setup_code_required"] is True
    finally:
        app_mod.app.dependency_overrides.pop(app_mod.db_session, None)


def test_reset_constants_include_new_protected_and_cleared_tables() -> None:
    for tbl in (
        "storage_objects",
        "storage_object_drafts",
        "storage_bindings",
        "dashboards",
        "dashboard_revisions",
        "dashboard_templates",
    ):
        assert tbl in reset_constants.PROTECTED_CONTROL_PLANE_TABLES
    assert "storage_field_state" in reset_constants.CLEARED_PG_TABLES
    assert "storage_record_outbox" in reset_constants.CLEARED_PG_TABLES


@pytest.mark.asyncio
async def test_broker_purge_skips_shared_multi_tenant_queues_rst05() -> None:
    shared_cfg = broker_mod.BrokerConfig(
        amqp_url="amqp://user:pass@127.0.0.1:5672/",
        binding_pattern="telemetry.v1.*",
        live_binding_pattern="telemetry.live.v1.*",
    )
    res = await broker_purge._purge_broker_softly(shared_cfg)
    assert res["purged"] is False
    assert res["status"] == "SKIPPED_SHARED_QUEUE_EPOCH_FENCED"
    assert res["messages_purged"] == 0


@pytest.mark.asyncio
async def test_reset_crash_recovery_from_orphaned_resetting_rst06(monkeypatch: pytest.MonkeyPatch) -> None:
    tid = uuid4()
    aid = uuid4()
    stale_op_id = uuid4()
    executed_sql: list[str] = []

    async def _fake_fetch_one(_session, sql: str, _params: dict):
        low = sql.lower()
        if "from admin_accounts" in low:
            return {"id": aid, "tenant_id": tid, "login": "admin", "password_hash": "hash", "disabled_at": None}
        if "pg_try_advisory_xact_lock" in low or "pg_try_advisory_lock" in low:
            return {"acquired": True}
        if "from telemetry_generations" in low:
            return {"active_epoch": 3, "lifecycle_state": "RESETTING", "reset_operation_id": stale_op_id}
        if "from storage_operations" in low:
            return {"id": stale_op_id, "status": "RUNNING", "started_at": datetime.now(timezone.utc) - timedelta(minutes=10)}
        return {"cnt": 0}

    async def _fake_fetch_all(_session, _sql: str, _params: dict):
        return []

    async def _fake_execute(_session, sql: str, _params: dict):
        executed_sql.append(sql)

    monkeypatch.setattr(reset_stages, "verify_password", lambda _h, _p: True)
    monkeypatch.setattr(reset_stages, "fetch_one", _fake_fetch_one)
    monkeypatch.setattr(reset_stages, "execute", _fake_execute)
    monkeypatch.setattr("factorix.application.reset.inventory.fetch_one", _fake_fetch_one)
    monkeypatch.setattr("factorix.application.reset.inventory.fetch_all", _fake_fetch_all)

    run = await reset_stages.stage_r0_preflight(
        SimpleNamespace(), tid, aid, confirm_phrase=reset_constants.CONFIRM_PHRASE, password="pw", eff_td=None
    )
    assert run.previous_epoch == 3
    assert run.new_epoch == 4
    assert any("RESET_INTERRUPTED_RECOVERY" in s for s in executed_sql)
    assert any("FAILED_FENCED" in s for s in executed_sql)


@pytest.mark.asyncio
async def test_purge_expired_export_payloads_batched_and_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict]] = []
    returns = iter([2, 0])

    async def _fake_rowcount(_session, sql: str, params: dict) -> int:
        calls.append((sql, params))
        return next(returns, 0)

    session = SimpleNamespace(commit=AsyncMock())
    monkeypatch.setattr("factorix.modules.common.execute_rowcount", _fake_rowcount)

    purged1 = await historian_service.purge_expired_export_payloads(session, batch=10, max_batches=5)
    assert purged1 == 2
    assert session.commit.await_count == 1
    assert "csv_text = NULL" in calls[0][0]
    assert "status = 'EXPIRED'" in calls[0][0]

    purged2 = await historian_service.purge_expired_export_payloads(session, batch=10, max_batches=5)
    assert purged2 == 0


@pytest.mark.asyncio
async def test_str_cap_01_composite_key_and_system_display_names() -> None:
    inspector = storage_topology.StorageTopologyInspector(td_client=None, pg_pool=None)
    engines = await inspector.get_engines_info()
    assert engines["tdengine"]["features"]["composite_key"] is True

    assert storage_objects.friendly_system_display_name("database", "fx_t_9ed2d4e81f0c46f9a9e0d25a18492265", is_tenant_db=True) == "factorix_telemetry_main"
    assert storage_objects.friendly_system_display_name("stable", "op_float64") == "signal_numeric_float"
    assert storage_objects.friendly_system_display_name("stable", "model_snapshots") == "data_model_snapshots"
    assert storage_objects.friendly_system_display_name("stable", "st_energy_value") == "st_energy_value"


@pytest.mark.asyncio
async def test_sto_18_concurrent_patch_atomic_revision_check(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import APIRouter
    from factorix.transport.http.routers.storage import td_objects

    tid = uuid4()
    obj_id = uuid4()
    state = {"rev": 1}
    lock = asyncio.Lock()

    async def _fake_fetch_one(_sess, sql: str, _params: dict):
        if "FROM storage_objects" in sql:
            return {
                "id": obj_id,
                "object_type": "stable",
                "physical_db": f"fx_t_{tid.hex}",
                "physical_name": "st_energy_value",
                "display_name": "Energy",
                "description": "",
                "status": "ACTIVE",
                "schema_json": {},
                "tags_json": {},
                "revision": state["rev"],
                "updated_at": datetime.now(timezone.utc),
            }
        return None

    async def _fake_rowcount(_sess, sql: str, params: dict) -> int:
        if "UPDATE storage_objects" in sql:
            async with lock:
                exp = params.get("expected_rev")
                if exp is not None and state["rev"] != exp:
                    return 0
                state["rev"] = int(params["rev"])
                return 1
        return 0

    monkeypatch.setattr(td_objects, "fetch_one", _fake_fetch_one)
    monkeypatch.setattr(td_objects, "execute_rowcount", _fake_rowcount)
    monkeypatch.setattr(td_objects, "_assert_tenant_database_access", AsyncMock(return_value=True))

    ctx = SimpleNamespace(
        admin_dep=lambda: {"tenant_id": str(tid), "admin_id": str(uuid4())},
        db_dep=lambda: SimpleNamespace(),
        ids=lambda p: (tid, uuid4()),
        topology_inspector=SimpleNamespace(),
        revision_service=SimpleNamespace(),
    )
    router = APIRouter()
    td_objects.register(router, ctx)
    patch_route = next(r.endpoint for r in router.routes if getattr(r, "path", "") == "/api/v1/storage/td/objects/{object_id:path}" and "PATCH" in getattr(r, "methods", set()))

    principal = {"tenant_id": str(tid), "admin_id": str(uuid4())}

    async def _call(label: str):
        return await patch_route(
            object_id=f"stable:fx_t_{tid.hex}.st_energy_value",
            body={"display_name": label, "revision": 1},
            if_match=None,
            principal=principal,
            session=SimpleNamespace(),
        )

    results = await asyncio.gather(_call("First"), _call("Second"), return_exceptions=True)
    ok = [r for r in results if isinstance(r, dict)]
    conflicts = [r for r in results if isinstance(r, AppError) and r.status == 409 and r.code == "VERSION_CONFLICT"]
    assert len(ok) == 1
    assert len(conflicts) == 1
