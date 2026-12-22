"""Shared HTTP dependencies: settings, DB session, admin principal, the WebSocket hub, time parsing. Moved verbatim from ``factorix.transport.app`` (R2-E B2, move-only)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.modules.common import as_uuid, fetch_one
from factorix.platform.after_commit import flush, listen
from factorix.platform.permissions import (
    ADMINISTRATOR,
    authorize_request,
    explicit_path_object_refs,
    permissions_for_role,
    principal_role,
)
from factorix.transport.hub import Hub
from factorix.modules.identity import SESSION_COOKIE, assert_csrf, principal_from_token
from factorix.platform.db import session_factory
from factorix.platform.errors import AppError
from factorix.platform.settings import Settings, get_settings


_INITIAL_SETTINGS = settings = get_settings()
logger = logging.getLogger("factorix.transport.app")


def _settings() -> Settings:
    """Resolve current settings while still honoring test monkeypatches on `app.settings`."""
    return get_settings() if settings is _INITIAL_SETTINGS else settings


async def _flush_events(session: AsyncSession) -> None:
    try:
        await flush(session)
    except Exception:  # noqa: BLE001 - push delivery must never turn a committed request into an error
        logger.exception("After-commit event delivery failed")


async def db_session() -> AsyncIterator[AsyncSession]:
    """Bind with function scope so commit and event flush precede HTTP success.

    FastAPI's default request scope sends the response first. A following
    request could then miss a login, a hierarchy change or a replicated write.
    All consumers, including principal checks, share the same dependency scope.
    """
    factory = session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            session.info.pop("fx_events", None)
            raise
        else:
            await _flush_events(session)


async def _commit_now(session: AsyncSession) -> None:
    """Commit at an explicit intermediate durability boundary.

    Used where the caller acts on the response: the edge marks outbox rows ACKED, so the rows must
    be durable first. After-commit events are delivered right after the commit.
    """
    await session.commit()
    await _flush_events(session)


async def _enforce_path_object_scope(
    session: AsyncSession,
    principal: dict[str, Any],
    path_params: dict[str, Any],
) -> None:
    refs = explicit_path_object_refs(path_params)
    if not refs:
        return
    tenant_id = as_uuid(principal["tenant_id"])
    for parameter, table, object_id in refs:
        if parameter == "remote_dashboard_id":
            sql = """SELECT 1 AS found FROM replica_dashboards rd
                JOIN fleet_installations fi ON fi.tenant_id = rd.tenant_id
                  AND fi.origin_installation_id = rd.origin_installation_id
                WHERE rd.center_id = :id AND rd.tenant_id = :tenant_id
                  AND rd.accessible = TRUE AND fi.enrollment_state = 'CONFIRMED'
                  AND rd.published_revision > 0 LIMIT 1"""
        else:
            sql = f"SELECT 1 AS found FROM {table} WHERE id = :id AND tenant_id = :tenant_id LIMIT 1"
        found = await fetch_one(
            session,
            sql,
            {"id": object_id, "tenant_id": tenant_id},
        )
        if found is None:
            raise AppError(404, "NOT_FOUND", "Resource not found.")


async def admin(request: Request, session: AsyncSession = Depends(db_session, scope="function")) -> dict[str, Any]:
    row = await principal_from_token(session, request.cookies.get(SESSION_COOKIE))
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        assert_csrf(request.headers.get("x-csrf-token"), row["csrf_hash"])
    principal = dict(row)
    role = principal_role(row)
    principal["role"] = role or "UNKNOWN"
    principal["permissions"] = permissions_for_role(role)
    principal["is_admin"] = role == ADMINISTRATOR
    route = request.scope.get("route")
    route_path = getattr(route, "path", None) or request.url.path
    authorize_request(
        principal,
        request.method,
        route_path,
        path_params=request.path_params,
    )
    await _enforce_path_object_scope(session, principal, dict(request.path_params))
    return principal


def _ids(row: dict[str, Any]) -> tuple[Any, Any]:
    return as_uuid(row["tenant_id"]), as_uuid(row["admin_id"])


hub = Hub()


async def _publish_committed(events: list[dict[str, Any]]) -> None:
    hub.dispatch(events)


listen(_publish_committed)


async def _run_step(name: str, step: Any) -> None:
    """Run one background step in its own session; failures are logged and never stop the loop."""
    started = time.monotonic()
    try:
        async with session_factory()() as session:
            await step(session)
            await session.commit()
            await _flush_events(session)
        elapsed = time.monotonic() - started
        if elapsed > SLOW_REQUEST_S:
            logger.warning("Background step %s took %.2f s", name, elapsed)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - one failing step must not stop the others
        logger.exception("Background step %s failed", name)


def _opt_time(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    return None


SLOW_REQUEST_S = 1.0


def _time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise AppError(422, "TIMEZONE", "Timestamps must include a timezone.")
    return parsed.astimezone(timezone.utc)
