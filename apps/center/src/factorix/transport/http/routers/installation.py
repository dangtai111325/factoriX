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


# Browser timing capture is explicitly enabled alongside LIVE_TRACE and is
# process-local, bounded and restricted to the requesting administrator.
from pydantic import BaseModel, Field
from uuid import UUID
from factorix.application import browser_trace
from factorix.modules.common import fetch_all

class BrowserTraceStart(BaseModel):
    signal_ids: list[UUID] = Field(min_length=1, max_length=32)

class BrowserTraceBatch(BaseModel):
    batch_id: UUID
    rows: list[dict[str, Any]] = Field(max_length=64)
    dropped: int = Field(default=0, ge=0, le=1000000)

@router.post("/api/v1/system/browser-trace")
async def start_browser_trace(body: BrowserTraceStart, principal: dict[str, Any] = Depends(admin),
                              session: AsyncSession = Depends(db_session, scope="function")) -> dict:
    tenant, actor = _ids(principal)
    rows = await fetch_all(session, """
        SELECT id FROM signal_definitions WHERE tenant_id=:tenant AND id=ANY(:ids)
        UNION
        SELECT rs.center_id AS id FROM replica_signals rs
        JOIN fleet_installations fi ON fi.tenant_id=rs.tenant_id
          AND fi.origin_installation_id=rs.origin_installation_id
        WHERE rs.tenant_id=:tenant AND rs.center_id=ANY(:ids) AND rs.status='ACTIVE'
          AND rs.accessible=TRUE AND fi.enrollment_state='CONFIRMED' AND fi.revoked_at IS NULL
    """, {"tenant": tenant, "ids": body.signal_ids})
    if {str(r["id"]) for r in rows} != set(map(str, body.signal_ids)):
        raise AppError(404, "TRACE_SCOPE", "One or more signals are unavailable.")
    return browser_trace.start(tenant, actor, body.signal_ids)

@router.post("/api/v1/system/browser-trace/{trace_id}/renew")
async def renew_browser_trace(trace_id: UUID, principal: dict[str, Any] = Depends(admin)) -> dict:
    tenant, actor = _ids(principal)
    return browser_trace.renew(str(trace_id), tenant, actor)

@router.post("/api/v1/system/browser-trace/{trace_id}/stop")
async def stop_browser_trace(trace_id: UUID, principal: dict[str, Any] = Depends(admin)) -> dict:
    tenant, actor = _ids(principal)
    return browser_trace.stop(str(trace_id), tenant, actor)

@router.post("/api/v1/system/browser-trace/{trace_id}/rows")
async def append_browser_trace(trace_id: UUID, body: BrowserTraceBatch,
                               principal: dict[str, Any] = Depends(admin)) -> dict:
    tenant, actor = _ids(principal)
    return browser_trace.append(str(trace_id), tenant, actor, body.batch_id, body.rows, body.dropped)

@router.get("/api/v1/system/browser-trace/{trace_id}")
async def read_browser_trace(trace_id: UUID, after: int = 0, limit: int = 1000,
                             principal: dict[str, Any] = Depends(admin)) -> dict:
    tenant, actor = _ids(principal)
    return browser_trace.read(str(trace_id), tenant, actor, after, limit)
