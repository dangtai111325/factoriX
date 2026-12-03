"""Center Factory Model mount service and read-only mirrored-ID protection."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.modules.common import as_uuid, audit, execute, fetch_all, fetch_one, utcnow
from factorix.platform.errors import AppError


async def assert_not_mirrored_id(session: AsyncSession, tenant_id: UUID, entity_id: UUID) -> None:
    """Reject mutations targeting a replicated Edge entity on Center (`403 MIRROR_READ_ONLY`)."""
    row = await fetch_one(
        session,
        "SELECT kind, origin_installation_id FROM replica_identity_map WHERE tenant_id = :tid AND center_id = :cid LIMIT 1",
        {"tid": tenant_id, "cid": entity_id},
    )
    if row is not None:
        raise AppError(
            403,
            "MIRROR_READ_ONLY",
            f"Mirrored {row['kind']} belongs to an Edge node and is read-only on Center.",
        )


async def list_mounts(session: AsyncSession, *, tenant_id: UUID) -> list[dict[str, Any]]:
    rows = await fetch_all(
        session,
        """
        SELECT em.*, fi.label AS edge_label, fi.link_status,
               r.name AS center_parent_name, rr.name AS origin_root_name
        FROM edge_mounts em
        JOIN fleet_installations fi ON fi.id = em.fleet_installation_id AND fi.tenant_id = em.tenant_id
        LEFT JOIN resources r ON r.id = em.center_parent_id AND r.tenant_id = em.tenant_id
        LEFT JOIN replica_resources rr ON rr.center_id = em.origin_root_id AND rr.tenant_id = em.tenant_id
        WHERE em.tenant_id = :tid
        ORDER BY LOWER(fi.label) ASC
        """,
        {"tid": tenant_id},
    )
    return [
        {
            "id": str(r["id"]),
            "fleet_installation_id": str(r["fleet_installation_id"]),
            "origin_installation_id": str(r["origin_installation_id"]),
            "edge_label": str(r["edge_label"]),
            "link_status": str(r["link_status"]),
            "origin_root_id": str(r["origin_root_id"]) if r.get("origin_root_id") else None,
            "origin_root_name": r.get("origin_root_name"),
            "center_parent_id": str(r["center_parent_id"]) if r.get("center_parent_id") else None,
            "center_parent_name": r.get("center_parent_name"),
            "alias": r.get("alias"),
            "status": str(r["status"]),
            "version": int(r["version"]),
            "updated_at": r["updated_at"],
        }
        for r in rows
    ]


async def attach_or_move_mount(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    fleet_id: UUID,
    center_parent_id: UUID | None,
    origin_root_id: UUID | None = None,
    alias: str | None = None,
    expected_version: int | None = None,
) -> dict[str, Any]:
    """Bind or move an Edge catalog subtree under a Center-owned parent (mapped IDs stay unchanged)."""
    fleet = await fetch_one(
        session,
        "SELECT * FROM fleet_installations WHERE id = :fid AND tenant_id = :tid",
        {"fid": fleet_id, "tid": tenant_id},
    )
    if fleet is None:
        raise AppError(404, "NOT_FOUND", "Edge installation not found.")
    if str(fleet["enrollment_state"]) == "REVOKED":
        raise AppError(409, "EDGE_REVOKED", "Cannot mount a revoked Edge installation.")

    if center_parent_id is not None:
        await assert_not_mirrored_id(session, tenant_id, center_parent_id)
        parent_row = await fetch_one(
            session,
            "SELECT id, status FROM resources WHERE id = :pid AND tenant_id = :tid",
            {"pid": center_parent_id, "tid": tenant_id},
        )
        if parent_row is None or str(parent_row.get("status")) == "ARCHIVED":
            raise AppError(404, "PARENT_NOT_FOUND", "Target Center parent resource was not found or is archived.")

    if origin_root_id is not None:
        root_row = await fetch_one(
            session,
            """
            SELECT center_id, accessible FROM replica_resources
            WHERE tenant_id = :tid AND origin_installation_id = :oiid AND center_id = :oid
            """,
            {"tid": tenant_id, "oiid": fleet["origin_installation_id"], "oid": origin_root_id},
        )
        if root_row is None or not root_row.get("accessible"):
            raise AppError(409, "SCOPE_CONFLICT", "Selected Edge root is not present or is excluded from scope.")

    clean_alias = (alias or "").strip()[:100] or None
    now = utcnow()
    existing = await fetch_one(
        session,
        "SELECT * FROM edge_mounts WHERE tenant_id = :tid AND fleet_installation_id = :fid",
        {"tid": tenant_id, "fid": fleet_id},
    )
    if existing is None:
        mount_id = uuid4()
        await execute(
            session,
            """
            INSERT INTO edge_mounts (
                id, tenant_id, fleet_installation_id, origin_installation_id,
                origin_root_id, center_parent_id, alias, status, version, created_at, updated_at
            )
            VALUES (:id, :tid, :fid, :oiid, :oroot, :cpid, :alias, 'ACTIVE', 1, :now, :now)
            """,
            {
                "id": mount_id,
                "tid": tenant_id,
                "fid": fleet_id,
                "oiid": fleet["origin_installation_id"],
                "oroot": origin_root_id,
                "cpid": center_parent_id,
                "alias": clean_alias,
                "now": now,
            },
        )
    else:
        if expected_version is not None and int(existing["version"]) != expected_version:
            raise AppError(409, "VERSION_CONFLICT", "Edge mount changed concurrently; refresh and retry.")
        await execute(
            session,
            """
            UPDATE edge_mounts
            SET center_parent_id = :cpid,
                origin_root_id = :oroot,
                alias = :alias,
                status = 'ACTIVE',
                version = version + 1,
                updated_at = :now
            WHERE id = :id
            """,
            {
                "id": existing["id"],
                "cpid": center_parent_id,
                "oroot": origin_root_id if origin_root_id is not None else existing.get("origin_root_id"),
                "alias": clean_alias,
                "now": now,
            },
        )

    await audit(
        session,
        tenant_id=tenant_id,
        event_type="EDGE_MOUNT_UPDATED",
        actor_id=actor_id,
        entity_type="fleet_installation",
        entity_id=fleet_id,
        before=None,
        after={"center_parent_id": str(center_parent_id) if center_parent_id else None, "alias": clean_alias},
        correlation_id=uuid4().hex,
    )
    mounts = await list_mounts(session, tenant_id=tenant_id)
    return next(m for m in mounts if m["fleet_installation_id"] == str(fleet_id))


async def detach_mount(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    fleet_id: UUID,
    expected_version: int | None = None,
) -> dict[str, Any]:
    existing = await fetch_one(
        session,
        "SELECT * FROM edge_mounts WHERE tenant_id = :tid AND fleet_installation_id = :fid",
        {"tid": tenant_id, "fid": fleet_id},
    )
    if existing is None:
        raise AppError(404, "NOT_FOUND", "Mount not found.")
    if expected_version is not None and int(existing["version"]) != expected_version:
        raise AppError(409, "VERSION_CONFLICT", "Edge mount changed concurrently.")
    await execute(
        session,
        "UPDATE edge_mounts SET status = 'DETACHED', center_parent_id = NULL, version = version + 1, updated_at = :now WHERE id = :id",
        {"id": existing["id"], "now": utcnow()},
    )
    await audit(session, tenant_id=tenant_id, event_type="EDGE_MOUNT_DETACHED", actor_id=actor_id, entity_type="fleet_installation", entity_id=fleet_id, before=None, after={"status": "DETACHED"}, correlation_id=uuid4().hex)
    mounts = await list_mounts(session, tenant_id=tenant_id)
    return next(m for m in mounts if m["fleet_installation_id"] == str(fleet_id))


async def get_mounted_factory_tree(session: AsyncSession, *, tenant_id: UUID) -> dict[str, Any]:
    """Return active Edge mounts + read-only mirrored resources + relations for Factory Structure & Graph."""
    mounts = [m for m in await list_mounts(session, tenant_id=tenant_id) if m["status"] == "ACTIVE"]
    res_rows = await fetch_all(
        session,
        """
        SELECT rr.*, fi.id AS fleet_installation_id, fi.label AS edge_label, fi.link_status
        FROM replica_resources rr
        JOIN fleet_installations fi
          ON fi.tenant_id = rr.tenant_id AND fi.origin_installation_id = rr.origin_installation_id
        WHERE rr.tenant_id = :tid AND rr.accessible = TRUE AND rr.status <> 'ARCHIVED'
        ORDER BY LOWER(rr.name) ASC, rr.center_id ASC
        """,
        {"tid": tenant_id},
    )
    mounts_by_origin = {m["origin_installation_id"]: m for m in mounts}
    mounted_resources = []
    for r in res_rows:
        oiid = str(r["origin_installation_id"])
        mount = mounts_by_origin.get(oiid)
        if mount is None:
            continue
        parent_id = str(r["mapped_parent_id"]) if r.get("mapped_parent_id") else mount["center_parent_id"]
        mounted_resources.append(
            {
                "id": str(r["center_id"]),
                "origin_id": str(r["origin_id"]),
                "origin_installation_id": oiid,
                "fleet_installation_id": str(r["fleet_installation_id"]),
                "edge_label": str(r["edge_label"]),
                "link_status": str(r["link_status"]),
                "parent_id": parent_id,
                "type_key": str(r["type_key"]),
                "code": str(r["code"]),
                "name": str(r["name"]),
                "description": str(r.get("description") or ""),
                "status": str(r["status"]),
                "read_only": True,
                "mirrored": True,
            }
        )
    return {"mounts": mounts, "resources": mounted_resources}


async def get_edge_mirror_tabs(session: AsyncSession, *, tenant_id: UUID, fleet_id: UUID) -> dict[str, Any]:
    fleet = await fetch_one(
        session,
        "SELECT origin_installation_id, label, link_status FROM fleet_installations WHERE id = :fid AND tenant_id = :tid",
        {"fid": fleet_id, "tid": tenant_id},
    )
    if fleet is None:
        raise AppError(404, "NOT_FOUND", "Edge installation not found.")
    oiid = as_uuid(fleet["origin_installation_id"])
    resources = await fetch_all(
        session,
        "SELECT center_id, origin_id, mapped_parent_id, type_key, code, name, status, revision FROM replica_resources WHERE tenant_id = :tid AND origin_installation_id = :oiid AND accessible = TRUE ORDER BY LOWER(name) ASC",
        {"tid": tenant_id, "oiid": oiid},
    )
    connections = await fetch_all(
        session,
        "SELECT center_id, origin_id, name, protocol, status, health, last_success_at, version FROM replica_connections WHERE tenant_id = :tid AND origin_installation_id = :oiid AND accessible = TRUE ORDER BY LOWER(name) ASC",
        {"tid": tenant_id, "oiid": oiid},
    )
    signals = await fetch_all(
        session,
        "SELECT center_id, origin_id, mapped_resource_id, key, display_name, data_type, unit, status, history_capable FROM replica_signals WHERE tenant_id = :tid AND origin_installation_id = :oiid AND accessible = TRUE ORDER BY key ASC",
        {"tid": tenant_id, "oiid": oiid},
    )
    models = await fetch_all(
        session,
        "SELECT center_id, origin_id, mapped_resource_id, name, status, schema_version, fields_json, revision FROM replica_models WHERE tenant_id = :tid AND origin_installation_id = :oiid AND accessible = TRUE ORDER BY LOWER(name) ASC",
        {"tid": tenant_id, "oiid": oiid},
    )
    dashboards = await fetch_all(
        session,
        "SELECT center_id, origin_id, name, description, published_revision, document_json, updated_at FROM replica_dashboards WHERE tenant_id = :tid AND origin_installation_id = :oiid AND accessible = TRUE ORDER BY LOWER(name) ASC",
        {"tid": tenant_id, "oiid": oiid},
    )
    storage = await fetch_all(
        session,
        "SELECT center_id, origin_id, kind, logical_name, retention_days, size_bytes, recorded_sources_count, sampled_at FROM replica_storage_inventory WHERE tenant_id = :tid AND origin_installation_id = :oiid AND accessible = TRUE ORDER BY LOWER(logical_name) ASC",
        {"tid": tenant_id, "oiid": oiid},
    )
    cat_state = await fetch_one(
        session,
        "SELECT applied_revision, last_applied_at FROM replica_catalog_state WHERE tenant_id = :tid AND origin_installation_id = :oiid",
        {"tid": tenant_id, "oiid": oiid},
    )
    return {
        "origin_installation_id": str(oiid),
        "label": str(fleet["label"]),
        "link_status": str(fleet["link_status"]),
        "catalog_revision": int((cat_state or {}).get("applied_revision") or 0),
        "last_catalog_sync_at": (cat_state or {}).get("last_applied_at"),
        "resources": [{**r, "center_id": str(r["center_id"]), "origin_id": str(r["origin_id"]), "mapped_parent_id": str(r["mapped_parent_id"]) if r.get("mapped_parent_id") else None} for r in resources],
        "connections": [{**c, "center_id": str(c["center_id"]), "origin_id": str(c["origin_id"])} for c in connections],
        "signals": [{**s, "center_id": str(s["center_id"]), "origin_id": str(s["origin_id"]), "mapped_resource_id": str(s["mapped_resource_id"])} for s in signals],
        "models": [{**m, "center_id": str(m["center_id"]), "origin_id": str(m["origin_id"]), "mapped_resource_id": str(m["mapped_resource_id"]) if m.get("mapped_resource_id") else None} for m in models],
        "dashboards": [{**d, "center_id": str(d["center_id"]), "origin_id": str(d["origin_id"])} for d in dashboards],
        "storage": [{**st, "center_id": str(st["center_id"]), "origin_id": str(st["origin_id"])} for st in storage],
    }
