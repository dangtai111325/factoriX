"""Resource graph neighbours, operator source catalog and committed evaluation inspection."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application import data_sources
from factorix.application.replication.adapters import (
    augment_local_resource_neighbors,
    replica_resource_graph_neighbors,
)
from factorix.modules import resources
from factorix.modules.common import fetch_one, parse_uuid
from factorix.platform.errors import AppError

from factorix.transport.http.routing import RouteTable

from factorix.transport.http.deps import _ids, admin, db_session

router = RouteTable()


@router.get("/api/v1/graph/neighbors")
@router.get("/api/v1/resources/neighbors")
async def graph(
    resource_id: str,
    depth: int = 1,
    relation_types: str = "",
    include_data: bool = False,
    as_of: str | None = None,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    cid = parse_uuid(resource_id)
    moment = datetime.fromisoformat(as_of.replace("Z", "+00:00")) if as_of else None
    codes = [item for item in relation_types.split(",") if item]
    try:
        payload = await resources.neighbors(
            session,
            tenant_id,
            cid,
            depth=depth,
            relation_codes=codes,
            as_of=moment,
            include_data=include_data,
        )
    except AppError as exc:
        if exc.status == 404:
            replica = await replica_resource_graph_neighbors(
                session,
                tenant_id,
                cid,
                depth=depth,
                relation_codes=codes,
                as_of=moment,
                include_data=include_data,
            )
            if replica is not None:
                return replica
        raise
    try:
        return await augment_local_resource_neighbors(
            session,
            tenant_id,
            payload,
            resource_id=cid,
            depth=depth,
            relation_codes=codes,
            include_data=include_data,
        )
    except Exception:  # noqa: BLE001 - mirrored graph augmentation must never break local graph reads
        return payload


async def source_context(principal=Depends(admin), session=Depends(db_session, scope="function")):
    tenant, _ = _ids(principal)
    node = await fetch_one(
        session, "SELECT installation_id, display_name FROM installation_profile WHERE singleton_id=1", {}
    )
    if not node:
        raise AppError(409, "INSTALLATION_REQUIRED", "Complete installation setup to browse sources.")
    return session, tenant, node["installation_id"], node["display_name"], set(principal["permissions"])


SourceContext = Annotated[tuple, Depends(source_context, scope="function")]


@router.get("/api/v1/data-sources")
async def list_sources(
    ctx: SourceContext,
    kind: Literal["signal", "model_field"] | None = None,
    origin_id: UUID | None = None,
    asset_id: UUID | None = None,
    data_type: str | None = None,
    quality: str | None = Query(None, max_length=32),
    history: bool | None = None,
    protocol: str | None = Query(None, max_length=32),
    model_id: UUID | None = None,
    field_path: str | None = Query(None, max_length=1024),
    q: str = Query("", max_length=256),
    cursor: UUID | None = None,
    limit: int = Query(40, ge=1, le=200),
):
    session, tenant, node, label, _ = ctx
    items = []
    after = cursor
    while True:
        page = await data_sources.source_page(
            session,
            tenant,
            node,
            node_label=label,
            kind=kind,
            origin=origin_id,
            asset=asset_id,
            dtype=data_type,
            protocol=protocol,
            model=model_id,
            path=field_path,
            q=q,
            after=after,
            limit=limit,
        )
        rows = await data_sources.describe(session, tenant, page["items"])
        readings = await data_sources.preview_readings(session, tenant, rows, installation=node)
        for row in rows:
            row["preview"] = readings.get(row["point_id"])
            actual = row["preview"] or {}
            if quality and quality.upper() not in (actual.get("quality"), actual.get("freshness") or "NO_DATA"):
                continue
            if history is not None and bool(row["capabilities"]["historical"]) != history:
                continue
            items.append(row)
            if len(items) > limit:
                return {"items": items[:limit], "next_cursor": items[limit - 1]["point_id"]}
        if not page["next_cursor"]:
            return {"items": items, "next_cursor": None}
        if len(items) == limit and not quality and history is None:
            return {"items": items, "next_cursor": page["next_cursor"]}
        after = page["next_cursor"]


class SourceBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    point_id: UUID
    origin_id: UUID
    kind: Literal["signal", "model_field"]
    revision: int
    data_type: str
    unit: str | None


class ResolveSources(BaseModel):
    bindings: list[SourceBinding] = Field(min_length=1, max_length=200)


@router.post("/api/v1/data-sources/resolve")
async def resolve_sources(body: ResolveSources, ctx: SourceContext):
    session, tenant, node, label, _ = ctx
    ids = list({r.point_id for r in body.bindings})
    page = await data_sources.source_page(session, tenant, node, node_label=label, ids=ids, limit=len(ids))
    rows = {r["point_id"]: r for r in await data_sources.describe(session, tenant, page["items"])}
    items = []
    for binding in body.bindings:
        row = rows.get(binding.point_id)
        if row is None:
            items.append({"point_id": binding.point_id, "status": "UNAVAILABLE"})
        elif any(row[key] != value for key, value in binding.model_dump().items()):
            items.append({"point_id": binding.point_id, "status": "CHANGED"})
        else:
            items.append({"point_id": binding.point_id, "status": "CURRENT", "source": row})
    return {"items": items}


@router.get("/api/v1/data-sources/{point_id}/inspect")
async def inspect(
    point_id: UUID,
    ctx: SourceContext,
    dependency_offset: int = Query(0, ge=0),
    dependency_limit: int = Query(50, ge=1, le=100),
):
    session, tenant, node, label, permissions = ctx
    return await data_sources.inspect_source(
        session,
        tenant,
        node,
        point_id,
        node_label=label,
        permissions=permissions,
        dependency_offset=dependency_offset,
        dependency_limit=dependency_limit,
    )
