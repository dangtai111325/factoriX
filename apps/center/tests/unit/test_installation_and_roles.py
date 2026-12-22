"""Phase 1 Gate G1 unit & HTTP tests: installation singleton, capabilities, TLS identity, role guards."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from factorix.application.installation import (
    ALL_CAPABILITIES,
    InstallationSettingsIn,
    InstallationSetupIn,
    capabilities_for_role,
    ensure_tls_identity,
    read_tls_fingerprint,
    setup_installation,
    update_settings,
)
from factorix.application.installation.service import (
    validate_advertised_endpoint,
    validate_display_name,
    validate_role,
    validate_timezone,
)
from factorix.platform.errors import AppError


def test_capabilities_matrix_matches_edge_and_center() -> None:
    edge = capabilities_for_role("EDGE")
    center = capabilities_for_role("CENTER")
    assert set(edge) == set(ALL_CAPABILITIES)
    assert set(center) == set(ALL_CAPABILITIES)

    assert edge["can_collect_ot"] is True
    assert edge["can_manage_local_resources"] is True
    assert edge["can_pair_as_edge"] is True
    assert edge["can_manage_fleet"] is False
    assert edge["can_manage_enterprise_resources"] is False
    assert edge["can_view_mirrors"] is False

    assert center["can_collect_ot"] is False
    assert center["can_manage_local_resources"] is False
    assert center["can_pair_as_edge"] is False
    assert center["can_manage_fleet"] is True
    assert center["can_manage_enterprise_resources"] is True
    assert center["can_view_mirrors"] is True
    assert center["can_execute_owned_models"] is True
    assert center["can_manage_local_storage"] is True

    with pytest.raises(AppError) as exc:
        capabilities_for_role("HYBRID")
    assert exc.value.status == 422 and exc.value.code == "INVALID_ROLE"


def test_installation_validators() -> None:
    assert validate_role(" center ") == "CENTER"
    assert validate_display_name("  Line 1 Edge  ") == "Line 1 Edge"
    for bad in ("", "   ", "x" * 101, "line\x00one"):
        with pytest.raises(AppError) as exc:
            validate_display_name(bad)
        assert exc.value.status == 422 and exc.value.code == "INVALID_DISPLAY_NAME"

    assert validate_timezone("Asia/Ho_Chi_Minh") == "Asia/Ho_Chi_Minh"
    with pytest.raises(AppError) as exc:
        validate_timezone("Mars/Olympus_Mons")
    assert exc.value.status == 422 and exc.value.code == "INVALID_TIMEZONE"

    assert validate_advertised_endpoint(None) is None
    assert validate_advertised_endpoint(" https://center.lan:8443/ ") == "https://center.lan:8443"
    for bad_url in (
        "http://center.lan:8080",
        "https://user:pass@center.lan:8443",
        "https://center.lan:8443?x=1",
        "https://center.lan:8443#frag",
    ):
        with pytest.raises(AppError) as exc:
            validate_advertised_endpoint(bad_url)
        assert exc.value.status == 422 and exc.value.code == "INVALID_ENDPOINT"


def test_tls_identity_is_persistent_and_has_sha256_fingerprint(tmp_path: Path) -> None:
    inst_id = str(uuid4())
    cert1, key1, fp1 = ensure_tls_identity(tmp_path, inst_id)
    assert cert1.is_file() and key1.is_file()
    assert len(fp1) == 64 and all(c in "0123456789abcdef" for c in fp1)
    assert read_tls_fingerprint(tmp_path) == fp1

    cert_bytes = cert1.read_bytes()
    cert2, key2, fp2 = ensure_tls_identity(tmp_path, inst_id)
    assert cert2 == cert1 and key2 == key1 and fp2 == fp1
    assert cert2.read_bytes() == cert_bytes


def test_settings_patch_rejects_role_and_installation_id() -> None:
    with pytest.raises(ValidationError):
        InstallationSettingsIn.model_validate({"expected_version": 1, "role": "CENTER"})
    with pytest.raises(ValidationError):
        InstallationSettingsIn.model_validate({"expected_version": 1, "installation_id": str(uuid4())})


async def test_setup_installation_atomic_and_idempotent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from factorix.application.installation import service as svc

    store: dict[str, Any] = {"row": None, "audits": []}
    now = datetime.now(timezone.utc)
    boot_tenant = uuid4()
    boot_admin = uuid4()

    async def fake_bootstrap(_s: Any, _b: Any, *, actor_ip_note: str) -> dict[str, Any]:
        del actor_ip_note
        if store["row"] is not None:
            raise AppError(409, "ADMIN_EXISTS", "Already exists")
        return {"tenant_id": str(boot_tenant), "admin_id": str(boot_admin), "login": "admin", "email": "a@example.com"}

    async def fake_fetch_one(_s: Any, sql: str, params: dict[str, Any]) -> dict[str, Any] | None:
        if "SELECT * FROM installation_profile" in sql:
            return store["row"]
        if "INSERT INTO installation_profile" in sql:
            store["row"] = {
                "singleton_id": 1,
                "installation_id": params["installation_id"],
                "role": params["role"],
                "display_name": params["display_name"],
                "timezone": params["timezone"],
                "advertised_endpoint": params["advertised_endpoint"],
                "tls_fingerprint": params["tls_fingerprint"],
                "schema_version": 1,
                "version": 1,
                "idempotency_key": params["idempotency_key"],
                "setup_payload_hash": params["setup_payload_hash"],
                "initialized_at": now,
                "updated_at": now,
            }
            return store["row"]
        return None

    async def fake_audit(_s: Any, **kwargs: Any) -> None:
        store["audits"].append(kwargs)

    monkeypatch.setattr(svc, "bootstrap_admin", fake_bootstrap)
    monkeypatch.setattr(svc, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(svc, "audit", fake_audit)

    payload = InstallationSetupIn(
        role="CENTER",
        display_name="HQ Center",
        timezone="Asia/Ho_Chi_Minh",
        advertised_endpoint="https://hq.local:8443",
        idempotency_key="setup-key-1",
        admin={
            "login": "admin",
            "email": "admin@example.com",
            "password": "StrongPassword!123",
            "full_name": "HQ Admin",
            "locale": "en",
        },
    )

    created = await setup_installation(SimpleNamespace(), payload, data_dir=tmp_path)
    assert created["role"] == "CENTER"
    assert created["capabilities"]["can_manage_fleet"] is True
    assert created["capabilities"]["can_collect_ot"] is False
    assert created["tls_fingerprint"] and len(created["tls_fingerprint"]) == 64
    assert len(store["audits"]) == 1 and store["audits"][0]["event_type"] == "INSTALLATION_SETUP"

    # Identical idempotent retry succeeds without error
    retried = await setup_installation(SimpleNamespace(), payload, data_dir=tmp_path)
    assert retried["installation_id"] == created["installation_id"]

    # Conflicting re-setup raises 409 ALREADY_INITIALIZED
    conflict_payload = payload.model_copy(update={"role": "EDGE", "idempotency_key": "setup-key-2"})
    with pytest.raises(AppError) as exc:
        await setup_installation(SimpleNamespace(), conflict_payload, data_dir=tmp_path)
    assert exc.value.status == 409 and exc.value.code == "ALREADY_INITIALIZED"


async def test_update_settings_optimistic_lock(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from factorix.application.installation import service as svc

    now = datetime.now(timezone.utc)
    inst_id = uuid4()
    row = {
        "singleton_id": 1,
        "installation_id": inst_id,
        "role": "EDGE",
        "display_name": "Line 1",
        "timezone": "UTC",
        "advertised_endpoint": None,
        "tls_fingerprint": None,
        "schema_version": 1,
        "version": 2,
        "initialized_at": now,
        "updated_at": now,
    }

    async def fake_fetch_one(_s: Any, sql: str, params: dict[str, Any]) -> dict[str, Any] | None:
        if "SELECT * FROM installation_profile" in sql:
            return row
        if "UPDATE installation_profile" in sql:
            if params["expected_version"] != row["version"]:
                return None
            row["display_name"] = params["display_name"]
            row["version"] += 1
            return row
        return None

    monkeypatch.setattr(svc, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(svc, "audit", AsyncMock())

    with pytest.raises(AppError) as conflict:
        await update_settings(
            SimpleNamespace(),
            tenant_id=uuid4(),
            actor_id=uuid4(),
            body=InstallationSettingsIn(expected_version=1, display_name="Line 2"),
            data_dir=tmp_path,
        )
    assert conflict.value.status == 409 and conflict.value.code == "VERSION_CONFLICT"

    updated = await update_settings(
        SimpleNamespace(),
        tenant_id=uuid4(),
        actor_id=uuid4(),
        body=InstallationSettingsIn(expected_version=2, display_name="Line 2"),
        data_dir=tmp_path,
    )
    assert updated["display_name"] == "Line 2" and updated["version"] == 3


async def test_http_installation_routes_and_center_ot_denial(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from factorix.application.installation import service as svc
    from factorix.transport import app as A
    from factorix.transport.http import deps as D
    from factorix.transport.http.routers import probes as P

    now = datetime.now(timezone.utc)
    state: dict[str, Any] = {
        "role": "CENTER",
        "initialized": False,
        "inst_id": uuid4(),
    }

    class _Nested:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *_a: Any) -> None:
            return None

    fake_session = SimpleNamespace(begin_nested=lambda: _Nested(), commit=AsyncMock(), rollback=AsyncMock())

    async def fake_db() -> Any:
        yield fake_session

    async def fake_admin() -> dict[str, Any]:
        return {
            "tenant_id": str(uuid4()),
            "admin_id": str(uuid4()),
            "login": "admin",
            "session_id": str(uuid4()),
            "csrf_hash": "ok",
        }

    async def fake_get_profile(_s: Any) -> dict[str, Any] | None:
        if not state["initialized"]:
            return None
        return {
            "singleton_id": 1,
            "installation_id": state["inst_id"],
            "role": state["role"],
            "display_name": "Test Node",
            "timezone": "UTC",
            "advertised_endpoint": None,
            "tls_fingerprint": "a" * 64,
            "schema_version": 1,
            "version": 1,
            "initialized_at": now,
            "updated_at": now,
        }

    async def fake_public_status(_s: Any) -> dict[str, Any]:
        return {"initialized": state["initialized"], "setup_required": not state["initialized"]}

    async def fake_probe_fetch_one(_s: Any, sql: str, _p: Any) -> dict[str, Any] | None:
        if "installation_profile" in sql:
            return {"role": state["role"], "installation_id": state["inst_id"]} if state["initialized"] else None
        return {"ok": 1}

    monkeypatch.setitem(A.app.dependency_overrides, A.db_session, fake_db)
    monkeypatch.setitem(A.app.dependency_overrides, D.db_session, fake_db)
    monkeypatch.setitem(A.app.dependency_overrides, A.admin, fake_admin)
    monkeypatch.setitem(A.app.dependency_overrides, D.admin, fake_admin)

    monkeypatch.setattr(svc, "get_profile", fake_get_profile)
    monkeypatch.setattr(svc, "audit", AsyncMock())
    from factorix.transport.http.routers import installation as inst_router

    monkeypatch.setattr(inst_router, "get_public_status", fake_public_status)
    monkeypatch.setattr(P, "fetch_one", fake_probe_fetch_one)
    monkeypatch.setattr(P, "_settings", lambda: SimpleNamespace(appliance=True, collector_mode="acquisition", tdengine_dsn="ws://td"))

    async with AsyncClient(transport=ASGITransport(app=A.app), base_url="http://test") as client:
        # Unauthenticated before setup
        r0 = await client.get("/api/v1/installation")
        assert r0.status_code == 200 and r0.json() == {"initialized": False, "setup_required": True}

        # Pre-setup readiness succeeds without local OT workers
        r_pre = await client.get("/health/ready?verbose=1")
        assert r_pre.status_code == 200 and r_pre.json()["initialized"] is False

        # Center initialized -> health ready stays 200 without local OT workers, OT mutations return 403 ROLE_NOT_SUPPORTED
        state["initialized"] = True
        state["role"] = "CENTER"
        r_center = await client.get("/health/ready?verbose=1")
        assert r_center.status_code == 200 and r_center.json()["role"] == "CENTER"

        for method, path, body in (
            ("POST", "/api/v1/connections", {"name": "plc", "protocol": "modbus", "site_id": str(uuid4()), "config_json": {}}),
            ("POST", "/api/v1/signals/bulk", {"resource_id": str(uuid4()), "items": []}),
            ("POST", "/api/v1/mappings/validate", {"raw_type": "float", "target_type": "float64", "transforms": []}),
        ):
            denied = await client.request(method, path, json=body)
            assert denied.status_code == 403
            assert denied.json()["error"]["code"] == "ROLE_NOT_SUPPORTED"

        # Authenticated /api/v1/installation returns full capabilities
        monkeypatch.setattr(inst_router.identity, "touch_me", AsyncMock(return_value={"login": "admin"}))
        monkeypatch.setattr(inst_router, "principal_from_token", AsyncMock(return_value={"admin_id": str(uuid4())}))
        client.cookies.set("fx_session", "valid")
        r_auth = await client.get("/api/v1/installation")
        assert r_auth.status_code == 200
        assert r_auth.json()["role"] == "CENTER"
        assert r_auth.json()["capabilities"]["can_manage_fleet"] is True
        assert "private" not in r_auth.text.lower()


def test_manager_first_run_proof_interop_and_bounds():
    from factorix.transport.http.routers.installation import _valid_first_run_proof

    key = "synthetic-setup-test-key"
    origin = "http://127.0.0.1:18980"
    proof = "v1.1770000000.0123456789abcdef0123456789abcdef.6f44a93a4c5a300043ec52685bde47dff68980edc673d2ed856ae30397d88e40"
    assert _valid_first_run_proof(proof, key, origin, 1770000000)
    assert _valid_first_run_proof(proof, key, origin, 1770000900)
    assert not _valid_first_run_proof(proof, key, origin, 1770000901)
    assert not _valid_first_run_proof(proof, key, origin, 1769999969)
    assert not _valid_first_run_proof(proof, key, "http://127.0.0.1:18982", 1770000000)
    assert not _valid_first_run_proof(proof, key, "http://192.0.2.10:18980", 1770000000)
    assert not _valid_first_run_proof(proof, "wrong", origin, 1770000000)
    assert not _valid_first_run_proof(proof, "", origin, 1770000000)
    assert not _valid_first_run_proof(proof + "\n", key, origin, 1770000000)
    assert not _valid_first_run_proof("", key, origin, 1770000000)


async def test_installation_route_accepts_only_authorized_first_run_handoff(monkeypatch):
    from starlette.requests import Request
    from factorix.transport.http.routers import installation as route

    origin = "http://127.0.0.1:18980"
    proof = "v1.1770000000.0123456789abcdef0123456789abcdef."
    import hmac
    nonce = "0123456789abcdef0123456789abcdef"
    key = "synthetic-setup-test-key"
    proof += hmac.digest(key.encode(), f"factorix-first-run-v1\n1770000000\n{nonce}\n{origin}".encode(), "sha256").hex()
    monkeypatch.setattr(route, "time", SimpleNamespace(time=lambda: 1770000000))
    monkeypatch.setattr(route, "_settings", lambda: SimpleNamespace(
        environment="production", web_origin=origin, bootstrap_token=key, data_dir=None,
    ))
    init = AsyncMock(return_value={"initialized": True})
    commit = AsyncMock()
    monkeypatch.setattr(route, "setup_installation", init)
    monkeypatch.setattr(route, "_commit_now", commit)
    payload = object()
    session = object()
    name = b"x-factorix-setup-handoff"
    valid = (name, proof.encode())
    for headers in ([], [(name, b"invalid")], [valid, valid], [valid, (b"x-bootstrap-token", key.encode())]):
        with pytest.raises(AppError):
            await route.setup(Request({"type": "http", "headers": headers}), payload, session)
    init.assert_not_awaited()
    commit.assert_not_awaited()
    assert await route.setup(Request({"type": "http", "headers": [valid]}), payload, session) == {"initialized": True}
    init.assert_awaited_once_with(session, payload, data_dir=None)
    commit.assert_awaited_once_with(session)


def test_permanent_delete_gate_explicit_setting(monkeypatch):
    from types import SimpleNamespace
    from factorix.platform import settings, permissions
    from factorix.platform.errors import AppError
    monkeypatch.setattr(settings,"get_settings",lambda:SimpleNamespace(permanent_delete_enabled=False))
    with pytest.raises(AppError) as exc:
        permissions.require_permanent_delete()
    assert exc.value.code == "DELETE_UNAVAILABLE"
    monkeypatch.setattr(settings,"get_settings",lambda:SimpleNamespace(permanent_delete_enabled=True))
    permissions.require_permanent_delete()
