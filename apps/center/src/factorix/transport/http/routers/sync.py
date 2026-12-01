"""Local Edge & role-shared Synchronization administration endpoints (`/api/v1/sync/*`)."""

from __future__ import annotations

from typing import Any

from fastapi import Depends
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
from factorix.application.installation import require_capability
from factorix.application.replication import push_catalog_snapshot_from_edge
from factorix.transport.http.deps import _commit_now, _ids, admin, db_session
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
    session: AsyncSession = Depends(db_session),
) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    return await get_sync_status(session, tenant_id=tenant_id)


@router.post("/api/v1/sync/pairing-code", status_code=201)
async def sync_pairing_code(
    body: PairingCodeIn | None = None,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session),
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
    session: AsyncSession = Depends(db_session),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    return await revoke_pairing_code(session, tenant_id=tenant_id, actor_id=actor_id)


@router.post("/api/v1/sync/connect")
async def sync_connect(
    body: ConnectIn,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session),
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
    session: AsyncSession = Depends(db_session),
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
    session: AsyncSession = Depends(db_session),
    _cap: dict[str, Any] = Depends(_require_edge_pair),
) -> dict[str, Any]:
    del principal
    return await test_center_connection_from_edge(session)


@router.post("/api/v1/sync/pause")
async def sync_pause(
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session),
    _cap: dict[str, Any] = Depends(_require_edge_pair),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    return await set_edge_paused_on_edge(session, tenant_id=tenant_id, actor_id=actor_id, paused=True)


@router.post("/api/v1/sync/resume")
async def sync_resume(
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session),
    _cap: dict[str, Any] = Depends(_require_edge_pair),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    return await set_edge_paused_on_edge(session, tenant_id=tenant_id, actor_id=actor_id, paused=False)


@router.post("/api/v1/sync/disconnect")
async def sync_disconnect(
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session),
    _cap: dict[str, Any] = Depends(_require_edge_pair),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    res = await disconnect_from_center(session, tenant_id=tenant_id, actor_id=actor_id)
    await _commit_now(session)
    return res


@router.post("/api/v1/sync/push-catalog")
async def sync_push_catalog(
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session),
    _cap: dict[str, Any] = Depends(_require_edge_pair),
) -> dict[str, Any]:
    del principal
    return await push_catalog_snapshot_from_edge(session)
