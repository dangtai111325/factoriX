"""API flow against the migrated database."""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

ROOT = Path(__file__).resolve().parents[4]
for candidate in (ROOT / ".env", ROOT / ".env.test.example"):
    if candidate.is_file():
        for line in candidate.read_text(encoding="utf-8").splitlines():
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())
os.environ["FACTORIX_BOOTSTRAP_TOKEN"] = "integration-bootstrap-token"
os.environ["FACTORIX_ENVIRONMENT"] = "test"
os.environ["FACTORIX_COOKIE_SECURE"] = "false"

from factorix.platform.settings import get_settings

get_settings.cache_clear()
import factorix.platform.db as db_module

db_module._engine = None
db_module._session_factory = None

from factorix.transport.app import app
from sqlalchemy import text
from factorix.platform.db import session_factory
from tests.safety.test_destructive_guard import check_destructive_test_db_guard


@pytest.fixture(autouse=True)
async def _close_pool_between_tests():
    yield
    try:
        await _wipe()
    except Exception:
        pass
    engine = db_module._engine
    db_module._engine = None
    db_module._session_factory = None
    if engine is not None:
        await engine.dispose()


async def _wipe() -> None:
    settings = get_settings()
    check_destructive_test_db_guard(
        settings.database_url,
        os.environ.get("FACTORIX_ENABLE_DESTRUCTIVE_TESTS"),
    )
    factory = session_factory()
    async with factory() as session:
        await session.execute(
            text(
                """
                TRUNCATE TABLE
                  tenants, sites, admin_accounts, sessions, login_throttle, password_reset_codes,
                  installation_profile,
                  resource_types, resources, relation_types, resource_relations, type_adjacency,
                  hierarchy_templates, hierarchy_views,
                  secret_store, connections, acquisition_jobs,
                  source_fields, signal_definitions, signal_bindings, mapping_definitions,
                  formula_definitions, formula_dependencies, output_groups, output_group_members, model_refs, model_snapshots, model_state,
                  commissioning_jobs,
                  observations, ingest_dedup, latest_signal_state, observation_quarantine,
                  dashboards, dashboard_revisions, retention_policies, retention_jobs,
                  saved_queries, audit_events, export_jobs,
                  storage_operations, storage_dependencies, storage_physical_registry,
                  storage_design_versions, storage_recording_policies, storage_field_bindings,
                  storage_datasets, storage_designs,
                  collector_runtime_status, telemetry_generations
                RESTART IDENTITY CASCADE
                """
            )
        )
        await session.commit()


def _stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


async def _check_independent_model_copy(client: AsyncClient, headers: dict, source: dict, signal_id: str) -> None:
    path = f"/api/v1/data-models/{source['id']}"
    duplicate = await client.post(path + "/duplicate", headers=headers, json={"name": "Mapped copy", "state": "RUNNING"})
    assert duplicate.status_code == 201, duplicate.text
    copy_id = duplicate.json()["created"][0]["id"]
    assert copy_id and copy_id != source["id"]
    copy_path = f"/api/v1/data-models/{copy_id}"
    initial = (await client.get(copy_path)).json()
    mapping = {"key": "temperature_copy", "type": "field", "mode": "mapping", "ref": {"signal_id": signal_id}}
    patch = {
        "version": initial["version"],
        "spec": {"version": 2, "root": {"type": "object", "children": [mapping]}},
    }
    saved = await client.patch(copy_path, headers=headers, json=patch)
    assert saved.status_code == 200, saved.text
    assert (await client.patch(copy_path, headers=headers, json=patch)).status_code == 409
    current = saved.json()
    for operation, expected in (("pause", "PAUSED"), ("resume", "RUNNING")):
        change = await client.post(copy_path + "/" + operation, headers=headers, json={"version": current["version"]})
        assert change.status_code == 200, change.text
        reloaded = (await client.get(copy_path)).json()
        assert reloaded["version"] > current["version"]
        assert reloaded["state"] == expected
        assert reloaded["spec"]["root"]["children"][0]["key"] == "temperature_copy"
        current = reloaded
    original = (await client.get(path)).json()
    assert original["version"] == source["version"]
    assert original["spec"] == source["spec"]


@pytest.mark.asyncio
async def test_auth_resource_ingest_formula_dashboard(monkeypatch: pytest.MonkeyPatch) -> None:
    await _wipe()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://localhost") as client:
        denied = await client.post(
            "/api/v1/auth/bootstrap",
            json={"login": "fxadmin", "email": "fxadmin@example.com", "password": "Correct-Horse-9", "display_name": "FactoriX", "tenant_code": "primary"},
        )
        assert denied.status_code == 403
        created = await client.post(
            "/api/v1/auth/bootstrap",
            headers={"X-Bootstrap-Token": "integration-bootstrap-token"},
            json={"login": "fxadmin", "email": "fxadmin@example.com", "password": "Correct-Horse-9", "display_name": "FactoriX", "tenant_code": "primary"},
        )
        assert created.status_code == 201, created.text
        assert created.json()["email"] == "fxadmin@example.com"
        again = await client.post(
            "/api/v1/auth/bootstrap",
            headers={"X-Bootstrap-Token": "integration-bootstrap-token"},
            json={"login": "other", "email": "other@example.com", "password": "Correct-Horse-9", "display_name": "FactoriX", "tenant_code": "other"},
        )
        assert again.status_code == 409
        bad = await client.post("/api/v1/auth/login", json={"login": "fxadmin", "password": "wrong-password-1"})
        assert bad.status_code == 401
        login = await client.post("/api/v1/auth/login", json={"login": "fxadmin", "password": "Correct-Horse-9"})
        assert login.status_code == 200, login.text
        by_email = await client.post("/api/v1/auth/login", json={"login": "FXADMIN@example.com", "password": "Correct-Horse-9"})
        assert by_email.status_code == 200, by_email.text
        csrf = client.cookies.get("fx_csrf")
        assert csrf
        headers = {"X-CSRF-Token": csrf}
        assert (await client.get("/api/v1/auth/me")).json()["login"] == "fxadmin"
        async with AsyncClient(transport=transport, base_url="http://localhost") as stranger:
            assert (await stranger.get("/api/v1/resources")).status_code == 401

        site = await client.post(
            "/api/v1/sites",
            headers=headers,
            json={"code": "SiteA", "name": "Site A", "timezone": "Asia/Ho_Chi_Minh"},
        )
        assert site.status_code == 201, site.text
        site_id = site.json()["id"]
        enterprise = await client.post(
            "/api/v1/resources",
            headers=headers,
            json={"type_key": "enterprise", "code": "ORG", "name": "ORG"},
        )
        assert enterprise.status_code == 201, enterprise.text
        second = await client.post(
            "/api/v1/resources",
            headers=headers,
            json={"type_key": "enterprise", "code": "NORTH", "name": "North"},
        )
        assert second.status_code == 201, second.text
        listed = await client.get("/api/v1/resources?view=all&limit=200", headers=headers)
        codes = {item["code"] for item in listed.json()["items"]}
        assert {"ORG", "NORTH"} <= codes
        site_resource = await client.post(
            "/api/v1/resources",
            headers=headers,
            json={
                "type_key": "site",
                "code": "SiteA-Site",
                "name": "Site A",
                "site_id": site_id,
                "parent_id": enterprise.json()["id"],
            },
        )
        assert site_resource.status_code == 201, site_resource.text
        plant = await client.post(
            "/api/v1/resources",
            headers=headers,
            json={
                "type_key": "plant",
                "code": "Plant-A",
                "name": "Plant A",
                "site_id": site_id,
                "parent_id": site_resource.json()["id"],
            },
        )
        assert plant.status_code == 201, plant.text
        machine = await client.post(
            "/api/v1/resources",
            headers=headers,
            json={
                "type_key": "machine",
                "code": "UNIT-01",
                "name": "UNIT-01",
                "site_id": site_id,
                "parent_id": plant.json()["id"],
            },
        )
        assert machine.status_code == 201, machine.text
        renamed = await client.patch(
            f"/api/v1/resources/{machine.json()['id']}",
            headers=headers,
            json={"version": 1, "name": "May UNIT-01"},
        )
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["id"] == machine.json()["id"]

        # Legacy /api/v1/edges mutations & /api/v1/edge-sync/* are permanently retired (410, P0.03).
        legacy_edge = await client.post("/api/v1/edges", headers=headers, json={"name": "node-alpha", "site_id": site_id})
        assert legacy_edge.status_code == 410 and legacy_edge.json()["error"]["code"] == "LEGACY_EDGE_RETIRED"
        refused = await client.post("/api/v1/edge-sync/enroll", json={"enrollment_token": "tok"})
        assert refused.status_code == 410 and refused.json()["error"]["code"] == "EDGE_SYNC_DISABLED", refused.text
        monkeypatch.setattr(get_settings(), "collector_mode", "edge")
        assert (await client.post("/api/v1/edge-sync/enroll", json={"enrollment_token": "tok"})).status_code == 410

        connection = await client.post(
            "/api/v1/connections",
            headers=headers,
            json={
                "name": "PLC UNIT",
                "site_id": site_id,
                "protocol": "modbus_tcp",
                "config": {"host": "192.168.2.108", "port": 1502, "unit_id": 1, "timeout_ms": 3000, "retries": 1},
            },
        )
        assert connection.status_code == 201, connection.text
        job_id = connection.json()["jobs"][0]["id"]
        bulk = await client.post(
            "/api/v1/signals/bulk",
            headers=headers,
            json={
                "resource_id": machine.json()["id"],
                "atomic": True,
                "items": [
                    {
                        "key": "machine_temp_1",
                        "name": "Nhiet do may",
                        "data_type": "float64",
                        "unit": "Cel",
                        "source_field": {
                            "acquisition_job_id": job_id,
                            "address_kind": "modbus_register",
                            "address": {"offset": 100, "native_type": "float32"},
                        },
                    }
                ],
            },
        )
        assert bulk.status_code == 201, bulk.text
        signal_id = bulk.json()["created"][0]
        moment = datetime.now(timezone.utc)
        newer = _stamp(moment)
        older = _stamp(moment - timedelta(seconds=30))
        older_dt = datetime.fromisoformat(older.replace("Z", "+00:00"))
        newer_dt = datetime.fromisoformat(newer.replace("Z", "+00:00"))
        zero_dt = moment + timedelta(seconds=1)
        async with session_factory()() as db:
            from factorix.platform.db import ensure_observation_partitions

            await ensure_observation_partitions(db, today=newer_dt.date())
            tenant_id_row = (await db.execute(text("SELECT tenant_id FROM resources WHERE id = :id"), {"id": machine.json()["id"]})).scalar_one()
            obs1_id, obs0_id, obs2_id = uuid4(), uuid4(), uuid4()
            await db.execute(
                text(
                    """
                    INSERT INTO observations (
                      id, tenant_id, resource_id, signal_id, event_uid, event_time, source_time, received_time,
                      value_type, quality, value_json, origin, config_revision, provenance_json
                    )
                    VALUES
                      (:id1, :t, :r, :s, 'acq:temp:1', :t1, :t1, :t1, 'float64', 'GOOD', '{"v": 49.5}'::jsonb, 'LIVE', 1, '{}'::jsonb),
                      (:id0, :t, :r, :s, 'acq:temp:0', :t0, :t0, :t0, 'float64', 'GOOD', '{"v": 10}'::jsonb, 'REPLAYED', 1, '{}'::jsonb),
                      (:id2, :t, :r, :s, 'acq:temp:zero', :t2, :t2, :t2, 'float64', 'GOOD', '{"v": 0}'::jsonb, 'LIVE', 1, '{}'::jsonb)
                    """
                ),
                {"id1": obs1_id, "id0": obs0_id, "id2": obs2_id, "t": tenant_id_row, "r": machine.json()["id"], "s": signal_id, "t1": newer_dt, "t0": older_dt, "t2": zero_dt},
            )
            await db.execute(
                text(
                    """
                    INSERT INTO latest_signal_state (
                      tenant_id, signal_id, resource_id, observation_id, value_type, value_json, quality,
                      event_time, received_time, source_time, config_revision, origin, data_epoch, updated_at
                    )
                    VALUES (:t, :s, :r, :id2, 'float64', '{"v": 0}'::jsonb, 'GOOD', :t2, :t2, :t2, 1, 'LIVE', 1, :t2)
                    ON CONFLICT (tenant_id, signal_id) DO UPDATE SET
                      observation_id = EXCLUDED.observation_id,
                      value_json = EXCLUDED.value_json,
                      event_time = EXCLUDED.event_time,
                      received_time = EXCLUDED.received_time
                    """
                ),
                {"t": tenant_id_row, "s": signal_id, "r": machine.json()["id"], "id2": obs2_id, "t2": zero_dt},
            )
            await db.commit()
        assert (await client.get(f"/api/v1/signals/{signal_id}/latest")).json()["value"] == 0
        formula = await client.post(
            "/api/v1/formulas",
            headers=headers,
            json={
                "resource_id": machine.json()["id"],
                "key": "temp_f",
                "display_name": "Nhiet do F",
                "expression": "temp_c * 9 / 5 + 32",
                "aliases": {"temp_c": signal_id},
                "unit": "F",
            },
        )
        assert formula.status_code == 201, formula.text
        assert (await client.post(f"/api/v1/formulas/{formula.json()['id']}/publish", headers=headers)).status_code == 200
        model = await client.post(
            "/api/v1/data-models",
            headers=headers,
            json={
                "name": "State",
                "spec": {"version": 2, "root": {"type": "object", "children": [
                    {"key": "source_timestamp", "type": "field", "mode": "calculated", "expr": f"latest_ts({{{{sig:{signal_id}}}}})", "value_type": "timestamp"},
                    {"key": "publish_timestamp", "type": "field", "mode": "calculated", "expr": "now()", "value_type": "timestamp"},
                    {"key": "temperature", "type": "field", "mode": "mapping", "ref": {"signal_id": signal_id}},
                ]}},
            },
        )
        assert model.status_code == 201, model.text
        preview = await client.post("/api/v1/data-models/preview", headers=headers, json={"spec": model.json()["spec"]})
        assert preview.status_code == 200, preview.text
        assert preview.json()["body"].startswith('{"source_timestamp":') and '"temperature":0' in preview.json()["body"]
        usage = await client.get(f"/api/v1/signals/{signal_id}/usage")
        assert [m["id"] for m in usage.json()["models"]] == [model.json()["id"]]
        await _check_independent_model_copy(client, headers, model.json(), signal_id)
        dashboard = await client.post("/api/v1/dashboards", headers=headers, json={"name": "Chuyen lap rap", "site_id": site_id})
        assert dashboard.status_code == 201, dashboard.text
        drafted = await client.patch(
            f"/api/v1/dashboards/{dashboard.json()['id']}",
            headers=headers,
            # A pre-schema-v1 draft is still accepted: it is upgraded to schema v1 on save.
            json={"version": 1, "document": {"widgets": [{"id": "w1", "type": "kpi", "bindings": [{"signal_id": signal_id}]}]}},
        )
        assert drafted.status_code == 200, drafted.text
        assert drafted.json()["document"]["schema_version"] == 1
        published = await client.post(f"/api/v1/dashboards/{dashboard.json()['id']}/publish", headers=headers,
                                      json={"version": drafted.json()["version"]})
        assert published.status_code == 200, published.text
        overview = await client.get("/api/v1/overview")
        assert overview.json()["machines"] == 1
        assert (await client.get("/api/v1/storage/overview")).json()["observations"] >= 2
        history = await client.get(
            "/api/v1/observations/history",
            params={"signal_id": signal_id, "start": older, "end": _stamp(datetime.now(timezone.utc) + timedelta(minutes=1))},
        )
        assert history.status_code == 200, history.text
        assert any(item["value"] == 0 for item in history.json()["items"])
        assert (await client.post("/api/v1/auth/logout", headers=headers)).status_code == 200
        assert (await client.get("/api/v1/auth/me")).status_code == 401


class _MemoryMailer:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send_code(self, recipient: str, code: str) -> None:
        self.sent.append((recipient, code))


@pytest.mark.asyncio
async def test_password_reset_code_is_single_use() -> None:
    await _wipe()
    mailer = _MemoryMailer()
    app.state.mailer = mailer
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://localhost") as client:
            created = await client.post(
                "/api/v1/auth/bootstrap",
                headers={"X-Bootstrap-Token": "integration-bootstrap-token"},
                json={"login": "fxadmin", "email": "fxadmin@example.com", "password": "Correct-Horse-9", "display_name": "FactoriX", "tenant_code": "primary"},
            )
            assert created.status_code == 201, created.text
            missing = await client.post("/api/v1/auth/forgot", json={"email": "nobody@example.com"})
            assert missing.status_code == 200, missing.text
            assert missing.json() == {"status": "accepted"}
            assert mailer.sent == []
            asked = await client.post("/api/v1/auth/forgot", json={"email": "FXADMIN@example.com"})
            assert asked.status_code == 200, asked.text
            assert "code" not in asked.json()
            assert len(mailer.sent) == 1
            code = mailer.sent[0][1]
            wrong = await client.post(
                "/api/v1/auth/reset",
                json={"email": "fxadmin@example.com", "code": "000000" if code != "000000" else "000001", "new_password": "Correct-Horse-8"},
            )
            assert wrong.status_code == 401
            still = await client.post("/api/v1/auth/login", json={"login": "fxadmin", "password": "Correct-Horse-9"})
            assert still.status_code == 200, still.text
            changed = await client.post(
                "/api/v1/auth/reset",
                json={"email": "fxadmin@example.com", "code": code, "new_password": "Correct-Horse-8"},
            )
            assert changed.status_code == 200, changed.text
            reused = await client.post(
                "/api/v1/auth/reset",
                json={"email": "fxadmin@example.com", "code": code, "new_password": "Correct-Horse-7"},
            )
            assert reused.status_code == 401
            old = await client.post("/api/v1/auth/login", json={"login": "fxadmin@example.com", "password": "Correct-Horse-9"})
            assert old.status_code == 401
            fresh = await client.post("/api/v1/auth/login", json={"login": "fxadmin@example.com", "password": "Correct-Horse-8"})
            assert fresh.status_code == 200, fresh.text
    finally:
        app.state.mailer = None
        await _wipe()


@pytest.mark.asyncio
async def test_move_and_archive_cannot_leave_an_active_child_under_an_archived_parent() -> None:
    await _wipe()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
        credentials = {"login": "fxadmin", "password": "Correct-Horse-9"}
        created = await client.post(
            "/api/v1/auth/bootstrap",
            headers={"X-Bootstrap-Token": "integration-bootstrap-token"},
            json={**credentials, "email": "fxadmin@example.com", "display_name": "FactoriX", "tenant_code": "primary"},
        )
        assert created.status_code == 201, created.text
        login = await client.post("/api/v1/auth/login", json=credentials)
        assert login.status_code == 200, login.text
        client.headers["X-CSRF-Token"] = client.cookies["fx_csrf"]
        site = await client.post("/api/v1/sites", json={"code": "Plant", "name": "Plant", "timezone": "UTC"})
        assert site.status_code == 201, site.text

        async def create(kind, code):
            response = await client.post(
                "/api/v1/resources",
                json={"type_key": kind, "name": code, "code": code, "site_id": site.json()["id"]},
            )
            assert response.status_code == 201, response.text
            return response.json()

        for index in range(4):
            zone = await create("zone", f"Zone-{index}")
            machine = await create("machine", f"Machine-{index}")
            parent_path = f"/api/v1/resources/{zone['id']}"
            child_path = f"/api/v1/resources/{machine['id']}"
            move = client.post(child_path + "/move", json={"parent_id": zone["id"], "version": machine["version"]})
            archive = client.post(parent_path + "/archive", json={})
            operations = (move, archive) if index % 2 else (archive, move)
            responses = await asyncio.gather(*operations)
            assert sorted(r.status_code for r in responses) == [200, 409], [r.text for r in responses]
            parent = (await client.get(parent_path)).json()
            child = (await client.get(child_path)).json()
            assert child["status"] == "ACTIVE"
            assert (child["parent_id"] == zone["id"]) == (parent["status"] == "ACTIVE")


async def _verify_viewer_in_chrome(credentials: dict[str, str]) -> None:
    """Serve the compiled SPA and the same guarded integration database over loopback."""
    import socket

    import uvicorn
    from playwright.async_api import async_playwright, expect

    assert (Path(os.environ["FACTORIX_WEB_DIST"]) / "index.html").is_file()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", access_log=False, log_level="warning"))
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if serving.done():
                        await serving
                        pytest.fail("Loopback server exited during startup")
                    await asyncio.sleep(0.05)

            async with async_playwright() as driver:
                browser = await driver.chromium.launch(channel="chrome")
                try:
                    page = await browser.new_page(base_url=origin)
                    await page.goto("/login")
                    await page.locator("#login-identity").fill(credentials["login"])
                    await page.locator("#login-password").fill(credentials["password"])
                    await page.locator("button[type=submit]").click()
                    await page.locator("main").first.wait_for()
                    await page.locator("#login-password").wait_for(state="hidden")
                    await page.goto("/dashboards")
                    await expect(
                        page.get_by_text(
                            "No dashboards available. Ask a dashboard editor to publish one for your team.",
                            exact=True,
                        )
                    ).to_be_visible()
                    for label in ("Import", "New dashboard"):
                        await expect(page.get_by_role("button", name=label, exact=True)).to_have_count(0)
                    profile = await page.request.get("/api/v1/auth/me")
                    assert (await profile.json())["role"] == "VIEWER"
                    cookies = {item["name"]: item["value"] for item in await page.context.cookies()}
                    denied = await page.request.post(
                        "/api/v1/dashboards",
                        headers={"X-CSRF-Token": cookies["fx_csrf"], "Origin": origin},
                        data={"name": "Denied by role"},
                    )
                    assert denied.status == 403
                    assert (await denied.json())["error"]["code"] == "FORBIDDEN"
                finally:
                    await browser.close()
        finally:
            server.should_exit = True
            await asyncio.wait_for(serving, 10)


@pytest.mark.asyncio
async def test_viewer_tracks_leaf_visibility_without_write_access_and_loses_session_on_role_change() -> None:
    """Exercise real cookies, CSRF, role checks and catalog visibility on the isolated database."""
    await _wipe()
    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="http://localhost/api/v1/") as admin,
        AsyncClient(transport=transport, base_url="http://localhost/api/v1/") as viewer,
    ):
        owner = {"login": "fxadmin", "password": "Correct-Horse-9"}
        reader = {"login": "fxreader", "password": "Reader-Horse-9"}
        created = await admin.post(
            "auth/bootstrap",
            headers={"X-Bootstrap-Token": "integration-bootstrap-token"},
            json={**owner, "email": "fxadmin@example.com", "display_name": "FactoriX", "tenant_code": "primary"},
        )
        assert created.status_code == 201
        assert (await admin.post("auth/login", json=owner)).status_code == 200
        admin.headers["X-CSRF-Token"] = admin.cookies["fx_csrf"]
        account = await admin.post(
            "admin/users", json={**reader, "email": "fxreader@example.com", "role": "VIEWER"},
        )
        assert account.status_code == 201
        assert (await viewer.post("auth/login", json=reader)).status_code == 200
        viewer.headers["X-CSRF-Token"] = viewer.cookies["fx_csrf"]
        profile = (await viewer.get("auth/me")).json()
        assert profile["role"] == "VIEWER"
        assert "metadata.read" in profile["permissions"]
        assert "config.write" not in profile["permissions"]
        if os.environ.get("FACTORIX_TEST_VIEWER_CHROME") == "1":
            await _verify_viewer_in_chrome(reader)

        site = await admin.post("sites", json={"code": "Plant", "name": "Plant", "timezone": "UTC"})
        assert site.status_code == 201
        leaf = await admin.post(
            "resources",
            json={"type_key": "machine", "code": "Pump-1", "name": "Pump", "site_id": site.json()["id"]},
        )
        assert leaf.status_code == 201
        key = leaf.json()["id"]
        path = f"resources/{key}"
        zone = await admin.post(
            "resources", json={"type_key": "zone", "code": "Zone", "name": "Zone", "site_id": site.json()["id"]},
        )
        assert zone.status_code == 201
        renamed = await admin.patch(path, json={"name": "Renamed pump", "version": leaf.json()["version"]})
        assert renamed.status_code == 200, renamed.text
        moved = await admin.post(
            path + "/move", json={"parent_id": zone.json()["id"], "version": renamed.json()["version"]},
        )
        assert moved.status_code == 200, moved.text
        impact = await admin.get(path + "/archive-impact")
        assert impact.status_code == 200, impact.text

        async def visible(view: str) -> list[str]:
            response = await viewer.get("resources", params={"view": view, "q": "Pump-1"})
            assert response.status_code == 200
            return [item["id"] for item in response.json()["items"]]

        assert await visible("all") == [key]
        for operation in ("archive", "restore"):
            denied = await viewer.post(f"{path}/{operation}", json={})
            assert denied.status_code == 403
            assert denied.json()["error"]["code"] == "FORBIDDEN"
            assert (await admin.post(f"{path}/{operation}", json={})).status_code == 200
            archived = operation == "archive"
            assert await visible("all") == ([] if archived else [key])
            assert await visible("archived") == ([key] if archived else [])

        restored = (await viewer.get(path)).json()
        assert restored["id"] == key
        assert restored["parent_id"] == zone.json()["id"]
        assert restored["name"] == "Renamed pump"

        changed = await admin.patch(f"admin/users/{account.json()['id']}", json={"role": "AUDITOR"})
        assert changed.status_code == 200
        assert (await viewer.get("auth/me")).status_code == 401
        assert (await viewer.get(path)).status_code == 401
        assert (await viewer.post("auth/login", json=reader)).status_code == 200
        assert (await viewer.get("auth/me")).json()["role"] == "AUDITOR"
        assert (await viewer.get(path)).status_code == 403
        assert (await admin.get(path)).json()["status"] == "ACTIVE"
