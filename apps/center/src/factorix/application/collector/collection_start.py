"""One transaction for Add Data, with a replayable receipt for a lost HTTP response."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.collector.collection_jobs import JobIn, JobPatch, create_job, update_job
from factorix.application.collector.commissioning import _approve_http_reads
from factorix.application.collector.schemas import SignalBulkIn
from factorix.application.collector.signal_bulk import bulk_signals
from factorix.modules.common import audit, execute, fetch_one, parse_uuid
from factorix.platform.errors import AppError


class CollectionStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    connection_id: UUID
    connection_version: int = Field(ge=1)
    approved_post_version: int | None = Field(default=None, ge=1, strict=True)
    job_id: UUID | None = None
    job_version: int | None = Field(default=None, ge=1)
    name: str = Field(min_length=1, max_length=160)
    mode: Literal["POLL", "SUBSCRIBE"]
    interval_ms: int | None
    timeout_ms: int = Field(ge=200, le=30000)
    source_config_json: dict[str, Any] | None = None
    targets: list[SignalBulkIn] = Field(min_length=1)


async def _select_job(session: AsyncSession, tenant_id: UUID, body: CollectionStart) -> str:
    values: dict[str, Any] = {
        "name": body.name.strip(), "mode": body.mode, "interval_ms": body.interval_ms,
        "timeout_ms": body.timeout_ms, "enabled": True,
    }
    if not values["name"]:
        raise AppError(422, "JOB_NAME", "Give the Job a name.")
    if body.source_config_json is not None:
        values["source_config_json"] = body.source_config_json
    if body.job_id is None:
        if body.job_version is not None:
            raise AppError(422, "JOB", "Select the existing Job before sending its version.")
        created = await create_job(session, tenant_id, JobIn(connection_id=str(body.connection_id), create_new=True, **values))
        return str(created["id"])

    job = await fetch_one(session, """
        SELECT id, version, name, mode, interval_ms, timeout_ms, enabled, source_config_json
        FROM acquisition_jobs WHERE id = :id AND connection_id = :connection_id FOR UPDATE
    """, {"id": body.job_id, "connection_id": body.connection_id})
    if job is None:
        raise AppError(404, "JOB", "Select a Job on this connection.")
    if body.job_version != job["version"]:
        raise AppError(409, "VERSION_CONFLICT", "This Job changed. Reload its settings and review your draft.")
    if any(job[key] != value for key, value in values.items()):
        await update_job(session, tenant_id, str(body.job_id), JobPatch(version=body.job_version, **values))
    return str(body.job_id)


async def _receipt(
    session: AsyncSession, tenant_id: UUID, actor: UUID, request_id: UUID,
) -> dict[str, Any] | None:
    row = await fetch_one(session, """
        SELECT after_json FROM audit_events
        WHERE tenant_id = :tenant_id AND actor_id = :actor AND entity_type = 'collection_start'
          AND entity_id = :request_id AND event_type = 'COLLECTION_STARTED'
        ORDER BY occurred_at DESC LIMIT 1
    """, {"tenant_id": tenant_id, "actor": actor, "request_id": request_id})
    return row["after_json"] if row else None


async def collection_receipt(
    session: AsyncSession, tenant_id: UUID, actor: UUID, request_id: UUID,
) -> dict[str, Any]:
    receipt = await _receipt(session, tenant_id, actor, request_id)
    if receipt is None:
        raise AppError(404, "NO_RECEIPT", "No committed save found yet. Check again or retry the same draft.")
    return receipt["result"]


async def start_collection_group(
    session: AsyncSession, tenant_id: UUID, actor: UUID, body: CollectionStart, correlation_id: str,
) -> dict[str, Any]:
    # The HTTP dependency owns commit/rollback and dispatches queued events only after commit.
    # Serialize lost-response retries before testing versions, including concurrent duplicates.
    await execute(session, "SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))", {
        "scope": f"collection-start/{tenant_id}/{actor}/{body.request_id}",
    })
    encoded = json.dumps(body.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(encoded.encode()).hexdigest()
    receipt = await _receipt(session, tenant_id, actor, body.request_id)
    if receipt is not None:
        if receipt["digest"] != digest:
            raise AppError(409, "COLLECTION_ALREADY_COMMITTED", "This draft was already saved with different settings. Check Signals before starting another collection.")
        return {**receipt["result"], "replayed": True}

    connection = await fetch_one(session, """
        SELECT version, protocol, config_json FROM connections
        WHERE tenant_id = :tenant_id AND id = :id AND status <> 'ARCHIVED' FOR UPDATE
    """, {"tenant_id": tenant_id, "id": body.connection_id})
    if connection is None:
        raise AppError(404, "NOT_FOUND", "Connection not found.")
    if body.connection_version != connection["version"]:
        raise AppError(409, "VERSION_CONFLICT", "This connection changed. Reload its settings and review your draft.")

    fields = []
    seen: set[UUID] = set()
    for target in body.targets:
        resource = parse_uuid(target.resource_id)
        if resource in seen or not target.atomic:
            raise AppError(422, "TARGET", "Use one atomic field list for each resource.")
        seen.add(resource)
        for item in target.items:
            source = item.source_field or {}
            if not source.get("address_kind") or not isinstance(source.get("address"), dict) or not source["address"]:
                raise AppError(422, "ADDRESS", "Each field needs a source address.")
            # The worker reads only this address. Ignore any alternate address or untrusted Job ID.
            fields.append({"address": source["address"]})
    _approve_http_reads({"fields": fields}, connection, body.approved_post_version)
    job_id = await _select_job(session, tenant_id, body)
    counts = []
    for index, target in enumerate(body.targets):
        items = [item.model_copy(update={
            "source_field": {**(item.source_field or {}), "acquisition_job_id": job_id},
        }) for item in target.items]
        try:
            result = await bulk_signals(
                session, tenant_id, actor, target.model_copy(update={"items": items}), correlation_id,
            )
        except AppError as exc:
            errors = [{**error, "path": f"targets[{index}].{error['path']}"} for error in exc.field_errors]
            raise AppError(
                exc.status, exc.code, f"Resource {index + 1}: {exc.message} The entire group was rolled back.",
                field_errors=errors, extra={"resource_id": target.resource_id},
            ) from exc
        counts.append(result["count"])

    result_body = {
        "job_id": job_id, "counts": counts, "count": sum(counts), "request_id": str(body.request_id),
        "resource_id": body.targets[0].resource_id,
    }
    await audit(
        session, tenant_id=tenant_id, actor_id=actor, event_type="COLLECTION_STARTED", entity_type="collection_start",
        entity_id=body.request_id, before=None,
        after={"digest": digest, "connection_id": str(body.connection_id), "result": result_body},
        correlation_id=correlation_id,
    )
    return {**result_body, "replayed": False}
