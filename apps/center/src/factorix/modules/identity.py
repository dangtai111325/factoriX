"""Single-admin session authentication."""

from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.domain.catalog import CONTAINS_PAIRS, RELATION_TYPES, SYSTEM_TYPES
from factorix.domain.passwords import PasswordPolicyError, validate_email, validate_login, validate_password
from factorix.platform.mail import ResetMailer
from factorix.modules.common import as_uuid, audit, execute, fetch_all, fetch_one, iso_ms, utcnow
from factorix.platform.errors import AppError
from factorix.platform.permissions import (
    ADMINISTRATOR,
    ROLE_DISPLAY_NAMES,
    VIEWER,
    legacy_0026_compat_enabled,
    permissions_for_role,
    principal_role,
    require_role,
)
from factorix.platform.security import hash_password, hash_token, new_token, tokens_equal, verify_password
from factorix.platform.settings import Settings

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

SESSION_COOKIE = "fx_session"
CSRF_COOKIE = "fx_csrf"
LOCK_AFTER = 5
LOCK_MINUTES = 15
WINDOW_MINUTES = 15
RESET_MINUTES = 10
RESET_ATTEMPTS = 5


class BootstrapIn(BaseModel):
    login: str
    email: str
    password: str
    full_name: str = Field(default="", max_length=120)
    display_name: str = Field(default="My Workspace", max_length=120)
    tenant_code: str | None = Field(default=None, max_length=64)
    locale: str = "en"
    timezone: str = "UTC"


class ForgotIn(BaseModel):
    email: str


class ResetIn(BaseModel):
    email: str
    code: str
    new_password: str


class LoginIn(BaseModel):
    login: str
    password: str


class PasswordIn(BaseModel):
    current_password: str
    new_password: str


class UserCreateIn(BaseModel):
    login: str
    email: str
    password: str
    full_name: str = Field(default="", max_length=120)
    role: str = VIEWER
    locale: str = "en"
    timezone: str = "UTC"


class UserPatchIn(BaseModel):
    role: str | None = None
    full_name: str | None = Field(default=None, max_length=120)
    disabled: bool | None = None


class UserPasswordResetIn(BaseModel):
    new_password: str


def _cookies(response: Response, settings: Settings, session_token: str, csrf_token: str) -> None:
    max_age = settings.session_ttl_minutes * 60
    response.set_cookie(
        SESSION_COOKIE,
        session_token,
        max_age=max_age,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        path="/",
    )
    response.set_cookie(
        CSRF_COOKIE,
        csrf_token,
        max_age=max_age,
        httponly=False,
        secure=settings.secure_cookies,
        samesite="lax",
        path="/",
    )


def clear_cookies(response: Response, settings: Settings) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", secure=settings.secure_cookies, samesite="lax")
    response.delete_cookie(CSRF_COOKIE, path="/", secure=settings.secure_cookies, samesite="lax")


async def bootstrap_admin(session: AsyncSession, body: BootstrapIn, *, actor_ip_note: str) -> dict[str, Any]:
    del actor_ip_note
    existing = await fetch_one(session, "SELECT id FROM admin_accounts WHERE disabled_at IS NULL LIMIT 1", {})
    if existing:
        raise AppError(409, "ADMIN_EXISTS", "An administrator already exists. Bootstrap cannot run again.")
    login = validate_login(body.login)
    email = validate_email(body.email)
    validate_password(body.password, login)
    if body.locale not in {"vi", "en"}:
        raise AppError(422, "INVALID_LOCALE", "Locale only supports vi or en.")
    full_name = (body.full_name or "").strip() or login
    if len(full_name) > 120:
        raise AppError(422, "INVALID_NAME", "Full name must be at most 120 characters.")
    workspace_name = (body.display_name or "My Workspace").strip() or "My Workspace"
    raw_code = (body.tenant_code or "").strip().lower()
    if raw_code:
        if len(raw_code) < 2 or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,63}", raw_code):
            raise AppError(422, "INVALID_TENANT", "Tenant code is invalid.")
        tenant_code = raw_code
    else:
        tenant_code = f"ws-{secrets.token_hex(4)}"
    tenant_id = uuid4()
    admin_id = uuid4()
    now = utcnow()
    await execute(
        session,
        """
        INSERT INTO tenants (id, code, display_name, status, created_at)
        VALUES (:id, :code, :name, 'ACTIVE', :now)
        """,
        {"id": tenant_id, "code": tenant_code, "name": workspace_name, "now": now},
    )
    role_column = await _admin_role_column_available(session) if legacy_0026_compat_enabled() else True
    if role_column:
        await execute(
            session,
            """
            INSERT INTO admin_accounts (
                id, tenant_id, login, email, password_hash, locale, timezone, full_name, role, created_at
            )
            VALUES (
                :id, :tenant_id, :login, :email, :password_hash, :locale, :timezone, :full_name, :role, :now
            )
            """,
            {
                "id": admin_id,
                "tenant_id": tenant_id,
                "login": login,
                "email": email,
                "password_hash": hash_password(body.password),
                "locale": body.locale,
                "timezone": body.timezone,
                "full_name": full_name,
                "role": ADMINISTRATOR,
                "now": now,
            },
        )
    else:
        await execute(
            session,
            """
            INSERT INTO admin_accounts (
                id, tenant_id, login, email, password_hash, locale, timezone, full_name, created_at
            )
            VALUES (
                :id, :tenant_id, :login, :email, :password_hash, :locale, :timezone, :full_name, :now
            )
            """,
            {
                "id": admin_id,
                "tenant_id": tenant_id,
                "login": login,
                "email": email,
                "password_hash": hash_password(body.password),
                "locale": body.locale,
                "timezone": body.timezone,
                "full_name": full_name,
                "now": now,
            },
        )
    for key, name, category in SYSTEM_TYPES:
        await execute(
            session,
            """
            INSERT INTO resource_types (id, tenant_id, key, name, category, schema_json, is_system, revision)
            VALUES (:id, :tenant_id, :key, :name, :category, '{}'::jsonb, TRUE, 1)
            """,
            {"id": uuid4(), "tenant_id": tenant_id, "key": key, "name": name, "category": category},
        )
    for code, inverse, acyclic, temporal in RELATION_TYPES:
        await execute(
            session,
            """
            INSERT INTO relation_types (
                id, tenant_id, code, inverse_label, from_categories, to_categories, acyclic, temporal
            ) VALUES (
                :id, :tenant_id, :code, :inverse, '[]'::jsonb, '[]'::jsonb, :acyclic, :temporal
            )
            """,
            {
                "id": uuid4(),
                "tenant_id": tenant_id,
                "code": code,
                "inverse": inverse,
                "acyclic": acyclic,
                "temporal": temporal,
            },
        )
    for parent, child in CONTAINS_PAIRS:
        await execute(
            session,
            """
            INSERT INTO type_adjacency (tenant_id, relation_code, parent_type_key, child_type_key)
            VALUES (:tenant_id, 'CONTAINS', :parent, :child)
            """,
            {"tenant_id": tenant_id, "parent": parent, "child": child},
        )
    await audit(
        session,
        tenant_id=tenant_id,
        event_type="ADMIN_BOOTSTRAP",
        actor_id=admin_id,
        entity_type="admin",
        entity_id=admin_id,
        before=None,
        after={"login": login, "role": ADMINISTRATOR},
        correlation_id=uuid4().hex,
    )
    return {"tenant_id": str(tenant_id), "admin_id": str(admin_id), "login": login, "email": email}


async def _lock_status(session: AsyncSession, login: str) -> dict[str, Any] | None:
    return await fetch_one(session, "SELECT * FROM login_throttle WHERE login = :login", {"login": login})


def _as_datetime(value: Any) -> datetime:
    if isinstance(value, str):
        return datetime.fromisoformat(value)
    return value


async def login_admin(session: AsyncSession, settings: Settings, body: LoginIn) -> dict[str, str]:
    identifier = body.login.strip()
    by_email = "@" in identifier
    lookup = identifier.lower() if by_email else identifier
    now = utcnow()
    throttle = await _lock_status(session, lookup)
    if throttle and throttle["locked_until"] is not None:
        locked = throttle["locked_until"]
        locked = _as_datetime(locked)
        if locked > now:
            seconds = int((locked - now).total_seconds())
            raise AppError(
                429,
                "LOCKED",
                "Account is temporarily locked.",
                retryable=True,
                extra={"retry_after_seconds": max(seconds, 1)},
            )
    if by_email:
        account = await fetch_one(
            session,
            """
            SELECT id, tenant_id, login, email, password_hash, disabled_at
            FROM admin_accounts WHERE lower(email) = :email
            """,
            {"email": lookup},
        )
    else:
        account = await fetch_one(
            session,
            """
            SELECT id, tenant_id, login, email, password_hash, disabled_at
            FROM admin_accounts WHERE login = :login
            """,
            {"login": lookup},
        )
    ok = bool(account and account["disabled_at"] is None and verify_password(account["password_hash"], body.password))
    if not ok:
        await _record_failure(session, lookup, now)
        raise AppError(401, "INVALID_CREDENTIALS", "Invalid email or password.")
    await execute(session, "DELETE FROM login_throttle WHERE login = :login", {"login": lookup})
    session_token = new_token()
    csrf_token = new_token()
    session_id = uuid4()
    await execute(
        session,
        """
        INSERT INTO sessions (id, admin_id, token_hash, csrf_hash, expires_at, created_at)
        VALUES (:id, :admin_id, :token_hash, :csrf_hash, :expires_at, :now)
        """,
        {
            "id": session_id,
            "admin_id": as_uuid(account["id"]),
            "token_hash": hash_token(session_token),
            "csrf_hash": hash_token(csrf_token),
            "expires_at": now + timedelta(minutes=settings.session_ttl_minutes),
            "now": now,
        },
    )
    await audit(
        session,
        tenant_id=as_uuid(account["tenant_id"]),
        event_type="AUTH_LOGIN",
        actor_id=as_uuid(account["id"]),
        entity_type="session",
        entity_id=session_id,
        before=None,
        after={"login": account["login"]},
        correlation_id=uuid4().hex,
    )
    return {"session_token": session_token, "csrf_token": csrf_token}


async def _admin_role_column_available(session: AsyncSession) -> bool:
    row = await fetch_one(
        session,
        """
        SELECT 1 AS present
        FROM information_schema.columns
        WHERE table_schema = ANY(current_schemas(false))
          AND table_name = 'admin_accounts'
          AND column_name = 'role'
        LIMIT 1
        """,
        {},
    )
    return row is not None


async def _lock_tenant_admin_scope(session: AsyncSession, tenant_id: UUID) -> None:
    # Namespaced transaction advisory lock avoids granting runtime UPDATE on tenants while
    # serializing all user/role mutations for one tenant on the matched row.
    row = await fetch_one(
        session,
        "SELECT id, pg_advisory_xact_lock(hashtextextended('factorix:tenant-admin:' || CAST(id AS text), 0)) AS admin_lock "
        "FROM tenants WHERE id = :tenant_id",
        {"tenant_id": tenant_id},
    )
    if row is None:
        raise AppError(404, "TENANT_NOT_FOUND", "Workspace not found.")


def _require_user_admin_available() -> None:
    if legacy_0026_compat_enabled():
        raise AppError(
            503,
            "FEATURE_UNAVAILABLE",
            "User and role management requires schema 0027_rbac_roles.",
        )


def _user_view(row: dict[str, Any]) -> dict[str, Any]:
    role = principal_role(row) or "UNKNOWN"
    disabled_at = row.get("disabled_at")
    created_at = row.get("created_at")
    return {
        "id": str(row["id"]),
        "login": row["login"],
        "email": row.get("email") or "",
        "full_name": row.get("full_name") or row["login"],
        "role": role,
        "locale": row.get("locale") or "en",
        "timezone": row.get("timezone") or "UTC",
        "disabled": disabled_at is not None,
        "disabled_at": iso_ms(disabled_at) if disabled_at is not None else None,
        "created_at": iso_ms(created_at) if created_at is not None else None,
    }


def _validated_identity(login: str, email: str, password: str | None = None) -> tuple[str, str]:
    try:
        clean_login = validate_login(login)
        clean_email = validate_email(email)
    except PasswordPolicyError as exc:
        raise AppError(422, exc.code, str(exc)) from exc
    if password is not None:
        try:
            validate_password(password, clean_login)
        except PasswordPolicyError as exc:
            raise AppError(422, exc.code, str(exc)) from exc
    return clean_login, clean_email


async def _active_admin_count(session: AsyncSession, tenant_id: UUID, *, excluding: UUID | None = None) -> int:
    sql = (
        "SELECT COUNT(*) AS count FROM admin_accounts "
        "WHERE tenant_id = :tenant_id AND disabled_at IS NULL AND role = :role"
    )
    params: dict[str, Any] = {"tenant_id": tenant_id, "role": ADMINISTRATOR}
    if excluding is not None:
        sql += " AND id <> :excluding"
        params["excluding"] = excluding
    row = await fetch_one(session, sql, params)
    return int(row["count"]) if row and row.get("count") is not None else 0


async def list_admin_users(session: AsyncSession, tenant_id: UUID) -> dict[str, Any]:
    _require_user_admin_available()
    rows = await fetch_all(
        session,
        """
        SELECT id, tenant_id, login, email, full_name, role, locale, timezone, disabled_at, created_at
        FROM admin_accounts
        WHERE tenant_id = :tenant_id
        ORDER BY created_at NULLS LAST, login
        """,
        {"tenant_id": tenant_id},
    )
    return {"items": [_user_view(row) for row in rows]}


async def create_admin_user(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    body: UserCreateIn,
    correlation_id: str,
) -> dict[str, Any]:
    _require_user_admin_available()
    await _lock_tenant_admin_scope(session, tenant_id)
    login, email = _validated_identity(body.login, body.email, body.password)
    role = require_role(body.role)
    if body.locale not in {"vi", "en"}:
        raise AppError(422, "INVALID_LOCALE", "Locale only supports vi or en.")
    full_name = (body.full_name or "").strip() or login
    if len(full_name) > 120:
        raise AppError(422, "INVALID_NAME", "Full name must be at most 120 characters.")
    timezone_name = (body.timezone or "UTC").strip() or "UTC"
    if len(timezone_name) > 64:
        raise AppError(422, "INVALID_TIMEZONE", "Timezone is too long.")
    by_login = await fetch_one(
        session,
        "SELECT id FROM admin_accounts WHERE login = :login LIMIT 1",
        {"login": login},
    )
    by_email = await fetch_one(
        session,
        "SELECT id FROM admin_accounts WHERE lower(email) = :email LIMIT 1",
        {"email": email},
    )
    if by_login is not None or by_email is not None:
        field_errors: list[dict[str, str]] = []
        if by_login is not None:
            field_errors.append({"path": "login", "code": "DUPLICATE", "message": "Login already exists."})
        if by_email is not None:
            field_errors.append({"path": "email", "code": "DUPLICATE", "message": "Email already exists."})
        raise AppError(
            409,
            "USER_EXISTS",
            "A user with that login or email already exists.",
            field_errors=field_errors,
        )
    user_id = uuid4()
    now = utcnow()
    try:
        await execute(
            session,
            """
            INSERT INTO admin_accounts (
                id, tenant_id, login, email, password_hash, locale, timezone, full_name, role, created_at
            )
            VALUES (
                :id, :tenant_id, :login, :email, :password_hash, :locale, :timezone, :full_name, :role, :now
            )
            """,
            {
                "id": user_id,
                "tenant_id": tenant_id,
                "login": login,
                "email": email,
                "password_hash": hash_password(body.password),
                "locale": body.locale,
                "timezone": timezone_name,
                "full_name": full_name,
                "role": role,
                "now": now,
            },
        )
    except IntegrityError as exc:
        raise AppError(
            409,
            "USER_EXISTS",
            "A user with that login or email already exists.",
        ) from exc
    await audit(
        session,
        tenant_id=tenant_id,
        event_type="USER_CREATED",
        actor_id=actor_id,
        entity_type="admin",
        entity_id=user_id,
        before=None,
        after={"login": login, "email": email, "role": role},
        correlation_id=correlation_id,
    )
    return _user_view(
        {
            "id": user_id,
            "login": login,
            "email": email,
            "full_name": full_name,
            "role": role,
            "locale": body.locale,
            "timezone": timezone_name,
            "disabled_at": None,
            "created_at": now,
        }
    )


async def update_admin_user(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    user_id: UUID,
    body: UserPatchIn,
    correlation_id: str,
) -> dict[str, Any]:
    _require_user_admin_available()
    await _lock_tenant_admin_scope(session, tenant_id)
    existing = await fetch_one(
        session,
        """
        SELECT id, tenant_id, login, email, full_name, role, locale, timezone, disabled_at, created_at
        FROM admin_accounts
        WHERE id = :id AND tenant_id = :tenant_id
        FOR UPDATE
        """,
        {"id": user_id, "tenant_id": tenant_id},
    )
    if existing is None:
        raise AppError(404, "USER_NOT_FOUND", "User not found.")
    old_role = principal_role(existing) or "UNKNOWN"
    new_role = require_role(body.role) if body.role is not None else old_role
    was_disabled = existing.get("disabled_at") is not None
    new_disabled = body.disabled if body.disabled is not None else was_disabled
    old_full_name = existing.get("full_name") or existing["login"]
    new_full_name = old_full_name
    if body.full_name is not None:
        cleaned = body.full_name.strip()
        if len(cleaned) > 120:
            raise AppError(422, "INVALID_NAME", "Full name must be at most 120 characters.")
        new_full_name = cleaned or existing["login"]
    losing_active_admin = (
        not was_disabled
        and old_role == ADMINISTRATOR
        and (new_role != ADMINISTRATOR or new_disabled)
    )
    if losing_active_admin:
        others = await _active_admin_count(session, tenant_id, excluding=user_id)
        if others == 0:
            raise AppError(
                409,
                "LAST_ADMIN",
                "The last active Administrator cannot be removed or disabled.",
            )
    now = utcnow()
    if new_role != old_role:
        await execute(
            session,
            "UPDATE admin_accounts SET role = :role WHERE id = :id AND tenant_id = :tenant_id",
            {"role": new_role, "id": user_id, "tenant_id": tenant_id},
        )
        await execute(
            session,
            "UPDATE sessions SET revoked_at = :now WHERE admin_id = :id AND revoked_at IS NULL",
            {"now": now, "id": user_id},
        )
        await audit(
            session,
            tenant_id=tenant_id,
            event_type="USER_ROLE_CHANGED",
            actor_id=actor_id,
            entity_type="admin",
            entity_id=user_id,
            before={"role": old_role},
            after={"role": new_role},
            correlation_id=correlation_id,
        )
    if new_disabled != was_disabled:
        if new_disabled:
            await execute(
                session,
                "UPDATE admin_accounts SET disabled_at = :now WHERE id = :id AND tenant_id = :tenant_id",
                {"now": now, "id": user_id, "tenant_id": tenant_id},
            )
            await execute(
                session,
                "UPDATE sessions SET revoked_at = :now WHERE admin_id = :id AND revoked_at IS NULL",
                {"now": now, "id": user_id},
            )
            await audit(
                session,
                tenant_id=tenant_id,
                event_type="USER_DISABLED",
                actor_id=actor_id,
                entity_type="admin",
                entity_id=user_id,
                before={"disabled": False},
                after={"disabled": True},
                correlation_id=correlation_id,
            )
        else:
            await execute(
                session,
                "UPDATE admin_accounts SET disabled_at = NULL WHERE id = :id AND tenant_id = :tenant_id",
                {"id": user_id, "tenant_id": tenant_id},
            )
            await audit(
                session,
                tenant_id=tenant_id,
                event_type="USER_ENABLED",
                actor_id=actor_id,
                entity_type="admin",
                entity_id=user_id,
                before={"disabled": True},
                after={"disabled": False},
                correlation_id=correlation_id,
            )
    if new_full_name != old_full_name:
        await execute(
            session,
            "UPDATE admin_accounts SET full_name = :full_name WHERE id = :id AND tenant_id = :tenant_id",
            {"full_name": new_full_name, "id": user_id, "tenant_id": tenant_id},
        )
        await audit(
            session,
            tenant_id=tenant_id,
            event_type="USER_UPDATED",
            actor_id=actor_id,
            entity_type="admin",
            entity_id=user_id,
            before={"full_name": existing.get("full_name")},
            after={"full_name": new_full_name},
            correlation_id=correlation_id,
        )
    updated = dict(existing)
    updated["role"] = new_role
    updated["full_name"] = new_full_name
    updated["disabled_at"] = (existing.get("disabled_at") or now) if new_disabled else None
    return _user_view(updated)


async def admin_reset_user_password(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    user_id: UUID,
    body: UserPasswordResetIn,
    correlation_id: str,
) -> dict[str, str]:
    _require_user_admin_available()
    await _lock_tenant_admin_scope(session, tenant_id)
    target = await fetch_one(
        session,
        """
        SELECT id, login, disabled_at
        FROM admin_accounts
        WHERE id = :id AND tenant_id = :tenant_id
        FOR UPDATE
        """,
        {"id": user_id, "tenant_id": tenant_id},
    )
    if target is None:
        raise AppError(404, "USER_NOT_FOUND", "User not found.")
    try:
        validate_password(body.new_password, str(target["login"]))
    except PasswordPolicyError as exc:
        raise AppError(422, exc.code, str(exc)) from exc
    now = utcnow()
    await execute(
        session,
        "UPDATE admin_accounts SET password_hash = :password_hash WHERE id = :id AND tenant_id = :tenant_id",
        {
            "password_hash": hash_password(body.new_password),
            "id": user_id,
            "tenant_id": tenant_id,
        },
    )
    await execute(
        session,
        "UPDATE sessions SET revoked_at = :now WHERE admin_id = :id AND revoked_at IS NULL",
        {"now": now, "id": user_id},
    )
    await execute(
        session,
        """
        UPDATE password_reset_codes
        SET consumed_at = :now
        WHERE admin_id = :admin_id AND consumed_at IS NULL
        """,
        {"now": now, "admin_id": user_id},
    )
    await audit(
        session,
        tenant_id=tenant_id,
        event_type="USER_PASSWORD_RESET",
        actor_id=actor_id,
        entity_type="admin",
        entity_id=user_id,
        before=None,
        after={"login": target["login"], "sessions_revoked": True},
        correlation_id=correlation_id,
    )
    return {"status": "updated"}


async def change_admin_password(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    admin_id: UUID,
    session_id: UUID,
    body: PasswordIn,
    correlation_id: str,
) -> dict[str, str]:
    await _lock_tenant_admin_scope(session, tenant_id)
    account = await fetch_one(
        session,
        "SELECT password_hash, login FROM admin_accounts WHERE id = :id AND tenant_id = :tenant_id",
        {"id": admin_id, "tenant_id": tenant_id},
    )
    if account is None or not verify_password(account["password_hash"], body.current_password):
        raise AppError(401, "INVALID_CREDENTIALS", "Current password is incorrect.")
    try:
        validate_password(body.new_password, str(account["login"]))
    except PasswordPolicyError as exc:
        raise AppError(422, exc.code, str(exc)) from exc
    now = utcnow()
    await execute(
        session,
        "UPDATE admin_accounts SET password_hash = :password_hash WHERE id = :id AND tenant_id = :tenant_id",
        {
            "password_hash": hash_password(body.new_password),
            "id": admin_id,
            "tenant_id": tenant_id,
        },
    )
    await execute(
        session,
        "UPDATE sessions SET revoked_at = :now WHERE admin_id = :id AND revoked_at IS NULL AND id <> :session_id",
        {"now": now, "id": admin_id, "session_id": session_id},
    )
    await audit(
        session,
        tenant_id=tenant_id,
        event_type="AUTH_PASSWORD_CHANGED",
        actor_id=admin_id,
        entity_type="admin",
        entity_id=admin_id,
        before=None,
        after={"login": account["login"], "other_sessions_revoked": True},
        correlation_id=correlation_id,
    )
    return {"status": "updated"}


async def _record_failure(session: AsyncSession, login: str, now: Any) -> None:
    """Commit lockout state outside the request transaction, which rolls back on 401."""
    del session
    from factorix.platform.db import session_factory

    factory = session_factory()
    async with factory() as extra:
        current = await _lock_status(extra, login)
        window_started = current["window_started"] if current else None
        if isinstance(window_started, str):
            from datetime import datetime

            window_started = datetime.fromisoformat(window_started)
        if current is None or window_started is None or (now - window_started) > timedelta(minutes=WINDOW_MINUTES):
            await execute(
                extra,
                """
                INSERT INTO login_throttle (login, failed_count, window_started, locked_until)
                VALUES (:login, 1, :now, NULL)
                ON CONFLICT (login) DO UPDATE
                SET failed_count = 1, window_started = :now, locked_until = NULL
                """,
                {"login": login, "now": now},
            )
        else:
            failed = int(current["failed_count"]) + 1
            locked_until = now + timedelta(minutes=LOCK_MINUTES) if failed >= LOCK_AFTER else None
            await execute(
                extra,
                """
                UPDATE login_throttle
                SET failed_count = :failed, locked_until = :locked_until
                WHERE login = :login
                """,
                {"login": login, "failed": failed, "locked_until": locked_until},
            )
        await extra.commit()


async def principal_from_token(session: AsyncSession, token: str | None) -> dict[str, Any]:
    if not token:
        raise AppError(401, "UNAUTHENTICATED", "Authentication required.")
    compat = legacy_0026_compat_enabled()
    role_column = await _admin_role_column_available(session) if compat else True
    role_expr = "a.role" if role_column else "NULL AS role"
    row = await fetch_one(
        session,
        f"""
        SELECT s.id AS session_id, s.csrf_hash, s.expires_at, s.revoked_at,
               a.id AS admin_id, a.tenant_id, a.login, a.email, a.locale, a.timezone,
               a.full_name, {role_expr}, a.disabled_at
        FROM sessions s
        JOIN admin_accounts a ON a.id = s.admin_id
        WHERE s.token_hash = :token_hash
        """,
        {"token_hash": hash_token(token)},
    )
    if row is None or row["revoked_at"] is not None or row["disabled_at"] is not None:
        raise AppError(401, "UNAUTHENTICATED", "Invalid session.")
    expires = row["expires_at"]
    if isinstance(expires, str):
        from datetime import datetime

        expires = datetime.fromisoformat(expires)
    if expires <= utcnow():
        raise AppError(401, "SESSION_EXPIRED", "Session has expired.")
    if compat:
        if not role_column:
            # Explicit 0026 compatibility: only an already-validated existing account row gets
            # the built-in single-administrator semantics; missing principals raise above.
            row["role"] = ADMINISTRATOR
        else:
            canonical = principal_role(row)
            row["role"] = ADMINISTRATOR if canonical == ADMINISTRATOR else "UNKNOWN"
    else:
        row["role"] = principal_role(row) or "UNKNOWN"
    return row


def assert_csrf(header_token: str | None, csrf_hash: str) -> None:
    if not header_token or not tokens_equal(csrf_hash, header_token):
        raise AppError(403, "CSRF", "Missing or invalid CSRF token.")


async def execute_logout(session: AsyncSession, session_id: UUID) -> None:
    await execute(
        session,
        "UPDATE sessions SET revoked_at = :now WHERE id = :id AND revoked_at IS NULL",
        {"now": utcnow(), "id": session_id},
    )


async def touch_me(row: dict[str, Any]) -> dict[str, Any]:
    role = principal_role(row) or "UNKNOWN"
    return {
        "admin_id": row["admin_id"],
        "tenant_id": row["tenant_id"],
        "login": row["login"],
        "email": row.get("email") or "",
        "full_name": row.get("full_name") or row["login"],
        "locale": row["locale"],
        "timezone": row["timezone"],
        "role": role,
        "role_label": ROLE_DISPLAY_NAMES.get(role, "Unknown"),
        "permissions": permissions_for_role(role),
    }


_ACCEPTED = {"status": "accepted"}


async def request_password_reset(session: AsyncSession, body: ForgotIn, mailer: ResetMailer) -> dict[str, str]:
    """Always the same response. The code is never returned and unknown emails are not disclosed."""
    try:
        email = validate_email(body.email)
    except PasswordPolicyError:
        return dict(_ACCEPTED)
    account = await fetch_one(
        session,
        """
        SELECT id, tenant_id, disabled_at FROM admin_accounts WHERE lower(email) = :email
        """,
        {"email": email},
    )
    if account is None or account["disabled_at"] is not None:
        return dict(_ACCEPTED)
    now = utcnow()
    recent = await fetch_one(
        session,
        """
        SELECT COUNT(*) AS sent, MAX(created_at) AS latest
        FROM password_reset_codes
        WHERE admin_id = :admin_id AND created_at > :since
        """,
        {"admin_id": as_uuid(account["id"]), "since": now - timedelta(minutes=WINDOW_MINUTES)},
    )
    if recent and int(recent["sent"] or 0) >= RESET_ATTEMPTS:
        return dict(_ACCEPTED)
    latest = recent["latest"] if recent else None
    if latest is not None and (now - _as_datetime(latest)) < timedelta(seconds=60):
        return dict(_ACCEPTED)
    code = f"{secrets.randbelow(1_000_000):06d}"
    code_id = uuid4()
    await execute(
        session,
        """
        UPDATE password_reset_codes
        SET consumed_at = :now
        WHERE admin_id = :admin_id AND consumed_at IS NULL
        """,
        {"now": now, "admin_id": as_uuid(account["id"])},
    )
    await execute(
        session,
        """
        INSERT INTO password_reset_codes (id, admin_id, code_hash, expires_at, attempts, created_at)
        VALUES (:id, :admin_id, :code_hash, :expires_at, 0, :now)
        """,
        {
            "id": code_id,
            "admin_id": as_uuid(account["id"]),
            "code_hash": hash_token(code),
            "expires_at": now + timedelta(minutes=RESET_MINUTES),
            "now": now,
        },
    )
    await audit(
        session,
        tenant_id=as_uuid(account["tenant_id"]),
        event_type="AUTH_RESET_REQUESTED",
        actor_id=as_uuid(account["id"]),
        entity_type="admin",
        entity_id=as_uuid(account["id"]),
        before=None,
        after={"channel": "email"},
        correlation_id=uuid4().hex,
    )
    try:
        mailer.send_code(email, code)
    except AppError:
        await execute(session, "DELETE FROM password_reset_codes WHERE id = :id", {"id": code_id})
        return dict(_ACCEPTED)
    return dict(_ACCEPTED)


async def confirm_password_reset(session: AsyncSession, body: ResetIn) -> dict[str, str]:
    try:
        email = validate_email(body.email)
    except PasswordPolicyError as exc:
        raise AppError(401, "INVALID_CODE", "Code is incorrect or has expired.") from exc
    account = await fetch_one(
        session,
        """
        SELECT id, tenant_id, login, password_hash, disabled_at
        FROM admin_accounts WHERE lower(email) = :email
        """,
        {"email": email},
    )
    if account is None or account["disabled_at"] is not None:
        raise AppError(401, "INVALID_CODE", "Code is incorrect or has expired.")
    await _lock_tenant_admin_scope(session, as_uuid(account["tenant_id"]))
    now = utcnow()
    row = await fetch_one(
        session,
        """
        SELECT id, code_hash, expires_at, attempts
        FROM password_reset_codes
        WHERE admin_id = :admin_id AND consumed_at IS NULL
        ORDER BY created_at DESC
        LIMIT 1
        """,
        {"admin_id": as_uuid(account["id"])},
    )
    code = body.code.strip()
    expired = row is None or _as_datetime(row["expires_at"]) <= now
    exhausted = row is not None and int(row["attempts"]) >= RESET_ATTEMPTS
    matched = bool(row) and (not expired) and (not exhausted) and len(code) == 6 and code.isdigit() and tokens_equal(str(row["code_hash"]), code)
    if not matched:
        if row is not None and not expired and not exhausted and code.isdigit() and len(code) == 6:
            await _note_reset_failure(as_uuid(row["id"]))
        raise AppError(401, "INVALID_CODE", "Code is incorrect or has expired.")
    try:
        validate_password(body.new_password, str(account["login"]))
    except PasswordPolicyError as exc:
        raise AppError(422, exc.code, str(exc)) from exc
    await execute(
        session,
        "UPDATE admin_accounts SET password_hash = :password_hash WHERE id = :id",
        {"password_hash": hash_password(body.new_password), "id": as_uuid(account["id"])},
    )
    await execute(
        session,
        """
        UPDATE password_reset_codes
        SET consumed_at = :now
        WHERE admin_id = :admin_id AND consumed_at IS NULL
        """,
        {"now": now, "admin_id": as_uuid(account["id"])},
    )
    await execute(
        session,
        "UPDATE sessions SET revoked_at = :now WHERE admin_id = :id AND revoked_at IS NULL",
        {"now": now, "id": as_uuid(account["id"])},
    )
    await audit(
        session,
        tenant_id=as_uuid(account["tenant_id"]),
        event_type="AUTH_RESET_COMPLETED",
        actor_id=as_uuid(account["id"]),
        entity_type="admin",
        entity_id=as_uuid(account["id"]),
        before=None,
        after={"login": account["login"]},
        correlation_id=uuid4().hex,
    )
    return {"status": "updated"}


async def _note_reset_failure(code_id: UUID) -> None:
    from factorix.platform.db import session_factory

    factory = session_factory()
    async with factory() as extra:
        await execute(
            extra,
            "UPDATE password_reset_codes SET attempts = attempts + 1 WHERE id = :id AND consumed_at IS NULL",
            {"id": code_id},
        )
        await extra.commit()


def require_bootstrap_token(settings: Settings, presented: str | None) -> None:
    expected = settings.bootstrap_token
    if settings.environment == "development" and not expected:
        return
    if not expected or not presented:
        raise AppError(403, "BOOTSTRAP_DISABLED", "Admin bootstrap is not enabled.")
    import hmac

    if not hmac.compare_digest(expected, presented):
        raise AppError(403, "BOOTSTRAP_DENIED", "Setup code is incorrect.")


def safe_settings_view() -> dict[str, Any]:
    return {"users_roles_editor": False, "ot_writes": False, "demo_seed": False}


async def revert_to_zero(session: AsyncSession) -> int:
    """Permanently disabled (A4(c) safety guard). Kept only so old imports keep resolving.

    The former body ran ``TRUNCATE <every public table> RESTART IDENTITY CASCADE`` (configuration, accounts and
    all). It must never be reachable again: it raises before touching the session. Clearing telemetry is the
    selective reset (``modules.telemetry_reset``, ``/api/v1/admin/telemetry-reset``).
    """
    raise AppError(
        410,
        "ENDPOINT_GONE",
        "Destructive revert-to-zero is permanently disabled. Use the selective telemetry reset instead.",
    )
