"""Installation profile status, atomic first-run setup, and mutable settings endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.installation import (
    InstallationSettingsIn,
    InstallationSetupIn,
    get_authenticated_profile,
    get_public_status,
    setup_installation,
    update_settings,
)
from factorix.modules import identity
from factorix.modules.identity import SESSION_COOKIE, principal_from_token, require_bootstrap_token
from factorix.platform.errors import AppError
from factorix.transport.http.deps import _commit_now, _ids, _settings, admin, db_session
from factorix.transport.http.routing import RouteTable

router = RouteTable()


@router.get("/api/v1/installation")
async def get_installation(
    request: Request,
    session: AsyncSession = Depends(db_session),
) -> dict[str, Any]:
    """Return minimal public setup status anonymously, or full profile + capabilities when signed in."""
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        try:
            await identity.touch_me(await principal_from_token(session, token))
        except AppError:
            token = None
    if not token:
        return await get_public_status(session)
    return await get_authenticated_profile(session, data_dir=_settings().data_dir)


@router.post("/api/v1/installation/setup", status_code=201)
async def setup(
    request: Request,
    body: InstallationSetupIn,
    session: AsyncSession = Depends(db_session),
) -> dict[str, Any]:
    """Atomically initialize singleton role (EDGE/CENTER) + initial admin + TLS identity."""
    cfg = _settings()
    require_bootstrap_token(cfg, request.headers.get("x-bootstrap-token"))
    result = await setup_installation(session, body, data_dir=cfg.data_dir)
    await _commit_now(session)
    return result


@router.patch("/api/v1/installation/settings")
async def patch_installation_settings(
    body: InstallationSettingsIn,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session),
) -> dict[str, Any]:
    """Update display_name, timezone, or advertised_endpoint with optimistic version lock."""
    tenant_id, actor_id = _ids(principal)
    return await update_settings(
        session,
        tenant_id=tenant_id,
        actor_id=actor_id,
        body=body,
        data_dir=_settings().data_dir,
    )
