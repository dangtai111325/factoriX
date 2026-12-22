"""Connector types, connections, commissioning (tests, capture, jobs). Moved verbatim from ``factorix.transport.app`` (R2-E B2, move-only)."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any
from uuid import uuid4

from fastapi import Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.installation import require_capability
from factorix.application.replication.adapters import (
    get_replica_connection,
    list_replica_connections,
    list_unified_connections,
)
from factorix.modules import collect
from factorix.modules.collect import CaptureIn, ConnectionIn, ConnectionPatch, TestIn
from factorix.modules.common import execute, fetch_all, fetch_one, jsonb, parse_uuid
from factorix.modules.protocols import connection_config_schema, validate_interval
from factorix.domain.source_address import PROTOCOL_KEYS, STRUCTURED_ADDRESSES
from factorix.application.collector.config_notify import notify_config_changed
from factorix.application.collector.commissioning import BrowseIn, QueryPreviewIn, request_commission
from factorix_core.protocol_catalog import PROTOCOL_CATALOG, normalize_protocol
from factorix_core.sql_validator import SqlValidationError, validate_sql_source
from factorix.platform.errors import AppError
from factorix.platform.http import correlation_id

from factorix.transport.http.routing import RouteTable

from factorix.transport.http.deps import _commit_now, _ids, _run_step, _settings, admin, db_session

router = RouteTable()
_require_ot = require_capability("can_collect_ot")


@router.get("/api/v1/connector-types")
async def connector_types(principal: dict[str, Any] = Depends(admin)) -> dict[str, Any]:
    del principal
    return {"items": [{"protocol": key, **asdict(spec)} for key, spec in PROTOCOL_CATALOG.items()]}


@router.get("/api/v1/connector-types/{protocol}/schema")
async def connector_schema(protocol: str, principal: dict[str, Any] = Depends(admin)) -> dict[str, Any]:
    del principal
    key = normalize_protocol(protocol)
    spec = PROTOCOL_CATALOG.get(key)
    if spec is None:
        raise AppError(404, "NOT_FOUND", "Protocol not found.")
    model = STRUCTURED_ADDRESSES.get(key)
    return {
        "protocol": key, **asdict(spec), "can_write": False,
        "connection_schema": connection_config_schema(key),
        "address_schema": model.model_json_schema() if model else {"type": "object", "allowed_keys": sorted(PROTOCOL_KEYS[key])},
    }


@router.get("/api/v1/connections")
async def connections(
    protocol: str | None = None,
    site_id: str | None = None,
    status: str | None = None,
    origin_installation_id: str | None = None,
    q: str | None = None,
    limit: int | None = None,
    cursor: str | None = None,
    offset: int | None = None,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    paginated = any(value is not None for value in (q, limit, cursor, offset))
    if not paginated:
        # Preserve the legacy exact response shape (`{"items": [...]}`) for existing clients/tests.
        items = [] if origin_installation_id else list(await collect.list_connections(session, tenant_id, protocol=protocol, site_id=site_id, status=status))
        if not site_id:
            items.extend(
                await list_replica_connections(
                    session, tenant_id, protocol=protocol, status=status, origin_installation_id=origin_installation_id
                )
            )
        return {"items": items}
    local_items = (
        []
        if origin_installation_id
        else list(await collect.list_connections(session, tenant_id, protocol=protocol, site_id=site_id, status=status))
    )
    return await list_unified_connections(
        session,
        tenant_id,
        local_items=local_items,
        include_replica=not site_id,
        protocol=protocol,
        status=status,
        origin_installation_id=origin_installation_id,
        query=q,
        limit=200 if limit is None else limit,
        offset=offset,
        cursor=cursor,
    )


@router.post("/api/v1/connections", status_code=201)
async def create_connection(body: ConnectionIn, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function"), _cap: dict[str, Any] = Depends(_require_ot)) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    cfg = _settings()
    return await collect.create_connection(session, tenant_id, actor, body, data_key=cfg.data_key, correlation_id=correlation_id(request))


@router.get("/api/v1/connections/{connection_id}")
async def connection_detail(connection_id: str, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function")) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    cid = parse_uuid(connection_id)
    try:
        return await collect.get_connection(session, tenant_id, cid)
    except AppError as exc:
        if exc.status == 404:
            replica = await get_replica_connection(session, tenant_id, cid)
            if replica is not None:
                return replica
        raise


@router.patch("/api/v1/connections/{connection_id}")
async def patch_connection(connection_id: str, body: ConnectionPatch, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function"), _cap: dict[str, Any] = Depends(_require_ot)) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    return await collect.patch_connection(session, tenant_id, actor, parse_uuid(connection_id), body, data_key=_settings().data_key, correlation_id=correlation_id(request))


@router.post("/api/v1/connections/{connection_id}/pause")
async def pause_connection(connection_id: str, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function"), _cap: dict[str, Any] = Depends(_require_ot)) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    return await collect.pause_connection(session, tenant_id, actor, parse_uuid(connection_id), correlation_id(request))


@router.post("/api/v1/connections/{connection_id}/resume")
async def resume_connection(connection_id: str, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function"), _cap: dict[str, Any] = Depends(_require_ot)) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    return await collect.resume_connection(session, tenant_id, actor, parse_uuid(connection_id), correlation_id(request))


@router.delete("/api/v1/connections/{connection_id}")
async def delete_connection(connection_id: str, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function"), _cap: dict[str, Any] = Depends(_require_ot)) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    return await collect.archive_connection(session, tenant_id, actor, parse_uuid(connection_id), correlation_id(request))


@router.post("/api/v1/connections/{connection_id}/capture", status_code=202)
async def capture_connection(connection_id: str, body: CaptureIn, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function"), _cap: dict[str, Any] = Depends(_require_ot)) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    return await collect.capture_connection(session, tenant_id, actor, parse_uuid(connection_id), body, correlation_id(request))


@router.post("/api/v1/connections/{connection_id}/tests", status_code=202)
async def commission(connection_id: str, request: Request, body: TestIn | None = None, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function"), _cap: dict[str, Any] = Depends(_require_ot)) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    mode = body.mode if body and body.mode else "FULL"
    fields = body.fields if body else None
    config = body.config if body else None
    return await collect.request_commission(
        session, tenant_id, actor, parse_uuid(connection_id), correlation_id(request), mode=mode, fields=fields, config=config, test_path=body.test_path if body else None
    )


@router.post("/api/v1/connections/{connection_id}/query-preview", status_code=202)
async def query_preview(connection_id: str, request: Request, body: QueryPreviewIn, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function"), _cap: dict[str, Any] = Depends(_require_ot)) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    return await request_commission(session, tenant_id, actor, parse_uuid(connection_id), correlation_id(request), command="QUERY_PREVIEW", preview=body)


@router.post("/api/v1/connections/{connection_id}/browse", status_code=202)
async def browse_connection(connection_id: str, request: Request, body: BrowseIn, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function"), _cap: dict[str, Any] = Depends(_require_ot)) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    return await request_commission(session, tenant_id, actor, parse_uuid(connection_id), correlation_id(request), command="BROWSE", browse=body)


@router.get("/api/v1/commissioning/{job_id}")
async def commission_job(job_id: str, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function")) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    row = await fetch_one(session, "SELECT id, connection_id, stages_json, status, error_code, diagnostic, samples_json, started_at, completed_at FROM commissioning_jobs WHERE id = :id AND tenant_id = :tenant_id", {"id": parse_uuid(job_id), "tenant_id": tenant_id})
    if row is None:
        raise AppError(404, "NOT_FOUND", "Commissioning job not found.")

    # 30-second reaper
    if row["status"] in {"PENDING", "RUNNING"}:
        started = row.get("started_at")
        if started:
            from factorix.modules.common import utcnow
            elapsed = (utcnow() - started).total_seconds()
            if elapsed > 30:
                await execute(
                    session,
                    """
                    UPDATE commissioning_jobs
                    SET status = 'FAILED', error_code = 'TIMEOUT', diagnostic = 'Commissioning job timed out after 30 seconds.', completed_at = :now
                    WHERE id = :id
                    """,
                    {"now": utcnow(), "id": row["id"]},
                )
                row["status"] = "FAILED"
                row["error_code"] = "TIMEOUT"
                row["diagnostic"] = "Commissioning job timed out after 30 seconds."

    status = "COMPLETED" if row["status"] == "PASSED" else row["status"]
    raw_samples = row.get("samples_json") or {}
    public_samples = {key: value for key, value in raw_samples.items() if key != "meta"} if isinstance(raw_samples, dict) else {}
    stages = list(row.get("stages_json") or [])
    return {
        "id": row["id"],
        "connection_id": row["connection_id"],
        "status": status,
        "error_code": row.get("error_code"),
        "diagnostic": row.get("diagnostic") or "",
        "stages_json": stages,
        "samples_json": public_samples,
        "started_at": row.get("started_at"),
        "completed_at": row.get("completed_at"),
    }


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


@router.get("/api/v1/connections/{connection_id}/jobs")
async def connection_jobs(connection_id: str, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function")) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    cid = parse_uuid(connection_id)
    try:
        conn = await collect.get_connection(session, tenant_id, cid)
    except AppError as exc:
        if exc.status == 404:
            replica = await get_replica_connection(session, tenant_id, cid)
            if replica is not None:
                return {
                    "items": [],
                    "read_only": True,
                    "mirrored": True,
                    "origin_installation_id": replica.get("origin_installation_id"),
                    "origin_label": replica.get("origin_label"),
                    "link_status": replica.get("link_status"),
                }
        raise
    return {"items": conn["jobs"]}


@router.post("/api/v1/jobs")
async def create_or_get_job(body: JobIn, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function"), _cap: dict[str, Any] = Depends(_require_ot)) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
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


@router.patch("/api/v1/jobs/{job_id}")
async def patch_job(job_id: str, body: JobPatch, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function"), _cap: dict[str, Any] = Depends(_require_ot)) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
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


@router.delete("/api/v1/jobs/{job_id}")
async def delete_job(job_id: str, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function"), _cap: dict[str, Any] = Depends(_require_ot)) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    job = await _locked_job(session, tenant_id, parse_uuid(job_id))
    if await fetch_one(session, "SELECT id FROM source_fields WHERE acquisition_job_id = :id LIMIT 1", {"id": job["id"]}):
        raise AppError(409, "JOB_HAS_FIELDS", "Pause this Job or remove its Fields before deleting it.")
    await execute(session, "DELETE FROM acquisition_jobs WHERE id = :id", {"id": job["id"]})
    await notify_config_changed(session, tenant_id)
    return {"id": job_id, "deleted": True}


@router.get("/api/v1/commissioning")
async def commissioning(principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function")) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    items = await fetch_all(
        session,
        """
        SELECT j.id, j.connection_id, j.status, j.error_code, j.diagnostic, j.started_at, j.completed_at, j.stages_json,
               c.name AS connection_name, c.protocol
        FROM commissioning_jobs j
        JOIN connections c ON c.id = j.connection_id
        WHERE j.tenant_id = :tenant_id
        ORDER BY j.started_at DESC NULLS LAST
        LIMIT 100
        """,
        {"tenant_id": tenant_id},
    )
    return {"items": items}
