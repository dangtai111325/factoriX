"""Center Factory Model mount service and read-only mirrored-ID protection."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.modules.common import as_uuid, audit, execute, fetch_all, fetch_one, iso_ms, utcnow
from factorix.platform.errors import AppError

_HEARTBEAT_OFFLINE_AFTER_S = 20


def _as_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def _effective_link(row: dict[str, Any], *, now: datetime | None = None) -> str:
    """Effective link status for a fleet installation row, using the same heartbeat window as adapters."""
    st = str(row.get("link_status") or "OFFLINE").upper()
    if st in {"REVOKED", "AUTH_ERROR", "INCOMPATIBLE", "PAIRING", "UNPAIRED"}:
        return st
    if "last_seen_at" in row:
        last_seen = _as_datetime(row.get("last_seen_at"))
        if last_seen is None:
            return "OFFLINE"
        if ((now or utcnow()) - last_seen).total_seconds() > _HEARTBEAT_OFFLINE_AFTER_S:
            return "OFFLINE"
    return st


async def _safe_all(session: AsyncSession, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    """Run an optional mirror-catalog query without breaking callers on a partial/older schema."""
    try:
        if hasattr(session, "begin_nested"):
            async with session.begin_nested():
                return await fetch_all(session, sql, params)
        return await fetch_all(session, sql, params)
    except Exception:  # noqa: BLE001 - mirror hierarchy is additive; never break the local resource list
        return []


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


def effective_mount_status(raw_status: str, *, root_id: Any, root_exists: Any, parent_id: Any, parent_exists: Any) -> str:
    if raw_status == "ACTIVE" and ((root_id and not root_exists) or (parent_id and not parent_exists)):
        return "SCOPE_CONFLICT"
    return raw_status


async def list_mounts(session: AsyncSession, *, tenant_id: UUID) -> list[dict[str, Any]]:
    rows = await fetch_all(
        session,
        """
        SELECT em.*, fi.label AS edge_label, fi.link_status, fi.last_seen_at, fi.enrollment_state,
               r.name AS center_parent_name, r.id AS center_parent_exists, rr.name AS origin_root_name,
               rr.center_id AS origin_root_center_id,
               COALESCE(rcs.applied_revision, 0) AS catalog_revision,
               COALESCE(rcs.scope_revision, 0) AS catalog_scope_revision
        FROM edge_mounts em
        JOIN fleet_installations fi ON fi.id = em.fleet_installation_id AND fi.tenant_id = em.tenant_id
          AND fi.origin_installation_id=em.origin_installation_id
        LEFT JOIN resources r ON r.id = em.center_parent_id AND r.tenant_id = em.tenant_id
          AND r.archived_at IS NULL AND r.status <> 'ARCHIVED'
        LEFT JOIN replica_resources rr
          ON rr.tenant_id = em.tenant_id
         AND rr.origin_installation_id = em.origin_installation_id
         AND (rr.center_id = em.origin_root_id OR rr.origin_id = em.origin_root_id)
         AND rr.accessible = TRUE AND rr.status = 'ACTIVE'
         AND EXISTS (SELECT 1 FROM replica_identity_map im WHERE im.tenant_id=rr.tenant_id
           AND im.center_id=rr.center_id AND im.origin_installation_id=rr.origin_installation_id
           AND im.origin_id=rr.origin_id AND im.origin_tenant_id=fi.origin_tenant_id AND im.kind='resource')
        LEFT JOIN replica_catalog_state rcs
          ON rcs.tenant_id = em.tenant_id
         AND rcs.origin_installation_id = em.origin_installation_id
         AND rcs.origin_tenant_id=fi.origin_tenant_id
        WHERE em.tenant_id = :tid
        ORDER BY LOWER(fi.label) ASC, em.id ASC
        """,
        {"tid": tenant_id},
    )
    now = utcnow()
    out: list[dict[str, Any]] = []
    for r in rows:
        raw_status = str(r["status"])
        effective_status = effective_mount_status(raw_status, root_id=r.get("origin_root_id"),
            root_exists=r.get("origin_root_center_id"), parent_id=r.get("center_parent_id"),
            parent_exists=r.get("center_parent_exists"))
        edge_revoked = str(r.get("enrollment_state") or "").upper() == "REVOKED"
        out.append(
            {
                "id": str(r["id"]),
                "fleet_installation_id": str(r["fleet_installation_id"]),
                "origin_installation_id": str(r["origin_installation_id"]),
                "edge_label": str(r["edge_label"]),
                "link_status": "REVOKED" if edge_revoked else _effective_link(r, now=now),
                "enrollment_state": str(r.get("enrollment_state") or ""),
                "origin_root_id": str(r["origin_root_id"]) if r.get("origin_root_id") else None,
                "origin_root_center_id": str(r["origin_root_center_id"]) if r.get("origin_root_center_id") else None,
                "origin_root_name": r.get("origin_root_name"),
                "center_parent_id": str(r["center_parent_id"]) if r.get("center_parent_id") else None,
                "center_parent_name": r.get("center_parent_name"),
                "alias": r.get("alias"),
                "status": effective_status,
                "catalog_revision": int(r.get("catalog_revision") or 0),
                "scope_revision": int(r.get("catalog_scope_revision") or r.get("scope_revision") or 1),
                "version": int(r["version"]),
                "updated_at": r["updated_at"],
            }
        )
    return out


async def _resolve_mount_target(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    fleet_id: UUID,
    center_parent_id: UUID | None,
    origin_root_id: UUID | None,
    expected_catalog_revision: int | None = None,
    expected_scope_revision: int | None = None,
    lock: bool = False,
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None, int, int]:
    """Validate mount target identity/catalog/scope guards and return canonical root info."""
    fleet = await fetch_one(
        session,
        "SELECT * FROM fleet_installations WHERE id = :fid AND tenant_id = :tid" + (" FOR UPDATE" if lock else ""),
        {"fid": fleet_id, "tid": tenant_id},
    )
    if fleet is None:
        raise AppError(404, "NOT_FOUND", "Edge installation not found.")
    if str(fleet.get("enrollment_state")) == "REVOKED":
        raise AppError(409, "EDGE_REVOKED", "Cannot mount a revoked Edge installation.")

    parent_row: dict[str, Any] | None = None
    if center_parent_id is not None:
        await assert_not_mirrored_id(session, tenant_id, center_parent_id)
        parent_row = await fetch_one(
            session,
            "SELECT id, status, archived_at, site_id, path_code, name FROM resources WHERE id = :pid AND tenant_id = :tid" + (" FOR SHARE" if lock else ""),
            {"pid": center_parent_id, "tid": tenant_id},
        )
        if (
            parent_row is None
            or parent_row.get("archived_at") is not None
            or str(parent_row.get("status") or "").upper() == "ARCHIVED"
        ):
            raise AppError(404, "PARENT_NOT_FOUND", "Target Center parent resource was not found or is archived.")

    catalog_state = await fetch_one(
        session,
        "SELECT applied_revision, scope_revision FROM replica_catalog_state WHERE tenant_id = :tid AND origin_installation_id = :oiid AND origin_tenant_id=:otid" + (" FOR SHARE" if lock else ""),
        {"tid": tenant_id, "oiid": fleet["origin_installation_id"], "otid": fleet["origin_tenant_id"]},
    )
    applied_revision = int((catalog_state or {}).get("applied_revision") or 0)
    scope_revision = int((catalog_state or {}).get("scope_revision") or 1)
    if expected_catalog_revision is not None and applied_revision != int(expected_catalog_revision):
        raise AppError(
            409,
            "EXPECTED_REVISION",
            "Edge catalog changed since preview; refresh and retry.",
            extra={"expected_catalog_revision": int(expected_catalog_revision), "applied_revision": applied_revision},
        )

    if expected_scope_revision is not None and scope_revision != expected_scope_revision:
        raise AppError(409, "SCOPE_CONFLICT", "Edge scope changed since preview; refresh and retry.")

    root_row: dict[str, Any] | None = None
    if origin_root_id is not None:
        if catalog_state is None:
            raise AppError(409, "SCOPE_CONFLICT", "Selected Edge root is not present or is excluded from scope.")
        root_row = await fetch_one(
            session,
            """
            SELECT rr.center_id, rr.origin_id, rr.status, rr.accessible
            FROM replica_resources rr
            JOIN replica_identity_map m
              ON m.tenant_id = rr.tenant_id
             AND m.origin_installation_id = rr.origin_installation_id
             AND m.kind = 'resource'
             AND m.origin_id = rr.origin_id
             AND m.center_id = rr.center_id
            WHERE rr.tenant_id = :tid
              AND rr.origin_installation_id = :oiid
              AND m.origin_tenant_id = :otid
              AND (rr.center_id = :oid OR rr.origin_id = :oid)
            LIMIT 1
            """,
            {
                "tid": tenant_id,
                "oiid": fleet["origin_installation_id"],
                "otid": fleet.get("origin_tenant_id"),
                "oid": origin_root_id,
            },
        )
        if (
            root_row is None
            or not root_row.get("accessible")
            or str(root_row.get("status") or "").upper() == "ARCHIVED"
        ):
            raise AppError(409, "SCOPE_CONFLICT", "Selected Edge root is not present or is excluded from scope.")

    return fleet, parent_row, root_row, applied_revision, scope_revision


async def preview_mount(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    fleet_id: UUID,
    center_parent_id: UUID | None,
    origin_root_id: UUID | None = None,
    expected_catalog_revision: int | None = None,
) -> dict[str, Any]:
    """Read-only projection preview for mounting/moving an Edge subtree; never mutates or audits."""
    fleet, parent_row, root_row, applied_revision, scope_revision = await _resolve_mount_target(
        session,
        tenant_id=tenant_id,
        fleet_id=fleet_id,
        center_parent_id=center_parent_id,
        origin_root_id=origin_root_id,
        expected_catalog_revision=expected_catalog_revision,
    )
    oiid = as_uuid(fleet["origin_installation_id"])
    canonical_root_id = as_uuid(root_row["origin_id"]) if root_row is not None else None

    origin_rows = await fetch_all(
        session,
        """
        SELECT rr.center_id, rr.origin_id, rr.mapped_parent_id, rr.mapped_type_id,
               rr.type_key, rr.code, rr.name, rr.description, rr.status, rr.revision,
               rr.origin_installation_id,
               fi.id AS fleet_installation_id, fi.label AS edge_label, fi.link_status, fi.last_seen_at
        FROM replica_resources rr
        JOIN fleet_installations fi
          ON fi.tenant_id = rr.tenant_id AND fi.origin_installation_id = rr.origin_installation_id
        JOIN replica_identity_map im ON im.tenant_id=rr.tenant_id AND im.center_id=rr.center_id
          AND im.origin_installation_id=rr.origin_installation_id AND im.origin_id=rr.origin_id
          AND im.origin_tenant_id=fi.origin_tenant_id AND im.kind='resource'
        WHERE rr.tenant_id = :tid
          AND rr.origin_installation_id = :oiid
          AND rr.accessible = TRUE
          AND rr.status = 'ACTIVE'
          AND fi.enrollment_state <> 'REVOKED'
        ORDER BY LOWER(rr.code) ASC, rr.center_id ASC
        """,
        {"tid": tenant_id, "oiid": oiid},
    )
    type_rows = await fetch_all(
        session,
        """
        SELECT center_id, origin_id, origin_installation_id, key, name, category
        FROM replica_types
        WHERE tenant_id = :tid AND origin_installation_id = :oiid
        """,
        {"tid": tenant_id, "oiid": oiid},
    )
    type_by_center: dict[str, dict[str, Any]] = {}
    type_by_origin_key: dict[tuple[str, str], dict[str, Any]] = {}
    for rt in type_rows:
        type_by_center[str(rt.get("center_id") or "").lower()] = rt
        type_by_origin_key[(str(rt.get("origin_installation_id") or "").lower(), str(rt.get("key") or "").lower())] = rt

    synthetic_mount = {
        "mount_id": None,
        "fleet_installation_id": fleet_id,
        "origin_installation_id": oiid,
        "origin_root_id": canonical_root_id,
        "center_parent_id": center_parent_id,
        "mount_alias": None,
        "edge_label": str(fleet.get("label") or ""),
        "link_status": str(fleet.get("link_status") or "UNKNOWN"),
        "last_seen_at": fleet.get("last_seen_at"),
        "center_parent_exists": center_parent_id,
        "center_parent_site_id": (parent_row or {}).get("site_id"),
        "center_parent_path_code": (parent_row or {}).get("path_code"),
        "center_parent_name": (parent_row or {}).get("name"),
    }
    rows, mount_root_ids = _project_origin_mount_rows(
        synthetic_mount,
        origin_rows,
        type_by_center,
        type_by_origin_key,
        now=utcnow(),
    )
    rows.sort(key=lambda item: (str(item.get("code") or ""), str(item.get("id") or "")))
    return {
        "preview": True,
        "fleet_installation_id": str(fleet_id),
        "origin_installation_id": str(oiid),
        "origin_tenant_id": str(fleet.get("origin_tenant_id") or ""),
        "origin_root_id": str(canonical_root_id) if canonical_root_id else None,
        "origin_root_center_id": str(root_row["center_id"]) if root_row else None,
        "center_parent_id": str(center_parent_id) if center_parent_id else None,
        "catalog_revision": applied_revision,
        "scope_revision": scope_revision,
        "mount_root_ids": sorted(mount_root_ids),
        "origin_resource_count": len(origin_rows),
        "projected_resource_count": len(rows),
        "resources": rows,
    }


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
    expected_catalog_revision: int | None = None,
    expected_scope_revision: int | None = None,
) -> dict[str, Any]:
    """Bind or move an Edge catalog subtree under a Center-owned parent (mapped IDs stay unchanged)."""
    fleet, _parent_row, root_row, _applied_revision, _scope_revision = await _resolve_mount_target(
        session,
        tenant_id=tenant_id,
        fleet_id=fleet_id,
        center_parent_id=center_parent_id,
        origin_root_id=origin_root_id,
        expected_catalog_revision=expected_catalog_revision,
        expected_scope_revision=expected_scope_revision,
        lock=True,
    )
    canonical_root_id = as_uuid(root_row["origin_id"]) if root_row is not None else None

    clean_alias = (alias or "").strip()[:100] or None
    now = utcnow()
    existing = await fetch_one(
        session,
        "SELECT * FROM edge_mounts WHERE tenant_id = :tid AND fleet_installation_id = :fid FOR UPDATE",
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
                "oroot": canonical_root_id,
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
                "oroot": canonical_root_id if canonical_root_id is not None else existing.get("origin_root_id"),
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
        after={
            "center_parent_id": str(center_parent_id) if center_parent_id else None,
            "origin_root_id": str(canonical_root_id) if canonical_root_id else (existing.get("origin_root_id") if existing else None),
            "alias": clean_alias,
        },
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


def _cyclic_center_keys(by_center: dict[str, dict[str, Any]]) -> set[str]:
    """Return center-ID keys whose parent chain loops or leads into a loop (invalid paths)."""
    cyclic: set[str] = set()
    finished: set[str] = set()
    for start in by_center:
        path: list[str] = []
        index: dict[str, int] = {}
        current: str | None = start
        while current is not None and current in by_center and current not in finished:
            if current in index:
                cyclic.update(path)
                break
            index[current] = len(path)
            path.append(current)
            raw_parent = by_center[current].get("mapped_parent_id")
            current = str(raw_parent).lower() if raw_parent else None
            if current == path[-1]:
                cyclic.update(path)
                break
        if current is not None and current in finished and current in cyclic:
            cyclic.update(path)
        finished.update(path)
    return cyclic


def _project_origin_mount_rows(
    mount: dict[str, Any],
    origin_rows: list[dict[str, Any]],
    type_by_center: dict[str, dict[str, Any]],
    type_by_origin_key: dict[tuple[str, str], dict[str, Any]],
    *,
    now: datetime,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Project one mount's accessible origin rows under its effective Center parent."""
    if not origin_rows or (mount.get("center_parent_id") and not mount.get("center_parent_exists")):
        return [], set()
    oiid = str(mount["origin_installation_id"]).lower()
    mount_id = str(mount.get("mount_id") or "")
    fleet_id = str(mount.get("fleet_installation_id") or "")
    edge_label = str(mount.get("edge_label") or "")
    link_status = _effective_link(mount, now=now)
    mount_alias = mount.get("mount_alias")
    center_parent_id = str(mount["center_parent_id"]) if mount.get("center_parent_id") and mount.get("center_parent_exists") else None
    center_parent_site_id = mount.get("center_parent_site_id")
    center_parent_path = str(mount.get("center_parent_path_code") or "") if center_parent_id else ""
    origin_root_key = str(mount["origin_root_id"]).lower() if mount.get("origin_root_id") else None

    by_center = {str(r["center_id"]).lower(): r for r in origin_rows}
    cyclic_keys = _cyclic_center_keys(by_center)
    children_by_parent: dict[str, list[str]] = {}
    for r in origin_rows:
        key = str(r["center_id"]).lower()
        if key in cyclic_keys:
            continue
        pid = str(r["mapped_parent_id"]).lower() if r.get("mapped_parent_id") else None
        if pid:
            children_by_parent.setdefault(pid, []).append(key)

    included: set[str] = set()
    mount_root_ids: set[str] = set()
    if origin_root_key:
        root_key = None
        if origin_root_key in by_center and origin_root_key not in cyclic_keys:
            root_key = origin_root_key
        else:
            for key, r in by_center.items():
                if key not in cyclic_keys and str(r["origin_id"]).lower() == origin_root_key:
                    root_key = key
                    break
        if root_key is None:
            return [], set()
        stack = [root_key]
        while stack:
            current = stack.pop()
            if current in included or current not in by_center or current in cyclic_keys:
                continue
            included.add(current)
            stack.extend(children_by_parent.get(current, []))
        mount_root_ids.add(root_key)
    else:
        # Filter invalid paths: never promote orphans of excluded/archived parents or project cycles.
        for key, r in sorted(by_center.items()):
            if key not in cyclic_keys and not r.get("mapped_parent_id"):
                mount_root_ids.add(key)
        stack = list(mount_root_ids)
        while stack:
            current = stack.pop()
            if current in included or current not in by_center or current in cyclic_keys:
                continue
            included.add(current)
            stack.extend(children_by_parent.get(current, []))

    effective_parent: dict[str, str | None] = {}
    for key in included:
        if key in mount_root_ids:
            effective_parent[key] = center_parent_id
        else:
            pid = str(by_center[key]["mapped_parent_id"]).lower() if by_center[key].get("mapped_parent_id") else None
            if pid in included:
                effective_parent[key] = pid
    included &= set(effective_parent)

    path_cache: dict[str, str] = {}
    site_cache: dict[str, str | None] = {}

    def effective_path(key: str, guard: int = 0) -> str:
        if key in path_cache:
            return path_cache[key]
        row = by_center.get(key)
        if row is None:
            return ""
        code = str(row.get("code") or "")
        if guard > 64 or key in mount_root_ids:
            path = f"{center_parent_path}/{code}" if center_parent_path else code
        else:
            parent_key = effective_parent.get(key)
            if parent_key and parent_key in by_center:
                parent_path = effective_path(parent_key, guard + 1)
                path = f"{parent_path}/{code}" if parent_path else code
            else:
                path = f"{center_parent_path}/{code}" if center_parent_path else code
        path_cache[key] = path
        return path

    def effective_site(key: str, guard: int = 0) -> str | None:
        if key in site_cache:
            return site_cache[key]
        parent_key = effective_parent.get(key)
        if not parent_key or parent_key not in by_center or guard > 64:
            site = str(center_parent_site_id) if center_parent_site_id else None
        else:
            site = effective_site(parent_key, guard + 1)
        site_cache[key] = site
        return site

    out: list[dict[str, Any]] = []
    for key in included:
        row = by_center[key]
        type_key = str(row.get("type_key") or "machine").lower()
        type_meta = type_by_center.get(str(row.get("mapped_type_id") or "").lower()) or type_by_origin_key.get((oiid, type_key))
        is_root = key in mount_root_ids
        parent_id = effective_parent.get(key)
        path_code = effective_path(key)
        site_id = effective_site(key)
        out.append(
            {
                "id": str(row["center_id"]),
                "name": str(row.get("name") or ""),
                "code": str(row.get("code") or ""),
                "type_key": type_key,
                "type_category": str((type_meta or {}).get("category") or ""),
                "type_name": str((type_meta or {}).get("name") or ""),
                "parent_id": parent_id,
                "site_id": site_id,
                "status": "ACTIVE",
                "version": int(row.get("revision") or 1),
                "archived_at": None,
                "description": str(row.get("description") or ""),
                "properties_json": {},
                "tags_json": [],
                "path_code": path_code,
                "read_only": True,
                "mirrored": True,
                "owner_kind": "EDGE_MIRROR",
                "origin_kind": "EDGE",
                "origin_id": str(row["origin_id"]),
                "origin_installation_id": str(row["origin_installation_id"]),
                "fleet_installation_id": fleet_id,
                "edge_label": edge_label,
                "origin_label": edge_label,
                "link_status": link_status,
                "mount_id": mount_id,
                "mount_alias": mount_alias,
                "is_mount_root": is_root,
                "readonly_reason": "MIRROR_READ_ONLY",
            }
        )
    return out, mount_root_ids


async def load_mounted_resource_rows(session: AsyncSession, tenant_id: UUID) -> list[dict[str, Any]]:
    """Return active-mounted, accessible mirrored Edge resources for the unified Center catalog.

    Each row uses the same snake_case shape as `GET /api/v1/resources?view=all` items, with
    effective parent/site/path resolved across the mount boundary and read-only origin metadata.
    Rows are sorted by `(code, id)`. Mappings in `replica_identity_map` are never modified.
    """
    mounts_rows = await _safe_all(
        session,
        """
        SELECT em.id AS mount_id, em.fleet_installation_id, em.origin_installation_id,
               em.origin_root_id, em.center_parent_id, em.alias AS mount_alias,
               fi.label AS edge_label, fi.link_status, fi.last_seen_at,
               cp.id AS center_parent_exists,
               cp.site_id AS center_parent_site_id,
               cp.path_code AS center_parent_path_code,
               cp.name AS center_parent_name
        FROM edge_mounts em
        JOIN fleet_installations fi
          ON fi.id = em.fleet_installation_id AND fi.tenant_id = em.tenant_id
          AND fi.origin_installation_id=em.origin_installation_id
        LEFT JOIN resources cp
          ON cp.id = em.center_parent_id AND cp.tenant_id = em.tenant_id
         AND cp.archived_at IS NULL AND cp.status <> 'ARCHIVED'
        WHERE em.tenant_id = :tid
          AND em.status = 'ACTIVE'
          AND fi.enrollment_state <> 'REVOKED'
        ORDER BY LOWER(fi.label) ASC, em.id ASC
        """,
        {"tid": tenant_id},
    )
    if not mounts_rows:
        return []

    resource_rows = await _safe_all(
        session,
        """
        SELECT rr.center_id, rr.origin_id, rr.mapped_parent_id, rr.mapped_type_id,
               rr.type_key, rr.code, rr.name, rr.description, rr.status, rr.revision,
               rr.origin_installation_id,
               fi.id AS fleet_installation_id, fi.label AS edge_label, fi.link_status, fi.last_seen_at
        FROM replica_resources rr
        JOIN fleet_installations fi
          ON fi.tenant_id = rr.tenant_id AND fi.origin_installation_id = rr.origin_installation_id
        JOIN replica_identity_map im ON im.tenant_id=rr.tenant_id AND im.center_id=rr.center_id
          AND im.origin_installation_id=rr.origin_installation_id AND im.origin_id=rr.origin_id
          AND im.origin_tenant_id=fi.origin_tenant_id AND im.kind='resource'
        WHERE rr.tenant_id = :tid
          AND rr.accessible = TRUE
          AND rr.status = 'ACTIVE'
          AND fi.enrollment_state <> 'REVOKED'
        ORDER BY LOWER(rr.code) ASC, rr.center_id ASC
        """,
        {"tid": tenant_id},
    )
    if not resource_rows:
        return []

    type_rows = await _safe_all(
        session,
        """
        SELECT center_id, origin_id, origin_installation_id, key, name, category
        FROM replica_types
        WHERE tenant_id = :tid
        """,
        {"tid": tenant_id},
    )
    type_by_center: dict[str, dict[str, Any]] = {}
    type_by_origin_key: dict[tuple[str, str], dict[str, Any]] = {}
    for rt in type_rows:
        type_by_center[str(rt.get("center_id") or "").lower()] = rt
        type_by_origin_key[(str(rt.get("origin_installation_id") or "").lower(), str(rt.get("key") or "").lower())] = rt

    rows_by_origin: dict[str, list[dict[str, Any]]] = {}
    for row in resource_rows:
        rows_by_origin.setdefault(str(row["origin_installation_id"]).lower(), []).append(row)

    now = utcnow()
    out: list[dict[str, Any]] = []
    for mount in mounts_rows:
        origin_rows = rows_by_origin.get(str(mount["origin_installation_id"]).lower()) or []
        rows, _roots = _project_origin_mount_rows(mount, origin_rows, type_by_center, type_by_origin_key, now=now)
        out.extend(rows)
    out.sort(key=lambda item: (str(item.get("code") or ""), str(item.get("id") or "")))
    return out


async def get_mounted_factory_tree(session: AsyncSession, *, tenant_id: UUID) -> dict[str, Any]:
    """Return active Edge mounts + read-only mounted resources for Factory Structure & Graph."""
    all_mounts = await list_mounts(session, tenant_id=tenant_id)
    mounts = [
        m for m in all_mounts
        if m["status"] == "ACTIVE"
        and str(m.get("enrollment_state") or "").upper() != "REVOKED"
        and str(m.get("link_status") or "").upper() != "REVOKED"
    ]
    rows = await load_mounted_resource_rows(session, tenant_id)
    resources = [
        {
            "id": r["id"],
            "origin_id": r["origin_id"],
            "origin_installation_id": r["origin_installation_id"],
            "fleet_installation_id": r["fleet_installation_id"],
            "edge_label": r["edge_label"],
            "link_status": r["link_status"],
            "parent_id": r["parent_id"],
            "type_key": r["type_key"],
            "code": r["code"],
            "name": r["name"],
            "description": r["description"],
            "status": r["status"],
            "read_only": True,
            "mirrored": True,
            "owner_kind": r["owner_kind"],
            "origin_kind": r["origin_kind"],
            "mount_id": r["mount_id"],
            "mount_alias": r["mount_alias"],
            "is_mount_root": r["is_mount_root"],
            "site_id": r["site_id"],
            "path_code": r["path_code"],
            "readonly_reason": r["readonly_reason"],
        }
        for r in rows
    ]
    return {"mounts": mounts, "resources": resources}


async def get_edge_mirror_tabs(session: AsyncSession, *, tenant_id: UUID, fleet_id: UUID) -> dict[str, Any]:
    fleet = await fetch_one(
        session,
        "SELECT origin_installation_id, label, link_status, last_seen_at, enrollment_state FROM fleet_installations WHERE id = :fid AND tenant_id = :tid",
        {"fid": fleet_id, "tid": tenant_id},
    )
    if fleet is None:
        raise AppError(404, "NOT_FOUND", "Edge installation not found.")
    oiid = as_uuid(fleet["origin_installation_id"])
    if str(fleet.get("enrollment_state") or "").upper() == "REVOKED" or _effective_link(fleet) == "REVOKED":
        # Revoked scope must not leak last-known replica data through the Edge detail tabs.
        return {
            "origin_installation_id": str(oiid),
            "label": str(fleet["label"]),
            "link_status": "REVOKED",
            "catalog_revision": 0,
            "last_catalog_sync_at": None,
            "resources": [],
            "connections": [],
            "signals": [],
            "models": [],
            "dashboards": [],
            "storage": [],
        }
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
        "link_status": _effective_link(fleet),
        "catalog_revision": int((cat_state or {}).get("applied_revision") or 0),
        "last_catalog_sync_at": (cat_state or {}).get("last_applied_at"),
        "resources": [{**r, "center_id": str(r["center_id"]), "origin_id": str(r["origin_id"]), "mapped_parent_id": str(r["mapped_parent_id"]) if r.get("mapped_parent_id") else None} for r in resources],
        "connections": [{**c, "center_id": str(c["center_id"]), "origin_id": str(c["origin_id"])} for c in connections],
        "signals": [{**s, "center_id": str(s["center_id"]), "origin_id": str(s["origin_id"]), "mapped_resource_id": str(s["mapped_resource_id"])} for s in signals],
        "models": [{**m, "center_id": str(m["center_id"]), "origin_id": str(m["origin_id"]), "mapped_resource_id": str(m["mapped_resource_id"]) if m.get("mapped_resource_id") else None} for m in models],
        "dashboards": [{**d, "center_id": str(d["center_id"]), "origin_id": str(d["origin_id"])} for d in dashboards],
        "storage": [{**st, "center_id": str(st["center_id"]), "origin_id": str(st["origin_id"])} for st in storage],
    }
