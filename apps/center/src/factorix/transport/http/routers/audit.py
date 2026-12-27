"""Tenant-scoped audit search with bounded, redacted response summaries."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.modules.common import fetch_all, parse_uuid
from factorix.platform.errors import AppError
from factorix.platform.permissions import ADMINISTRATOR, legacy_0026_compat_enabled, principal_role
from factorix.transport.http.routing import RouteTable
from factorix.transport.http.deps import _ids, admin, db_session

router = RouteTable()

# Expose only structured, non-secret fields. Free text, URLs, payloads and nested
# objects are deliberately excluded even for historical rows written before redaction.
_NUMERIC = frozenset({"revision", "version", "schema_revision", "count", "duration_ms", "attempts"})
_BOOLEAN = frozenset({"enabled", "disabled", "sessions_revoked", "read_only"})
_CODES = {
    "role": {"ADMINISTRATOR", "ENGINEER", "OPERATOR", "VIEWER", "AUDITOR"},
    "state": {"ACTIVE", "PAUSED", "REVOKED", "DRAFT", "QUEUED", "GENERATING", "COMPLETED", "PARTIAL", "FAILED", "CANCELLED"},
    "status": {"ACTIVE", "PAUSED", "REVOKED", "ENABLED", "DISABLED", "SUCCESS", "FAILED", "PARTIAL"},
}

def audit_summary(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    result: dict[str, Any] = {}
    for key, item in value.items():
        if key in _NUMERIC and type(item) is int and 0 <= item <= 2**53:
            result[key] = item
        elif key in _BOOLEAN and type(item) is bool:
            result[key] = item
        elif key in _CODES and isinstance(item, str) and item.upper() in _CODES[key]:
            result[key] = item.upper()
    return result or None

# Only explicit event names establish an outcome. Other events remain unknown.
_RESULT_SQL = """CASE
    WHEN event_type ~ '(^|_)(FAILED|FAILURE|ERROR|DENIED|REJECTED)(_|$)' THEN 'FAILED'
    WHEN event_type ~ '(^|_)(CREATED|UPDATED|DELETED|ENABLED|DISABLED|SUCCESS|COMPLETED|ACKNOWLEDGED)(_|$)' THEN 'SUCCESS'
    ELSE 'UNKNOWN' END"""

def _timestamp(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("timezone required")
        return parsed.astimezone(timezone.utc)
    except ValueError as exc:
        raise AppError(422, "TIME_RANGE", "Use an ISO timestamp with a timezone.") from exc

def _labels(principal: dict[str, Any]) -> tuple[str, str]:
    """Only administrators may resolve current account and resource names.

    Read labels from known tenant tables, never from the historic JSON.
    """
    if principal_role(principal) != ADMINISTRATOR:
        return "NULL::text", "NULL::text"
    actor = """(SELECT concat_ws(' · ', NULLIF(NULLIF(trim(a.full_name), ''), a.login), a.login)
                FROM admin_accounts a WHERE a.tenant_id=:tenant_id AND a.id=e.actor_id)"""
    names = """CASE
        WHEN e.entity_type IN ('signal', 'signal_definition') THEN (
            SELECT s.display_name FROM signal_definitions s WHERE s.tenant_id=:tenant_id AND s.id=e.entity_id)
        WHEN e.entity_type IN ('resource', 'asset', 'machine') THEN (
            SELECT r.name FROM resources r WHERE r.tenant_id=:tenant_id AND r.id=e.entity_id)
        WHEN e.entity_type='connection' THEN (
            SELECT c.name FROM connections c WHERE c.tenant_id=:tenant_id AND c.id=e.entity_id)
    """
    if not legacy_0026_compat_enabled():
        names += """WHEN e.entity_type='integration_output' THEN (
            SELECT o.name FROM integration_outputs o WHERE o.tenant_id=:tenant_id AND o.id=e.entity_id)
        """
    return actor, names + " END"


@router.get("/api/v1/audit-events")
async def audit_events(
    limit: int = 50, severity: str | None = None, entity_type: str | None = None,
    entity_id: UUID | None = None, actor_id: UUID | None = None, event_type: str | None = None,
    outcome: str | None = None, from_time: str | None = None, to_time: str | None = None,
    q: str | None = None, cursor: str | None = None, principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    limit = min(max(limit, 1), 500)
    clauses = ["tenant_id = :tenant_id"]
    params: dict[str, Any] = {"tenant_id": tenant_id, "limit": limit + 1}
    for key, value in (("severity", severity.upper() if severity else None), ("entity_type", entity_type),
                       ("entity_id", parse_uuid(entity_id) if entity_id else None),
                       ("actor_id", parse_uuid(actor_id) if actor_id else None), ("event_type", event_type)):
        if value is not None:
            clauses.append(f"{key} = :{key}")
            params[key] = value
    actor_label, object_label = _labels(principal)
    needle = (q or "").strip()
    if needle:
        if len(needle) > 120:
            raise AppError(422, "AUDIT_QUERY", "Use up to 120 characters.")
        # strpos matches literal underscores and percent signs. Only allowlisted columns
        # are searched, with the same role policy used to display the current names.
        clauses.append(f"""(
            strpos(lower(event_type), lower(:needle)) > 0
            OR strpos(lower(replace(event_type, '_', ' ')), lower(:needle)) > 0
            OR strpos(lower(entity_type), lower(:needle)) > 0
            OR strpos(lower(replace(entity_type, '_', ' ')), lower(:needle)) > 0
            OR strpos(lower({actor_label}), lower(:needle)) > 0
            OR strpos(lower({object_label}), lower(:needle)) > 0
            OR CAST(entity_id AS text) = lower(:needle)
            OR CAST(actor_id AS text) = lower(:needle)
            OR CAST(id AS text) = lower(:needle)
        )""")
        params["needle"] = needle
    if outcome:
        if outcome not in {"SUCCESS", "FAILED", "UNKNOWN"}:
            raise AppError(422, "OUTCOME", "Invalid audit outcome.")
        clauses.append(f"({_RESULT_SQL}) = :outcome")
        params["outcome"] = outcome
    start = _timestamp(from_time) if from_time else None
    end = _timestamp(to_time) if to_time else None
    if start and end and start >= end:
        raise AppError(422, "TIME_RANGE", "The end must follow the start.")
    if start:
        clauses.append("occurred_at >= :start")
        params["start"] = start
    if end:
        clauses.append("occurred_at < :end")
        params["end"] = end
    if cursor:
        parts = cursor.split("|")
        if len(parts) > 2:
            raise AppError(422, "CURSOR", "Invalid cursor.")
        at = _timestamp(parts[0])
        if len(parts) == 2:
            try:
                row_id = UUID(parts[1])
            except ValueError as exc:
                raise AppError(422, "CURSOR", "Invalid cursor.") from exc
            clauses.append("(occurred_at, id) < (:cursor_at, :cursor_id)")
            params["cursor_id"] = row_id
        else:
            clauses.append("occurred_at < :cursor_at")
        params["cursor_at"] = at
    rows = await fetch_all(session, f"""
        SELECT id, event_type, actor_id, entity_type, entity_id, before_json, after_json,
               correlation_id, occurred_at, severity, ({_RESULT_SQL}) AS outcome,
               {actor_label} AS actor_label, {object_label} AS object_label
        FROM audit_events e WHERE {" AND ".join(clauses)}
        ORDER BY occurred_at DESC, id DESC LIMIT :limit
    """, params)
    has_more = len(rows) > limit
    items = rows[:limit]
    next_cursor = None
    if has_more and items:
        last = items[-1]
        at = last["occurred_at"]
        next_cursor = (at.isoformat() if hasattr(at, "isoformat") else str(at)) + "|" + str(last["id"])
    for row in items:
        try:
            row["correlation_id"] = str(UUID(str(row["correlation_id"])))
        except (ValueError, TypeError, KeyError):
            row["correlation_id"] = None
        row["before_json"] = audit_summary(row.get("before_json"))
        row["after_json"] = audit_summary(row.get("after_json"))
    return {"items": items, "next_cursor": next_cursor, "has_more": has_more}
