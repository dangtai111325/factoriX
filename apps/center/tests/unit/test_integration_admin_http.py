"""Isolated HTTP contracts. No appliance, database, peer or external requests."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from factorix.application.integration_access import IntegrationAccess
from factorix.platform.errors import AppError
from factorix.platform.http import json_error
from factorix.transport.http import deps
from factorix.transport.http.integration_transport import require_protected_transport
from factorix.transport.http.routers import integrations as routes

from test_integration_access import CENTER, EXPIRY, NOW, SCOPE, TENANT, MemoryRepository

BASE = "/api/v1/integrations"
APPS = BASE + "/applications"
QUERY = BASE + "/explorer/query"
NEW = {"name": "MES", "description": "Factory", "scope": SCOPE.to_dict(), "expires_at": EXPIRY.isoformat()}


class Repository(MemoryRepository):
    role = "CENTER"

    async def get_application_for_update(self, application_id):
        return await self.get_application(application_id)

    async def list_applications(self):
        return list(self.apps.values())

    async def list_credentials(self, application_id):
        return [key for key in reversed(self.keys.values()) if key.application_id == application_id]


@pytest.fixture
def setup(monkeypatch):
    from fastapi.exceptions import RequestValidationError
    from factorix.transport.app import request_context, request_validation_error

    app = FastAPI()
    app.middleware("http")(request_context)
    app.add_exception_handler(RequestValidationError, request_validation_error)
    routes.router.register(app)
    session = MagicMock()
    session.commit = AsyncMock()
    repo = Repository()
    access = IntegrationAccess(repo, TENANT, CENTER, lambda: NOW)
    actor = uuid4()
    identity = {"tenant_id": TENANT, "admin_id": actor, "role": "ADMINISTRATOR", "is_admin": True}
    audit = AsyncMock()
    available = AsyncMock(return_value=True)
    monkeypatch.setattr(routes, "access_for_admin", AsyncMock(return_value=access))
    monkeypatch.setattr(routes, "audit", audit)
    monkeypatch.setattr(routes, "_commit_now", AsyncMock())
    monkeypatch.setattr(routes.SignalReader, "grants_available", available)

    async def db():
        yield session

    async def admin():
        return identity

    @app.exception_handler(AppError)
    async def error(request, exc):
        return json_error(exc.status, exc.code, exc.message)

    app.dependency_overrides[deps.db_session] = db
    app.dependency_overrides[deps.admin] = admin
    with TestClient(app, base_url="https://admin.example") as client:
        yield SimpleNamespace(client=client, repo=repo, identity=identity, audit=audit, available=available)


@pytest.mark.parametrize("role,flag", [("VIEWER", True), ("ADMINISTRATOR", False), (None, True)])
def test_admin_gate_precedes_access_and_dispatch(setup, role, flag):
    setup.identity.update(role=role, is_admin=flag)
    for method, path, body in (
        ("GET", APPS, None), ("GET", BASE + "/grants", None), ("POST", APPS, NEW),
        ("POST", QUERY, {"application_id": str(uuid4()), "method": "GET", "path": "/info"}),
    ):
        assert setup.client.request(method, path, json=body).status_code == 403
    routes.access_for_admin.assert_not_awaited()
    setup.audit.assert_not_awaited()


def test_application_and_key_lifecycle_reveal_only_on_issue(setup):
    client = setup.client
    response = client.post(APPS, json=NEW)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    token = response.json()["token"]
    app = response.json()["application"]
    path = APPS + "/" + app["id"]
    key = app["credentials"][0]
    assert key["prefix"] == token.split(".")[0]
    assert set(key) == {"id", "prefix", "issued_at", "expires_at", "last_used_at", "revoked_at"}
    listing = client.get(APPS)
    assert listing.json() == {"items": [app]}
    assert token not in listing.text
    assert "verifier" not in listing.text
    assert listing.headers["cache-control"] == "private, no-store"
    rotate = client.post(path + "/keys/" + key["id"] + "/rotate", json={"expires_at": EXPIRY.isoformat()})
    assert rotate.status_code == 200
    new = rotate.json()
    assert token != new["token"]
    assert new["application"]["credentials"][1]["revoked_at"]
    new_key = new["application"]["credentials"][0]
    revoked = client.post(path + "/keys/" + new_key["id"] + "/revoke", json={})
    assert revoked.status_code == 200
    assert revoked.json()["credentials"][0]["revoked_at"]
    issued = client.post(path + "/keys", json={"expires_at": EXPIRY.isoformat()})
    assert issued.status_code == 200
    assert issued.json()["token"] not in client.get(APPS).text
    assert all(secret not in repr(setup.audit.await_args_list) for secret in (token, new["token"], issued.json()["token"]))
    for call in setup.audit.await_args_list:
        assert call.kwargs["actor_id"] == setup.identity["admin_id"]
        assert str(call.kwargs["entity_id"]) == app["id"]
        assert call.kwargs["tenant_id"] == TENANT


def test_revision_and_scope_checks_precede_writes(setup):
    client = setup.client
    setup.available.return_value = False
    assert client.post(APPS, json=NEW).status_code == 422
    assert not setup.repo.apps
    assert setup.audit.await_args.kwargs["event_type"].endswith("_FAILED")
    setup.available.return_value = True
    assert client.post(APPS, json={**NEW, "scope": {**NEW["scope"], "permissions": ["models.read"]}}).status_code == 422
    assert client.post(APPS, json={**NEW, "expires_at": "2027-01-01T00:00:00"}).status_code == 422
    app = client.post(APPS, json=NEW).json()["application"]
    path = APPS + "/" + app["id"]
    changed = client.put(path + "/scope", json={"scope": NEW["scope"], "scope_revision": 1})
    assert changed.json()["scope_revision"] == 2
    stale = client.put(path + "/enabled", json={"enabled": False, "scope_revision": 1})
    assert stale.status_code == 409
    assert client.get(APPS).json()["items"][0]["enabled"]
    assert client.put(path + "/enabled", json={"enabled": "false", "scope_revision": 2}).status_code == 422
    setup.available.return_value = False
    assert client.post(path + "/keys", json={"expires_at": EXPIRY.isoformat()}).status_code == 422
    disabled = client.put(path + "/enabled", json={"enabled": False, "scope_revision": 2})
    assert disabled.json()["credentials"][0]["revoked_at"] is not None
    assert client.put(path + "/enabled", json={"enabled": True, "scope_revision": 3}).status_code == 422


def test_explorer_uses_current_key_and_real_read_only_dispatch(setup):
    client = setup.client
    app = client.post(APPS, json=NEW).json()["application"]
    request = {"application_id": app["id"], "method": "GET", "path": "/info"}
    response = client.post(QUERY, json=request)
    assert response.status_code == 200
    assert response.json()["capabilities"] == ["values.read"]
    assert response.json()["write"] is False
    assert client.get(BASE + "/explorer/info").json()["role"] == "CENTER"
    assert "/points/latest" in client.get(BASE + "/explorer/openapi.json").json()["paths"]
    for extra in ({"path": "/api/v1/admin/users"}, {"method": "DELETE"}, {"path": "//remote"},
                  {"path": "/points/latest", "body": {}}, {"token": "invalid"}):
        assert client.post(QUERY, json={**request, **extra}).status_code in {404, 422}
    setup.repo.keys.clear()
    assert client.post(QUERY, json=request).status_code == 403


def test_explorer_does_not_return_data_if_access_changes_during_read(setup, monkeypatch):
    client = setup.client
    app = client.post(APPS, json=NEW).json()["application"]

    async def revoke_during_read(session, access, principal, *args):
        await access.revoke(principal.application_id, principal.key_id)
        return {"value": "withheld"}

    monkeypatch.setattr(routes.data_api_v1, "preview", revoke_during_read)
    response = client.post(QUERY, json={"application_id": app["id"], "method": "GET", "path": "/info"})
    assert response.status_code == 401
    assert "withheld" not in response.text


@pytest.mark.parametrize(("host", "peer", "scheme", "relays", "allowed"), [
    ("admin.example", "192.0.2.1", "https", "", True),
    ("admin.example", "127.0.0.1", "http", "", False),
    ("localhost", "127.0.0.1", "http", "", True),
    ("127.0.0.1", "192.0.2.1", "http", "", False),
    ("site.localhost", "::1", "http", "", True),
    ("localhost", "192.0.2.1", "http", "192.0.2.1,2001:db8::1", True),
    ("localhost", "2001:db8::1", "http", "192.0.2.1,2001:db8::1", True),
    ("localhost", "192.0.2.2", "http", "192.0.2.1", False),
    ("localhost", "192.0.2.1", "http", "192.0.2.1,0.0.0.0/0", False),
    ("localhost.evil.example", "127.0.0.1", "http", "127.0.0.1", False),
    ("localhost", "192.0.2.1", "http", "192.0.2.1,", False),
])
def test_transport_ignores_forwarded_headers(monkeypatch, host, peer, scheme, relays, allowed):
    monkeypatch.setenv("FACTORIX_INTEGRATION_LOOPBACK_RELAYS", relays)
    request = Request({
        "type": "http", "scheme": scheme, "path": "/", "client": (peer, 1234), "server": ("localhost", 8080),
        "headers": [(b"host", host.encode()), (b"x-forwarded-for", b"127.0.0.1"), (b"x-forwarded-proto", b"https")],
    })
    if allowed:
        require_protected_transport(request)
    else:
        with pytest.raises(AppError) as error:
            require_protected_transport(request)
        assert error.value.code == "HTTPS_REQUIRED"


def test_http_over_lan_never_reveals_new_credential(setup):
    response = setup.client.post("http://admin.example" + APPS, json=NEW)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "HTTPS_REQUIRED"
    assert not setup.repo.keys

def test_malformed_body_and_untrusted_header_are_not_reflected(setup):
    marker = "never-echo-a-secret"
    response = setup.client.post(APPS, json={"secret": marker}, headers={"X-Correlation-ID": marker})
    assert response.status_code == 422
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-correlation-id"] == response.json()["error"]["correlation_id"]
    assert marker not in response.text
    assert marker not in str(response.headers)
