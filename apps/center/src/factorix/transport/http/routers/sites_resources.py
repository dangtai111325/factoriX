"""Sites, resource types, resources, relations and hierarchy views. Moved verbatim from ``factorix.transport.app`` (R2-E B2, move-only)."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.replication import assert_not_mirrored_id
from factorix.modules import resources
from factorix.modules.common import as_uuid, fetch_one, parse_uuid
from factorix.modules.resources import (
    CloneResourceIn,
    HierarchyIn,
    ImportIn,
    InsertResourceIn,
    MoveIn,
    PromoteIn,
    ReferenceIn,
    RelationIn,
    ResetAttributeIn,
    ResourceIn,
    ResourcePatch,
    SiteIn,
    TopicImportIn,
    TypeIn,
)
from factorix.platform.errors import AppError
from factorix.platform.http import correlation_id

from factorix.transport.http.routing import RouteTable

from factorix.transport.http.deps import _ids, admin, db_session

router = RouteTable()


class _Sites:
    pass


@router.get("/api/v1/sites")
async def sites(principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    return {"items": await resources.list_sites(session, tenant_id)}


@router.post("/api/v1/sites", status_code=201)
async def create_site(body: SiteIn, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    return await resources.create_site(session, tenant_id, actor, body, correlation_id(request))


@router.get("/api/v1/sites/{site_id}")
async def site_detail(site_id: str, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    return await resources.get_site(session, tenant_id, parse_uuid(site_id))


@router.get("/api/v1/resource-types")
async def resource_types(principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    return {"items": await resources.list_types(session, tenant_id)}


@router.post("/api/v1/resource-types", status_code=201)
async def create_type(body: TypeIn, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    return await resources.create_type(session, tenant_id, actor, body, correlation_id(request))


@router.get("/api/v1/resources")
async def list_resources(
    parent_id: str | None = None,
    type_key: str | None = None,
    q: str | None = None,
    include_archived: bool = False,
    limit: int = 100,
    cursor: str | None = None,
    view: str | None = None,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session),
) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    return await resources.list_resources(session, tenant_id, parent_id=parent_id, type_key=type_key, query=q, include_archived=include_archived, limit=limit, cursor=cursor, view=view)


@router.post("/api/v1/resources", status_code=201)
async def create_resource(body: ResourceIn, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    from factorix.application.replication.catalog_export import emit_catalog_change_safely

    tenant_id, actor = _ids(principal)
    res = await resources.create_resource(session, tenant_id, actor, body, correlation_id(request))
    await emit_catalog_change_safely(
        session,
        tenant_id=tenant_id,
        entity_kind="resource",
        entity_id=parse_uuid(res["id"]),
        operation="UPSERT",
        payload={"name": res.get("name"), "code": res.get("code"), "origin_parent_id": res.get("parent_id"), "status": res.get("status"), "type_key": res.get("type_key")},
    )
    return res


@router.get("/api/v1/resources/duplicates")
async def resource_duplicates(
    name: str | None = None,
    code: str | None = None,
    parent_id: str | None = None,
    exclude_id: str | None = None,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session),
) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    items = await resources.find_duplicate_candidates(
        session,
        tenant_id,
        name=name,
        code=code,
        parent_id=parent_id,
        exclude_id=exclude_id,
    )
    return {"items": items}


@router.get("/api/v1/resources/{resource_id}")
async def resource_detail(resource_id: str, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    return await resources.get_resource(session, tenant_id, parse_uuid(resource_id))


@router.patch("/api/v1/resources/{resource_id}")
async def patch_resource(resource_id: str, body: ResourcePatch, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    from factorix.application.replication.catalog_export import emit_catalog_change_safely

    tenant_id, actor = _ids(principal)
    rid = parse_uuid(resource_id)
    await assert_not_mirrored_id(session, tenant_id, rid)
    res = await resources.patch_resource(session, tenant_id, actor, rid, body, correlation_id(request))
    await emit_catalog_change_safely(
        session,
        tenant_id=tenant_id,
        entity_kind="resource",
        entity_id=rid,
        operation="UPSERT",
        payload={"name": res.get("name"), "code": res.get("code"), "origin_parent_id": res.get("parent_id"), "status": res.get("status"), "type_key": res.get("type_key")},
    )
    return res


@router.get("/api/v1/resources/{resource_id}/archive-impact")
async def resource_archive_impact(resource_id: str, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    return await resources.archive_impact(session, tenant_id, parse_uuid(resource_id))


@router.post("/api/v1/resources/{resource_id}/archive")
async def archive_resource(resource_id: str, request: Request, body: resources.ArchiveIn | None = None, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    from factorix.application.replication.catalog_export import emit_catalog_change_safely

    tenant_id, actor = _ids(principal)
    rid = parse_uuid(resource_id)
    await assert_not_mirrored_id(session, tenant_id, rid)
    await resources.assert_no_active_references(session, tenant_id, rid)
    await resources.assert_no_active_mounts(session, tenant_id, rid)
    res = await resources.archive_resource(
        session, tenant_id, actor, rid, correlation_id(request), archive_models=bool(body and body.archive_models)
    )
    await emit_catalog_change_safely(session, tenant_id=tenant_id, entity_kind="resource", entity_id=rid, operation="TOMBSTONE", payload={"status": "ARCHIVED"})
    return res


@router.post("/api/v1/resources/{resource_id}/restore")
async def restore_resource(resource_id: str, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    from factorix.application.replication.catalog_export import emit_catalog_change_safely

    tenant_id, actor = _ids(principal)
    rid = parse_uuid(resource_id)
    await assert_not_mirrored_id(session, tenant_id, rid)
    res = await resources.restore_resource(session, tenant_id, actor, rid, correlation_id(request))
    await emit_catalog_change_safely(
        session,
        tenant_id=tenant_id,
        entity_kind="resource",
        entity_id=rid,
        operation="UPSERT",
        payload={"name": res.get("name"), "code": res.get("code"), "origin_parent_id": res.get("parent_id"), "status": res.get("status"), "type_key": res.get("type_key")},
    )
    return res


@router.post("/api/v1/resources/{resource_id}/move")
async def move_resource(resource_id: str, body: MoveIn, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    from factorix.application.replication.catalog_export import emit_catalog_change_safely

    tenant_id, actor = _ids(principal)
    rid = parse_uuid(resource_id)
    await assert_not_mirrored_id(session, tenant_id, rid)
    res = await resources.move_resource(session, tenant_id, actor, rid, body, correlation_id(request))
    await emit_catalog_change_safely(
        session,
        tenant_id=tenant_id,
        entity_kind="resource",
        entity_id=rid,
        operation="UPSERT",
        payload={
            "name": res.get("name"),
            "code": res.get("code"),
            "origin_parent_id": res.get("parent_id"),
            "status": res.get("status"),
            "type_key": res.get("type_key"),
            "description": res.get("description") or "",
        },
    )
    return res


@router.post("/api/v1/resources/{resource_id}/insert")
async def insert_resource(resource_id: str, body: InsertResourceIn, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    from factorix.application.replication.catalog_export import emit_catalog_change_safely

    tenant_id, actor = _ids(principal)
    rid = parse_uuid(resource_id)
    await assert_not_mirrored_id(session, tenant_id, rid)
    result = await resources.insert_resource(session, tenant_id, actor, rid, body, correlation_id(request))
    catalog_events = result.pop("catalog_events", [])
    if not body.preview:
        for event in catalog_events:
            await emit_catalog_change_safely(
                session,
                tenant_id=tenant_id,
                entity_kind="resource",
                entity_id=parse_uuid(event["entity_id"]),
                operation=str(event.get("operation") or "UPSERT"),
                payload=dict(event.get("payload") or {}),
            )
    return result


@router.get("/api/v1/resources/{resource_id}/factory-restructure-impact")
async def factory_restructure_impact(resource_id: str, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    from factorix.application.installation import get_profile
    profile=await get_profile(session)
    if not principal.get("is_admin") or not profile or profile.get("role")!="EDGE":
        raise AppError(403,"FORBIDDEN","Factory restructuring requires the local Edge administrator.")
    rid=parse_uuid(resource_id)
    await assert_not_mirrored_id(session,tenant_id,rid)
    return await resources.factory_restructure_impact(session,tenant_id,rid)


@router.get("/api/v1/resources/{resource_id}/delete-impact")
async def resource_delete_impact(resource_id: str, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    return await resources.permanent_delete_impact(session,tenant_id,parse_uuid(resource_id))


@router.delete("/api/v1/resources/{resource_id}")
async def delete_resource(resource_id: str, request: Request, version: int, impact_token: str, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    rid = parse_uuid(resource_id)
    await assert_not_mirrored_id(session,tenant_id,rid)
    from factorix.platform.permissions import require_permanent_delete
    require_permanent_delete()
    return await resources.promote_resource(session,tenant_id,actor,rid,PromoteIn(version=version),correlation_id(request),permanent=True,impact_token=impact_token)


@router.get("/api/v1/resources/{resource_id}/promote-impact")
async def resource_promote_impact(resource_id: str, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    return await resources.promote_impact(session, tenant_id, parse_uuid(resource_id))


@router.post("/api/v1/resources/{resource_id}/promote")
async def promote_resource(resource_id: str, body: PromoteIn, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    from factorix.application.replication.catalog_export import emit_catalog_change_safely

    tenant_id, actor = _ids(principal)
    rid = parse_uuid(resource_id)
    await assert_not_mirrored_id(session, tenant_id, rid)
    result = await resources.promote_resource(session, tenant_id, actor, rid, body, correlation_id(request))
    catalog_events = result.pop("catalog_events", [])
    if not body.preview:
        for event in catalog_events:
            await emit_catalog_change_safely(
                session,
                tenant_id=tenant_id,
                entity_kind="resource",
                entity_id=parse_uuid(event["entity_id"]),
                operation=str(event.get("operation") or "UPSERT"),
                payload=dict(event.get("payload") or {}),
            )
    return result


@router.post("/api/v1/resources/{resource_id}/clone")
async def clone_resource(resource_id: str, body: CloneResourceIn, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    from factorix.application.replication.catalog_export import emit_catalog_change_safely

    tenant_id, actor = _ids(principal)
    rid = parse_uuid(resource_id)
    await assert_not_mirrored_id(session, tenant_id, rid)
    result = await resources.clone_resource(session, tenant_id, actor, rid, body, correlation_id(request))
    catalog_events = result.pop("catalog_events", [])
    for event in catalog_events:
        await emit_catalog_change_safely(
            session,
            tenant_id=tenant_id,
            entity_kind="resource",
            entity_id=parse_uuid(event["entity_id"]),
            operation=str(event.get("operation") or "UPSERT"),
            payload=dict(event.get("payload") or {}),
        )
    return result


@router.get("/api/v1/resources/{resource_id}/references")
async def resource_references(resource_id: str, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    return await resources.list_references(session, tenant_id, parse_uuid(resource_id))


@router.post("/api/v1/resources/{resource_id}/references", status_code=201)
async def create_resource_reference(resource_id: str, body: ReferenceIn, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    rid = parse_uuid(resource_id)
    await assert_not_mirrored_id(session, tenant_id, rid)
    return await resources.create_reference(session, tenant_id, actor, rid, body, correlation_id(request))


@router.delete("/api/v1/resources/{resource_id}/references/{reference_id}")
async def delete_resource_reference(resource_id: str, reference_id: str, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    rid = parse_uuid(resource_id)
    ref_id = parse_uuid(reference_id)
    await assert_not_mirrored_id(session, tenant_id, rid)
    return await resources.unlink_reference(session, tenant_id, actor, rid, ref_id, correlation_id(request))


@router.post("/api/v1/resources/{resource_id}/attributes/reset")
async def reset_resource_attribute(resource_id: str, body: ResetAttributeIn, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    from factorix.application.replication.catalog_export import emit_catalog_change_safely

    tenant_id, actor = _ids(principal)
    rid = parse_uuid(resource_id)
    await assert_not_mirrored_id(session, tenant_id, rid)
    res = await resources.reset_attribute(session, tenant_id, actor, rid, body, correlation_id(request))
    await emit_catalog_change_safely(
        session,
        tenant_id=tenant_id,
        entity_kind="resource",
        entity_id=rid,
        operation="UPSERT",
        payload={
            "name": res.get("name"),
            "code": res.get("code"),
            "origin_parent_id": res.get("parent_id"),
            "status": res.get("status"),
            "type_key": res.get("type_key"),
            "description": res.get("description") or "",
        },
    )
    return res


@router.get("/api/v1/resource-relations")
async def list_resource_relations(
    relation_code: str | None = None,
    resource_id: str | None = None,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session),
) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    return await resources.list_relations(session, tenant_id, relation_code=relation_code, resource_id=resource_id)


@router.post("/api/v1/resources/import")
async def import_resources(body: ImportIn, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    return await resources.import_resources(session, tenant_id, actor, body, correlation_id(request))


@router.post("/api/v1/resources/import/from-topics")
async def import_resources_from_topics(body: TopicImportIn, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    return await resources.import_from_topics(session, tenant_id, actor, body, correlation_id(request))


@router.post("/api/v1/resource-relations", status_code=201)
async def create_relation(body: RelationIn, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    from_uuid = parse_uuid(body.from_id)
    to_uuid = parse_uuid(body.to_id)
    await assert_not_mirrored_id(session, tenant_id, from_uuid)
    await assert_not_mirrored_id(session, tenant_id, to_uuid)
    if body.relation_code == resources.REFERENCE_RELATION:
        return await resources.create_reference(
            session,
            tenant_id,
            actor,
            from_uuid,
            ReferenceIn(target_id=str(to_uuid), valid_from=body.valid_from),
            correlation_id(request),
        )
    from factorix.modules.resources import _aware, _link, _resource

    source = await _resource(session, tenant_id, from_uuid)
    target = await _resource(session, tenant_id, to_uuid)
    if body.relation_code == "CONTAINS":
        await resources._assert_contains(session, tenant_id, source["type_key"], target["type_key"], source, "CONTAINS")
    await _link(session, tenant_id, as_uuid(source["id"]), as_uuid(target["id"]), body.relation_code, _aware(body.valid_from))
    return {"status": "created", "from_id": source["id"], "to_id": target["id"], "relation_code": body.relation_code}


@router.get("/api/v1/hierarchy-presets")
async def presets(principal: dict[str, Any] = Depends(admin)) -> dict[str, Any]:
    del principal
    return resources.hierarchy_presets()


@router.post("/api/v1/hierarchy-views", status_code=201)
async def create_hierarchy(body: HierarchyIn, request: Request, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, actor = _ids(principal)
    return await resources.create_hierarchy(session, tenant_id, actor, body, correlation_id(request))


@router.post("/api/v1/hierarchy-views/{view_id}/validate")
async def validate_hierarchy(view_id: str, principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session)) -> dict[str, Any]:
    tenant_id, _actor = _ids(principal)
    row = await fetch_one(session, "SELECT level_rules_json FROM hierarchy_views WHERE id = :id AND tenant_id = :tenant_id", {"id": parse_uuid(view_id), "tenant_id": tenant_id})
    if row is None:
        raise AppError(404, "NOT_FOUND", "Hierarchy template not found.")
    errors = resources.validate_levels(row["level_rules_json"] or [])
    return {"valid": not errors, "errors": errors}
