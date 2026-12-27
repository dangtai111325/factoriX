"""HTTP dependency adapters for installation roles and machine credentials."""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.fleet.machine_auth import authenticate_machine_peer
from factorix.application.installation.capabilities import ALL_CAPABILITIES
from factorix.application.installation.service import enforce_capability
from factorix.platform.errors import AppError
from factorix.transport.http.deps import admin, db_session


def require_machine_peer(
    *,
    required_scope: str = "replication",
    required_local_role: str | None = "CENTER",
) -> Callable[..., Awaitable[dict[str, Any]]]:
    """Authenticate machine Bearer token against active `peer_trust` rows; reject human cookies."""

    async def _guard(
        request: Request,
        session: AsyncSession = Depends(db_session, scope="function"),
    ) -> dict[str, Any]:
        scheme = (request.url.scheme or "").lower()
        allow_insecure = os.environ.get("FACTORIX_ALLOW_INSECURE_LOCAL_TEST", "").strip() in {"1", "true", "TRUE"}
        if scheme != "https" and not allow_insecure:
            raise AppError(
                403,
                "HTTPS_REQUIRED",
                "Replication endpoints require HTTPS transport on the replication port (:8443).",
            )

        return await authenticate_machine_peer(
            session, request.headers.get("authorization"),
            required_scope=required_scope, required_local_role=required_local_role,
        )

    return _guard


def require_capability(capability: str) -> Callable[..., Awaitable[dict[str, Any]]]:
    """Return a FastAPI dependency that enforces a capability of the persisted installation role."""
    if capability not in ALL_CAPABILITIES:
        raise ValueError(f"Unknown capability: {capability}")

    async def _guard(
        request: Request,
        principal: dict[str, Any] = Depends(admin),
        session: AsyncSession = Depends(db_session, scope="function"),
    ) -> dict[str, Any]:
        return await enforce_capability(
            session, principal, capability, method=request.method, path=request.url.path,
        )

    return _guard
