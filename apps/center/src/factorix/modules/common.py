"""Shared query helpers."""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from factorix_core.time import iso, iso_ms, utcnow  # noqa: F401  (shared kernel, R2-E B7; re-exported here)

_PARTITION = re.compile(r"observations_\d{4}_\d{2}")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def dump(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    output: dict[str, Any] = {}
    for key, value in dict(row).items():
        if isinstance(value, memoryview):
            output[key] = bytes(value)
        else:
            output[key] = value
    return output


def rows(result: Any) -> list[dict[str, Any]]:
    return [item for item in (dump(row) for row in result) if item is not None]


async def fetch_one(session: AsyncSession, sql: str, params: dict[str, Any]) -> dict[str, Any] | None:
    result = await session.execute(text(sql), params)
    return dump(result.mappings().first())


async def fetch_all(session: AsyncSession, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    result = await session.execute(text(sql), params)
    return rows(result.mappings().all())


async def execute(session: AsyncSession, sql: str, params: dict[str, Any]) -> None:
    await session.execute(text(sql), params)


async def execute_rowcount(session: AsyncSession, sql: str, params: dict[str, Any]) -> int:
    """Execute a DML statement and return the number of affected rows (for optimistic locking)."""
    result = await session.execute(text(sql), params)
    return int(result.rowcount or 0)


def queue_stream_event(
    session: AsyncSession,
    kind: str,
    tenant_id: Any,
    payload: dict[str, Any],
    *,
    signal_id: Any = None,
    group_id: Any = None,
) -> None:
    """Queue a push event for the ``/stream`` hub; it leaves the process only after commit.

    Routing (see ``factorix.transport.hub``): ``latest`` goes to sockets subscribed to
    ``signal_id``; ``health`` goes to every socket of the tenant; any other kind carrying a
    ``group_id`` (``model_body``, ``model_event``) goes to sockets subscribed to that group via
    ``{"op": "subscribe_models"}``. ``payload`` is sent to the browser as-is.
    """
    from factorix.platform.after_commit import queue

    event: dict[str, Any] = {"kind": kind, "tenant_id": str(tenant_id), "payload": payload}
    if signal_id is not None:
        event["signal_id"] = str(signal_id)
    if group_id is not None:
        event["group_id"] = str(group_id)
    queue(session, event)


def jsonb(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, default=str)


def as_uuid(value: Any) -> UUID:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError) as exc:
        from factorix.platform.errors import AppError

        raise AppError(422, "INVALID_ID", "Invalid identifier.") from exc


def parse_uuid(value: str, code: str = "INVALID_ID") -> UUID:
    del code
    return as_uuid(value)


#: Entity types whose edits change the resource/signal catalog the model engine compiles against.
_CATALOG_ENTITY_TYPES = frozenset({"resource", "resource_type", "signal"})


_SENSITIVE_AUDIT_KEY_PARTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "apikey",
    "api_key",
    "private_key",
    "credential",
    "authorization",
    "cookie",
    "csrf",
    "data_key",
    "encryption_key",
)


def _audit_key_is_sensitive(key: Any) -> bool:
    normalized = re.sub(r"[^a-z0-9]+", "_", str(key).lower()).strip("_")
    if not normalized or normalized in {"id", "correlation_id", "key_version"} or normalized.endswith("_id"):
        return False
    return any(part in normalized for part in _SENSITIVE_AUDIT_KEY_PARTS)


def redact_audit_value(value: Any) -> Any:
    """Recursively replace secret-bearing keys before they are written to ``audit_events``."""
    if isinstance(value, dict):
        return {
            key: ("[REDACTED]" if _audit_key_is_sensitive(key) else redact_audit_value(item))
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_audit_value(item) for item in value]
    return value


async def audit(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    event_type: str,
    actor_id: UUID | None,
    entity_type: str,
    entity_id: UUID | None,
    before: Any,
    after: Any,
    correlation_id: str,
    severity: str | None = None,
) -> None:
    if severity is None:
        if event_type in {"EDGE_OFFLINE", "COMMISSION_FAILED", "MAIL_FAILED", "REVERT_TO_ZERO", "CONNECTION_DEGRADED"}:
            severity = "WARN"
        elif "FAIL" in event_type or "ERROR" in event_type:
            severity = "ERROR"
        else:
            severity = "INFO"
    await execute(
        session,
        """
        INSERT INTO audit_events (
            id, tenant_id, event_type, actor_id, entity_type, entity_id,
            before_json, after_json, correlation_id, occurred_at, severity
        ) VALUES (
            gen_random_uuid(), :tenant_id, :event_type, :actor_id, :entity_type, :entity_id,
            CAST(:before_json AS jsonb), CAST(:after_json AS jsonb), :correlation_id, :occurred_at, :severity
        )
        """,
        {
            "tenant_id": tenant_id,
            "event_type": event_type,
            "actor_id": actor_id,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "before_json": None if before is None else jsonb(redact_audit_value(before)),
            "after_json": None if after is None else jsonb(redact_audit_value(after)),
            "correlation_id": correlation_id,
            "occurred_at": utcnow(),
            "severity": severity,
        },
    )
    # Catalog-visible edits must reach the model engine at once, not after its idle-refresh TTL.
    # ``data_model`` is deliberately absent: ``data_models.py`` already queues its own ``CHANGE_EVENT``.
    if entity_type in _CATALOG_ENTITY_TYPES and hasattr(session, "info"):
        queue_stream_event(session, "catalog_changed", tenant_id, {"type": "catalog_changed", "domain": entity_type})


_KNOWN_PARTITIONS: set[str] = set()


async def create_partitions_for(session: AsyncSession, moment: datetime) -> None:
    from factorix.platform.db import _month_start, _shift_month
    from factorix.platform.settings import managed_profile_enabled

    managed = managed_profile_enabled()
    months = [_shift_month(moment.date(), -1), _month_start(moment.date()), _shift_month(moment.date(), 1)]
    for start in months:
        name = f"observations_{start.year}_{start.month:02d}"
        if name in _KNOWN_PARTITIONS:
            continue
        if not _PARTITION.fullmatch(name):
            raise RuntimeError("partition")
        end = _shift_month(start, 1)
        start_s, end_s = start.isoformat(), end.isoformat()
        if not _DAY.fullmatch(start_s) or not _DAY.fullmatch(end_s):
            raise RuntimeError("partition bound")
        exists = await session.execute(text("SELECT to_regclass(:name)"), {"name": f"public.{name}"})
        if exists.scalar() is not None:
            _KNOWN_PARTITIONS.add(name)
            continue
        if managed:
            raise RuntimeError(
                f"Observation partition {name} is missing; managed runtime does not create DDL partitions. "
                "Run the managed maintenance job (provision_managed_db.py apply-grants)."
            )
        await session.execute(
            text(
                f"CREATE TABLE {name} PARTITION OF observations "
                f"FOR VALUES FROM ('{start_s}') TO ('{end_s}')"
            )
        )
        _KNOWN_PARTITIONS.add(name)
