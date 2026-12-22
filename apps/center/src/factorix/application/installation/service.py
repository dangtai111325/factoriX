"""Installation singleton profile lifecycle, validation, and role capability guards."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.installation.capabilities import (
    ALL_CAPABILITIES,
    capabilities_for_role,
)
from factorix.application.installation.tls_identity import (
    ensure_tls_identity,
    read_tls_fingerprint,
)
from factorix.modules.common import as_uuid, audit, execute, fetch_one, utcnow
from factorix.modules.identity import BootstrapIn, bootstrap_admin
from factorix.platform.errors import AppError

_SETUP_ADVISORY_LOCK_KEY = 74200101
_UNSET = object()


class InstallationAdminIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    login: str
    email: str
    password: str
    full_name: str = ""
    locale: str = "en"


class InstallationSetupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: str
    display_name: str
    timezone: str = "UTC"
    advertised_endpoint: str | None = None
    idempotency_key: str | None = Field(default=None, max_length=128)
    admin: InstallationAdminIn


class InstallationSettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    display_name: str | None = None
    timezone: str | None = None
    advertised_endpoint: str | None = None


def validate_role(role: str) -> str:
    cleaned = (role or "").strip().upper()
    if cleaned not in {"EDGE", "CENTER"}:
        raise AppError(
            422,
            "INVALID_ROLE",
            "Deployment role must be EDGE or CENTER.",
            field_errors={"role": "Choose EDGE or CENTER."},
        )
    return cleaned


def validate_display_name(display_name: str) -> str:
    cleaned = (display_name or "").strip()
    if not cleaned or len(cleaned) > 100 or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise AppError(
            422,
            "INVALID_DISPLAY_NAME",
            "Installation name must be 1 to 100 visible characters with no control characters.",
            field_errors={"display_name": "Must be 1 to 100 printable characters."},
        )
    return cleaned


def validate_timezone(timezone_name: str) -> str:
    cleaned = (timezone_name or "").strip()
    if not cleaned or len(cleaned) > 64 or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise AppError(
            422,
            "INVALID_TIMEZONE",
            "Timezone must be a valid IANA timezone identifier.",
            field_errors={"timezone": "Provide a valid IANA timezone (e.g. Europe/Berlin, UTC)."},
        )
    try:
        ZoneInfo(cleaned)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise AppError(
            422,
            "INVALID_TIMEZONE",
            f"Unknown timezone '{cleaned}'.",
            field_errors={"timezone": "Provide a valid IANA timezone (e.g. Europe/Berlin, UTC)."},
        ) from exc
    return cleaned


def validate_advertised_endpoint(endpoint: str | None) -> str | None:
    if endpoint is None:
        return None
    cleaned = endpoint.strip()
    if not cleaned:
        return None
    if len(cleaned) > 255 or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise AppError(
            422,
            "INVALID_ENDPOINT",
            "Advertised endpoint must be a clean https:// URL without spaces or control characters.",
            field_errors={"advertised_endpoint": "Invalid endpoint URL."},
        )
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise AppError(
            422,
            "INVALID_ENDPOINT",
            "Advertised endpoint must be an https://host[:port][/path] URL without credentials, query, or fragment.",
            field_errors={"advertised_endpoint": "Use https://host[:port] with no credentials, query, or fragment."},
        )
    return cleaned.rstrip("/") if parsed.path == "/" else cleaned


def _setup_payload_hash(body: InstallationSetupIn, role: str, display_name: str, tz: str, endpoint: str | None) -> str:
    canonical = json.dumps(
        {
            "role": role,
            "display_name": display_name,
            "timezone": tz,
            "advertised_endpoint": endpoint,
            "login": body.admin.login.strip(),
            "email": body.admin.email.strip().lower(),
            "full_name": body.admin.full_name.strip(),
            "locale": body.admin.locale.strip(),
            "pw_sha": hashlib.sha256(body.admin.password.encode("utf-8")).hexdigest(),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _is_postgres_session(session: AsyncSession) -> bool:
    try:
        bind = session.get_bind()
        return getattr(getattr(bind, "dialect", None), "name", "") == "postgresql"
    except Exception:
        return False


async def _harden_sync_transaction(session: AsyncSession, *, lock_setup: bool = False) -> None:
    if not _is_postgres_session(session):
        return
    await session.execute(text("SET LOCAL synchronous_commit = on"))
    if lock_setup:
        await session.execute(text("SELECT pg_advisory_xact_lock(:lock_key)"), {"lock_key": _SETUP_ADVISORY_LOCK_KEY})


def _serialize_profile(row: dict[str, Any], *, data_dir: Path | str | None = None) -> dict[str, Any]:
    from factorix.platform.settings import get_settings
    role = str(row["role"]).upper()
    tls_fp = row.get("tls_fingerprint") or read_tls_fingerprint(data_dir)
    return {
        "initialized": True,
        "setup_required": False,
        "installation_id": str(row["installation_id"]),
        "role": role,
        "display_name": str(row["display_name"]),
        "timezone": str(row.get("timezone") or "UTC"),
        "advertised_endpoint": row.get("advertised_endpoint"),
        "tls_fingerprint": tls_fp,
        "schema_version": int(row.get("schema_version") or 1),
        "version": int(row.get("version") or 1),
        "initialized_at": row["initialized_at"],
        "updated_at": row["updated_at"],
        "capabilities": {**capabilities_for_role(role), "can_permanent_delete": get_settings().permanent_delete_enabled},
    }


async def get_profile(session: AsyncSession) -> dict[str, Any] | None:
    return await fetch_one(session, "SELECT * FROM installation_profile WHERE singleton_id = 1", {})


async def get_public_status(session: AsyncSession) -> dict[str, Any]:
    row = await get_profile(session)
    if row is not None:
        return {"initialized": True, "setup_required": False}
    existing_admin = await fetch_one(session, "SELECT id FROM admin_accounts WHERE disabled_at IS NULL LIMIT 1", {})
    initialized = existing_admin is not None
    return {"initialized": initialized, "setup_required": not initialized}


async def get_authenticated_profile(session: AsyncSession, *, data_dir: Path | str | None = None) -> dict[str, Any]:
    row = await get_profile(session)
    if row is None:
        raise AppError(409, "INSTALLATION_NOT_INITIALIZED", "Complete initial installation setup first.")
    return _serialize_profile(row, data_dir=data_dir)


async def ensure_default_edge_profile(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    display_name: str,
    timezone_name: str,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Create the default EDGE installation profile alongside legacy `/auth/bootstrap` if none exists."""
    await _harden_sync_transaction(session, lock_setup=True)
    existing = await get_profile(session)
    if existing is not None:
        return _serialize_profile(existing, data_dir=data_dir)
    cleaned_name = validate_display_name(display_name)
    cleaned_tz = validate_timezone(timezone_name)
    installation_id = uuid4()
    tls_fp = read_tls_fingerprint(data_dir)
    if tls_fp is None and data_dir is not None:
        _, _, tls_fp = ensure_tls_identity(data_dir, str(installation_id))
    now = utcnow()
    row = await fetch_one(
        session,
        """
        INSERT INTO installation_profile (
            singleton_id, installation_id, role, display_name, timezone,
            tls_fingerprint, schema_version, version, created_at, initialized_at, updated_at
        )
        VALUES (1, :installation_id, 'EDGE', :display_name, :timezone, :tls_fingerprint, 1, 1, :now, :now, :now)
        RETURNING *
        """,
        {
            "installation_id": installation_id,
            "display_name": cleaned_name,
            "timezone": cleaned_tz,
            "tls_fingerprint": tls_fp,
            "now": now,
        },
    )
    assert row is not None
    del tenant_id
    return _serialize_profile(row, data_dir=data_dir)


async def setup_installation(
    session: AsyncSession,
    body: InstallationSetupIn,
    *,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Atomically initialize singleton installation role + initial administrator account."""
    role = validate_role(body.role)
    display_name = validate_display_name(body.display_name)
    tz = validate_timezone(body.timezone)
    endpoint = validate_advertised_endpoint(body.advertised_endpoint)
    idem_key = (body.idempotency_key or "").strip() or None
    payload_hash = _setup_payload_hash(body, role, display_name, tz, endpoint)

    await _harden_sync_transaction(session, lock_setup=True)

    existing = await get_profile(session)
    if existing is not None:
        if (
            idem_key is not None
            and existing.get("idempotency_key") == idem_key
            and existing.get("setup_payload_hash") == payload_hash
        ):
            return _serialize_profile(existing, data_dir=data_dir)
        raise AppError(409, "ALREADY_INITIALIZED", "Installation role and administrator have already been configured.")

    boot_result = await bootstrap_admin(
        session,
        BootstrapIn(
            login=body.admin.login,
            email=body.admin.email,
            password=body.admin.password,
            full_name=body.admin.full_name,
            display_name=display_name,
            locale=body.admin.locale,
            timezone=tz,
        ),
        actor_ip_note="",
    )

    installation_id = uuid4()
    tls_fp = read_tls_fingerprint(data_dir)
    if tls_fp is None and data_dir is not None:
        _, _, tls_fp = ensure_tls_identity(data_dir, str(installation_id))

    now = utcnow()
    row = await fetch_one(
        session,
        """
        INSERT INTO installation_profile (
            singleton_id, installation_id, role, display_name, timezone,
            advertised_endpoint, tls_fingerprint, schema_version, version,
            idempotency_key, setup_payload_hash, created_at, initialized_at, updated_at
        )
        VALUES (
            1, :installation_id, :role, :display_name, :timezone,
            :advertised_endpoint, :tls_fingerprint, 1, 1,
            :idempotency_key, :setup_payload_hash, :now, :now, :now
        )
        RETURNING *
        """,
        {
            "installation_id": installation_id,
            "role": role,
            "display_name": display_name,
            "timezone": tz,
            "advertised_endpoint": endpoint,
            "tls_fingerprint": tls_fp,
            "idempotency_key": idem_key,
            "setup_payload_hash": payload_hash,
            "now": now,
        },
    )
    assert row is not None

    await audit(
        session,
        tenant_id=as_uuid(boot_result["tenant_id"]),
        event_type="INSTALLATION_SETUP",
        actor_id=as_uuid(boot_result["admin_id"]),
        entity_type="installation",
        entity_id=installation_id,
        before=None,
        after={"role": role, "display_name": display_name, "timezone": tz},
        correlation_id=uuid4().hex,
    )
    profile = _serialize_profile(row, data_dir=data_dir)
    profile["admin"] = boot_result
    return profile


async def update_settings(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    body: InstallationSettingsIn,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Update mutable installation profile fields with optimistic version check."""
    await _harden_sync_transaction(session, lock_setup=False)
    existing = await get_profile(session)
    if existing is None:
        raise AppError(409, "INSTALLATION_NOT_INITIALIZED", "Complete initial installation setup first.")

    fields_set = body.model_fields_set
    new_name = (
        validate_display_name(body.display_name or "")
        if "display_name" in fields_set
        else str(existing["display_name"])
    )
    new_tz = (
        validate_timezone(body.timezone or "")
        if "timezone" in fields_set
        else str(existing["timezone"])
    )
    new_endpoint = (
        validate_advertised_endpoint(body.advertised_endpoint)
        if "advertised_endpoint" in fields_set
        else existing.get("advertised_endpoint")
    )

    now = utcnow()
    updated = await fetch_one(
        session,
        """
        UPDATE installation_profile
        SET display_name = :display_name,
            timezone = :timezone,
            advertised_endpoint = :advertised_endpoint,
            version = version + 1,
            updated_at = :now
        WHERE singleton_id = 1 AND version = :expected_version
        RETURNING *
        """,
        {
            "display_name": new_name,
            "timezone": new_tz,
            "advertised_endpoint": new_endpoint,
            "expected_version": body.expected_version,
            "now": now,
        },
    )
    if updated is None:
        raise AppError(
            409,
            "VERSION_CONFLICT",
            "Installation settings were modified concurrently; reload and retry.",
        )

    await audit(
        session,
        tenant_id=tenant_id,
        event_type="INSTALLATION_SETTINGS_UPDATED",
        actor_id=actor_id,
        entity_type="installation",
        entity_id=as_uuid(updated["installation_id"]),
        before={
            "display_name": existing["display_name"],
            "timezone": existing["timezone"],
            "advertised_endpoint": existing.get("advertised_endpoint"),
            "version": existing["version"],
        },
        after={
            "display_name": updated["display_name"],
            "timezone": updated["timezone"],
            "advertised_endpoint": updated.get("advertised_endpoint"),
            "version": updated["version"],
        },
        correlation_id=uuid4().hex,
    )
    return _serialize_profile(updated, data_dir=data_dir)


def require_capability(capability: str) -> Callable[..., Awaitable[dict[str, Any]]]:
    """Return a FastAPI dependency that enforces a capability of the persisted installation role."""
    if capability not in ALL_CAPABILITIES:
        raise ValueError(f"Unknown capability: {capability}")

    from factorix.transport.http.deps import admin, db_session

    async def _guard(
        request: Request,
        principal: dict[str, Any] = Depends(admin),
        session: AsyncSession = Depends(db_session, scope="function"),
    ) -> dict[str, Any]:
        profile = await get_profile(session)
        if profile is None:
            raise AppError(
                409,
                "INSTALLATION_NOT_INITIALIZED",
                "Complete initial installation setup before performing this operation.",
            )
        role = str(profile["role"]).upper()
        caps = capabilities_for_role(role)
        if not caps.get(capability, False):
            await audit(
                session,
                tenant_id=as_uuid(principal["tenant_id"]),
                event_type="CAPABILITY_DENIED",
                actor_id=as_uuid(principal["admin_id"]),
                entity_type="installation",
                entity_id=as_uuid(profile["installation_id"]),
                before=None,
                after={
                    "role": role,
                    "required_capability": capability,
                    "method": request.method,
                    "path": request.url.path,
                },
                correlation_id=uuid4().hex,
            )
            await session.commit()
            raise AppError(
                403,
                "ROLE_NOT_SUPPORTED",
                f"Operation requires capability '{capability}', which is disabled on a {role} installation.",
            )
        return profile

    return _guard
