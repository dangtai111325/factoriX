"""WebSocket ``/stream``: subscribe signals/models/recorded tables/catalog/health, initial snapshot,
``latest`` frames. Moved verbatim from ``factorix.transport.app`` (R2-E B2, move-only)."""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any
from uuid import UUID, uuid4

from fastapi import WebSocket, WebSocketDisconnect

from factorix.modules import telemetry
from factorix.modules.common import as_uuid, audit, fetch_all, iso_ms, utcnow
from factorix.transport.hub import HEARTBEAT_INTERVAL_S, Channel, origin_allowed
from factorix.modules.identity import SESSION_COOKIE, principal_from_token
from factorix.platform.db import session_factory
from factorix.platform.errors import AppError
from factorix.platform.permissions import (
    HISTORY_READ,
    METADATA_READ,
    STORAGE_READ,
    enforce_object_scope,
    normalize_role,
    stream_access_allowed,
    stream_message_allowed,
    stream_op_allowed,
)

from factorix.transport.http.routing import RouteTable

from factorix.transport.http.deps import _settings, hub

router = RouteTable()


STREAM_MAX_SIGNALS = 5000
STREAM_MAX_GROUPS = 500


#: Recorded table keys are ``<database>.<subtable>`` (TDengine identifiers).
_SUBTABLE_KEY = re.compile(r"^[A-Za-z0-9_]+\.[A-Za-z0-9_]+$")
STREAM_MAX_SUBTABLES = 200
#: Revalidate the session cookie while a socket streams (heartbeats guarantee this runs when idle).
STREAM_SESSION_REVALIDATE_S = 2.0


def _stream_ids(values: Any, limit: int) -> list[UUID]:
    if not isinstance(values, list):
        return []
    ids: list[UUID] = []
    for item in values[:limit]:
        try:
            ids.append(UUID(str(item)))
        except ValueError:
            continue
    return ids


def _scope_allows(principal: dict[str, Any] | None, permission: str, **path_params: Any) -> bool:
    if principal is None:
        return True
    try:
        enforce_object_scope(principal, permission, route="/stream", method="WS", path_params=path_params)
    except AppError:
        return False
    return True


def _latest_message(row: dict[str, Any]) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "type": "latest",
        "signal_id": str(row["signal_id"]),
        "value": row.get("value"),
        "quality": row.get("raw_quality"),
        "effective_status": row.get("effective_status"),
        "reason_code": row.get("reason_code"),
        "received_time": row.get("received_time"),
        "source_time": row.get("source_time"),
    }
    for key in (
        "evaluated_at",
        "stale_after_ms",
        "freshness",
        "delivery_lag_ms",
        "connection_id",
        "data_epoch",
        "last_acquired_at",
        "last_value_changed_at",
        "source_health",
        "connection_health",
        "broker_health",
        "storage_health",
    ):
        if row.get(key) is not None:
            msg[key] = row[key]
    return msg


async def _stream_subscribe_signals(
    channel: Channel,
    tenant_id: UUID,
    message: dict[str, Any],
    principal: dict[str, Any] | None = None,
) -> tuple[int, list[str]]:
    requested = _stream_ids(message.get("signal_ids"), STREAM_MAX_SIGNALS)
    valid: list[UUID] = []
    async with session_factory()() as session:
        if requested:
            rows = await fetch_all(
                session,
                "SELECT id FROM signal_definitions WHERE tenant_id = :tenant_id AND id = ANY(:ids)",
                {"tenant_id": tenant_id, "ids": requested},
            )
            accepted_ids = {as_uuid(row["id"]) for row in rows}
            unresolved = [item for item in requested if item not in accepted_ids]
            if unresolved:
                # Mirrored Edge signals live in replica_signals (mapped center_id), not in local
                # signal_definitions. Accept only active, accessible mirrors of a same-tenant,
                # enrolled, non-revoked Edge installation; revoked mirrors are re-evaluated on
                # every (re)subscribe and dropped from live fanout via channel.signals below.
                try:
                    mirror_rows = await fetch_all(
                        session,
                        """
                        SELECT rs.center_id AS id
                        FROM replica_signals rs
                        JOIN fleet_installations fi
                          ON fi.tenant_id = rs.tenant_id
                         AND fi.origin_installation_id = rs.origin_installation_id
                        WHERE rs.tenant_id = :tenant_id
                          AND rs.center_id = ANY(:ids)
                          AND rs.status = 'ACTIVE'
                          AND rs.accessible = TRUE
                          AND fi.enrollment_state <> 'REVOKED'
                        """,
                        {"tenant_id": tenant_id, "ids": unresolved},
                    )
                    for row in mirror_rows:
                        try:
                            accepted_ids.add(as_uuid(row["id"]))
                        except Exception:  # noqa: BLE001 - ignore malformed mirror rows
                            continue
                except Exception:  # noqa: BLE001 - missing replica schema keeps local subscriptions working
                    pass
            ordered: list[UUID] = []
            seen_requested: set[UUID] = set()
            for item in requested:
                if item in accepted_ids and item not in seen_requested:
                    seen_requested.add(item)
                    ordered.append(item)
            valid = ordered
        if principal is not None:
            valid = [
                item
                for item in valid
                if _scope_allows(principal, HISTORY_READ, signal_id=str(item))
            ]
        if message.get("mode") != "add":
            channel.signals.clear()
        channel.signals.update(str(item) for item in valid)
        # Initial snapshot so the page shows current values immediately, then pushes follow.
        for start in range(0, len(valid), 200):
            for row in await telemetry.latest_states(session, tenant_id, valid[start : start + 200]):
                channel.offer(_latest_message(row))
    accepted = {str(item) for item in valid}
    rejected = [str(item) for item in message.get("signal_ids") or [] if str(item) not in accepted][:200]
    return len(channel.signals), rejected


async def _stream_subscribe_models(
    channel: Channel,
    tenant_id: UUID,
    message: dict[str, Any],
    principal: dict[str, Any] | None = None,
) -> int:
    requested = _stream_ids(message.get("group_ids"), STREAM_MAX_GROUPS)
    valid: list[str] = []
    if requested:
        async with session_factory()() as session:
            rows = await fetch_all(
                session,
                "SELECT id FROM output_groups WHERE tenant_id = :tenant_id AND id = ANY(:ids)",
                {"tenant_id": tenant_id, "ids": requested},
            )
            valid = [str(row["id"]) for row in rows]
            if principal is not None:
                valid = [
                    item
                    for item in valid
                    if _scope_allows(principal, METADATA_READ, group_id=item)
                ]
    if message.get("mode") != "add":
        channel.groups.clear()
    channel.groups.update(valid)
    return len(channel.groups)


def _stream_subtable_keys(values: Any, limit: int = STREAM_MAX_SUBTABLES) -> list[str]:
    """Valid ``<database>.<subtable>`` keys of a ``subscribe_subtables`` message (invalid ones dropped)."""
    if not isinstance(values, list):
        return []
    keys: list[str] = []
    for item in values[:limit]:
        text = str(item).strip()
        if _SUBTABLE_KEY.match(text) and text not in keys:
            keys.append(text)
    return keys


_SUBSCRIPTION_OPS = {
    "subscribe",
    "subscribe_models",
    "subscribe_subtables",
    "subscribe_catalog",
    "subscribe_health",
}


def _scoped_socket_send(socket: WebSocket, role: str, *, validate_session: Any = None):
    """Wrap ``socket.send_json`` with session revalidation and role message filtering."""

    async def _send(message: dict[str, Any]) -> None:
        if validate_session is not None and not await validate_session():
            return
        if message.get("type") == "batch" and isinstance(message.get("messages"), list):
            kept = [
                item
                for item in message["messages"]
                if isinstance(item, dict) and stream_message_allowed(role, item)
            ]
            if not kept:
                return
            if len(kept) == 1:
                await socket.send_json(kept[0])
            else:
                await socket.send_json({"type": "batch", "messages": kept})
            return
        if stream_message_allowed(role, message):
            await socket.send_json(message)

    return _send


async def _stream_principal_from_token(token: str | None) -> dict[str, Any] | None:
    if not token:
        return None
    try:
        async with session_factory()() as session:
            return await principal_from_token(session, token)
    except AppError:
        return None
    except Exception:  # noqa: BLE001 - fail closed if session validation cannot run
        return None


async def _audit_stream_denied(principal: dict[str, Any], reason: str) -> None:
    """Best-effort audit record for a WebSocket authorization denial (never breaks the socket)."""
    try:
        tenant_id = as_uuid(principal.get("tenant_id"))
        actor_raw = principal.get("admin_id")
        actor_id = as_uuid(actor_raw) if actor_raw else None
        async with session_factory()() as extra:
            await audit(
                extra,
                tenant_id=tenant_id,
                event_type="STREAM_ACCESS_DENIED",
                actor_id=actor_id,
                entity_type="stream",
                entity_id=None,
                before=None,
                after={"reason": reason, "role": principal.get("role")},
                correlation_id=uuid4().hex,
            )
            await extra.commit()
    except Exception:  # noqa: BLE001 - audit is best-effort and must not leak details to the socket
        pass


@router.websocket("/stream")
async def stream(socket: WebSocket) -> None:
    cfg = _settings()
    allowed = [cfg.web_origin] if cfg.web_origin else []
    if not origin_allowed(socket.headers.get("origin"), socket.headers.get("host"), allowed):
        await socket.close(code=4403)
        return
    await socket.accept()
    token = socket.cookies.get(SESSION_COOKIE)
    async with session_factory()() as session:
        try:
            principal = await principal_from_token(session, token)
        except AppError:
            await socket.close(code=4401)
            return
    tenant_id = as_uuid(principal["tenant_id"])
    role = normalize_role(principal.get("role"))
    if not role or not stream_access_allowed(role):
        await _audit_stream_denied(principal, "connect_denied")
        await socket.close(code=4403)
        return
    async def _close_socket() -> None:
        await socket.close(code=1011)

    channel: Channel | None = None
    last_session_check = time.monotonic()

    async def _session_still_active(*, force: bool = False) -> bool:
        nonlocal last_session_check
        now = time.monotonic()
        if not force and now - last_session_check < STREAM_SESSION_REVALIDATE_S:
            return True
        fresh = await _stream_principal_from_token(token)
        last_session_check = time.monotonic()
        fresh_role = normalize_role(fresh.get("role")) if fresh else None
        still_valid = bool(
            fresh is not None
            and fresh_role == role
            and str(fresh.get("admin_id") or "") == str(principal.get("admin_id") or "")
            and str(fresh.get("session_id") or "") == str(principal.get("session_id") or "")
        )
        if not still_valid:
            await _audit_stream_denied(principal, "session_invalid")
            if channel is not None:
                channel.close()
            try:
                await socket.close(code=4401)
            except Exception:  # noqa: BLE001 - socket may already be gone
                pass
        return still_valid

    channel = Channel(
        _scoped_socket_send(socket, role, validate_session=lambda: _session_still_active(force=False)),
        str(tenant_id),
        on_close=_close_socket,
    )
    channel.principal = {
        "admin_id": str(principal.get("admin_id") or ""),
        "tenant_id": str(tenant_id),
        "role": role,
    }
    hub.register(channel)
    sender = asyncio.create_task(channel.run(), name="stream-sender")
    try:
        while not channel.closed:
            try:
                message = await socket.receive_json()
            except (ValueError, KeyError):
                channel.offer({"type": "error", "code": "BAD_MESSAGE", "message": "Messages must be JSON objects."})
                continue
            if not isinstance(message, dict):
                continue
            if not await _session_still_active(force=True):
                break
            op = message.get("op")
            if isinstance(op, str) and op in _SUBSCRIPTION_OPS and not stream_op_allowed(role, op):
                await _audit_stream_denied(principal, f"op_denied:{op}")
                channel.offer({"type": "error", "code": "FORBIDDEN", "message": "Subscription is not allowed for your role."})
                continue
            if op == "subscribe":
                count, rejected = await _stream_subscribe_signals(channel, tenant_id, message, principal)
                channel.offer({"type": "subscribed", "count": count, "rejected": rejected, "heartbeat_s": HEARTBEAT_INTERVAL_S})
            elif op == "subscribe_models":
                count = await _stream_subscribe_models(channel, tenant_id, message, principal)
                channel.offer({"type": "subscribed_models", "count": count})
            elif op == "subscribe_subtables":
                # Recorded rows of user subtables: the browser is pushed the newest row per subtable.
                keys = _stream_subtable_keys(message.get("subtables") or message.get("subtable_keys"))
                if principal is not None:
                    keys = [
                        key
                        for key in keys
                        if _scope_allows(principal, STORAGE_READ, subtable_key=key)
                    ]
                channel.subtables.clear()
                channel.subtables.update(keys)
                channel.offer({"type": "subscribed", "subtable_count": len(channel.subtables)})
            elif op == "subscribe_catalog":
                # Catalog changes (storage objects, signals, models) of this tenant.
                channel.catalog = True
                channel.offer({"type": "catalog_subscribed"})
            elif op == "subscribe_health":
                # Health events are delivered to every socket of the tenant; acknowledged for clients.
                channel.offer({"type": "subscribed_health"})
            elif op == "ping" and stream_op_allowed(role, op):
                channel.offer({"type": "pong", "server_time": iso_ms(utcnow())})
    except (WebSocketDisconnect, RuntimeError):
        # RuntimeError: the sender closed a broken socket while receive() was waiting.
        pass
    finally:
        hub.unregister(channel)
        sender.cancel()
        try:
            await sender
        except asyncio.CancelledError:
            pass
