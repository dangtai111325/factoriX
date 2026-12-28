"""Bounded operator queries against fresh disposable PG only, no network or provider reads."""

import os
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.application.health import system
from factorix.transport.http.routers.system_health import _bundle
from factorix.transport.http import deps
from factorix.transport.app import app
from factorix.platform.security import hash_password
from test_output_acceptance_delivery import lab


@pytest.mark.asyncio
async def test_system_health_on_both_installation_roles(monkeypatch):
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    tenant, installation = uuid4(), uuid4()
    monkeypatch.setattr(system, "_historian", AsyncMock(return_value={"state": "UNKNOWN", "bytes": None}))
    try:
        async with AsyncSession(engine) as session:
            await session.execute(text("""INSERT INTO tenants(id,code,display_name,created_at)
                VALUES(:tenant,:code,'Fixture',now())"""), {"tenant": tenant, "code": tenant.hex})
            for role in ("EDGE", "CENTER"):
                await session.execute(text("""INSERT INTO installation_profile(singleton_id,installation_id,role,display_name)
                    VALUES (1,:inst,:role,'Fixture') ON CONFLICT(singleton_id)
                    DO UPDATE SET installation_id=excluded.installation_id,role=excluded.role"""),
                    {"inst": installation, "role": role})
                result = await system.system_health(session, tenant, 15)
                assert result["role"] == role and result["installation_id"] == installation
                assert result["postgres"]["bytes"] > 0 and result["storage"]["postgres_groups"]["delivery"] > 0
                assert result["freshness"]["sampled"] == 0 and result["peers"] == []
                assert result["peer_total"] == result["connections"]["total"] == 0
                bundle = _bundle(result, uuid4())
                assert bundle["window"]["minutes"] == 15
                if role == "EDGE":
                    assert result["replica_freshness"] is bundle["replica_freshness"] is None
                else:
                    assert result["replica_freshness"]["sampled"] == bundle["replica_freshness"]["sampled"] == 0
            await session.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_n04_n05_admin_lifecycle_and_diagnostics_http_are_audited(lab, monkeypatch, caplog):
    marker = "fixture-not-a-real-secret"
    password, replacement = "Synthetic-First-9!", "Synthetic-Second-8!"
    monkeypatch.setattr(deps, "session_factory", lambda: lab.factory)
    monkeypatch.setattr(system, "_historian", AsyncMock(return_value={"state": "UNKNOWN", "bytes": None, "error": marker}))
    monkeypatch.setenv("FACTORIX_RELEASE_VERSION", "1.1.0")
    monkeypatch.setenv("FACTORIX_RELEASE_COMMIT", "b" * 40)
    async with lab.factory.begin() as session:
        await session.execute(text("UPDATE admin_accounts SET password_hash=:hash WHERE id=:actor"),
                              {"actor": lab.actor, "hash": hash_password(password)})
        await session.execute(text("UPDATE resources SET name=:name WHERE tenant_id=:tenant"),
                              {"tenant": lab.tenant, "name": marker})
        login = (await session.execute(text("SELECT login FROM admin_accounts WHERE id=:actor"),
                                       {"actor": lab.actor})).scalar_one()
    client = dict(transport=httpx.ASGITransport(app=app), base_url="https://fixture.invalid/api/v1/")
    async with httpx.AsyncClient(**client) as owner, httpx.AsyncClient(**client) as viewer:
        async def authenticate(user, name, secret):
            response = await user.post("auth/login", json={"login": name, "password": secret})
            assert response.status_code == 200
            user.headers["X-CSRF-Token"] = user.cookies["fx_csrf"]

        await authenticate(owner, login, password)
        created = await owner.post("admin/users", json=dict(login="reader", email="reader@example.invalid",
                                                            password=password, role="VIEWER"))
        assert created.status_code == 201
        uid = created.json()["id"]
        await authenticate(viewer, "reader", password)
        assert (await viewer.get("audit-events")).status_code == 403
        assert (await viewer.patch(f"admin/users/{uid}", json={"role": "ADMINISTRATOR"})).status_code == 403
        assert (await viewer.post("system/diagnostics", json={})).status_code == 403
        denied = await owner.patch(f"admin/users/{lab.actor}", json={"disabled": True},
                                   headers={"X-Correlation-Id": marker})
        assert denied.status_code == 409
        assert (await owner.patch(f"admin/users/{uid}", json={"role": "AUDITOR"})).status_code == 200
        assert (await viewer.get("auth/me")).status_code == 401
        await authenticate(viewer, "reader", password)
        assert (await viewer.get("audit-events")).status_code == 200
        assert (await viewer.get("admin/users")).status_code == 403
        assert (await owner.post(f"admin/users/{uid}/password", json={"new_password": replacement})).status_code == 200
        assert (await viewer.get("auth/me")).status_code == 401
        await authenticate(viewer, "reader", replacement)
        assert (await owner.patch(f"admin/users/{uid}", json={"disabled": True})).status_code == 200
        assert (await viewer.get("auth/me")).status_code == 401
        response = await owner.post("system/diagnostics", json={"minutes": 15})
        assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
        body = response.json()
        assert body["role"] == "EDGE" and body["version"] == "1.1.0" and body["build"] == "b" * 40
        assert body["window"]["minutes"] == 15 and body["window"]["start"] < body["window"]["end"]
        request_id = UUID(body["request_id"])
        for forbidden in (marker, password, replacement, owner.cookies["fx_session"], owner.cookies["fx_csrf"]):
            assert forbidden not in response.text and forbidden not in caplog.text
        async with lab.factory.begin() as session:
            events = (await session.execute(text("""SELECT event_type,actor_id,entity_id,correlation_id,after_json
                FROM audit_events WHERE tenant_id=:tenant AND actor_id=:actor"""),
                {"tenant": lab.tenant, "actor": lab.actor})).all()
            changes = {r.event_type for r in events if r.entity_id == UUID(uid)}
            assert {"USER_CREATED", "USER_ROLE_CHANGED", "USER_DISABLED", "USER_PASSWORD_RESET"} <= changes
            blocked = next(r for r in events if r.event_type == "USER_UPDATE_DENIED")
            assert blocked.entity_id == lab.actor and blocked.after_json == {"code": "LAST_ADMIN", "status": 409}
            assert marker not in repr(blocked)
            bundle = next(r for r in events if r.event_type == "SYSTEM_DIAGNOSTICS_DOWNLOADED")
            assert bundle.correlation_id == request_id.hex and bundle.entity_id == lab.node
            assert marker not in json.dumps(bundle.after_json) and password not in repr(events)


@pytest.mark.asyncio
async def test_n03_critical_storage_stops_only_optional_report_before_history(lab, monkeypatch):
    from factorix.application.reports import engine, worker
    from test_output_acceptance_delivery import report_job

    job, output = await report_job(lab, monkeypatch, notify=True)
    monkeypatch.setattr(worker, "disk_stats", lambda _: {"pressure": "CRITICAL"})
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert await worker.process(pool)
    engine.read.assert_not_called()
    async with lab.factory.begin() as session:
        row = (await session.execute(text("SELECT status,issues FROM report_runs WHERE id=:id"), {"id": job["id"]})).one()
        assert row.status == "FAILED" and row.issues[0]["code"] == "REPORT_STORAGE_CRITICAL"
        assert not (await session.execute(text("SELECT id FROM integration_deliveries WHERE output_id=:id"),
                                          {"id": output.id})).all()
        assert (await session.execute(text("SELECT id FROM signal_definitions WHERE id=:id"),
                                      {"id": lab.point})).scalar_one() == lab.point
