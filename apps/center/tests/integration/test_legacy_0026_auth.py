"""Real PostgreSQL compatibility proof for explicit legacy 0026 verify mode.

Opt in only in an isolated disposable runner with:
  FACTORIX_LEGACY_0026_TEST_DB=1
  FACTORIX_LEGACY_TEST_EXPECTED_HEAD=0026_archive_retention|0027_rbac_roles
  exact explicit legacy triplet, FACTORIX_ENVIRONMENT=test, destructive-test guard,
  and an authorized disposable *_test PostgreSQL alias as FACTORIX_DATABASE_URL.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from urllib.parse import unquote, urlparse
from uuid import uuid4

import asyncpg
import pytest

_ACTIVATED = os.environ.get("FACTORIX_LEGACY_0026_TEST_DB") == "1"
pytestmark = pytest.mark.skipif(
    not _ACTIVATED,
    reason="legacy 0026 integration requires an explicit disposable database",
)

_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "postgres-test", "factorix-pg-test"}
_ALLOWED_DBS = {"factorix_test", "factorix_ci", "test_db"}
_LEGACY_ENV = {
    "FACTORIX_SECURITY_PROFILE": "legacy",
    "FACTORIX_SCHEMA_MODE": "verify",
    "FACTORIX_LEGACY_SCHEMA_HEAD": "0026_archive_retention",
}


def _assert_disposable_target(environ: Mapping[str, str] | None = None) -> None:
    env = os.environ if environ is None else environ
    if env.get("FACTORIX_ENABLE_DESTRUCTIVE_TESTS") != "YES_I_USE_EPHEMERAL_DB":
        raise RuntimeError("Legacy integration guard missing for explicit disposable database.")
    if env.get("FACTORIX_ENVIRONMENT") != "test":
        raise RuntimeError("Legacy integration guard requires FACTORIX_ENVIRONMENT=test.")
    if env.get("FACTORIX_LEGACY_0026_TEST_DB") != "1":
        raise RuntimeError("Legacy integration guard requires FACTORIX_LEGACY_0026_TEST_DB=1.")
    for name, expected in _LEGACY_ENV.items():
        if env.get(name) != expected:
            raise RuntimeError(f"Legacy integration guard requires {name}={expected}.")
    parsed = urlparse(env.get("FACTORIX_DATABASE_URL", ""))
    host = (parsed.hostname or "").lower()
    db = unquote(parsed.path.lstrip("/")).lower()
    if (
        parsed.scheme != "postgresql+asyncpg"
        or parsed.query
        or parsed.fragment
        or not parsed.username
        or not parsed.password
        or host not in _ALLOWED_HOSTS
        or (db not in _ALLOWED_DBS and not db.endswith(("_test", "-test")))
    ):
        raise RuntimeError("Legacy integration guard refused: target is not an authorized disposable test database.")
    if env.get("FACTORIX_LEGACY_TEST_EXPECTED_HEAD") not in {"0026_archive_retention", "0027_rbac_roles"}:
        raise RuntimeError("Legacy integration guard requires an exact expected schema head.")


if _ACTIVATED:
    _assert_disposable_target()

from factorix.platform import schema_guard as SG
from factorix.platform.db import to_asyncpg_dsn


def _plain_dsn() -> str:
    return to_asyncpg_dsn(os.environ["FACTORIX_DATABASE_URL"])


def _db_observation() -> tuple[str, bool, list[tuple[str, str]]]:
    async def read() -> tuple[str, bool, list[tuple[str, str]]]:
        conn = await asyncpg.connect(_plain_dsn())
        try:
            head = await conn.fetchval("SELECT version_num FROM alembic_version")
            role_col = await conn.fetchval(
                "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'admin_accounts' AND column_name = 'role')"
            )
            columns = [
                (row["table_name"], row["column_name"])
                for row in await conn.fetch(
                    "SELECT table_name, column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' ORDER BY table_name, ordinal_position"
                )
            ]
            return str(head), bool(role_col), columns
        finally:
            await conn.close()

    return asyncio.run(read())


def _latest_session_revoked_at() -> object:
    async def read() -> object:
        conn = await asyncpg.connect(_plain_dsn())
        try:
            return await conn.fetchval(
                "SELECT revoked_at FROM sessions ORDER BY created_at DESC LIMIT 1"
            )
        finally:
            await conn.close()

    return asyncio.run(read())


def test_documentation_mode_is_not_enabled_by_default() -> None:
    with pytest.raises(RuntimeError, match="disposable database"):
        _assert_disposable_target({})


def test_explicit_legacy_pin_accepts_only_exact_0026_and_real_legacy_app_flow(
    monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    active_env = dict(os.environ)
    for label, override in (
        ("missing_destructive", {"FACTORIX_ENABLE_DESTRUCTIVE_TESTS": ""}),
        ("wrong_environment", {"FACTORIX_ENVIRONMENT": "production"}),
        ("wrong_profile", {"FACTORIX_SECURITY_PROFILE": "managed"}),
        ("wrong_mode", {"FACTORIX_SCHEMA_MODE": "migrate"}),
        ("wrong_pin", {"FACTORIX_LEGACY_SCHEMA_HEAD": "0027_rbac_roles"}),
        ("bad_host", {"FACTORIX_DATABASE_URL": "postgresql+asyncpg://x:y@production-db:5432/factorix_test"}),
        ("bad_db", {"FACTORIX_DATABASE_URL": "postgresql+asyncpg://x:y@postgres-test:5432/factorix"}),
        ("query_override", {"FACTORIX_DATABASE_URL": active_env["FACTORIX_DATABASE_URL"] + "?host=production"}),
        ("fragment_override", {"FACTORIX_DATABASE_URL": active_env["FACTORIX_DATABASE_URL"] + "#production"}),
        ("missing_password", {"FACTORIX_DATABASE_URL": "postgresql+asyncpg://x@postgres-test:5432/factorix_test"}),
        ("bad_expected", {"FACTORIX_LEGACY_TEST_EXPECTED_HEAD": "0028"}),
    ):
        with pytest.raises(RuntimeError, match="guard|target|expected"):
            _assert_disposable_target({**active_env, **override})
        del label

    expected = os.environ["FACTORIX_LEGACY_TEST_EXPECTED_HEAD"]
    head, has_role, before_columns = _db_observation()
    assert head == expected
    if expected == "0027_rbac_roles":
        assert has_role is True
        with pytest.raises(SG.SchemaIncompatibleError, match="incompatible"):
            SG.verify_schema(dsn=_plain_dsn())
        plain_env = {k: v for k, v in os.environ.items() if k not in _LEGACY_ENV}
        # This intermediate revision is neither the pinned legacy schema nor the current head.
        with pytest.raises(SG.SchemaIncompatibleError, match="incompatible"):
            SG.verify_schema(dsn=_plain_dsn(), environ=plain_env)
        assert _db_observation() == (head, has_role, before_columns)
        return

    assert head == "0026_archive_retention"
    assert has_role is False
    assert SG.verify_schema(dsn=_plain_dsn()) == "0026_archive_retention"

    monkeypatch.setenv("FACTORIX_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FACTORIX_BOOTSTRAP_TOKEN", "integration-bootstrap-token")
    monkeypatch.setenv("FACTORIX_COOKIE_SECURE", "false")
    monkeypatch.setenv("FACTORIX_RUN_BACKGROUND_WORKERS", "false")
    monkeypatch.setenv("FACTORIX_WEB_ORIGIN", "http://localhost:8080")
    from factorix.platform.settings import get_settings

    get_settings.cache_clear()
    import factorix.platform.db as db_module

    monkeypatch.setattr(db_module, "_engine", None)
    monkeypatch.setattr(db_module, "_session_factory", None)

    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from factorix.transport.app import app

    try:
        suffix = uuid4().hex[:8]
        login_name = f"legacy{suffix}"
        password = "Correct-Horse-9"
        with TestClient(app, base_url="http://localhost:8080") as client:
            boot = client.post(
                "/api/v1/auth/bootstrap",
                headers={"X-Bootstrap-Token": "integration-bootstrap-token"},
                json={
                    "login": login_name,
                    "email": f"{login_name}@example.com",
                    "password": password,
                    "display_name": "Synthetic Legacy",
                    "tenant_code": f"legacy-{suffix}",
                },
            )
            assert boot.status_code == 201, boot.text
            bad = client.post("/api/v1/auth/login", json={"login": login_name, "password": "Wrong-Password-9"})
            assert bad.status_code == 401
            signed_in = client.post("/api/v1/auth/login", json={"login": login_name, "password": password})
            assert signed_in.status_code == 200, signed_in.text
            csrf = client.cookies.get("fx_csrf")
            session_token = client.cookies.get("fx_session")
            assert csrf and session_token
            headers = {"X-CSRF-Token": csrf}

            me = client.get("/api/v1/auth/me")
            assert me.status_code == 200, me.text
            assert me.json()["login"] == login_name
            assert me.json()["role"] == "ADMINISTRATOR"
            assert "admin.users" not in me.json()["permissions"]
            status = client.get("/api/v1/auth/status")
            assert status.status_code == 200 and status.json()["user"]["role"] == "ADMINISTRATOR"
            ordinary = client.get("/api/v1/connections")
            assert ordinary.status_code == 200 and ordinary.json() == {"items": []}
            profile = client.get("/api/v1/installation")
            assert profile.status_code == 200 and profile.json()["initialized"] is True

            users = client.get("/api/v1/admin/users")
            assert users.status_code == 503 and users.json()["error"]["code"] == "FEATURE_UNAVAILABLE"
            blocked_write = client.post(
                "/api/v1/admin/users",
                headers=headers,
                json={
                    "login": f"new{suffix}",
                    "email": f"new{suffix}@example.com",
                    "password": password,
                    "role": "VIEWER",
                },
            )
            assert blocked_write.status_code == 503
            assert blocked_write.json()["error"]["code"] == "FEATURE_UNAVAILABLE"

            ws_headers = {"cookie": f"fx_session={session_token}", "origin": "http://localhost:8080"}
            with client.websocket_connect("/stream", headers=ws_headers) as socket:
                socket.send_json({"op": "subscribe_catalog"})
                assert socket.receive_json() == {"type": "catalog_subscribed"}
                socket.send_json({"op": "ping"})
                assert socket.receive_json()["type"] == "pong"

            signed_out = client.post("/api/v1/auth/logout", headers=headers)
            assert signed_out.status_code == 200 and signed_out.json() == {"status": "signed_out"}
            assert client.get("/api/v1/auth/me").status_code == 401
            with client.websocket_connect("/stream", headers=ws_headers) as socket:
                with pytest.raises(WebSocketDisconnect) as closed:
                    socket.receive_json()
                assert closed.value.code == 4401

        after_head, after_role, after_columns = _db_observation()
        assert (after_head, after_role, after_columns) == (head, has_role, before_columns)
        assert _latest_session_revoked_at() is not None
    finally:
        get_settings.cache_clear()
