"""Installation profile status, atomic first-run setup, and mutable settings endpoints."""

from __future__ import annotations

import hmac
import os
import re
import time
from typing import Any
from urllib.parse import urlsplit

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
    session: AsyncSession = Depends(db_session, scope="function"),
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
    profile = await get_authenticated_profile(session, data_dir=_settings().data_dir)
    return {**profile, "release_version": os.environ.get("FACTORIX_RELEASE_VERSION", "").strip() or None}


_FIRST_RUN_PROOF = re.compile(r"v1\.([1-9][0-9]{0,10})\.([0-9a-f]{32})\.([0-9a-f]{64})", re.ASCII)


def _valid_first_run_proof(proof: str, key: str, origin: str, now: int) -> bool:
    match = _FIRST_RUN_PROOF.fullmatch(proof) if len(proof) <= 112 else None
    if match is None or not key:
        return False
    issued, nonce, tag = match.groups()
    if not -30 <= now - int(issued) <= 900:
        return False
    try:
        url = urlsplit(origin)
        valid_transport = url.scheme == "https" or (url.scheme == "http" and url.hostname == "127.0.0.1")
    except ValueError:
        return False
    if not (valid_transport and url.hostname and url.username is None and url.password is None
            and not url.path and not url.query and not url.fragment):
        return False
    message = f"factorix-first-run-v1\n{issued}\n{nonce}\n{origin}".encode("utf-8")
    return hmac.compare_digest(hmac.digest(key.encode("utf-8"), message, "sha256").hex(), tag)


@router.post("/api/v1/installation/setup", status_code=201)
async def setup(
    request: Request,
    body: InstallationSetupIn,
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    """Atomically initialize singleton role (EDGE/CENTER) + initial admin + TLS identity."""
    cfg = _settings()
    proofs = request.headers.getlist("x-factorix-setup-handoff")
    bootstrap = request.headers.getlist("x-bootstrap-token")
    if proofs:
        if (bootstrap or len(proofs) != 1
                or not _valid_first_run_proof(proofs[0], cfg.bootstrap_token, cfg.web_origin.rstrip("/"), int(time.time()))):
            raise AppError(403, "SETUP_HANDOFF_DENIED", "Reopen FactoriX Manager and choose Continue setup.")
    else:
        require_bootstrap_token(cfg, request.headers.get("x-bootstrap-token"))
    result = await setup_installation(session, body, data_dir=cfg.data_dir)
    await _commit_now(session)
    return result


@router.patch("/api/v1/installation/settings")
async def patch_installation_settings(
    body: InstallationSettingsIn,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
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
