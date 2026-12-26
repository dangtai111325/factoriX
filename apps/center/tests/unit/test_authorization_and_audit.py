"""G2 authorization/audit tests: role catalog, central HTTP enforcement, scoped WS and user lifecycle."""

from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from starlette.websockets import WebSocketDisconnect

from factorix.modules import common as common_mod
from factorix.modules import identity, storage_designs
from factorix.platform import permissions as P
from factorix.platform.errors import AppError
from factorix.platform.security import hash_token
from factorix.transport import app as app_mod
from factorix.transport.http import deps as deps_mod
from factorix.transport.http.routers import audit as audit_router
from factorix.transport.http.routers import auth as auth_router
from factorix.transport.http.routers import connections as connections_router
from factorix.transport.http.routers import installation as installation_router
from factorix.transport.ws import stream as stream_mod

TENANT = uuid4()
ACTOR = uuid4()
CSRF = "test-csrf-token"
COOKIE = f"{deps_mod.SESSION_COOKIE}=test-session-token"
TEST_SESSION_ID = "a0000000-0000-0000-0000-000000000001"
LEGACY_0026_ENV = {
    "FACTORIX_SECURITY_PROFILE": "legacy",
    "FACTORIX_SCHEMA_MODE": "verify",
    "FACTORIX_LEGACY_SCHEMA_HEAD": "0026_archive_retention",
}


@pytest.fixture(autouse=True)
def _normal_schema_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts in normal/current schema mode unless it opts into legacy compat."""
    for name in ("FACTORIX_SECURITY_PROFILE", "FACTORIX_SCHEMA_MODE", "FACTORIX_LEGACY_SCHEMA_HEAD"):
        monkeypatch.delenv(name, raising=False)


def _enable_legacy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in LEGACY_0026_ENV.items():
        monkeypatch.setenv(name, value)


# --------------------------------------------------------------------------------------------------
# Catalog, mapping, default-deny, scope hooks
# --------------------------------------------------------------------------------------------------


def test_fixed_role_catalog_and_permission_subsets() -> None:
    assert set(P.ROLE_CATALOG) == {"ADMINISTRATOR", "ENGINEER", "OPERATOR", "VIEWER", "AUDITOR"}
    assert P.normalize_role("Administrator") == P.ADMINISTRATOR
    assert P.normalize_role("admin") is None
    assert P.principal_role({}) is None
    assert P.principal_role({"role": "admin"}) is None
    assert P.normalize_role("operator") == P.OPERATOR
    assert P.normalize_role("root") is None
    with pytest.raises(AppError) as exc:
        P.require_role("root")
    assert exc.value.status == 422 and exc.value.code == "INVALID_ROLE"

    assert P.permissions_for_role(P.ADMINISTRATOR) == sorted(P.PERMISSION_CATALOG)
    assert P.has_permission(P.VIEWER, P.METADATA_READ)
    assert P.has_permission(P.VIEWER, P.HISTORY_READ)
    assert P.has_permission(P.VIEWER, P.DASHBOARD_READ)
    assert not P.has_permission(P.VIEWER, P.CONFIG_WRITE)
    assert not P.has_permission(P.VIEWER, P.STORAGE_WRITE)
    assert not P.has_permission(P.VIEWER, P.ADMIN_USERS)
    assert P.has_permission(P.OPERATOR, P.CONNECTIONS_OPERATE)
    assert P.has_permission(P.OPERATOR, P.MODELS_OPERATE)
    assert not P.has_permission(P.OPERATOR, P.CONFIG_WRITE)
    assert not P.has_permission(P.OPERATOR, P.ADMIN_SYSTEM)
    assert P.has_permission(P.ENGINEER, P.CONFIG_WRITE)
    assert P.has_permission(P.ENGINEER, P.DASHBOARD_WRITE)
    assert P.has_permission(P.ENGINEER, P.STORAGE_WRITE)
    assert not P.has_permission(P.ENGINEER, P.ADMIN_USERS)
    assert not P.has_permission(P.ENGINEER, P.AUDIT_READ)
    assert P.permissions_for_role(P.AUDITOR) == [P.AUDIT_READ, P.AUTH_SELF]


def test_route_catalog_covers_every_admin_dependency_route_explicitly() -> None:
    try:
        from fastapi.routing import iter_route_contexts

        routes = [ctx.route for ctx in iter_route_contexts(app_mod.app.routes)]
    except ImportError:
        routes = list(app_mod.app.routes)

    def uses_admin(dep: Any) -> bool:
        if dep is None:
            return False
        if getattr(dep, "call", None) is deps_mod.admin:
            return True
        return any(uses_admin(child) for child in getattr(dep, "dependencies", []) or [])

    pairs: set[tuple[str, str]] = set()
    for route in routes:
        path = getattr(route, "path", None)
        methods = getattr(route, "methods", None)
        if not path or not methods:
            continue
        if not uses_admin(getattr(route, "dependant", None)):
            continue
        for method in methods:
            if method not in {"HEAD", "OPTIONS"}:
                pairs.add((method, path))
    assert pairs
    unmapped = sorted(pair for pair in pairs if P.permission_for_route(*pair) is None)
    assert unmapped == []
    assert set(P.ROUTE_PERMISSIONS) == pairs


def test_representative_route_mapping_and_default_deny() -> None:
    assert P.permission_for_route("GET", "/api/v1/connections") == P.METADATA_READ
    assert P.permission_for_route("POST", "/api/v1/connections/{connection_id}/pause") == P.CONNECTIONS_OPERATE
    assert P.permission_for_route("POST", "/api/v1/connections") == P.CONFIG_WRITE
    assert P.permission_for_route("POST", "/api/v1/admin/users") == P.ADMIN_USERS
    assert P.permission_for_route("POST", "/api/v1/admin/telemetry-reset/execute") == P.ADMIN_SYSTEM
    assert P.permission_for_route("GET", "/api/v1/audit-events") == P.AUDIT_READ
    assert P.permission_for_route("GET", "/api/v1/storage/recording/streams") == P.STORAGE_READ
    assert P.permission_for_route("DELETE", "/api/v1/storage/td/objects/{object_id:path}") == P.STORAGE_WRITE
    assert P.permission_for_route("POST", "/api/v1/definitely-not-mapped") is None

    with pytest.raises(AppError) as unknown:
        P.authorize_request({"role": P.ADMINISTRATOR}, "POST", "/api/v1/definitely-not-mapped")
    assert unknown.value.status == 403 and unknown.value.code == "FORBIDDEN"

    with pytest.raises(AppError) as unknown_role:
        P.authorize_request({"role": "ROOT"}, "GET", "/api/v1/connections")
    assert unknown_role.value.status == 403 and unknown_role.value.code == "FORBIDDEN"

    assert P.authorize_request({"role": P.VIEWER}, "GET", "/api/v1/connections") == P.METADATA_READ
    with pytest.raises(AppError) as viewer_write:
        P.authorize_request({"role": P.VIEWER}, "POST", "/api/v1/connections")
    assert viewer_write.value.status == 403 and viewer_write.value.code == "FORBIDDEN"


def test_resource_scope_hook_can_narrow_a_permission() -> None:
    denied_id = str(uuid4())
    allowed_id = str(uuid4())

    def hook(principal: dict[str, Any], permission: str, context: dict[str, Any]) -> bool:
        del principal, permission
        return context["path_params"].get("signal_id") != denied_id

    P.register_scope_hook(P.METADATA_READ, hook)
    try:
        with pytest.raises(AppError) as exc:
            P.authorize_request(
                {"role": P.VIEWER, "tenant_id": TENANT},
                "GET",
                "/api/v1/signals/{signal_id}/usage",
                path_params={"signal_id": denied_id},
            )
        assert exc.value.status == 403 and exc.value.code == "FORBIDDEN"
        assert (
            P.authorize_request(
                {"role": P.VIEWER, "tenant_id": TENANT},
                "GET",
                "/api/v1/signals/{signal_id}/usage",
                path_params={"signal_id": allowed_id},
            )
            == P.METADATA_READ
        )
    finally:
        P.clear_scope_hooks()


# --------------------------------------------------------------------------------------------------
# Identity lifecycle + audit
# --------------------------------------------------------------------------------------------------


def _user_row(*, role: str = "ADMINISTRATOR", disabled_at: Any = None, user_id: UUID | None = None) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    return {
        "id": user_id or uuid4(),
        "tenant_id": TENANT,
        "login": "bob",
        "email": "bob@example.com",
        "full_name": "Bob Builder",
        "role": role,
        "locale": "en",
        "timezone": "UTC",
        "disabled_at": disabled_at,
        "created_at": now,
    }


async def test_create_admin_user_hashes_password_and_audits(monkeypatch: pytest.MonkeyPatch) -> None:
    executes: list[tuple[str, dict[str, Any]]] = []
    audits: list[dict[str, Any]] = []

    async def fake_fetch_one(_session: Any, sql: str, _params: dict[str, Any]) -> Any:
        if "FROM tenants" in sql and "pg_advisory_xact_lock" in sql:
            return {"id": TENANT}
        assert "admin_accounts" in sql
        return None

    async def fake_execute(_session: Any, sql: str, params: dict[str, Any]) -> None:
        executes.append((sql, params))

    async def fake_audit(_session: Any, **kwargs: Any) -> None:
        audits.append(kwargs)

    monkeypatch.setattr(identity, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(identity, "execute", fake_execute)
    monkeypatch.setattr(identity, "audit", fake_audit)

    body = identity.UserCreateIn(
        login="op1",
        email="op1@example.com",
        password="StrongPassword!123",
        full_name="Operator One",
        role="Operator",
        locale="en",
        timezone="UTC",
    )
    created = await identity.create_admin_user(
        None,  # type: ignore[arg-type]
        tenant_id=TENANT,
        actor_id=ACTOR,
        body=body,
        correlation_id="cid-create",
    )
    assert created["role"] == P.OPERATOR and created["login"] == "op1"
    assert len(executes) == 1
    insert_sql, params = executes[0]
    assert "INSERT INTO admin_accounts" in insert_sql and "role" in insert_sql
    assert params["password_hash"].startswith("$argon2")
    assert "StrongPassword!123" not in json.dumps(params, default=str)
    assert len(audits) == 1
    event = audits[0]
    assert event["event_type"] == "USER_CREATED"
    assert event["actor_id"] == ACTOR and event["tenant_id"] == TENANT
    assert event["entity_id"] == UUID(created["id"])
    assert event["after"] == {"login": "op1", "email": "op1@example.com", "role": P.OPERATOR}
    assert "StrongPassword!123" not in json.dumps(event, default=str)


async def test_create_admin_user_rejects_duplicates_and_invalid_roles(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_fetch_one(_session: Any, sql: str, _params: dict[str, Any]) -> Any:
        if "FROM tenants" in sql and "pg_advisory_xact_lock" in sql:
            return {"id": TENANT}
        if "WHERE login" in sql:
            return {"id": uuid4()}
        return None

    monkeypatch.setattr(identity, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(identity, "execute", lambda *a, **k: None)
    monkeypatch.setattr(identity, "audit", lambda *a, **k: None)

    with pytest.raises(AppError) as invalid_role:
        await identity.create_admin_user(
            None,  # type: ignore[arg-type]
            tenant_id=TENANT,
            actor_id=ACTOR,
            body=identity.UserCreateIn(login="new1", email="new1@example.com", password="StrongPassword!123", role="root"),
            correlation_id="cid",
        )
    assert invalid_role.value.status == 422 and invalid_role.value.code == "INVALID_ROLE"

    with pytest.raises(AppError) as duplicate:
        await identity.create_admin_user(
            None,  # type: ignore[arg-type]
            tenant_id=TENANT,
            actor_id=ACTOR,
            body=identity.UserCreateIn(login="op1", email="op1@example.com", password="StrongPassword!123", role="VIEWER"),
            correlation_id="cid",
        )
    assert duplicate.value.status == 409 and duplicate.value.code == "USER_EXISTS"
    assert any(err.get("path") == "login" for err in duplicate.value.field_errors)


async def test_update_admin_user_role_change_revokes_sessions_and_audits(monkeypatch: pytest.MonkeyPatch) -> None:
    target = _user_row(role=P.ADMINISTRATOR)
    executes: list[tuple[str, dict[str, Any]]] = []
    audits: list[dict[str, Any]] = []

    async def fake_fetch_one(_session: Any, sql: str, _params: dict[str, Any]) -> Any:
        if "FROM tenants" in sql and "pg_advisory_xact_lock" in sql:
            return {"id": TENANT}
        if "COUNT(*)" in sql:
            return {"count": 1}
        return dict(target)

    async def fake_execute(_session: Any, sql: str, params: dict[str, Any]) -> None:
        executes.append((sql, params))

    async def fake_audit(_session: Any, **kwargs: Any) -> None:
        audits.append(kwargs)

    monkeypatch.setattr(identity, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(identity, "execute", fake_execute)
    monkeypatch.setattr(identity, "audit", fake_audit)

    result = await identity.update_admin_user(
        None,  # type: ignore[arg-type]
        tenant_id=TENANT,
        actor_id=ACTOR,
        user_id=UUID(str(target["id"])),
        body=identity.UserPatchIn(role="Engineer"),
        correlation_id="cid-role",
    )
    assert result["role"] == P.ENGINEER
    assert any("UPDATE admin_accounts SET role" in sql for sql, _ in executes)
    assert any("UPDATE sessions SET revoked_at" in sql for sql, _ in executes)
    assert len(audits) == 1
    event = audits[0]
    assert event["event_type"] == "USER_ROLE_CHANGED"
    assert event["actor_id"] == ACTOR and event["entity_id"] == UUID(str(target["id"]))
    assert event["before"] == {"role": P.ADMINISTRATOR} and event["after"] == {"role": P.ENGINEER}


async def test_last_active_administrator_cannot_be_disabled_or_demoted(monkeypatch: pytest.MonkeyPatch) -> None:
    target = _user_row(role=P.ADMINISTRATOR)
    executes: list[tuple[str, dict[str, Any]]] = []

    async def fake_fetch_one(_session: Any, sql: str, _params: dict[str, Any]) -> Any:
        if "FROM tenants" in sql and "pg_advisory_xact_lock" in sql:
            return {"id": TENANT}
        if "COUNT(*)" in sql:
            return {"count": 0}
        return dict(target)

    async def fake_execute(_session: Any, sql: str, params: dict[str, Any]) -> None:
        executes.append((sql, params))

    monkeypatch.setattr(identity, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(identity, "execute", fake_execute)
    monkeypatch.setattr(identity, "audit", lambda *a, **k: None)

    for patch in (identity.UserPatchIn(disabled=True), identity.UserPatchIn(role="ENGINEER")):
        with pytest.raises(AppError) as exc:
            await identity.update_admin_user(
                None,  # type: ignore[arg-type]
                tenant_id=TENANT,
                actor_id=ACTOR,
                user_id=UUID(str(target["id"])),
                body=patch,
                correlation_id="cid-last",
            )
        assert exc.value.status == 409 and exc.value.code == "LAST_ADMIN"
    assert executes == []


async def test_disable_and_admin_password_reset_revoke_sessions_and_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    target = _user_row(role=P.ENGINEER)
    executes: list[tuple[str, dict[str, Any]]] = []
    audits: list[dict[str, Any]] = []

    async def fake_fetch_one(_session: Any, sql: str, _params: dict[str, Any]) -> Any:
        if "FROM tenants" in sql and "pg_advisory_xact_lock" in sql:
            return {"id": TENANT}
        if "SELECT id, login, disabled_at" in sql:
            return {"id": target["id"], "login": target["login"], "disabled_at": None}
        return dict(target)

    async def fake_execute(_session: Any, sql: str, params: dict[str, Any]) -> None:
        executes.append((sql, params))

    async def fake_audit(_session: Any, **kwargs: Any) -> None:
        audits.append(kwargs)

    monkeypatch.setattr(identity, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(identity, "execute", fake_execute)
    monkeypatch.setattr(identity, "audit", fake_audit)

    disabled = await identity.update_admin_user(
        None,  # type: ignore[arg-type]
        tenant_id=TENANT,
        actor_id=ACTOR,
        user_id=UUID(str(target["id"])),
        body=identity.UserPatchIn(disabled=True),
        correlation_id="cid-disable",
    )
    assert disabled["disabled"] is True
    assert any("UPDATE admin_accounts SET disabled_at" in sql for sql, _ in executes)
    assert any("UPDATE sessions SET revoked_at" in sql for sql, _ in executes)
    assert audits[-1]["event_type"] == "USER_DISABLED" and audits[-1]["actor_id"] == ACTOR

    executes.clear()
    audits.clear()
    result = await identity.admin_reset_user_password(
        None,  # type: ignore[arg-type]
        tenant_id=TENANT,
        actor_id=ACTOR,
        user_id=UUID(str(target["id"])),
        body=identity.UserPasswordResetIn(new_password="AnotherStrong!456"),
        correlation_id="cid-reset",
    )
    assert result == {"status": "updated"}
    assert any("UPDATE admin_accounts SET password_hash" in sql for sql, _ in executes)
    assert any("UPDATE sessions SET revoked_at" in sql for sql, _ in executes)
    assert "AnotherStrong!456" not in json.dumps(executes, default=str)
    assert audits[-1]["event_type"] == "USER_PASSWORD_RESET"
    assert audits[-1]["actor_id"] == ACTOR and audits[-1]["entity_id"] == UUID(str(target["id"]))
    assert "AnotherStrong!456" not in json.dumps(audits, default=str)


async def test_touch_me_strict_roles_never_elevates_missing_role(monkeypatch: pytest.MonkeyPatch) -> None:
    legacy = {"admin_id": "a1", "tenant_id": "t1", "login": "admin", "email": "", "full_name": None, "locale": "en", "timezone": "UTC"}
    me = await identity.touch_me(legacy)
    assert me["role"] == "UNKNOWN" and me["permissions"] == []
    assert me["role_label"] == "Unknown"
    for role in P.ROLE_CATALOG:
        user = await identity.touch_me(legacy | {"role": role})
        assert user["role_label"] == P.ROLE_DISPLAY_NAMES[role]
        assert user["permissions"] == P.permissions_for_role(role)
    assert P.principal_role({"role": "admin"}) is None

    admin = legacy | {"role": "ADMINISTRATOR"}
    me_admin = await identity.touch_me(admin)
    assert me_admin["role"] == P.ADMINISTRATOR and P.ADMIN_USERS in me_admin["permissions"]

    viewer = legacy | {"role": "VIEWER"}
    me_viewer = await identity.touch_me(viewer)
    assert me_viewer["role"] == P.VIEWER
    assert P.METADATA_READ in me_viewer["permissions"] and P.ADMIN_USERS not in me_viewer["permissions"]


async def test_concurrent_admin_removal_serializes_on_tenant_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeSession:
        def __init__(self, store: "AdminStore") -> None:
            self.store = store
            self.holds_lock = False

        async def commit(self) -> None:
            if self.holds_lock:
                self.holds_lock = False
                self.store.lock.release()

        async def rollback(self) -> None:
            if self.holds_lock:
                self.holds_lock = False
                self.store.lock.release()

    class AdminStore:
        def __init__(self) -> None:
            self.lock = asyncio.Lock()
            self.admins: dict[UUID, dict[str, Any]] = {
                admin_a: _user_row(role=P.ADMINISTRATOR, user_id=admin_a),
                admin_b: _user_row(role=P.ADMINISTRATOR, user_id=admin_b),
            }

        async def fetch_one(self, session: FakeSession, sql: str, params: dict[str, Any]) -> Any:
            norm = " ".join(sql.split())
            if "FROM tenants" in norm and "pg_advisory_xact_lock" in norm:
                await self.lock.acquire()
                session.holds_lock = True
                return {"id": params["tenant_id"]}
            if "FROM admin_accounts" in norm and "COUNT(*)" in norm:
                assert session.holds_lock, "last-admin count must run under the tenant lock"
                count = sum(
                    1
                    for uid, row in self.admins.items()
                    if row["disabled_at"] is None
                    and row["role"] == P.ADMINISTRATOR
                    and uid != params.get("excluding")
                )
                return {"count": count}
            if "FROM admin_accounts" in norm:
                row = self.admins.get(params["id"])
                return dict(row) if row is not None else None
            raise AssertionError(norm)

        async def execute(self, _session: FakeSession, sql: str, params: dict[str, Any]) -> None:
            norm = " ".join(sql.split())
            if "UPDATE admin_accounts SET role" in norm:
                self.admins[params["id"]]["role"] = params["role"]
            elif "UPDATE admin_accounts SET disabled_at = :now" in norm:
                self.admins[params["id"]]["disabled_at"] = params["now"]
            elif "UPDATE sessions SET revoked_at" in norm:
                return None
            else:
                raise AssertionError(norm)

        async def audit(self, *_a: Any, **_k: Any) -> None:
            return None

    admin_a, admin_b = uuid4(), uuid4()
    for patch in (identity.UserPatchIn(disabled=True), identity.UserPatchIn(role="ENGINEER")):
        store = AdminStore()
        monkeypatch.setattr(identity, "fetch_one", store.fetch_one)
        monkeypatch.setattr(identity, "execute", store.execute)
        monkeypatch.setattr(identity, "audit", store.audit)

        async def attempt(target: UUID, session: FakeSession) -> str:
            try:
                await identity.update_admin_user(
                    session,  # type: ignore[arg-type]
                    tenant_id=TENANT,
                    actor_id=ACTOR,
                    user_id=target,
                    body=patch,
                    correlation_id="cid-race",
                )
                await session.commit()
                return "ok"
            except AppError as exc:
                await session.rollback()
                return exc.code

        results = await asyncio.gather(
            attempt(admin_a, FakeSession(store)),
            attempt(admin_b, FakeSession(store)),
        )
        assert sorted(results) == ["LAST_ADMIN", "ok"]
        active = [
            uid
            for uid, row in store.admins.items()
            if row["disabled_at"] is None and row["role"] == P.ADMINISTRATOR
        ]
        assert len(active) == 1


async def test_audit_logger_redacts_sensitive_keys_and_keeps_safe_actor(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    async def fake_execute(_session: Any, _sql: str, params: dict[str, Any]) -> None:
        captured.update(params)

    monkeypatch.setattr(common_mod, "execute", fake_execute)
    await common_mod.audit(
        None,  # type: ignore[arg-type]
        tenant_id=TENANT,
        event_type="USER_CREATED",
        actor_id=ACTOR,
        entity_type="admin",
        entity_id=uuid4(),
        before=None,
        after={
            "login": "op1",
            "password": "PlainTextPassword1!",
            "nested": {"access_token": "tok", "api_key": "key", "credential_id": "cred-1", "safe": "kept"},
        },
        correlation_id="cid-audit",
    )
    assert captured["actor_id"] == ACTOR and captured["event_type"] == "USER_CREATED"
    payload = json.loads(captured["after_json"])
    assert payload["login"] == "op1"
    assert payload["password"] == "[REDACTED]"
    assert payload["nested"]["access_token"] == "[REDACTED]"
    assert payload["nested"]["api_key"] == "[REDACTED]"
    assert payload["nested"]["credential_id"] == "cred-1"
    assert payload["nested"]["safe"] == "kept"


def test_rbac_migration_is_single_head_and_round_trip_sane() -> None:
    versions = Path(__file__).resolve().parents[2] / "migrations" / "versions"
    migrations: dict[str, dict[str, Any]] = {}
    for path in versions.glob("0*.py"):
        values: dict[str, Any] = {}
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id in ("revision", "down_revision")
            ):
                values[node.targets[0].id] = ast.literal_eval(node.value)
        migrations[values["revision"]] = values
    parents = {item["down_revision"] for item in migrations.values()}
    heads = [rev for rev in migrations if rev not in parents]
    assert heads == ["0040_output_policy"]
    assert all(len(rev) <= 32 for rev in migrations)
    assert migrations["0027_rbac_roles"]["down_revision"] == "0026_archive_retention"
    source = (versions / "0027_rbac_roles.py").read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS role" in source
    assert "DROP INDEX IF EXISTS one_active_admin" in source
    assert "CHECK (role IN" in source
    assert "CREATE UNIQUE INDEX IF NOT EXISTS one_active_admin" in source
    assert "Refusing downgrade 0027_rbac_roles" in source
    assert "active non-Administrator" in source
    assert "active Administrator accounts exist" in source
    assert "DO $$" not in source
    downgrade_body = source[source.index("def downgrade() -> None:") :]
    assert downgrade_body.index("Refusing downgrade") < downgrade_body.index("DROP COLUMN IF EXISTS role")
    assert downgrade_body.index("active Administrator accounts exist") < downgrade_body.index(
        "DROP COLUMN IF EXISTS role"
    )


def test_rbac_migration_downgrade_preflight_blocks_unsafe_and_restores_index_unconditionally(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    versions = Path(__file__).resolve().parents[2] / "migrations" / "versions"
    spec = importlib.util.spec_from_file_location("m0027", versions / "0027_rbac_roles.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    class Result:
        def __init__(self, value: Any) -> None:
            self.value = value

        def scalar(self) -> Any:
            return self.value

    class FakeBind:
        def __init__(self, *, role_column: bool, active_total: int, active_admins: int) -> None:
            self.role_column = role_column
            self.active_total = active_total
            self.active_admins = active_admins
            self.queries: list[str] = []

        def execute(self, clause: Any) -> Result:
            sql = " ".join(str(clause).split())
            self.queries.append(sql)
            if "information_schema.columns" in sql:
                return Result(1 if self.role_column else None)
            if "disabled_at IS NULL AND role = 'ADMINISTRATOR'" in sql:
                return Result(self.active_admins)
            if "SELECT COUNT(*) FROM admin_accounts WHERE disabled_at IS NULL" in sql:
                return Result(self.active_total)
            raise AssertionError(sql)

    def run_downgrade(*, role_column: bool, active_total: int, active_admins: int) -> tuple[list[str], FakeBind]:
        bind = FakeBind(role_column=role_column, active_total=active_total, active_admins=active_admins)
        statements: list[str] = []
        op = types.SimpleNamespace(
            get_bind=lambda: bind,
            execute=lambda sql: statements.append(" ".join(str(sql).split())),
        )
        monkeypatch.setattr(mod, "op", op)
        mod.downgrade()
        return statements, bind

    statements, _ = run_downgrade(role_column=True, active_total=1, active_admins=1)
    assert "ALTER TABLE admin_accounts DROP COLUMN IF EXISTS role" in statements
    assert any(
        "CREATE UNIQUE INDEX IF NOT EXISTS one_active_admin" in statement for statement in statements
    )

    with pytest.raises(RuntimeError, match="active non-Administrator"):
        run_downgrade(role_column=True, active_total=2, active_admins=1)

    with pytest.raises(RuntimeError, match="active Administrator accounts exist"):
        run_downgrade(role_column=True, active_total=2, active_admins=2)

    # Exactly one active administrator and no non-admin active account is the safe legacy roundtrip.
    statements, bind = run_downgrade(role_column=True, active_total=1, active_admins=1)
    assert bind.queries.index("SELECT COUNT(*) FROM admin_accounts WHERE disabled_at IS NULL") < len(
        bind.queries
    )
    assert statements[-1].startswith("CREATE UNIQUE INDEX IF NOT EXISTS one_active_admin")


# --------------------------------------------------------------------------------------------------
# Explicit legacy 0026 compatibility vs normal/current schema
# --------------------------------------------------------------------------------------------------


def _auth_session_row(**overrides: Any) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    row: dict[str, Any] = {
        "session_id": UUID(TEST_SESSION_ID),
        "csrf_hash": hash_token(CSRF),
        "expires_at": now + timedelta(hours=1),
        "revoked_at": None,
        "admin_id": ACTOR,
        "tenant_id": TENANT,
        "login": "legacyadmin",
        "email": "legacy@example.com",
        "locale": "en",
        "timezone": "UTC",
        "full_name": "Legacy Admin",
        "disabled_at": None,
    }
    row.update(overrides)
    return row


def test_legacy_0026_compat_requires_explicit_triplet() -> None:
    assert not P.legacy_0026_compat_enabled({})
    assert P.legacy_0026_compat_enabled(LEGACY_0026_ENV)
    assert not P.legacy_0026_compat_enabled({**LEGACY_0026_ENV, "FACTORIX_SECURITY_PROFILE": "managed"})
    assert not P.legacy_0026_compat_enabled({**LEGACY_0026_ENV, "FACTORIX_SCHEMA_MODE": "migrate"})
    assert not P.legacy_0026_compat_enabled(
        {**LEGACY_0026_ENV, "FACTORIX_LEGACY_SCHEMA_HEAD": "0027_rbac_roles"}
    )


async def test_legacy_0026_principal_synthesis_only_for_authenticated_existing_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_legacy_env(monkeypatch)
    seen: list[str] = []

    async def fake_fetch_one(_session: Any, sql: str, _params: dict[str, Any]) -> Any:
        norm = " ".join(sql.split())
        seen.append(norm)
        if "information_schema.columns" in norm:
            return None
        if "FROM sessions s" in norm:
            return _auth_session_row()
        raise AssertionError(norm)

    monkeypatch.setattr(identity, "fetch_one", fake_fetch_one)
    principal = await identity.principal_from_token(None, "tok")  # type: ignore[arg-type]
    assert principal["role"] == P.ADMINISTRATOR
    session_sql = next(sql for sql in seen if "FROM sessions s" in sql)
    assert "a.role" not in session_sql and "NULL AS role" in session_sql

    with pytest.raises(AppError) as no_token:
        await identity.principal_from_token(None, None)  # type: ignore[arg-type]
    assert no_token.value.status == 401

    now = datetime.now(timezone.utc)
    for case in (
        None,
        _auth_session_row(revoked_at=now),
        _auth_session_row(disabled_at=now),
        _auth_session_row(expires_at=now - timedelta(seconds=1)),
    ):

        async def fake_case(_session: Any, sql: str, _params: dict[str, Any], case: Any = case) -> Any:
            norm = " ".join(sql.split())
            if "information_schema.columns" in norm:
                return None
            return case

        monkeypatch.setattr(identity, "fetch_one", fake_case)
        with pytest.raises(AppError) as exc:
            await identity.principal_from_token(None, "tok")  # type: ignore[arg-type]
        assert exc.value.status == 401


async def test_legacy_0026_with_column_present_fails_closed_for_non_legacy_roles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_legacy_env(monkeypatch)
    for role_value, expected in (
        ("ADMINISTRATOR", P.ADMINISTRATOR),
        ("VIEWER", "UNKNOWN"),
        ("admin", "UNKNOWN"),
        (None, "UNKNOWN"),
    ):

        async def fake_fetch_one(_session: Any, sql: str, _params: dict[str, Any], role_value: Any = role_value) -> Any:
            norm = " ".join(sql.split())
            if "information_schema.columns" in norm:
                return {"present": 1}
            row = _auth_session_row()
            if role_value is not None:
                row["role"] = role_value
            return row

        monkeypatch.setattr(identity, "fetch_one", fake_fetch_one)
        principal = await identity.principal_from_token(None, "tok")  # type: ignore[arg-type]
        assert principal["role"] == expected


async def test_normal_schema_missing_or_unknown_role_never_elevates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_fetch_one(_session: Any, sql: str, _params: dict[str, Any]) -> Any:
        norm = " ".join(sql.split())
        assert "information_schema.columns" not in norm
        assert "FROM sessions s" in norm and "a.role" in norm
        return _auth_session_row()

    monkeypatch.setattr(identity, "fetch_one", fake_fetch_one)
    missing = await identity.principal_from_token(None, "tok")  # type: ignore[arg-type]
    assert missing["role"] == "UNKNOWN"
    with pytest.raises(AppError) as denied:
        P.authorize_request(missing, "GET", "/api/v1/connections")
    assert denied.value.status == 403 and denied.value.code == "FORBIDDEN"
    me = await identity.touch_me(_auth_session_row())
    assert me["role"] == "UNKNOWN" and me["permissions"] == []

    for role_value, expected in (("admin", "UNKNOWN"), ("VIEWER", P.VIEWER)):
        async def fake_role_fetch(
            _session: Any, sql: str, _params: dict[str, Any], role_value: str = role_value
        ) -> Any:
            assert "a.role" in " ".join(sql.split())
            return _auth_session_row(role=role_value)

        monkeypatch.setattr(identity, "fetch_one", fake_role_fetch)
        principal = await identity.principal_from_token(None, "tok")  # type: ignore[arg-type]
        assert principal["role"] == expected
        if expected == P.VIEWER:
            assert P.authorize_request(principal, "GET", "/api/v1/connections") == P.METADATA_READ
            with pytest.raises(AppError):
                P.authorize_request(principal, "POST", "/api/v1/connections")
        else:
            with pytest.raises(AppError):
                P.authorize_request(principal, "GET", "/api/v1/connections")


async def test_legacy_0026_bootstrap_works_without_role_column(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable_legacy_env(monkeypatch)
    executes: list[tuple[str, dict[str, Any]]] = []
    audits: list[dict[str, Any]] = []

    async def fake_fetch_one(_session: Any, sql: str, _params: dict[str, Any]) -> Any:
        norm = " ".join(sql.split())
        if "SELECT id FROM admin_accounts WHERE disabled_at IS NULL" in norm:
            return None
        if "information_schema.columns" in norm:
            return None
        raise AssertionError(norm)

    async def fake_execute(_session: Any, sql: str, params: dict[str, Any]) -> None:
        executes.append((" ".join(sql.split()), params))

    async def fake_audit(_session: Any, **kwargs: Any) -> None:
        audits.append(kwargs)

    monkeypatch.setattr(identity, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(identity, "execute", fake_execute)
    monkeypatch.setattr(identity, "audit", fake_audit)
    created = await identity.bootstrap_admin(
        None,  # type: ignore[arg-type]
        identity.BootstrapIn(
            login="legacyadmin",
            email="legacy@example.com",
            password="StrongPassword!123",
            full_name="Legacy Admin",
        ),
        actor_ip_note="",
    )
    assert created["login"] == "legacyadmin"
    admin_inserts = [(sql, params) for sql, params in executes if "INSERT INTO admin_accounts" in sql]
    assert len(admin_inserts) == 1
    insert_sql, insert_params = admin_inserts[0]
    assert "role" not in insert_sql and "role" not in insert_params
    assert audits and audits[0]["event_type"] == "ADMIN_BOOTSTRAP"

    # Normal schema always uses the role column.
    monkeypatch.delenv("FACTORIX_SECURITY_PROFILE")
    monkeypatch.delenv("FACTORIX_SCHEMA_MODE")
    monkeypatch.delenv("FACTORIX_LEGACY_SCHEMA_HEAD")
    executes.clear()
    audits.clear()
    await identity.bootstrap_admin(
        None,  # type: ignore[arg-type]
        identity.BootstrapIn(
            login="freshadmin",
            email="fresh@example.com",
            password="StrongPassword!123",
            full_name="Fresh Admin",
        ),
        actor_ip_note="",
    )
    normal_inserts = [(sql, params) for sql, params in executes if "INSERT INTO admin_accounts" in sql]
    assert normal_inserts and "role" in normal_inserts[0][0] and normal_inserts[0][1]["role"] == P.ADMINISTRATOR


async def test_legacy_0026_http_auth_status_me_ordinary_route_and_user_admin_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_legacy_env(monkeypatch)

    async def fake_identity_fetch(_session: Any, sql: str, _params: dict[str, Any]) -> Any:
        norm = " ".join(sql.split())
        if "information_schema.columns" in norm:
            return None
        if "FROM sessions s" in norm:
            return _auth_session_row()
        raise AssertionError(norm)

    async def fake_auth_fetch(_session: Any, sql: str, _params: dict[str, Any]) -> Any:
        if "admin_accounts" in sql:
            return {"id": ACTOR}
        raise AssertionError(sql)

    async def fake_list_connections(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        return []

    async def fake_replica(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        return []

    async def fake_installation_profile(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {"initialized": True, "role": "CENTER", "display_name": "Legacy Center"}

    monkeypatch.setattr(identity, "fetch_one", fake_identity_fetch)
    monkeypatch.setattr(auth_router, "fetch_one", fake_auth_fetch)
    monkeypatch.setattr(installation_router, "get_authenticated_profile", fake_installation_profile)
    monkeypatch.setattr("factorix.modules.collect.list_connections", fake_list_connections)
    monkeypatch.setattr(connections_router, "list_replica_connections", fake_replica)
    monkeypatch.setitem(app_mod.app.dependency_overrides, deps_mod.db_session, _fake_db)
    async with AsyncClient(
        transport=ASGITransport(app=app_mod.app),
        base_url="http://test",
        cookies={deps_mod.SESSION_COOKIE: "test-session-token"},
    ) as client:
        status = await client.get("/api/v1/auth/status")
        assert status.status_code == 200, status.text
        user = status.json()["user"]
        assert user["role"] == P.ADMINISTRATOR
        assert P.ADMIN_USERS not in user["permissions"]
        me = await client.get("/api/v1/auth/me")
        assert me.status_code == 200 and me.json()["role"] == P.ADMINISTRATOR
        ordinary = await client.get("/api/v1/connections")
        assert ordinary.status_code == 200 and ordinary.json() == {"items": []}
        profile = await client.get("/api/v1/installation")
        assert profile.status_code == 200 and profile.json()["initialized"] is True
        users = await client.get("/api/v1/admin/users")
        assert users.status_code == 503 and users.json()["error"]["code"] == "FEATURE_UNAVAILABLE"
        blocked_write = await client.post(
            "/api/v1/admin/users",
            headers={"x-csrf-token": CSRF},
            json={
                "login": "newviewer",
                "email": "newviewer@example.com",
                "password": "StrongPassword!123",
                "role": "VIEWER",
            },
        )
        assert blocked_write.status_code == 503
        assert blocked_write.json()["error"]["code"] == "FEATURE_UNAVAILABLE"

    with pytest.raises(AppError) as unavailable:
        await identity.list_admin_users(None, TENANT)  # type: ignore[arg-type]
    assert unavailable.value.status == 503 and unavailable.value.code == "FEATURE_UNAVAILABLE"


def test_legacy_0026_websocket_synthesized_admin_works(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable_legacy_env(monkeypatch)
    seen: list[str] = []

    async def fake_fetch_one(_session: Any, sql: str, _params: dict[str, Any]) -> Any:
        norm = " ".join(sql.split())
        seen.append(norm)
        if "information_schema.columns" in norm:
            return None
        if "FROM sessions s" in norm:
            return _auth_session_row()
        raise AssertionError(norm)

    monkeypatch.setattr(identity, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(stream_mod, "session_factory", _fake_stream_factory)
    client = TestClient(app_mod.app)
    with client.websocket_connect("/stream", headers={"cookie": COOKIE}) as socket:
        socket.send_json({"op": "subscribe_catalog"})
        assert socket.receive_json() == {"type": "catalog_subscribed"}
        socket.send_json({"op": "ping"})
        assert socket.receive_json()["type"] == "pong"


def test_legacy_0026_disables_non_legacy_role_semantics(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable_legacy_env(monkeypatch)
    assert P.permissions_for_role(P.VIEWER) == []
    assert not P.has_permission(P.VIEWER, P.METADATA_READ)
    assert P.permissions_for_role(P.ADMINISTRATOR) == sorted(set(P.PERMISSION_CATALOG) - {P.ADMIN_USERS})
    with pytest.raises(AppError) as denied:
        P.authorize_request({"role": P.ADMINISTRATOR}, "GET", "/api/v1/admin/users")
    assert denied.value.status == 503 and denied.value.code == "FEATURE_UNAVAILABLE"
    with pytest.raises(AppError) as non_admin:
        P.authorize_request({"role": P.VIEWER}, "GET", "/api/v1/connections")
    assert non_admin.value.status == 403


# --------------------------------------------------------------------------------------------------
# HTTP central enforcement through the admin dependency
# --------------------------------------------------------------------------------------------------


class _FakeSession:
    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None

    async def execute(self, *_a: Any, **_k: Any) -> Any:
        return None


class _FakeCtx:
    async def __aenter__(self) -> _FakeSession:
        return _FakeSession()

    async def __aexit__(self, *_a: Any) -> bool:
        return False


async def _fake_db():
    yield _FakeSession()


def _principal(role: str, *, session_id: str = TEST_SESSION_ID) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "csrf_hash": hash_token(CSRF),
        "expires_at": datetime.now(timezone.utc) + timedelta(hours=1),
        "revoked_at": None,
        "admin_id": str(ACTOR),
        "tenant_id": str(TENANT),
        "login": "tester",
        "email": "tester@example.com",
        "locale": "en",
        "timezone": "UTC",
        "full_name": "Tester",
        "disabled_at": None,
        "role": role,
    }


class _ClientContext:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, role: str) -> None:
        self.monkeypatch = monkeypatch
        self.role = role
        self.client: AsyncClient | None = None

    async def __aenter__(self) -> AsyncClient:
        async def fake_principal(_session: Any, _token: str | None) -> dict[str, Any]:
            return _principal(self.role)

        async def fake_object_fetch(_session: Any, _sql: str, _params: dict[str, Any]) -> dict[str, Any]:
            return {"found": 1}

        self.monkeypatch.setattr(deps_mod, "principal_from_token", fake_principal)
        self.monkeypatch.setattr(deps_mod, "fetch_one", fake_object_fetch)
        self.monkeypatch.setitem(app_mod.app.dependency_overrides, deps_mod.db_session, _fake_db)
        self.client = AsyncClient(
            transport=ASGITransport(app=app_mod.app),
            base_url="http://test",
            cookies={deps_mod.SESSION_COOKIE: "test-session-token"},
        )
        return self.client

    async def __aexit__(self, *_a: Any) -> bool:
        if self.client is not None:
            await self.client.aclose()
        return False


def _client(monkeypatch: pytest.MonkeyPatch, role: str) -> _ClientContext:
    return _ClientContext(monkeypatch, role)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("DELETE", "/api/v1/connections/{id}", None),
        ("PATCH", "/api/v1/connections/{id}", {}),
        ("POST", "/api/v1/connections/{id}/tests", {}),
        ("POST", "/api/v1/connections/{id}/capture", {}),
        ("POST", "/api/v1/jobs", {"connection_id": str(uuid4())}),
        ("PATCH", "/api/v1/jobs/{id}", {"version": 1}),
        ("POST", "/api/v1/signals/bulk", {}),
        ("PATCH", "/api/v1/signals/{id}", {"version": 1}),
        ("POST", "/api/v1/signals/bulk-address", {}),
        ("POST", "/api/v1/signals/bulk-properties", {}),
        ("POST", "/api/v1/signals/bulk-action", {}),
        ("POST", "/api/v1/resources", {}),
        ("PATCH", "/api/v1/resources/{id}", {}),
        ("POST", "/api/v1/data-models", {}),
        ("PATCH", "/api/v1/data-models/{id}", {}),
        ("POST", "/api/v1/data-models/{id}/pause", None),
        ("POST", "/api/v1/fleet/edges/{id}/pause", None),
        ("PATCH", "/api/v1/sync/sharing", {"export_scope": {}}),
        ("POST", "/api/v1/sync/run-once", None),
        ("POST", "/api/v1/resources/{id}/archive", None),
        ("DELETE", "/api/v1/signals/{id}", None),
        ("DELETE", "/api/v1/dashboards/{id}", None),
        ("DELETE", "/api/v1/storage/td/objects/fx_t_test.st_test", None),
        ("POST", "/api/v1/admin/telemetry-reset/execute", {}),
        (
            "POST",
            "/api/v1/admin/users",
            {"login": "newuser", "email": "newuser@example.com", "password": "StrongPassword!123", "role": "VIEWER"},
        ),
    ],
)
async def test_viewer_denied_representative_mutations(
    monkeypatch: pytest.MonkeyPatch, method: str, path: str, body: Any
) -> None:
    resolved = path.replace("{id}", str(uuid4()))
    async with _client(monkeypatch, P.VIEWER) as client:
        kwargs: dict[str, Any] = {"headers": {"x-csrf-token": CSRF}}
        if body is not None:
            kwargs["json"] = body
        response = await client.request(method, resolved, **kwargs)
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "FORBIDDEN"


async def test_viewer_polling_stale_commissioning_job_is_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    job_id = uuid4()

    async def stale_job(*_args, **_kwargs):
        return {"id": job_id, "connection_id": uuid4(), "status": "RUNNING",
                "started_at": datetime.now(timezone.utc) - timedelta(minutes=5)}

    async def reject_write(*_args, **_kwargs):
        pytest.fail("Polling a commissioning job must never update it")

    monkeypatch.setattr(connections_router, "fetch_one", stale_job)
    monkeypatch.setattr(connections_router, "execute", reject_write)
    async with _client(monkeypatch, P.VIEWER) as client:
        response = await client.get(f"/api/v1/commissioning/{job_id}")
    assert response.status_code == 200
    assert response.json()["status"] == "RUNNING"


@pytest.mark.parametrize(("role", "persist"), [(P.VIEWER, False), (P.OPERATOR, False),
                                                (P.ENGINEER, True), (P.ADMINISTRATOR, True)])
async def test_storage_validation_persists_only_for_writers(monkeypatch, role, persist) -> None:
    async def validate(*_args, **kwargs):
        assert kwargs["persist_result"] is persist
        return {"valid": True}

    monkeypatch.setattr(storage_designs, "validate_design", validate)
    async with _client(monkeypatch, role) as client:
        response = await client.post(f"/api/v1/storage/designs/{uuid4()}/validate", json={},
                                     headers={"x-csrf-token": CSRF})
    assert response.status_code == 200
    assert response.json()["valid"] is True


async def test_viewer_reads_metadata_and_auditor_only_reads_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_list_connections(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        return []

    async def fake_replica(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        return []

    async def fake_audit_fetch(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        return []

    monkeypatch.setattr("factorix.modules.collect.list_connections", fake_list_connections)
    monkeypatch.setattr(connections_router, "list_replica_connections", fake_replica)
    monkeypatch.setattr(audit_router, "fetch_all", fake_audit_fetch)

    async with _client(monkeypatch, P.VIEWER) as client:
        response = await client.get("/api/v1/connections")
    assert response.status_code == 200 and response.json() == {"items": []}

    async with _client(monkeypatch, P.AUDITOR) as client:
        audit_resp = await client.get("/api/v1/audit-events")
        assert audit_resp.status_code == 200 and audit_resp.json()["items"] == []
        denied_read = await client.get("/api/v1/connections")
        assert denied_read.status_code == 403 and denied_read.json()["error"]["code"] == "FORBIDDEN"
        denied_operate = await client.post(
            f"/api/v1/connections/{uuid4()}/pause", headers={"x-csrf-token": CSRF}
        )
        assert denied_operate.status_code == 403


async def test_operator_can_operate_safely_but_cannot_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    from factorix.modules import data_models as DM

    calls: list[tuple[Any, ...]] = []

    async def fake_set_state(
        _session: Any,
        tenant_id: Any,
        actor: Any,
        model_id: Any,
        state: str,
        _body: Any,
        _correlation: Any,
    ) -> dict[str, Any]:
        calls.append((tenant_id, actor, model_id, state))
        return {"id": str(model_id), "state": state}

    monkeypatch.setattr(DM, "set_state", fake_set_state)
    model_id = uuid4()

    async with _client(monkeypatch, P.OPERATOR) as client:
        ok = await client.post(
            f"/api/v1/data-models/{model_id}/pause",
            headers={"x-csrf-token": CSRF},
        )
        assert ok.status_code == 200, ok.text
        assert calls and calls[0][2] == model_id and calls[0][3] == "PAUSED"

        denied_reset = await client.post(
            "/api/v1/admin/telemetry-reset/execute",
            headers={"x-csrf-token": CSRF},
            json={},
        )
        assert denied_reset.status_code == 403
        denied_users = await client.post(
            "/api/v1/admin/users",
            headers={"x-csrf-token": CSRF},
            json={
                "login": "newuser",
                "email": "newuser@example.com",
                "password": "StrongPassword!123",
                "role": "VIEWER",
            },
        )
        assert denied_users.status_code == 403
        denied_config = await client.post(
            f"/api/v1/connections/{uuid4()}/capture",
            headers={"x-csrf-token": CSRF},
            json={},
        )
        assert denied_config.status_code == 403


async def test_explicit_path_object_scope_enforces_tenant_membership(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    async def deny_fetch(_session: Any, sql: str, params: dict[str, Any]) -> Any:
        calls.append((sql, params))
        return None

    monkeypatch.setattr(deps_mod, "fetch_one", deny_fetch)
    target = uuid4()
    with pytest.raises(AppError) as exc:
        await deps_mod._enforce_path_object_scope(None, _principal(P.ADMINISTRATOR), {"connection_id": str(target)})
    assert exc.value.status == 404 and exc.value.code == "NOT_FOUND"
    assert calls and "FROM connections" in calls[0][0]
    assert calls[0][1]["tenant_id"] == TENANT and calls[0][1]["id"] == target

    async with _client(monkeypatch, P.VIEWER) as client:
        async def cross_tenant_fetch(_session: Any, _sql: str, _params: dict[str, Any]) -> Any:
            return None

        monkeypatch.setattr(deps_mod, "fetch_one", cross_tenant_fetch)
        response = await client.get(f"/api/v1/connections/{uuid4()}")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


async def test_administrator_behavior_preserved_and_me_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _client(monkeypatch, P.ADMINISTRATOR) as client:
        response = await client.get("/api/v1/auth/me")
    assert response.status_code == 200
    body = response.json()
    assert body["role"] == P.ADMINISTRATOR
    assert P.ADMIN_USERS in body["permissions"]
    assert P.AUDIT_READ in body["permissions"]


async def test_administrator_user_admin_mutation_reaches_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    async def fake_create_user(_session: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"id": str(uuid4()), "login": kwargs["body"].login, "role": P.VIEWER}

    monkeypatch.setattr(identity, "create_admin_user", fake_create_user)
    async with _client(monkeypatch, P.ADMINISTRATOR) as client:
        response = await client.post(
            "/api/v1/admin/users",
            headers={"x-csrf-token": CSRF},
            json={
                "login": "newviewer",
                "email": "newviewer@example.com",
                "password": "StrongPassword!123",
                "role": "Viewer",
            },
        )
    assert response.status_code == 201, response.text
    assert calls and calls[0]["tenant_id"] == TENANT and calls[0]["actor_id"] == ACTOR
    assert response.json()["login"] == "newviewer"


# --------------------------------------------------------------------------------------------------
# WebSocket /stream scope
# --------------------------------------------------------------------------------------------------


def test_stream_permission_helpers() -> None:
    assert not P.stream_access_allowed(P.AUDITOR)
    for role in (P.VIEWER, P.OPERATOR, P.ENGINEER, P.ADMINISTRATOR):
        assert P.stream_access_allowed(role)
    assert P.stream_op_allowed(P.VIEWER, "subscribe")
    assert P.stream_op_allowed(P.VIEWER, "subscribe_catalog")
    assert not P.stream_op_allowed(P.AUDITOR, "subscribe")
    assert P.stream_message_allowed(P.VIEWER, {"type": "latest", "signal_id": "s1"})
    assert not P.stream_message_allowed(P.VIEWER, {"type": "admin_notice"})
    assert not P.stream_message_allowed(P.VIEWER, {"type": "secret_updated"})
    assert P.stream_message_allowed(P.ADMINISTRATOR, {"type": "admin_notice"})


async def test_scoped_socket_send_filters_privileged_event_kinds() -> None:
    class FakeSocket:
        def __init__(self) -> None:
            self.sent: list[dict[str, Any]] = []

        async def send_json(self, message: dict[str, Any]) -> None:
            self.sent.append(message)

    viewer_socket = FakeSocket()
    send_viewer = stream_mod._scoped_socket_send(viewer_socket, P.VIEWER)  # type: ignore[arg-type]
    await send_viewer(
        {
            "type": "batch",
            "messages": [
                {"type": "latest", "signal_id": "s1"},
                {"type": "admin_notice", "message": "secret"},
                {"type": "secret_updated"},
            ],
        }
    )
    await send_viewer({"type": "admin_notice"})
    assert viewer_socket.sent == [{"type": "latest", "signal_id": "s1"}]

    admin_socket = FakeSocket()
    send_admin = stream_mod._scoped_socket_send(admin_socket, P.ADMINISTRATOR)  # type: ignore[arg-type]
    await send_admin({"type": "admin_notice", "message": "allowed"})
    assert admin_socket.sent == [{"type": "admin_notice", "message": "allowed"}]

    revoked_socket = FakeSocket()

    async def revoked_session() -> bool:
        return False

    send_revoked = stream_mod._scoped_socket_send(
        revoked_socket, P.VIEWER, validate_session=revoked_session  # type: ignore[arg-type]
    )
    await send_revoked({"type": "latest", "signal_id": "s1"})
    assert revoked_socket.sent == []


async def test_ws_subscription_applies_object_scope_hooks(monkeypatch: pytest.MonkeyPatch) -> None:
    signal_id = uuid4()

    async def fake_fetch_all(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        return [{"id": str(signal_id)}]

    monkeypatch.setattr(stream_mod, "fetch_all", fake_fetch_all)
    monkeypatch.setattr(stream_mod, "session_factory", _fake_stream_factory)

    def deny_signal(principal: dict[str, Any], permission: str, context: dict[str, Any]) -> bool:
        del principal, permission
        return context["path_params"].get("signal_id") != str(signal_id)

    P.register_scope_hook(P.HISTORY_READ, deny_signal)
    try:
        channel = stream_mod.Channel(lambda _m: None, str(TENANT))
        count, rejected = await stream_mod._stream_subscribe_signals(
            channel,
            TENANT,
            {"signal_ids": [str(signal_id)]},
            _principal(P.VIEWER),
        )
    finally:
        P.clear_scope_hooks()
    assert count == 0 and rejected == [str(signal_id)]


def _fake_stream_factory():
    def factory() -> _FakeCtx:
        return _FakeCtx()

    return lambda: factory()


def test_websocket_requires_auth_and_denies_auditor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream_mod, "session_factory", _fake_stream_factory)

    async def unauth(_session: Any, _token: str | None) -> dict[str, Any]:
        raise AppError(401, "UNAUTHENTICATED", "Authentication required.")

    monkeypatch.setattr(stream_mod, "principal_from_token", unauth)
    client = TestClient(app_mod.app)
    with pytest.raises(WebSocketDisconnect) as unauth_exc:
        with client.websocket_connect("/stream", headers={"cookie": COOKIE}) as socket:
            socket.receive_json()
    assert unauth_exc.value.code == 4401

    async def auditor(_session: Any, _token: str | None) -> dict[str, Any]:
        return _principal(P.AUDITOR)

    monkeypatch.setattr(stream_mod, "principal_from_token", auditor)
    with pytest.raises(WebSocketDisconnect) as auditor_exc:
        with client.websocket_connect("/stream", headers={"cookie": COOKIE}) as socket:
            socket.receive_json()
    assert auditor_exc.value.code == 4403


def test_websocket_viewer_can_subscribe_to_allowed_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream_mod, "session_factory", _fake_stream_factory)

    async def viewer(_session: Any, _token: str | None) -> dict[str, Any]:
        return _principal(P.VIEWER)

    monkeypatch.setattr(stream_mod, "principal_from_token", viewer)
    client = TestClient(app_mod.app)
    with client.websocket_connect("/stream", headers={"cookie": COOKIE}) as socket:
        socket.send_json({"op": "subscribe_catalog"})
        assert socket.receive_json() == {"type": "catalog_subscribed"}
        socket.send_json({"op": "ping"})
        assert socket.receive_json()["type"] == "pong"


def test_websocket_rechecks_session_before_first_outbound_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    """A logout can commit between subscription and sending the queued response."""
    monkeypatch.setattr(stream_mod, "session_factory", _fake_stream_factory)
    active_checks = iter((True, True))  # handshake, then inbound subscribe

    async def viewer(_session: Any, _token: str | None) -> dict[str, Any]:
        if not next(active_checks, False):
            raise AppError(401, "UNAUTHENTICATED", "Invalid session.")
        return _principal(P.VIEWER)

    monkeypatch.setattr(stream_mod, "principal_from_token", viewer)
    client = TestClient(app_mod.app)
    with client.websocket_connect("/stream", headers={"cookie": COOKIE}) as socket:
        socket.send_json({"op": "subscribe_catalog"})
        with pytest.raises(WebSocketDisconnect) as exc:
            socket.receive_json()
    assert exc.value.code == 4401


def test_websocket_closes_when_session_is_revoked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream_mod, "session_factory", _fake_stream_factory)
    state = {"active": True}

    async def viewer(_session: Any, _token: str | None) -> dict[str, Any]:
        if not state["active"]:
            raise AppError(401, "UNAUTHENTICATED", "Invalid session.")
        return _principal(P.VIEWER)

    monkeypatch.setattr(stream_mod, "principal_from_token", viewer)
    client = TestClient(app_mod.app)
    with client.websocket_connect("/stream", headers={"cookie": COOKIE}) as socket:
        socket.send_json({"op": "subscribe_catalog"})
        assert socket.receive_json() == {"type": "catalog_subscribed"}
        state["active"] = False
        socket.send_json({"op": "ping"})
        with pytest.raises(WebSocketDisconnect) as exc:
            socket.receive_json()
    assert exc.value.code == 4401


async def test_stream_denial_audit_uses_safe_principal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream_mod, "session_factory", _fake_stream_factory)
    captured: list[dict[str, Any]] = []

    async def fake_audit(_session: Any, **kwargs: Any) -> None:
        captured.append(kwargs)

    monkeypatch.setattr(stream_mod, "audit", fake_audit)
    principal = _principal(P.AUDITOR)
    await stream_mod._audit_stream_denied(principal, "op_denied:subscribe")
    assert len(captured) == 1
    event = captured[0]
    assert event["event_type"] == "STREAM_ACCESS_DENIED"
    assert event["actor_id"] == ACTOR and event["tenant_id"] == TENANT
    assert event["after"] == {"reason": "op_denied:subscribe", "role": P.AUDITOR}


async def test_remote_dashboard_scope_is_explicit_and_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    route = "/api/v1/dashboards/remote/{remote_dashboard_id}"
    assert P.authorize_request(_principal(P.VIEWER), "GET", route) == P.DASHBOARD_READ
    assert P.authorize_request(_principal(P.VIEWER), "GET", "/api/v1/dashboards/remote") == P.DASHBOARD_READ
    assert P.permission_for_route("PATCH", route) is None
    target = uuid4()
    allowed = True
    async def scoped_fetch(_session, sql, params):
        assert "FROM replica_dashboards" in sql
        assert "rd.center_id = :id" in sql and "rd.tenant_id = :tenant_id" in sql
        assert "rd.accessible = TRUE" in sql and "fi.enrollment_state = 'CONFIRMED'" in sql
        assert "rd.published_revision > 0" in sql
        assert params == {"id": target, "tenant_id": TENANT}
        return {"found": 1} if allowed else None
    monkeypatch.setattr(deps_mod, "fetch_one", scoped_fetch)
    await deps_mod._enforce_path_object_scope(None, _principal(P.VIEWER), {"remote_dashboard_id": str(target)})
    allowed = False
    with pytest.raises(AppError) as exc:
        await deps_mod._enforce_path_object_scope(None, _principal(P.ADMINISTRATOR), {"remote_dashboard_id": str(target)})
    assert exc.value.status == 404
