"""Local Edge & role-shared Synchronization administration endpoints (`/api/v1/sync/*`)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import uuid4

from fastapi import Depends, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.fleet import (
    connect_to_center,
    create_pairing_code,
    disconnect_from_center,
    get_sync_status,
    revoke_pairing_code,
    set_edge_paused_on_edge,
    test_center_connection_from_edge,
    update_edge_sharing_scope,
)
from factorix.application.installation import get_profile
from factorix.transport.http.guards import require_capability
from factorix.application.replication import (
    cancel_backfill_job,
    capture_baseline_latest_snapshot,
    create_backfill_job,
    list_sync_progress,
    preview_backfill_coverage,
    push_catalog_snapshot_from_edge,
    retry_quarantine_item,
    run_backfill_job_on_edge,
    run_center_materializer_cycle,
    run_edge_sender_cycle,
)
from factorix.application.replication.delivery import list_gap_page, list_quarantine_page, public_backfill_job
from factorix.application.replication.ledger_batches import LedgerScope
from factorix.modules.common import as_uuid, fetch_all, parse_uuid
from factorix.modules.history_repository import get_history_provider
from factorix.platform.errors import AppError
from factorix.transport.http.deps import _commit_now, _ids, admin, db_session
from factorix.transport.http.routers.sync_responses import SyncGapPage, SyncProgressResponse, SyncQuarantinePage
from factorix.transport.http.routing import RouteTable

router = RouteTable()
_require_edge_pair = require_capability("can_pair_as_edge")


class PairingCodeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    export_scope: dict[str, Any] | None = None


class ConnectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    center_url: str
    expected_fingerprint: str
    pairing_code: str
    edge_endpoint: str | None = None
    export_scope: dict[str, Any] | None = None


class SharingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    export_scope: dict[str, Any]


@router.get("/api/v1/sync/status")
async def sync_status(
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    return await get_sync_status(session, tenant_id=tenant_id)


@router.post("/api/v1/sync/pairing-code", status_code=201)
async def sync_pairing_code(
    body: PairingCodeIn | None = None,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    return await create_pairing_code(
        session,
        tenant_id=tenant_id,
        actor_id=actor_id,
        export_scope=body.export_scope if body else None,
    )


@router.post("/api/v1/sync/pairing-code/revoke")
async def sync_pairing_code_revoke(
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    return await revoke_pairing_code(session, tenant_id=tenant_id, actor_id=actor_id)


@router.post("/api/v1/sync/connect")
async def sync_connect(
    body: ConnectIn,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_edge_pair),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    res = await connect_to_center(
        session,
        tenant_id=tenant_id,
        actor_id=actor_id,
        center_url=body.center_url,
        expected_fingerprint=body.expected_fingerprint,
        pairing_code=body.pairing_code,
        edge_endpoint=body.edge_endpoint,
        export_scope=body.export_scope,
    )
    await _commit_now(session)
    return res


@router.patch("/api/v1/sync/sharing")
async def sync_sharing(
    body: SharingIn,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_edge_pair),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    return await update_edge_sharing_scope(
        session,
        tenant_id=tenant_id,
        actor_id=actor_id,
        export_scope=body.export_scope,
    )


@router.post("/api/v1/sync/test")
async def sync_test(
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_edge_pair),
) -> dict[str, Any]:
    del principal
    return await test_center_connection_from_edge(session)


@router.post("/api/v1/sync/pause")
async def sync_pause(
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_edge_pair),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    return await set_edge_paused_on_edge(session, tenant_id=tenant_id, actor_id=actor_id, paused=True)


@router.post("/api/v1/sync/resume")
async def sync_resume(
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_edge_pair),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    return await set_edge_paused_on_edge(session, tenant_id=tenant_id, actor_id=actor_id, paused=False)


@router.post("/api/v1/sync/disconnect")
async def sync_disconnect(
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_edge_pair),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    res = await disconnect_from_center(session, tenant_id=tenant_id, actor_id=actor_id)
    await _commit_now(session)
    return res


@router.post("/api/v1/sync/push-catalog")
async def sync_push_catalog(
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_edge_pair),
) -> dict[str, Any]:
    del principal
    return await push_catalog_snapshot_from_edge(session)


class BackfillIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    origin_installation_id: str | None = None
    client_request_id: str | None = None
    selector: dict[str, Any] = {}
    history_mode: str = "signal_operational"
    from_ts: datetime
    to_ts: datetime


@router.get("/api/v1/sync/progress", response_model=SyncProgressResponse)
async def sync_progress(
    view: Literal["full", "active", "ledger"] = "full",
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    request: Request = None,
) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    batches = getattr(request.app.state, "ledger_batches", None) if request is not None else None
    if view == "ledger" and batches is not None:
        profile = await get_profile(session)
        if profile:
            scope = LedgerScope.from_profile(tenant_id, profile)
            # Avoid a pool deadlock if many authenticated requests wait for
            # the same batch. The reader owns its own read-only transaction.
            await _commit_now(session)
            return await batches.read(scope)
    progress = await list_sync_progress(session, tenant_id=tenant_id, view=view)
    if view == "active" and batches is not None:
        batches.reconcile(tenant_id, progress)
    return progress


@router.get("/api/v1/sync/gaps", response_model=SyncGapPage)
async def sync_gaps(
    cursor: str | None = None,
    limit: int = 200,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    return await list_gap_page(session, tenant_id=tenant_id, limit=limit, cursor=cursor)


@router.get("/api/v1/sync/quarantine", response_model=SyncQuarantinePage)
async def sync_quarantine(
    cursor: str | None = None,
    limit: int = 200,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    return await list_quarantine_page(session, tenant_id=tenant_id, limit=limit, cursor=cursor)


@router.post("/api/v1/sync/quarantine/{item_id}/retry")
async def sync_quarantine_retry(
    item_id: str,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    return await retry_quarantine_item(session, tenant_id=tenant_id, item_id=parse_uuid(item_id))


@router.get("/api/v1/sync/backfill")
async def sync_backfill_list(
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    rows = await fetch_all(
        session,
        "SELECT * FROM replication_backfill_jobs WHERE tenant_id = :tid ORDER BY created_at DESC LIMIT 100",
        {"tid": tenant_id},
    )
    return {"items": [public_backfill_job(row) for row in rows]}


@router.post("/api/v1/sync/backfill/preview")
async def sync_backfill_preview(
    body: BackfillIn,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    oiid = parse_uuid(body.origin_installation_id) if body.origin_installation_id else None
    return await preview_backfill_coverage(
        session,
        tenant_id=tenant_id,
        origin_installation_id=oiid,
        history_mode=body.history_mode,
        from_ts=body.from_ts,
        to_ts=body.to_ts,
        selector=body.selector,
    )


@router.post("/api/v1/sync/backfill", status_code=201)
async def sync_backfill_create(
    body: BackfillIn,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    prof = await get_profile(session)
    local_id = as_uuid(prof["installation_id"])
    is_edge = str(prof["role"]).upper() == "EDGE"
    oiid = parse_uuid(body.origin_installation_id) if body.origin_installation_id else local_id
    if (is_edge and oiid != local_id) or (not is_edge and oiid == local_id):
        raise AppError(422, "INVALID_BACKFILL_ORIGIN", "Choose an Origin Edge for this backfill.")
    job = await create_backfill_job(
        session,
        tenant_id=tenant_id,
        actor_id=actor_id,
        origin_installation_id=oiid,
        client_request_id=body.client_request_id or uuid4().hex,
        local_edge=is_edge,
        selector=body.selector,
        history_mode=body.history_mode,
        from_ts=body.from_ts,
        to_ts=body.to_ts,
    )
    created = job.pop("_created")
    if is_edge and created:
        job = await run_backfill_job_on_edge(session, tenant_id=tenant_id, job_id=parse_uuid(job["id"]))
    await _commit_now(session)
    return job


@router.post("/api/v1/sync/backfill/{job_id}/cancel")
async def sync_backfill_cancel(
    job_id: str,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    return await cancel_backfill_job(session, tenant_id=tenant_id, job_id=parse_uuid(job_id))


@router.post("/api/v1/sync/run-once")
async def sync_run_once(
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    """Trigger immediate local capture baseline/sender/materializer cycle cleanly."""
    tenant_id, _ = _ids(principal)
    prof = await get_profile(session)
    role = str((prof or {}).get("role") or "EDGE").upper()
    if role == "EDGE":
        captured = await capture_baseline_latest_snapshot(session, tenant_id=tenant_id)
        await session.commit()
        sent_res = await run_edge_sender_cycle(session)
        return {"role": role, "baseline_captured": captured, **sent_res}
    hp = get_history_provider()
    td_client = getattr(hp, "client", None) or getattr(hp, "td", None)
    mat_res = await run_center_materializer_cycle(session, td_client=td_client)
    await _commit_now(session)
    return {"role": role, **mat_res}
