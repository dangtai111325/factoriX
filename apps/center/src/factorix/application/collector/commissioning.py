"""Commissioning requests (capture, connection tests) handed to Acquisition via PG + NOTIFY. Moved verbatim from ``factorix.modules.collect`` (R2-E B6, move-only)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.modules.common import as_uuid, audit, execute, jsonb, utcnow
from factorix.modules.protocols import accept_connection, parse_config, public_protocol, unmask_config
from factorix.platform.errors import AppError
from factorix_core.protocol_catalog import PROTOCOL_CATALOG
from factorix_core.sql_validator import SqlSourceConfig, SqlValidationError, validate_sql_source

from factorix.application.collector.schemas import CaptureIn, SUBSCRIBE_PROTOCOLS
from factorix.application.collector.config_notify import assert_local_acquisition_can_run as _assert_local_acquisition_can_run
from factorix.application.collector.connections import _connection_row, bind_opc_profile, get_connection


def _set_deadline(meta: dict[str, Any]) -> datetime:
    """One deadline from enqueue including setup, sampling and writing the result."""
    requested = int(meta.get("seconds") or 0) if meta.get("command_type") == "CAPTURE" else 0
    budget = max(30, min(60, requested) + 20)
    now = utcnow()
    meta["timeout_seconds"] = budget
    meta["deadline_at"] = (now + timedelta(seconds=budget)).isoformat()
    return now


def _queued(job_id: UUID, meta: dict[str, Any]) -> dict[str, Any]:
    return {
        "job_id": str(job_id), "status": "PENDING", "poll_url": f"/api/v1/commissioning/{job_id}",
        "deadline_at": meta["deadline_at"], "timeout_seconds": meta["timeout_seconds"],
    }


def _approve_http_reads(
    meta: dict[str, Any], connection: dict[str, Any], approved_version: int | None,
) -> None:
    """Bind an explicit read-only POST decision to this command and connection revision."""
    if connection["protocol"] != "http":
        return
    config = meta.get("config_override") or connection.get("config_json") or {}
    methods = set()
    for field in meta.get("fields") or [{}]:
        address = field.get("address_json")
        if not isinstance(address, dict) or not address:
            address = field.get("address")
        method = address.get("method") if isinstance(address, dict) else None
        methods.add(str(method or config.get("method") or "GET").upper())
    if methods - {"GET", "POST"}:
        raise AppError(422, "HTTP_METHOD", "Only GET and explicitly approved read-only POST requests can be tested.")
    if approved_version is not None and approved_version != connection.get("version"):
        raise AppError(409, "POST_READ_STALE", "The HTTP connection changed. Reload it and confirm the read-only paths again.")
    if "POST" in methods:
        if type(approved_version) is not int or approved_version != connection.get("version"):
            raise AppError(409, "POST_READ_CONFIRMATION_REQUIRED", "Confirm that every POST path is read-only in Edit Connection or Add Data before testing.")
        meta["approved_post_version"] = approved_version


async def capture_connection(
    session: AsyncSession,
    tenant_id: UUID,
    actor: UUID,
    connection_id: UUID,
    body: CaptureIn,
    correlation_id: str,
) -> dict[str, Any]:
    conn = await get_connection(session, tenant_id, connection_id)
    await _assert_local_acquisition_can_run(session)

    default_filter = str((conn.get("config_json") or {}).get("path") or "/") if conn["protocol"] == "http" else "#"
    topic_filter = body.topic_filter or (body.topics[0] if body.topics else default_filter)
    meta = {
        "command_type": "CAPTURE",
        "topic_filter": topic_filter,
        "topics": body.topics or [topic_filter],
        "seconds": min(max(1, body.duration_seconds), 60),
        "max_messages": min(max(1, body.max_messages), 200),
        "browse_node": body.browse_node,
    }
    _approve_http_reads(meta, conn, body.approved_post_version)
    stages = [{"stage": "CAPTURE", "status": "PENDING", "duration_ms": None, "detail": ""}]
    job_id = uuid4()
    queued_at = _set_deadline(meta)
    await execute(
        session,
        """
        INSERT INTO commissioning_jobs (
            id, tenant_id, connection_id, requested_by, stages_json, status, diagnostic, samples_json, started_at
        ) VALUES (
            :id, :tenant_id, :connection_id, :actor, CAST(:stages AS jsonb), 'PENDING', '', CAST(:samples AS jsonb), :now
        )
        """,
        {
            "id": job_id,
            "tenant_id": tenant_id,
            "connection_id": connection_id,
            "actor": actor,
            "stages": jsonb(stages),
            "samples": jsonb({"meta": meta}),
            "now": queued_at,
        },
    )
    await audit(session, tenant_id=tenant_id, event_type="CAPTURE_REQUEST", actor_id=actor, entity_type="connection", entity_id=connection_id, before=None, after={"job_id": str(job_id), "protocol": conn["protocol"], "approved_post_version": meta.get("approved_post_version")}, correlation_id=correlation_id)
    await execute(
        session,
        "SELECT pg_notify(CAST(:channel AS text), CAST(:payload AS text))",
        {"channel": "factorix_commissioning", "payload": json.dumps({"job_id": str(job_id), "connection_id": str(connection_id)})},
    )
    return _queued(job_id, meta)


class TestIn(BaseModel):
    mode: str = "FULL"
    approved_post_version: int | None = Field(default=None, ge=1, strict=True)
    source_config: SqlSourceConfig | None = None
    fields: list[dict[str, Any]] = []
    # HTTP: a relative data path used to prove authentication when the test has no fields and the
    # connection has no ``path`` (R2-CN-01). Without any path AUTH is reported SKIPPED.
    test_path: str | None = Field(default=None, max_length=512)
    # Optional unsaved edits of the connection form: validated like a PATCH and sent to the edge
    # for this test only (the stored configuration is not changed).
    config: dict[str, Any] | None = None


class QueryPreviewIn(BaseModel):
    source_config: SqlSourceConfig
    preview_limit: int = Field(default=10, ge=1, le=25)


class BrowseIn(BaseModel):
    browse_filter: str | None = Field(default=None, max_length=128)
    browse_limit: int = Field(default=100, ge=1, le=500)


async def request_commission(
    session: AsyncSession,
    tenant_id: UUID,
    actor: UUID,
    connection_id: UUID,
    correlation_id: str,
    *,
    mode: str = "FULL",
    fields: list[dict[str, Any]] | None = None,
    config: dict[str, Any] | None = None,
    test_path: str | None = None,
    approved_post_version: int | None = None,
    source_config: SqlSourceConfig | None = None,
    command: Literal["COMMISSION", "QUERY_PREVIEW", "BROWSE"] = "COMMISSION",
    preview: QueryPreviewIn | None = None,
    browse: BrowseIn | None = None,
) -> dict[str, Any]:
    """Dispatch a real commissioning test to the edge; results come back via GET /commissioning/{id}."""
    connection = await _connection_row(session, tenant_id, connection_id)
    if connection["status"] == "ARCHIVED":
        raise AppError(409, "ARCHIVED", "Archived connections cannot be tested.")
    await _assert_local_acquisition_can_run(session)
    probe_path = (test_path or "").strip() or None
    if probe_path is not None and ("://" in probe_path or probe_path.startswith("//")):
        raise AppError(422, "TEST_PATH", "The test path must be relative to the base URL, for example /api/v1/status.", field_errors=[{"path": "test_path", "code": "INVALID"}])
    protocol = str(connection["protocol"])
    mode_upper = mode.upper()
    if mode_upper not in {"CONNECTIVITY", "FULL"}:
        raise AppError(422, "MODE", "Test mode must be CONNECTIVITY or FULL.")
    if mode_upper == "CONNECTIVITY":
        stage_names = ["REACH", "AUTH"]
    else:
        read_stage = "SUBSCRIBE" if protocol in SUBSCRIBE_PROTOCOLS else "READ"
        stage_names = ["REACH", "AUTH", read_stage, "SAMPLE", "MAP"]
    operation: dict[str, Any] = {}
    if command == "QUERY_PREVIEW":
        if protocol != "sql_database" or preview is None or not PROTOCOL_CATALOG[protocol].capabilities.can_query_preview:
            raise AppError(422, "UNSUPPORTED", "This connector does not provide SQL Query Preview.")
        try:
            source, _ = validate_sql_source(connection["config_json"]["engine"], preview.source_config.model_dump())
        except SqlValidationError as exc:
            raise AppError(422, exc.code, str(exc)) from None
        operation = {"command_type": command, "source_config": source.model_dump(), "preview_limit": preview.preview_limit}
        stage_names = ["REACH", "AUTH", "QUERY", "PREVIEW"]
    elif command == "BROWSE":
        if browse is None or not PROTOCOL_CATALOG[protocol].capabilities.can_browse:
            raise AppError(422, "UNSUPPORTED", "This connector does not provide browsing.")
        operation = {"command_type": command, **browse.model_dump()}
        stage_names = ["REACH", "PROTOCOL", "BROWSE"]
    stages = [
        {"stage": name, "status": "PENDING", "duration_ms": None, "detail": ""}
        for name in stage_names
    ]
    job_id = uuid4()
    meta: dict[str, Any] = {"mode": mode_upper, "fields": fields or [], **operation}
    if probe_path is not None:
        meta["test_path"] = probe_path
    if config:
        _, raw_config, _interval = accept_connection(protocol, unmask_config(config, connection["config_json"] or {}))
        meta["config_override"] = parse_config(protocol, raw_config)
    if source_config is not None:
        if command != "COMMISSION" or protocol != "sql_database" or mode_upper != "FULL" or not fields:
            raise AppError(422, "SQL_MAPPING", "A Snapshot mapping test needs a SQL connection, FULL mode and fields.")
        sql_connection = meta.get("config_override") or connection["config_json"]
        try:
            source, _ = validate_sql_source(sql_connection["engine"], source_config.model_dump())
        except SqlValidationError as exc:
            raise AppError(422, exc.code, str(exc)) from None
        meta["source_config"] = source.model_dump()
    _approve_http_reads(meta, connection, approved_post_version)
    if protocol == "opcua":
        stored = connection["config_json"] or {}
        draft = meta.get("config_override") or parse_config(protocol, stored)
        bind_opc_profile(draft, stored, None)
    queued_at = _set_deadline(meta)
    await execute(
        session,
        """
        INSERT INTO commissioning_jobs (
            id, tenant_id, connection_id, requested_by, stages_json, status, diagnostic, samples_json, started_at
        ) VALUES (
            :id, :tenant_id, :connection_id, :actor, CAST(:stages AS jsonb), 'PENDING', '', CAST(:samples AS jsonb), :now
        )
        """,
        {
            "id": job_id,
            "tenant_id": tenant_id,
            "connection_id": connection_id,
            "actor": actor,
            "stages": jsonb(stages),
            "samples": jsonb({"meta": meta}),
            "now": queued_at,
        },
    )
    await audit(session, tenant_id=tenant_id, event_type="COMMISSION_REQUEST", actor_id=actor, entity_type="connection", entity_id=connection_id, before=None, after={"job_id": str(job_id), "protocol": public_protocol(protocol), "mode": mode_upper, "draft_config": bool(config), "approved_post_version": meta.get("approved_post_version")}, correlation_id=correlation_id)
    await execute(
        session,
        "SELECT pg_notify(CAST(:channel AS text), CAST(:payload AS text))",
        {"channel": "factorix_commissioning", "payload": json.dumps({"job_id": str(job_id), "connection_id": str(connection_id)})},
    )
    return _queued(job_id, meta)
