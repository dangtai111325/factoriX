"""Center-side Edge fleet registry, LAN pairing, credential rotation, and factory mounts."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.fleet import (
    create_pairing_code,
    get_fleet_edge,
    get_pairing_status,
    list_fleet_edges,
    patch_fleet_edge,
    probe_edge,
    revoke_fleet_edge,
    revoke_pairing_code,
    rotate_fleet_credential,
    set_edge_paused_on_center,
    start_lan_pair,
    test_fleet_edge_from_center,
)
from factorix.transport.http.guards import require_capability
from factorix.application.replication import (
    attach_or_move_mount,
    detach_mount,
    duplicate_edge_dashboard_to_center,
    get_edge_mirror_tabs,
    get_edge_policy,
    get_mounted_factory_tree,
    list_mounts,
    preview_mount,
    save_desired_policy,
)
from factorix.modules.common import parse_uuid
from factorix.transport.http.deps import _commit_now, _ids, admin, db_session
from factorix.transport.http.routing import RouteTable

router = RouteTable()
_require_fleet = require_capability("can_manage_fleet")


class ProbeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str
    port: int = Field(default=8443, ge=1, le=65535)


class PairIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str
    host: str
    port: int = Field(default=8443, ge=1, le=65535)
    expected_fingerprint: str
    pairing_code: str
    center_url: str | None = None
    request_id: str | None = None


class EdgePatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    label: str | None = None
    host: str | None = None
    port: int | None = Field(default=None, ge=1, le=65535)


class MountIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    center_parent_id: str | None = None
    origin_root_id: str | None = None
    alias: str | None = None
    expected_version: int | None = Field(default=None, ge=1)
    expected_catalog_revision: int | None = Field(default=None, ge=0)
    expected_scope_revision: int | None = Field(default=None, ge=1)


class MountPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    center_parent_id: str | None = None
    origin_root_id: str | None = None
    expected_catalog_revision: int | None = Field(default=None, ge=0)


class DetachIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int | None = Field(default=None, ge=1)


class PolicySaveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1)
    default_mode: str = "LATEST"
    rules: list[dict[str, Any]] = Field(default_factory=list)


class FleetEdgeView(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    origin_installation_id: str
    origin_tenant_id: str
    last_history_applied_at: datetime | None = Field(
        default=None,
        description="Verified Center apply time for this Edge's latest replicated history batch, including backfill. "
                    "Null when no retained and readable receipt confirms the write.",
    )


class FleetEdgePage(BaseModel):
    model_config = ConfigDict(extra="allow")

    items: list[FleetEdgeView]


@router.get("/api/v1/fleet/edges", response_model=FleetEdgePage)
async def fleet_edges(
    q: str | None = None,
    link_status: str | None = None,
    sync_state: str | None = None,
    limit: int = 50,
    offset: int = 0,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    return await list_fleet_edges(
        session,
        tenant_id=tenant_id,
        q=q,
        link_status=link_status,
        sync_state=sync_state,
        limit=limit,
        offset=offset,
    )


@router.post("/api/v1/fleet/edges/probe")
async def fleet_probe(
    body: ProbeIn,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    del principal
    return await probe_edge(session, host=body.host, port=body.port)


@router.post("/api/v1/fleet/edges/pair")
async def fleet_pair(
    body: PairIn,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    req_uuid: UUID | None = parse_uuid(body.request_id) if body.request_id else None
    res = await start_lan_pair(
        session,
        tenant_id=tenant_id,
        actor_id=actor_id,
        label=body.label,
        host=body.host,
        port=body.port,
        expected_fingerprint=body.expected_fingerprint,
        pairing_code=body.pairing_code,
        center_url=body.center_url,
        request_id=req_uuid,
    )
    await _commit_now(session)
    return res


@router.get("/api/v1/fleet/pairing/{request_id}")
async def fleet_pairing_status(
    request_id: str,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    return await get_pairing_status(session, tenant_id=tenant_id, request_id=parse_uuid(request_id))


@router.post("/api/v1/fleet/pairing-code", status_code=201)
async def fleet_pairing_code(
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    return await create_pairing_code(session, tenant_id=tenant_id, actor_id=actor_id)


@router.post("/api/v1/fleet/pairing-code/revoke")
async def fleet_pairing_code_revoke(
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    return await revoke_pairing_code(session, tenant_id=tenant_id, actor_id=actor_id)


@router.get("/api/v1/fleet/edges/{edge_id}", response_model=FleetEdgeView)
async def fleet_edge_detail(
    edge_id: str,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    return await get_fleet_edge(session, tenant_id=tenant_id, fleet_id=parse_uuid(edge_id))


@router.get("/api/v1/fleet/edges/{edge_id}/mirrors")
async def fleet_edge_mirrors(
    edge_id: str,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    return await get_edge_mirror_tabs(session, tenant_id=tenant_id, fleet_id=parse_uuid(edge_id))


@router.patch("/api/v1/fleet/edges/{edge_id}")
async def fleet_edge_patch(
    edge_id: str,
    body: EdgePatchIn,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    return await patch_fleet_edge(
        session,
        tenant_id=tenant_id,
        actor_id=actor_id,
        fleet_id=parse_uuid(edge_id),
        expected_version=body.expected_version,
        label=body.label,
        host=body.host,
        port=body.port,
    )


@router.post("/api/v1/fleet/edges/{edge_id}/test")
async def fleet_edge_test(
    edge_id: str,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    return await test_fleet_edge_from_center(session, tenant_id=tenant_id, fleet_id=parse_uuid(edge_id))


@router.post("/api/v1/fleet/edges/{edge_id}/pause")
async def fleet_edge_pause(
    edge_id: str,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    return await set_edge_paused_on_center(session, tenant_id=tenant_id, actor_id=actor_id, fleet_id=parse_uuid(edge_id), paused=True)


@router.post("/api/v1/fleet/edges/{edge_id}/resume")
async def fleet_edge_resume(
    edge_id: str,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    return await set_edge_paused_on_center(session, tenant_id=tenant_id, actor_id=actor_id, fleet_id=parse_uuid(edge_id), paused=False)


@router.post("/api/v1/fleet/edges/{edge_id}/rotate-credential")
async def fleet_edge_rotate(
    edge_id: str,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    return await rotate_fleet_credential(session, tenant_id=tenant_id, actor_id=actor_id, fleet_id=parse_uuid(edge_id))


@router.post("/api/v1/fleet/edges/{edge_id}/revoke")
async def fleet_edge_revoke(
    edge_id: str,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    res = await revoke_fleet_edge(session, tenant_id=tenant_id, actor_id=actor_id, fleet_id=parse_uuid(edge_id))
    await _commit_now(session)
    return res


@router.get("/api/v1/fleet/mounts")
async def fleet_mounts(
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    return {"items": await list_mounts(session, tenant_id=tenant_id)}


@router.get("/api/v1/fleet/mounted-tree")
async def fleet_mounted_tree(
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    return await get_mounted_factory_tree(session, tenant_id=tenant_id)


@router.post("/api/v1/fleet/edges/{edge_id}/mount/preview")
async def fleet_mount_preview(
    edge_id: str,
    body: MountPreviewIn,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    return await preview_mount(
        session,
        tenant_id=tenant_id,
        fleet_id=parse_uuid(edge_id),
        center_parent_id=parse_uuid(body.center_parent_id) if body.center_parent_id else None,
        origin_root_id=parse_uuid(body.origin_root_id) if body.origin_root_id else None,
        expected_catalog_revision=body.expected_catalog_revision,
    )


@router.post("/api/v1/fleet/edges/{edge_id}/mount")
async def fleet_mount_attach(
    edge_id: str,
    body: MountIn,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    return await attach_or_move_mount(
        session,
        tenant_id=tenant_id,
        actor_id=actor_id,
        fleet_id=parse_uuid(edge_id),
        center_parent_id=parse_uuid(body.center_parent_id) if body.center_parent_id else None,
        origin_root_id=parse_uuid(body.origin_root_id) if body.origin_root_id else None,
        alias=body.alias,
        expected_version=body.expected_version,
        expected_catalog_revision=body.expected_catalog_revision,
        expected_scope_revision=body.expected_scope_revision,
    )


@router.post("/api/v1/fleet/edges/{edge_id}/mount/detach")
async def fleet_mount_detach(
    edge_id: str,
    body: DetachIn | None = None,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    return await detach_mount(
        session,
        tenant_id=tenant_id,
        actor_id=actor_id,
        fleet_id=parse_uuid(edge_id),
        expected_version=body.expected_version if body else None,
    )


@router.get("/api/v1/fleet/edges/{edge_id}/policy")
async def fleet_edge_policy_get(
    edge_id: str,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, _ = _ids(principal)
    return await get_edge_policy(session, tenant_id=tenant_id, fleet_id=parse_uuid(edge_id))


@router.put("/api/v1/fleet/edges/{edge_id}/policy")
async def fleet_edge_policy_put(
    edge_id: str,
    body: PolicySaveIn,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    res = await save_desired_policy(
        session,
        tenant_id=tenant_id,
        actor_id=actor_id,
        fleet_id=parse_uuid(edge_id),
        expected_revision=body.expected_revision,
        default_mode=body.default_mode,
        rules=body.rules,
    )
    await _commit_now(session)
    return res


class DuplicateEdgeDashboardIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = None


@router.post("/api/v1/fleet/edges/{edge_id}/dashboards/{dashboard_id}/duplicate", status_code=201)
async def fleet_duplicate_dashboard(
    edge_id: str,
    dashboard_id: str,
    body: DuplicateEdgeDashboardIn | None = None,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
    _cap: dict[str, Any] = Depends(_require_fleet),
) -> dict[str, Any]:
    tenant_id, actor_id = _ids(principal)
    res = await duplicate_edge_dashboard_to_center(
        session,
        tenant_id=tenant_id,
        actor_id=actor_id,
        fleet_id=parse_uuid(edge_id),
        center_dashboard_id=parse_uuid(dashboard_id),
        name=body.name if body else None,
    )
    await _commit_now(session)
    return res
