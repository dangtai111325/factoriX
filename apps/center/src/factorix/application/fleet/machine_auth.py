"""Dedicated machine-to-machine peer authentication (separate from human cookies/CSRF)."""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.installation import get_profile
from factorix.modules.common import as_uuid, fetch_one, utcnow
from factorix.platform.errors import AppError
from factorix.platform.security import hash_token


def require_machine_peer(
    *,
    required_scope: str = "replication",
    required_local_role: str | None = "CENTER",
) -> Callable[..., Awaitable[dict[str, Any]]]:
    """Authenticate machine Bearer token against active `peer_trust` rows; reject human cookies."""
    from factorix.transport.http.deps import db_session

    async def _guard(
        request: Request,
        session: AsyncSession = Depends(db_session),
    ) -> dict[str, Any]:
        scheme = (request.url.scheme or "").lower()
        allow_insecure = os.environ.get("FACTORIX_ALLOW_INSECURE_LOCAL_TEST", "").strip() in {"1", "true", "TRUE"}
        if scheme != "https" and not allow_insecure:
            raise AppError(
                403,
                "HTTPS_REQUIRED",
                "Replication endpoints require HTTPS transport on the replication port (:8443).",
            )

        auth_header = (request.headers.get("authorization") or "").strip()
        if not auth_header.lower().startswith("bearer "):
            raise AppError(401, "MACHINE_UNAUTHORIZED", "Missing Bearer machine credential.")
        raw_token = auth_header[7:].strip()
        if not raw_token:
            raise AppError(401, "MACHINE_UNAUTHORIZED", "Empty Bearer machine credential.")

        profile = await get_profile(session)
        if profile is None:
            raise AppError(409, "INSTALLATION_NOT_INITIALIZED", "Installation is not initialized.")
        local_role = str(profile["role"]).upper()
        if required_local_role and local_role != required_local_role:
            raise AppError(
                403,
                "ROLE_NOT_SUPPORTED",
                f"Machine route requires local role {required_local_role}, not {local_role}.",
            )

        row = await fetch_one(
            session,
            """
            SELECT pt.*, fi.enrollment_state, fi.label AS fleet_label
            FROM peer_trust pt
            LEFT JOIN fleet_installations fi ON fi.id = pt.fleet_installation_id
            WHERE pt.token_hash = :token_hash
            LIMIT 1
            """,
            {"token_hash": hash_token(raw_token)},
        )
        if row is None:
            raise AppError(401, "MACHINE_UNAUTHORIZED", "Invalid machine credential.")

        if str(row["state"]) not in {"ACTIVE", "ROTATING"} or row.get("revoked_at") is not None:
            raise AppError(401, "CREDENTIAL_REVOKED", "Machine credential has been revoked or disconnected.")

        expires_at = row.get("expires_at")
        if expires_at is not None and expires_at <= utcnow():
            raise AppError(401, "CREDENTIAL_EXPIRED", "Machine credential has expired.")

        scopes = list(row.get("scopes_json") or [])
        if required_scope and required_scope not in scopes:
            raise AppError(403, "MACHINE_SCOPE_DENIED", f"Credential lacks required '{required_scope}' scope.")

        return {
            "peer_trust_id": as_uuid(row["id"]),
            "tenant_id": as_uuid(row["tenant_id"]),
            "fleet_installation_id": as_uuid(row["fleet_installation_id"]) if row.get("fleet_installation_id") else None,
            "origin_installation_id": as_uuid(row["peer_installation_id"]),
            "origin_tenant_id": as_uuid(row["peer_tenant_id"]),
            "peer_role": str(row["peer_role"]).upper(),
            "peer_label": str(row.get("fleet_label") or row.get("peer_label") or ""),
            "peer_endpoint": str(row["peer_endpoint"]),
            "peer_tls_fingerprint": str(row["peer_tls_fingerprint"]),
            "credential_id": as_uuid(row["credential_id"]),
            "key_version": int(row["key_version"]),
            "enrollment_state": row.get("enrollment_state"),
            "scopes": scopes,
        }

    return _guard
