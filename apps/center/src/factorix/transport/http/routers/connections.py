"""Connector types, connections, commissioning (tests, capture, jobs). Moved verbatim from ``factorix.transport.app`` (R2-E B2, move-only)."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.transport.http.guards import require_capability
from factorix.application.replication.adapters import (
    get_replica_connection,
    list_replica_connections,
    list_unified_connections,
)
from factorix.modules import collect
from factorix.modules.collect import CaptureIn, ConnectionIn, ConnectionPatch, TestIn
from factorix.modules.common import execute, fetch_all, fetch_one, parse_uuid
from factorix.modules.protocols import connection_config_schema
from factorix.domain.source_address import PROTOCOL_KEYS, STRUCTURED_ADDRESSES
from factorix.application.collector.config_notify import notify_config_changed
from factorix.application.collector.commissioning import BrowseIn, QueryPreviewIn, request_commission
from factorix_core.protocol_catalog import PROTOCOL_CATALOG, normalize_protocol
from factorix.application.collector.job_bindings import job_field_page
from factorix.application.collector.collection_jobs import JobIn, JobPatch, _locked_job, create_job, update_job
from factorix.application.collector.collection_start import CollectionStart, collection_receipt, start_collection_group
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
        session, tenant_id, actor, parse_uuid(connection_id), correlation_id(request), mode=mode, fields=fields, config=config, test_path=body.test_path if body else None,
        approved_post_version=body.approved_post_version if body else None,
        source_config=body.source_config if body else None,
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

    # Timeout transitions belong to the audited background reaper. Polling must be read-only.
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


@router.get("/api/v1/connections/{connection_id}/jobs")
async def connection_jobs(
    connection_id: str, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function"),
    field_job_id: str | None = None, binding_state: str = "ALL", offset: int = 0,
) -> dict[str, Any]:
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
    result = {"items": conn["jobs"]}
    if field_job_id:
        job_id = parse_uuid(field_job_id)
        if not any(str(job["id"]) == str(job_id) for job in conn["jobs"]):
            raise AppError(404, "JOB", "Job not found on this connection.")
        result["fields"] = await job_field_page(session, tenant_id, cid, job_id, binding_state, offset)
    return result


@router.post("/api/v1/jobs")
async def create_or_get_job(body: JobIn, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function"), _cap: dict[str, Any] = Depends(_require_ot)) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    return await create_job(session, tenant_id, body)


@router.post("/api/v1/jobs/start-collection", status_code=201)
async def start_collection(
    body: CollectionStart, request: Request, principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"), _cap: dict[str, Any] = Depends(_require_ot),
) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    return await start_collection_group(session, tenant_id, actor, body, correlation_id(request))


@router.get("/api/v1/jobs/start-collection/{request_id}")
async def read_collection_receipt(
    request_id: str, principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"), _cap: dict[str, Any] = Depends(_require_ot),
) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    return await collection_receipt(session, tenant_id, actor, parse_uuid(request_id))


@router.patch("/api/v1/jobs/{job_id}")
async def patch_job(job_id: str, body: JobPatch, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function"), _cap: dict[str, Any] = Depends(_require_ot)) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    return await update_job(session, tenant_id, job_id, body)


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
