"""Job configuration and mutation shared by the individual and atomic Add Data operations."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.collector.config_notify import notify_config_changed
from factorix.modules.common import execute, fetch_one, jsonb, parse_uuid
from factorix.modules.protocols import validate_interval
from factorix.platform.errors import AppError
from factorix_core.protocol_catalog import PROTOCOL_CATALOG
from factorix_core.sql_validator import SqlValidationError, validate_sql_source


class JobIn(BaseModel):
    connection_id: str
    job_id: str | None = None
    name: str | None = Field(default=None, min_length=1, max_length=160)
    mode: str = "POLL"
    interval_ms: int | None = 1000
    timeout_ms: int = Field(default=3000, ge=200, le=30000)
    enabled: bool = True
    create_new: bool = False
    source_config_json: dict[str, Any] | None = None


class JobPatch(BaseModel):
    version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=160)
    mode: str | None = None
    interval_ms: int | None = None
    timeout_ms: int | None = Field(default=None, ge=200, le=30000)
    enabled: bool | None = None
    source_config_json: dict[str, Any] | None = None


def _job_config(conn: dict[str, Any], mode: str, interval: int | None, source: dict[str, Any], enabled: bool) -> dict[str, Any]:
    protocol = conn["protocol"]
    caps = PROTOCOL_CATALOG[protocol].capabilities
    if (mode == "POLL" and not caps.can_poll or mode == "SUBSCRIBE" and not caps.can_subscribe
            or mode not in {"POLL", "SUBSCRIBE"}):
        raise AppError(422, "MODE", "This connector does not support the selected Job mode.")
    if mode == "POLL" and interval is None:
        raise AppError(422, "INTERVAL", "A polling Job needs an interval.")
    validate_interval(protocol, interval)
    if protocol != "sql_database":
        if source:
            raise AppError(422, "CONFIG", "This connector has no Job source configuration.")
        return {}
    if not source and not enabled:
        return {}
    try:
        config, _ = validate_sql_source(conn["config_json"]["engine"], source)
    except SqlValidationError as exc:
        raise AppError(422, exc.code, str(exc)) from None
    return config.model_dump()


async def create_job(session: AsyncSession, tenant_id: UUID, body: JobIn) -> dict[str, Any]:
    conn_id = parse_uuid(body.connection_id)
    conn = await fetch_one(session, "SELECT id, protocol, config_json, status FROM connections WHERE id = :id AND tenant_id = :tenant_id FOR UPDATE", {"id": conn_id, "tenant_id": tenant_id})
    if conn is None or conn["status"] == "ARCHIVED":
        raise AppError(404, "NOT_FOUND", "Connection not found.")
    legacy = body.name is None and not body.create_new and body.source_config_json is None
    if legacy:
        if conn["protocol"] == "sql_database":
            raise AppError(422, "SQL_CONFIG", "Use a named Job or edit the default Job to configure a SQL Snapshot.")
        chosen = parse_uuid(body.job_id) if body.job_id else None
        if chosen is None:
            job = await fetch_one(session, "SELECT id FROM acquisition_jobs WHERE connection_id = :id AND name = 'Default Job'", {"id": conn_id})
        else:
            job = await fetch_one(session, "SELECT id FROM acquisition_jobs WHERE connection_id = :id AND id = :job_id", {"id": conn_id, "job_id": chosen})
            if job is None:
                raise AppError(404, "NOT_FOUND", "Job not found.")
        if job is not None:
            await execute(
                session,
                "UPDATE acquisition_jobs SET mode = :mode, interval_ms = :interval_ms, config_revision = config_revision + 1 WHERE id = :id",
                {"id": job["id"], "mode": body.mode, "interval_ms": body.interval_ms},
            )
            await notify_config_changed(session, tenant_id)
            return {"id": str(job["id"])}
    elif body.job_id is not None:
        raise AppError(422, "JOB", "Use PATCH to update an existing Job.")
    job_id = uuid4()
    name = ("Default Job" if legacy else (body.name if body.name is not None else f"Job {job_id}" )).strip()
    if not name:
        raise AppError(422, "JOB_NAME", "Give the Job a name.")
    source = {} if legacy else _job_config(conn, body.mode, body.interval_ms, body.source_config_json or {}, body.enabled)
    row = await fetch_one(session, """
        INSERT INTO acquisition_jobs (id, connection_id, name, mode, interval_ms, timeout_ms, enabled, source_config_json)
        VALUES (:id, :connection_id, :name, :mode, :interval_ms, :timeout_ms, :enabled, CAST(:source AS jsonb))
        ON CONFLICT (connection_id, name) DO NOTHING RETURNING id
    """, {"id": job_id, "connection_id": conn_id, "name": name, "mode": body.mode,
          "interval_ms": body.interval_ms, "timeout_ms": body.timeout_ms, "enabled": body.enabled,
          "source": jsonb(source)})
    if row is None:
        raise AppError(409, "DUPLICATE_JOB_NAME", "A Job with that name already exists for this connection.")
    await notify_config_changed(session, tenant_id)
    return {"id": str(job_id)}


async def _locked_job(session, tenant_id, job_id):
    row = await fetch_one(session, """
        SELECT j.*, c.protocol, c.config_json FROM acquisition_jobs j
        JOIN connections c ON c.id = j.connection_id
        WHERE j.id = :id AND c.tenant_id = :tenant_id AND c.status <> 'ARCHIVED'
        FOR UPDATE OF c, j
    """, {"id": job_id, "tenant_id": tenant_id})
    if row is None:
        raise AppError(404, "NOT_FOUND", "Job not found.")
    return row


async def update_job(session: AsyncSession, tenant_id: UUID, job_id: str, body: JobPatch) -> dict[str, Any]:
    old = await _locked_job(session, tenant_id, parse_uuid(job_id))
    if old["version"] != body.version:
        raise AppError(409, "VERSION_CONFLICT", "This Job changed. Reload it and try again.")
    changes = body.model_dump(exclude_unset=True, exclude={"version"})
    if any(value is None and key != "interval_ms" for key, value in changes.items()):
        raise AppError(422, "CONFIG", "Only the interval field can be cleared.")
    new = old | changes
    name = new["name"].strip()
    if not name:
        raise AppError(422, "JOB_NAME", "Give the Job a name.")
    duplicate = await fetch_one(session, "SELECT id FROM acquisition_jobs WHERE connection_id = :connection_id AND name = :name AND id <> :id", {"connection_id": old["connection_id"], "name": name, "id": old["id"]})
    if duplicate:
        raise AppError(409, "DUPLICATE_JOB_NAME", "A Job with that name already exists for this connection.")
    source = _job_config(new, new["mode"], new["interval_ms"], new["source_config_json"], new["enabled"])
    updated = await fetch_one(session, """
        UPDATE acquisition_jobs SET name = :name, mode = :mode, interval_ms = :interval_ms, timeout_ms = :timeout_ms,
            enabled = :enabled, source_config_json = CAST(:source AS jsonb), version = version + 1, config_revision = config_revision + 1
        WHERE id = :id RETURNING id, version, config_revision
    """, {"id": old["id"], "name": name, "mode": new["mode"], "interval_ms": new["interval_ms"],
          "timeout_ms": new["timeout_ms"], "enabled": new["enabled"], "source": jsonb(source)})
    await notify_config_changed(session, tenant_id)
    return dict(updated)
