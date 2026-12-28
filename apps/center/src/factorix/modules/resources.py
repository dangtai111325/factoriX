"""Factory resources, relations and contextual graph."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.domain.catalog import HIERARCHY_PRESETS, RELATION_TYPES, STRUCTURAL_CONTAINS_PAIRS
from factorix.domain.resources import (
    ATTRIBUTE_TYPES,
    REFERENCE_RELATION,
    ResourceInvariantError,
    assert_no_cycle,
    extract_local_attributes,
    infer_attribute_type,
    is_sensitive_attribute_key,
    join_path_code,
    normalize_attribute_options,
    normalize_attribute_record,
    normalize_attribute_type,
    normalize_attribute_unit,
    resolve_effective_attributes,
    rewrite_descendant_path,
    validate_attribute_key,
    validate_attribute_value,
    validate_code,
)
from factorix.modules.common import as_uuid, audit, execute, execute_rowcount, fetch_all, fetch_one, jsonb, parse_uuid, utcnow
from factorix.modules import usage
from factorix.platform.errors import AppError

MAX_PAGE = 200

FORBIDDEN_NAME = re.compile(r"[/#+$\x00-\x1f]")


class TypedAttributeIn(BaseModel):
    key: str
    type: str = "text"
    value: Any = None
    inherit: bool = True
    unit: str | None = None
    options: list[str] | None = None
    reset_to_inherited: bool = False


class ResourceIn(BaseModel):
    type_key: str
    code: str
    name: str = Field(min_length=1, max_length=200)
    display_name: str | None = Field(default=None, max_length=200)
    site_id: str | None = None
    create_site_timezone: str | None = None
    parent_id: str | None = None
    relation_code: str = "CONTAINS"
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    properties: dict[str, Any] = Field(default_factory=dict)
    attributes: list[TypedAttributeIn] | None = None
    valid_from: datetime | None = None


class ResourcePatch(BaseModel):
    version: int
    name: str | None = None
    description: str | None = None
    code: str | None = None
    properties: dict[str, Any] | None = None
    attributes: list[TypedAttributeIn] | None = None
    tags: list[str] | None = None


class ReferenceIn(BaseModel):
    target_id: str
    valid_from: datetime | None = None


class ResetAttributeIn(BaseModel):
    version: int
    key: str


class InsertResourceIn(BaseModel):
    preview: bool = False
    version: int
    anchor_version: int | None = None
    type_key: str
    code: str
    name: str = Field(min_length=1, max_length=200)
    display_name: str | None = Field(default=None, max_length=200)
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    properties: dict[str, Any] = Field(default_factory=dict)
    attributes: list[TypedAttributeIn] | None = None
    child_ids: list[str] | None = None
    child_versions: dict[str, int] | None = None
    child_type_key: str | None = None
    at: datetime | None = None


class PromoteIn(BaseModel):
    version: int
    preview: bool = False
    at: datetime | None = None


class CloneResourceIn(BaseModel):
    version: int
    parent_id: str | None = None
    name: str | None = Field(default=None, max_length=200)
    code: str | None = None
    include_descendants: bool = False


# Fields of a resource edit recorded in the change history: audit key -> resources column.
AUDITED_FIELDS = (("name", "name"), ("code", "code"), ("description", "description"), ("properties", "properties_json"), ("tags", "tags_json"))


def resource_changes(current: dict[str, Any], updated: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Before/after of every audited field that changed (R2-HS-05). ``updated`` uses audit keys.

    Only changed fields appear, each in both payloads, so the history can say exactly what changed.
    """
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    for key, column in AUDITED_FIELDS:
        if key not in updated:
            continue
        old = current.get(column)
        new = updated[key]
        if json.dumps(old, sort_keys=True, default=str) != json.dumps(new, sort_keys=True, default=str):
            before[key] = old
            after[key] = new
    return before, after


class MoveIn(BaseModel):
    version: int
    parent_id: str
    at: datetime | None = None


class TypeIn(BaseModel):
    key: str
    name: str
    category: str = "CUSTOM"
    properties_schema: dict[str, Any] = Field(default_factory=dict)
    parent_type_keys: list[str] = Field(default_factory=list)
    child_type_keys: list[str] = Field(default_factory=list)


class SiteIn(BaseModel):
    code: str
    name: str
    timezone: str = "UTC"


class RelationIn(BaseModel):
    from_id: str
    to_id: str
    relation_code: str
    valid_from: datetime | None = None
    valid_to: datetime | None = None


class HierarchyIn(BaseModel):
    name: str
    relation_filter: str = "CONTAINS"
    level_rules: list[dict[str, Any]] = Field(default_factory=list)
    root_selector: dict[str, Any] = Field(default_factory=dict)


class ImportIn(BaseModel):
    site_id: str | None = None
    dry_run: bool = True
    rows: list[dict[str, str]]


class TopicImportIn(BaseModel):
    topics: list[str]
    prefix_levels: int = 1
    level_types: list[str] = Field(default_factory=lambda: ["enterprise", "site", "area", "zone", "line", "machine"])
    skip_suffix_levels: int = 1
    dry_run: bool = True
    site_id: str | None = None


def _aware(value: datetime | None) -> datetime:
    if value is None:
        return utcnow()
    if value.tzinfo is None:
        raise AppError(422, "TIMEZONE", "Timestamps must include a timezone.")
    return value.astimezone(timezone.utc)


def _as_app_error(exc: ResourceInvariantError, path: str = "attributes") -> AppError:
    return AppError(422, exc.code, str(exc), field_errors=[{"path": path, "code": exc.code}])


def _normalize_typed_attributes(items: Sequence[TypedAttributeIn] | None) -> dict[str, dict[str, Any]] | None:
    if items is None:
        return None
    result: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(items):
        try:
            key = validate_attribute_key(item.key)
            if key in result:
                raise AppError(422, "DUPLICATE_ATTRIBUTE", f'The attribute "{key}" is listed twice.', field_errors=[{"path": f"attributes.{index}.key", "code": "DUPLICATE_ATTRIBUTE"}])
            result[key] = normalize_attribute_record(
                key,
                item.type,
                value=item.value,
                inherit=item.inherit,
                unit=item.unit,
                options=item.options,
                reset_to_inherited=item.reset_to_inherited,
            )
        except ResourceInvariantError as exc:
            raise _as_app_error(exc, f"attributes.{index}") from exc
    return result


def _normalize_properties_for_write(
    properties: Mapping[str, Any] | None,
    attributes: Sequence[TypedAttributeIn] | None,
) -> dict[str, Any]:
    props = dict(properties or {})
    if attributes is None:
        return props
    typed = _normalize_typed_attributes(attributes) or {}
    managed = set(typed)
    for key in list(props):
        name = str(key)
        if name == "_attributes" or name in managed:
            props.pop(key, None)
    if typed:
        props["_attributes"] = typed
    else:
        props.pop("_attributes", None)
    return props


def _typed_attributes_payload(resource: Mapping[str, Any]) -> list[dict[str, Any]]:
    local = extract_local_attributes(resource)
    out: list[dict[str, Any]] = []
    for key in sorted(local):
        entry = local[key]
        row: dict[str, Any] = {
            "key": key,
            "type": entry.get("type") or "text",
            "inherit": bool(entry.get("inherit", False)),
            "defined_locally": True,
            "has_local_value": bool(entry.get("has_value")),
            "legacy": bool(entry.get("legacy")),
        }
        if entry.get("has_value"):
            row["value"] = entry.get("value")
        if entry.get("unit") is not None:
            row["unit"] = entry.get("unit")
        if entry.get("options") is not None:
            row["options"] = entry.get("options")
        out.append(row)
    return out


async def _ancestor_chain(session: AsyncSession, tenant_id: UUID, resource: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Primary-parent chain nearest-first: [resource, parent, grandparent, ...]."""
    chain: list[dict[str, Any]] = [dict(resource)]
    seen: set[str] = {str(resource.get("id"))}
    parent_raw = resource.get("parent_id")
    while parent_raw and len(chain) < 64:
        try:
            parent_id = as_uuid(parent_raw)
        except AppError:
            break
        if str(parent_id) in seen:
            break
        seen.add(str(parent_id))
        row = await fetch_one(
            session,
            """
            SELECT id, name, code, path_code, parent_id, status, archived_at, properties_json
            FROM resources
            WHERE id = :id AND tenant_id = :tenant_id
            """,
            {"id": parent_id, "tenant_id": tenant_id},
        )
        if row is None:
            break
        chain.append(row)
        parent_raw = row.get("parent_id")
    return chain


async def _assert_not_mirrored(session: AsyncSession, tenant_id: UUID, resource_id: UUID) -> None:
    from factorix.application.replication import assert_not_mirrored_id

    await assert_not_mirrored_id(session, tenant_id, resource_id)


async def _notify_tree_changed(session: AsyncSession, tenant_id: UUID) -> None:
    from factorix.modules import collect

    await collect._notify_config_changed(session, tenant_id)


def _catalog_payload(resource: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "name": resource.get("name"),
        "code": resource.get("code"),
        "origin_parent_id": resource.get("parent_id"),
        "status": resource.get("status") or "ACTIVE",
        "type_key": resource.get("type_key"),
        "description": resource.get("description") or "",
    }


async def _relation_type_row(
    session: AsyncSession,
    tenant_id: UUID,
    relation_code: str,
    *,
    ensure_reference: bool = False,
) -> dict[str, Any] | None:
    row = await fetch_one(
        session,
        "SELECT id, acyclic FROM relation_types WHERE tenant_id = :tenant_id AND code = :code",
        {"tenant_id": tenant_id, "code": relation_code},
    )
    if row is None and ensure_reference and relation_code == REFERENCE_RELATION:
        # Existing tenants predate REFERENCES in the seeded catalog; add the row on demand in
        # the active transaction (no schema migration).
        catalog_entry = next((entry for entry in RELATION_TYPES if entry[0] == REFERENCE_RELATION), (REFERENCE_RELATION, "Referenced by", True, False))
        rel_id = uuid4()
        await execute(
            session,
            """
            INSERT INTO relation_types (
                id, tenant_id, code, inverse_label, from_categories, to_categories, acyclic, temporal
            ) VALUES (
                :id, :tenant_id, :code, :inverse, '[]'::jsonb, '[]'::jsonb, TRUE, FALSE
            )
            ON CONFLICT (tenant_id, code) DO NOTHING
            """,
            {"id": rel_id, "tenant_id": tenant_id, "code": relation_code, "inverse": str(catalog_entry[1])},
        )
        row = await fetch_one(
            session,
            "SELECT id, acyclic FROM relation_types WHERE tenant_id = :tenant_id AND code = :code",
            {"tenant_id": tenant_id, "code": relation_code},
        )
    return row


async def _close_incoming_contains(
    session: AsyncSession,
    tenant_id: UUID,
    child_id: UUID,
    relation_type_id: UUID,
    moment: datetime,
) -> None:
    await execute(
        session,
        """
        UPDATE resource_relations
        SET valid_to = :moment, revision = revision + 1
        WHERE tenant_id = :tenant_id AND to_id = :child AND relation_type_id = :relation_type_id AND valid_to IS NULL
        """,
        {"moment": moment, "tenant_id": tenant_id, "child": child_id, "relation_type_id": relation_type_id},
    )


async def _rewrite_subtree_paths(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    old_path_code: str,
    new_path_code: str,
    site_id: UUID | None,
    now: datetime,
    bump_version: bool = False,
) -> int:
    """Rewrite `path_code` (and site) for descendants under old_path_code using an exact prefix."""
    sql = (
        "UPDATE resources "
        "SET path_code = CAST(:new_prefix AS text) || SUBSTRING(path_code FROM CAST(:pos AS integer))"
        + (", version = version + 1" if bump_version else "")
        + ", updated_at = :now "
        + (", site_id = :site_id " if site_id is not None else "")
        + "WHERE tenant_id = :tenant_id AND left(path_code, CAST(:prefix_len AS integer)) = CAST(:old_prefix AS text)"
    )
    params: dict[str, Any] = {
        "new_prefix": new_path_code,
        "pos": len(old_path_code) + 1,
        "tenant_id": tenant_id,
        "prefix_len": len(old_path_code) + 1,
        "old_prefix": f"{old_path_code}/",
        "now": now,
    }
    if site_id is not None:
        params["site_id"] = site_id
    return await execute_rowcount(session, sql, params)


async def _assert_no_cross_site_bindings(
    session: AsyncSession,
    tenant_id: UUID,
    resource_id: UUID,
    old_path_code: str,
) -> None:
    active_bindings = await fetch_all(
        session,
        """
        SELECT sb.id, sd.id AS signal_id, sd.key, c.id AS connection_id, c.name AS connection_name
        FROM signal_bindings sb
        JOIN signal_definitions sd ON sd.id = sb.signal_id
        JOIN resources r ON r.id = sd.resource_id
        JOIN source_fields sf ON sf.id = sb.source_field_id
        JOIN acquisition_jobs aj ON aj.id = sf.acquisition_job_id
        JOIN connections c ON c.id = aj.connection_id
        WHERE r.tenant_id = :tenant_id
          AND (r.id = :resource_id OR left(r.path_code, CAST(:prefix_len AS integer)) = CAST(:old_prefix AS text))
          AND sb.enabled = TRUE AND sb.valid_to IS NULL
        """,
        {"tenant_id": tenant_id, "resource_id": resource_id, "prefix_len": len(old_path_code) + 1, "old_prefix": f"{old_path_code}/"},
    )
    if active_bindings:
        raise AppError(
            409,
            "CROSS_SITE_BINDINGS",
            f"Cannot move resource across sites because {len(active_bindings)} active signal binding(s) exist. Disconnect or remap signals first.",
        )


def _normalize_mounted_row(row: Mapping[str, Any]) -> dict[str, Any]:
    type_key = str(row.get("type_key") or "machine").strip().lower()
    return {
        "id": str(row.get("id") or row.get("center_id") or ""),
        "name": str(row.get("name") or ""),
        "code": str(row.get("code") or ""),
        "type_key": type_key,
        "type_category": str(row.get("type_category") or ""),
        "parent_id": str(row["parent_id"]) if row.get("parent_id") else None,
        "site_id": str(row["site_id"]) if row.get("site_id") else None,
        "status": str(row.get("status") or "ACTIVE"),
        "version": int(row.get("version") or row.get("revision") or 1),
        "archived_at": row.get("archived_at"),
        "description": str(row.get("description") or ""),
        "properties_json": dict(row.get("properties_json") or {}),
        "tags_json": list(row.get("tags_json") or []),
        "path_code": str(row.get("path_code") or ""),
        "read_only": True,
        "mirrored": True,
        "owner_kind": str(row.get("owner_kind") or "EDGE_MIRROR"),
        "origin_id": str(row["origin_id"]) if row.get("origin_id") else None,
        "origin_installation_id": str(row["origin_installation_id"]) if row.get("origin_installation_id") else None,
        "fleet_installation_id": str(row["fleet_installation_id"]) if row.get("fleet_installation_id") else None,
        "edge_label": str(row.get("edge_label") or ""),
        "link_status": str(row.get("link_status") or ""),
        "mount_id": str(row["mount_id"]) if row.get("mount_id") else None,
        "mount_alias": row.get("mount_alias"),
        "is_mount_root": bool(row.get("is_mount_root")),
        "readonly_reason": str(row.get("readonly_reason") or "MIRROR_READ_ONLY"),
    }


async def _load_mounted_rows_safe(session: AsyncSession, tenant_id: UUID) -> list[dict[str, Any]]:
    """Read active mounted Edge mirror rows through the replication mount helper when available."""
    try:
        from factorix.application.replication.mounts import load_mounted_resource_rows
    except (ImportError, AttributeError):
        return []
    raw_rows = await load_mounted_resource_rows(session, tenant_id)
    return [_normalize_mounted_row(row) for row in (raw_rows or []) if row.get("id") or row.get("center_id")]


async def _fill_mounted_paths(
    session: AsyncSession,
    tenant_id: UUID,
    local_rows: list[dict[str, Any]],
    mounted_rows: list[dict[str, Any]],
) -> None:
    if not mounted_rows:
        return
    mounted_by_id = {str(row["id"]): row for row in mounted_rows}
    local_by_id = {str(row["id"]): row for row in local_rows if row.get("id")}
    needed: list[UUID] = []
    for row in mounted_rows:
        parent_id = row.get("parent_id")
        if parent_id and str(parent_id) not in mounted_by_id and str(parent_id) not in local_by_id:
            try:
                needed.append(as_uuid(parent_id))
            except AppError:
                pass
    if needed:
        parents = await fetch_all(
            session,
            "SELECT id, code, path_code FROM resources WHERE tenant_id = :tenant_id AND id = ANY(:ids)",
            {"tenant_id": tenant_id, "ids": needed},
        )
        for parent in parents:
            local_by_id[str(parent["id"])] = parent
    memo: dict[str, str] = {}
    visiting: set[str] = set()

    def resolve(resource_id: str) -> str:
        if resource_id in memo:
            return memo[resource_id]
        row = mounted_by_id.get(resource_id)
        if row is None:
            local = local_by_id.get(resource_id)
            if local:
                return str(local.get("path_code") or local.get("code") or "")
            return ""
        if row.get("path_code"):
            memo[resource_id] = str(row["path_code"])
            return memo[resource_id]
        if resource_id in visiting:
            return str(row.get("code") or "")
        visiting.add(resource_id)
        parent_id = row.get("parent_id")
        parent_path = resolve(str(parent_id)) if parent_id else ""
        path = join_path_code(parent_path, str(row.get("code") or ""))
        visiting.discard(resource_id)
        row["path_code"] = path
        memo[resource_id] = path
        return path

    for row in mounted_rows:
        resolve(str(row["id"]))


def _resource_cursor(cursor: str | None) -> tuple[str, str] | None:
    if not cursor:
        return None
    code, sep, ident = cursor.partition(":")
    if not sep:
        return code, "~"
    try:
        if not code:
            raise ValueError("missing code")
        return code, str(UUID(ident))
    except ValueError as exc:
        raise AppError(422, "INVALID_CURSOR", "Invalid resource cursor.") from exc


def _resource_order(row: dict[str, Any]) -> tuple[str, str]:
    return str(row.get("code") or ""), str(row.get("id") or "")


def _filter_mounted_rows(
    rows: list[dict[str, Any]],
    *,
    parent_id: str | None,
    type_key: str | None,
    query: str | None,
    include_archived: bool,
    cursor: tuple[str, str] | None,
    view: str | None,
) -> list[dict[str, Any]]:
    parent_wanted = str(parse_uuid(parent_id)) if parent_id else None
    type_wanted = type_key.strip().lower() if type_key else None
    needle = query.strip().lower() if query else None
    out: list[dict[str, Any]] = []
    for row in rows:
        if not include_archived and (row.get("archived_at") is not None or str(row.get("status")) == "ARCHIVED"):
            continue
        if type_wanted and str(row.get("type_key") or "").lower() != type_wanted:
            continue
        if needle and needle not in str(row.get("name") or "").lower() and needle not in str(row.get("code") or "").lower():
            continue
        if parent_wanted:
            if str(row.get("parent_id") or "").lower() != parent_wanted.lower():
                continue
        elif view != "all" and not query and not type_key and row.get("parent_id"):
            continue
        if cursor and _resource_order(row) <= cursor:
            continue
        out.append(row)
    out.sort(key=_resource_order)
    return out


def _merge_resource_rows(local_rows: list[dict[str, Any]], mounted_rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in local_rows:
        key = str(row.get("id") or "")
        if key and key in seen:
            continue
        seen.add(key)
        merged.append(row)
    for row in mounted_rows:
        key = str(row.get("id") or "")
        if key and key in seen:
            continue
        seen.add(key)
        merged.append(row)
    merged.sort(key=_resource_order)
    return merged[: limit + 1]


async def create_site(
    session: AsyncSession,
    tenant_id: UUID,
    actor: UUID,
    body: SiteIn,
    correlation_id: str,
    *,
    first_only: bool = False,
) -> dict[str, Any]:
    code = validate_code(body.code)
    if not body.timezone or len(body.timezone) > 64:
        raise AppError(422, "TIMEZONE", "Invalid timezone.")
    try:
        ZoneInfo(body.timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise AppError(422, "TIMEZONE", "Choose a valid IANA timezone.") from exc
    # Site creation shares a tenant-scoped transaction lock. Runtime roles have
    # read-only access to tenants, so a row lock would require excess privileges.
    await fetch_one(
        session,
        "SELECT id, pg_advisory_xact_lock(hashtextextended('factorix:site-create:' || CAST(id AS text), 0)) "
        "FROM tenants WHERE id = :tenant_id",
        {"tenant_id": tenant_id},
    )
    if first_only and await fetch_one(session, "SELECT id FROM sites WHERE tenant_id = :tenant_id LIMIT 1", {"tenant_id": tenant_id}):
        raise AppError(409, "SITE_EXISTS", "An operational site already exists. Reload and choose it.")
    row_id = uuid4()
    now = utcnow()
    # Check first: only a real duplicate is a 409; any other database error stays a server error.
    existing = await fetch_one(
        session,
        "SELECT id FROM sites WHERE tenant_id = :tenant_id AND code = :code",
        {"tenant_id": tenant_id, "code": code},
    )
    if existing is not None:
        raise AppError(409, "DUPLICATE", "A site with this code already exists.", field_errors=[{"path": "code", "code": "DUPLICATE"}])
    await execute(
        session,
        """
        INSERT INTO sites (id, tenant_id, code, name, timezone, created_at)
        VALUES (:id, :tenant_id, :code, :name, :timezone, :now)
        """,
        {"id": row_id, "tenant_id": tenant_id, "code": code, "name": body.name.strip(), "timezone": body.timezone, "now": now},
    )
    created = await fetch_one(session, "SELECT * FROM sites WHERE id = :id", {"id": row_id})
    await audit(session, tenant_id=tenant_id, event_type="SITE_CREATE", actor_id=actor, entity_type="site", entity_id=row_id, before=None, after=created, correlation_id=correlation_id)
    assert created is not None
    return created


async def list_sites(session: AsyncSession, tenant_id: UUID) -> list[dict[str, Any]]:
    return await fetch_all(session, "SELECT * FROM sites WHERE tenant_id = :tenant_id ORDER BY code", {"tenant_id": tenant_id})


async def get_site(session: AsyncSession, tenant_id: UUID, site_id: UUID) -> dict[str, Any]:
    row = await fetch_one(session, "SELECT * FROM sites WHERE id = :id AND tenant_id = :tenant_id", {"id": site_id, "tenant_id": tenant_id})
    if row is None:
        raise AppError(404, "NOT_FOUND", "Site not found.")
    return row


async def _type_by_key(session: AsyncSession, tenant_id: UUID, key: str) -> dict[str, Any]:
    row = await fetch_one(
        session,
        "SELECT * FROM resource_types WHERE tenant_id = :tenant_id AND key = :key",
        {"tenant_id": tenant_id, "key": key},
    )
    if row is None:
        raise AppError(422, "UNKNOWN_TYPE", "Resource type does not exist.")
    return row


def sibling_name_key(name: str) -> str:
    """Comparison key of a resource name among its siblings: trimmed, case-insensitive (R3-HS-02)."""
    return str(name or "").strip().lower()


async def assert_unique_sibling_name(
    session: AsyncSession, tenant_id: UUID, parent_id: Any, name: str, *, exclude_id: Any = None, parent_name: str | None = None
) -> None:
    """409 DUPLICATE_NAME when an active sibling (same parent, or both roots) has the same name.
    Two lines named alike under one zone cannot be told apart in the tree, graph or models."""
    duplicate = await fetch_one(
        session,
        """
        SELECT id, code FROM resources
        WHERE tenant_id = :tenant_id AND archived_at IS NULL
          AND parent_id IS NOT DISTINCT FROM CAST(:parent_id AS uuid)
          AND lower(btrim(name)) = :name_key
          AND (CAST(:exclude_id AS uuid) IS NULL OR id <> CAST(:exclude_id AS uuid))
        LIMIT 1
        """,
        {
            "tenant_id": tenant_id,
            "parent_id": as_uuid(parent_id) if parent_id else None,
            "name_key": sibling_name_key(name),
            "exclude_id": as_uuid(exclude_id) if exclude_id else None,
        },
    )
    if duplicate:
        where = f"under {parent_name}" if parent_name else "at the top level"
        raise AppError(
            409,
            "DUPLICATE_NAME",
            f'Another resource {where} is already named "{name.strip()}" (code {duplicate["code"]}). Use a different name.',
            field_errors=[{"path": "name", "code": "DUPLICATE_NAME"}],
        )


async def lock_hierarchy_write(session: AsyncSession, tenant_id: UUID) -> None:
    """Serialize structural edits until commit, including their catalog records.

    A move and a parent archive can otherwise both validate against the old
    tree. Read-only browsing and writes in other tenants remain independent.
    """
    await execute(
        session,
        "SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))",
        {"scope": f"factorix:hierarchy:{tenant_id}"},
    )


async def create_resource(
    session: AsyncSession,
    tenant_id: UUID,
    actor: UUID,
    body: ResourceIn,
    correlation_id: str,
) -> dict[str, Any]:
    if len(body.name) > 200:
        raise AppError(422, "NAME_LENGTH", "Name must be at most 200 characters.", field_errors=[{"path": "name", "code": "NAME_LENGTH"}])
    if FORBIDDEN_NAME.search(body.name):
        raise AppError(422, "NAME_CHARS", "Names cannot contain / # + $ or control characters.", field_errors=[{"path": "name", "code": "NAME_CHARS"}])
    try:
        code = validate_code(body.code)
    except ResourceInvariantError as exc:
        raise AppError(422, exc.code, str(exc), field_errors=[{"path": "code", "code": exc.code}]) from exc
    try:
        properties_payload = _normalize_properties_for_write(body.properties, body.attributes)
    except ResourceInvariantError as exc:
        raise _as_app_error(exc) from exc
    type_row = await _type_by_key(session, tenant_id, body.type_key)
    if type_row["key"] == "enterprise" and body.parent_id:
        raise AppError(422, "ROOT_ONLY", "Enterprise cannot have a parent.", field_errors=[{"path": "parent_id", "code": "ROOT_ONLY"}])

    parent = None
    placement = "recommended"
    if body.parent_id:
        parent = await _resource(session, tenant_id, parse_uuid(body.parent_id))
        if parent.get("status") == "ARCHIVED" or parent.get("archived_at"):
            raise AppError(409, "ARCHIVED_PARENT", "Cannot add children under an archived resource.")
        
        tenant_row = await fetch_one(session, "SELECT hierarchy_mode FROM tenants WHERE id = :id", {"id": tenant_id})
        hierarchy_mode = (tenant_row.get("hierarchy_mode") if tenant_row else "guided") or "guided"
        parent_type_key = parent["type_key"] if "type_key" in parent else await _type_key(session, parent)
        is_std = await _is_standard_containment(session, tenant_id, parent_type_key, type_row["key"], body.relation_code)
        if is_std:
            placement = "recommended"
        else:
            if str(hierarchy_mode).lower() == "strict":
                raise AppError(422, "ADJACENCY", "This resource type cannot be placed under the selected parent in strict mode.")
            placement = "non_standard"

    creating_site = body.create_site_timezone is not None
    if creating_site:
        first_area = type_row["key"] == "area" and parent is not None and parent.get("type_key") == "enterprise"
        if body.site_id or body.relation_code != "CONTAINS" or not (type_row["key"] == "site" or first_area):
            raise AppError(422, "INVALID_SITE_CREATION", "A new operational site may accompany a Site or the first Area under an Enterprise.")
        if parent is not None:
            await _assert_not_mirrored(session, tenant_id, as_uuid(parent["id"]))

    site_id = parse_uuid(body.site_id) if body.site_id else None
    if site_id is not None:
        await get_site(session, tenant_id, site_id)
    elif parent is not None and not creating_site:
        if parent.get("site_id"):
            site_id = as_uuid(parent["site_id"])
        elif parent.get("type_key") == "site":
            site_row = await fetch_one(session, "SELECT id FROM sites WHERE tenant_id = :tenant_id AND (code = :code OR id = :id)", {"tenant_id": tenant_id, "code": parent["code"], "id": as_uuid(parent["id"])})
            if site_row:
                site_id = as_uuid(site_row["id"])

    if type_row["key"] != "enterprise" and site_id is None and not creating_site:
        # Domain-neutral: a workspace can model assets before it has created any site. Prefer the
        # tenant's first site so the resource still belongs to a physical location; when the tenant
        # has no site at all, only a custom resource type may exist on its own (the same allowance
        # ``enterprise`` already has).
        first_site = await fetch_one(
            session,
            "SELECT id FROM sites WHERE tenant_id = :tenant_id ORDER BY created_at ASC LIMIT 1",
            {"tenant_id": tenant_id},
        )
        if first_site:
            site_id = as_uuid(first_site["id"])
        elif str(type_row.get("category") or "").upper() != "CUSTOM":
            raise AppError(422, "SITE_REQUIRED", "This resource requires a site.")

    parent_id_val = as_uuid(parent["id"]) if parent else None
    if parent_id_val is None:
        duplicate = await fetch_one(
            session,
            "SELECT id FROM resources WHERE tenant_id = :tenant_id AND parent_id IS NULL AND lower(code) = lower(:code) AND archived_at IS NULL",
            {"tenant_id": tenant_id, "code": code},
        )
    else:
        duplicate = await fetch_one(
            session,
            "SELECT id FROM resources WHERE tenant_id = :tenant_id AND parent_id = :parent_id AND lower(code) = lower(:code) AND archived_at IS NULL",
            {"tenant_id": tenant_id, "parent_id": parent_id_val, "code": code},
        )
    if duplicate:
        parent_name = parent["name"] if parent else "root"
        raise AppError(409, "DUPLICATE", f'Another resource under {parent_name} already uses the code "{code}".', field_errors=[{"path": "code", "code": "DUPLICATE"}])
    await assert_unique_sibling_name(session, tenant_id, parent_id_val, body.name, parent_name=parent["name"] if parent else None)

    if creating_site:
        site = await create_site(
            session, tenant_id, actor, SiteIn(code=code, name=body.name.strip(), timezone=body.create_site_timezone),
            correlation_id, first_only=type_row["key"] == "area",
        )
        site_id = as_uuid(site["id"])

    if parent is not None:
        parent_path = parent.get("path_code") or parent["code"]
        path_code = f"{parent_path}/{code}"
    else:
        path_code = code

    now = utcnow()
    resource_id = uuid4()
    await execute(
        session,
        """
        INSERT INTO resources (
            id, tenant_id, site_id, parent_id, path_code, type_id, code, name, description, properties_json, tags_json,
            status, version, created_at, updated_at
        ) VALUES (
            :id, :tenant_id, :site_id, :parent_id, :path_code, :type_id, :code, :name, :description,
            CAST(:properties AS jsonb), CAST(:tags AS jsonb), 'ACTIVE', 1, :now, :now
        )
        """,
        {
            "id": resource_id,
            "tenant_id": tenant_id,
            "site_id": site_id,
            "parent_id": parent_id_val,
            "path_code": path_code,
            "type_id": as_uuid(type_row["id"]),
            "code": code,
            "name": body.name.strip(),
            "description": body.description,
            "properties": jsonb(properties_payload),
            "tags": jsonb(body.tags[:32]),
            "now": now,
        },
    )
    if parent is not None:
        moment = _aware(body.valid_from)
        if body.relation_code == "INSTALLED_AT":
            if type_row["key"] != "physical_asset":
                raise AppError(422, "DOMAIN", "Only physical assets can be installed at a functional position.")
            await _link(session, tenant_id, resource_id, as_uuid(parent["id"]), "INSTALLED_AT", moment)
        else:
            await _link(session, tenant_id, as_uuid(parent["id"]), resource_id, body.relation_code, moment)
    if type_row["key"] == "site" and not creating_site:
        existing_site = await fetch_one(session, "SELECT id FROM sites WHERE id = :id OR (tenant_id = :tenant_id AND lower(code) = lower(:code))", {"id": resource_id, "tenant_id": tenant_id, "code": code})
        target_site_id = resource_id
        if not existing_site:
            await execute(
                session,
                "INSERT INTO sites (id, tenant_id, code, name, timezone, created_at) VALUES (:id, :tenant_id, :code, :name, 'UTC', :now)",
                {"id": resource_id, "tenant_id": tenant_id, "code": code, "name": body.name.strip(), "now": now},
            )

    created = await get_resource(session, tenant_id, resource_id)
    created["placement"] = placement
    await audit(session, tenant_id=tenant_id, event_type="RESOURCE_CREATE", actor_id=actor, entity_type="resource", entity_id=resource_id, before=None, after={"id": str(resource_id), "code": code, "path_code": path_code}, correlation_id=correlation_id)
    return created


async def _type_key(session: AsyncSession, resource: dict[str, Any]) -> str:
    if resource.get("type_key"):
        return str(resource["type_key"])
    row = await fetch_one(session, "SELECT key FROM resource_types WHERE id = :id", {"id": as_uuid(resource["type_id"])})
    assert row is not None
    return str(row["key"])


async def _is_standard_containment(
    session: AsyncSession,
    tenant_id: UUID,
    parent_key: str,
    child_key: str,
    relation_code: str,
) -> bool:
    if relation_code == "INSTALLED_AT":
        return parent_key == "functional_position" and child_key == "physical_asset"
    if relation_code != "CONTAINS":
        return True
    if (parent_key, child_key) in STRUCTURAL_CONTAINS_PAIRS:
        return True
    row = await fetch_one(
        session,
        """
        SELECT 1 AS ok FROM type_adjacency
        WHERE tenant_id = :tenant_id AND relation_code = 'CONTAINS'
          AND parent_type_key = :parent AND child_type_key = :child
        """,
        {"tenant_id": tenant_id, "parent": parent_key, "child": child_key},
    )
    return row is not None


async def _assert_contains(
    session: AsyncSession,
    tenant_id: UUID,
    parent_key: str,
    child_key: str,
    parent: dict[str, Any],
    relation_code: str,
) -> None:
    if parent.get("status") == "ARCHIVED" or parent.get("archived_at"):
        raise AppError(409, "ARCHIVED_PARENT", "Cannot add children under an archived resource.")
    if relation_code == "INSTALLED_AT":
        if parent_key != "functional_position":
            raise AppError(422, "DOMAIN", "INSTALLED_AT links a physical asset to a functional position.")
        return
    if relation_code != "CONTAINS":
        return
    is_std = await _is_standard_containment(session, tenant_id, parent_key, child_key, relation_code)
    if not is_std:
        raise AppError(422, "ADJACENCY", "This resource type cannot be placed under the selected parent in strict mode.")


async def _link(session: AsyncSession, tenant_id: UUID, parent_id: UUID, child_id: UUID, relation_code: str, valid_from: datetime) -> UUID:
    relation = await _relation_type_row(
        session,
        tenant_id,
        relation_code,
        ensure_reference=(relation_code == REFERENCE_RELATION),
    )
    if relation is None:
        raise AppError(422, "RELATION", "Relation type does not exist.")
    if relation["acyclic"]:
        edges = await fetch_all(
            session,
            """
            SELECT to_id AS child_id, from_id AS parent_id
            FROM resource_relations
            WHERE tenant_id = :tenant_id AND relation_type_id = :relation_type_id AND valid_to IS NULL
            """,
            {"tenant_id": tenant_id, "relation_type_id": as_uuid(relation["id"])},
        )
        pairs = [(as_uuid(item["child_id"]), as_uuid(item["parent_id"])) for item in edges]
        try:
            assert_no_cycle(pairs, child_id, parent_id)
        except ResourceInvariantError as exc:
            raise AppError(422, exc.code, str(exc)) from exc
    relation_id = uuid4()
    await execute(
        session,
        """
        INSERT INTO resource_relations (
            id, tenant_id, from_id, to_id, relation_type_id, valid_from, revision, created_at
        ) VALUES (
            :id, :tenant_id, :from_id, :to_id, :relation_type_id, :valid_from, 1, :now
        )
        """,
        {
            "id": relation_id,
            "tenant_id": tenant_id,
            "from_id": parent_id,
            "to_id": child_id,
            "relation_type_id": as_uuid(relation["id"]),
            "valid_from": valid_from,
            "now": utcnow(),
        },
    )
    return relation_id


async def _resource(session: AsyncSession, tenant_id: UUID, resource_id: UUID) -> dict[str, Any]:
    row = await fetch_one(
        session,
        """
        SELECT r.*, t.key AS type_key, t.name AS type_name, t.category AS type_category
        FROM resources r JOIN resource_types t ON t.id = r.type_id
        WHERE r.id = :id AND r.tenant_id = :tenant_id
        """,
        {"id": resource_id, "tenant_id": tenant_id},
    )
    if row is None:
        raise AppError(404, "NOT_FOUND", "Resource not found.")
    return row


async def get_resource(session: AsyncSession, tenant_id: UUID, resource_id: UUID) -> dict[str, Any]:
    row = await _resource(session, tenant_id, resource_id)
    children = await fetch_one(
        session,
        """
        SELECT count(*) AS count FROM resource_relations rr
        JOIN relation_types rt ON rt.id = rr.relation_type_id
        WHERE rr.tenant_id = :tenant_id AND rr.from_id = :id AND rt.code = 'CONTAINS' AND rr.valid_to IS NULL
        """,
        {"tenant_id": tenant_id, "id": resource_id},
    )
    signals = await fetch_one(
        session,
        "SELECT count(*) AS count FROM signal_definitions WHERE resource_id = :id AND status = 'ACTIVE'",
        {"id": resource_id},
    )
    row["child_count"] = int(children["count"]) if children else 0
    row["signal_count"] = int(signals["count"]) if signals else 0
    row["breadcrumb"] = await breadcrumb(session, tenant_id, resource_id)
    chain = await _ancestor_chain(session, tenant_id, row)
    row["typed_attributes"] = _typed_attributes_payload(row)
    row["effective_attributes"] = resolve_effective_attributes(chain)
    references = await _resource_references_summary(session, tenant_id, resource_id)
    row["references"] = references
    row["primary_path"] = row.get("path_code") or row["code"]
    row["reference_paths"] = [item.get("reference_path") for item in references.get("incoming", []) if item.get("reference_path")]
    return row


async def breadcrumb(session: AsyncSession, tenant_id: UUID, resource_id: UUID) -> list[dict[str, str]]:
    chain: list[dict[str, str]] = []
    current: UUID | None = resource_id
    guard = 0
    while current is not None and guard < 32:
        guard += 1
        row = await fetch_one(
            session,
            "SELECT id, code, name FROM resources WHERE id = :id AND tenant_id = :tenant_id",
            {"id": current, "tenant_id": tenant_id},
        )
        if row is None:
            break
        chain.append({"id": row["id"], "code": row["code"], "name": row["name"]})
        parent = await fetch_one(
            session,
            """
            SELECT rr.from_id FROM resource_relations rr
            JOIN relation_types rt ON rt.id = rr.relation_type_id
            WHERE rr.tenant_id = :tenant_id AND rr.to_id = :id AND rt.code = 'CONTAINS' AND rr.valid_to IS NULL
            """,
            {"tenant_id": tenant_id, "id": current},
        )
        current = as_uuid(parent["from_id"]) if parent else None
    chain.reverse()
    return chain


async def list_resources(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    parent_id: str | None,
    type_key: str | None,
    query: str | None,
    include_archived: bool,
    limit: int,
    cursor: str | None,
    view: str | None = None,
) -> dict[str, Any]:
    limit = min(max(limit, 1), MAX_PAGE)
    params: dict[str, Any] = {"tenant_id": tenant_id, "limit": limit + 1}
    where = ["r.tenant_id = :tenant_id"]
    archived_only = view == "archived"
    if archived_only:
        where.append("r.archived_at IS NOT NULL AND r.status = 'ARCHIVED'")
    elif not include_archived:
        where.append("r.archived_at IS NULL")
    if type_key:
        where.append("t.key = :type_key")
        params["type_key"] = type_key
    if query:
        where.append("(r.name ILIKE :q OR r.code ILIKE :q)")
        params["q"] = f"%{query.strip()}%"
    if parent_id:
        where.append(
            """
            EXISTS (
                SELECT 1 FROM resource_relations rr
                JOIN relation_types rt ON rt.id = rr.relation_type_id
                WHERE rr.to_id = r.id AND rr.from_id = :parent_id AND rt.code = 'CONTAINS' AND rr.valid_to IS NULL
            )
            """
        )
        params["parent_id"] = parse_uuid(parent_id)
    elif view not in {"all", "archived"} and parent_id is None and not query and not type_key:
        where.append(
            """
            NOT EXISTS (
                SELECT 1 FROM resource_relations rr
                JOIN relation_types rt ON rt.id = rr.relation_type_id
                WHERE rr.to_id = r.id AND rt.code = 'CONTAINS' AND rr.valid_to IS NULL
            )
            """
        )
    cursor_key = _resource_cursor(cursor)
    if cursor_key:
        params["cursor_code"] = cursor_key[0]
        if cursor_key[1] == "~":
            where.append('r.code COLLATE "C" > :cursor_code')
        else:
            params["cursor_id"] = cursor_key[1]
            where.append('(r.code COLLATE "C", r.id) > (:cursor_code, CAST(:cursor_id AS uuid))')
    sql = f"""
        SELECT r.id, r.code, r.name, r.status, r.version, r.site_id, r.archived_at, t.key AS type_key, t.category AS type_category,
               r.description, r.properties_json, r.tags_json, r.path_code,
               (
                 SELECT rr.from_id FROM resource_relations rr
                 JOIN relation_types rt ON rt.id = rr.relation_type_id
                 WHERE rr.to_id = r.id AND rt.code = 'CONTAINS' AND rr.valid_to IS NULL
                 ORDER BY rr.valid_from DESC
                 LIMIT 1
               ) AS parent_id
        FROM resources r JOIN resource_types t ON t.id = r.type_id
        WHERE {' AND '.join(where)}
        ORDER BY r.code COLLATE "C", r.id
        LIMIT :limit
    """
    local_items = await fetch_all(session, sql, params)
    # Archived mirrors are managed exclusively on the owning Edge.
    mounted_all = [] if archived_only else await _load_mounted_rows_safe(session, tenant_id)
    mounted_filtered = _filter_mounted_rows(
        mounted_all,
        parent_id=parent_id,
        type_key=type_key,
        query=query,
        include_archived=include_archived,
        cursor=cursor_key,
        view=view,
    )
    if mounted_filtered:
        await _fill_mounted_paths(session, tenant_id, local_items, mounted_filtered)
    merged = _merge_resource_rows(local_items, mounted_filtered, limit)
    next_cursor = None
    if len(merged) > limit:
        next_cursor = ":".join(_resource_order(merged[limit - 1]))
        merged = merged[:limit]
    return {"items": merged, "next_cursor": next_cursor}


async def patch_resource(
    session: AsyncSession,
    tenant_id: UUID,
    actor: UUID,
    resource_id: UUID,
    body: ResourcePatch,
    correlation_id: str,
) -> dict[str, Any]:
    current = await _resource(session, tenant_id, resource_id)
    if int(current["version"]) != body.version:
        raise AppError(409, "RESOURCE_VERSION_CONFLICT", "This resource was modified elsewhere.")
    if current["archived_at"] is not None:
        raise AppError(409, "ARCHIVED", "Archived resources are read-only.")
    name = current["name"]
    if body.name is not None:
        name = body.name.strip()
        if len(name) > 200:
            raise AppError(422, "NAME_LENGTH", "Name must be at most 200 characters.", field_errors=[{"path": "name", "code": "NAME_LENGTH"}])
        if FORBIDDEN_NAME.search(name):
            raise AppError(422, "NAME_CHARS", "Names cannot contain / # + $ or control characters.", field_errors=[{"path": "name", "code": "NAME_CHARS"}])
        if sibling_name_key(name) != sibling_name_key(current["name"]):
            parent_row = await fetch_one(session, "SELECT name FROM resources WHERE id = :id", {"id": current["parent_id"]}) if current.get("parent_id") else None
            await assert_unique_sibling_name(
                session, tenant_id, current.get("parent_id"), name, exclude_id=resource_id, parent_name=parent_row["name"] if parent_row else None
            )
    description = body.description if body.description is not None else current["description"]
    code = current["code"]
    old_path_code = current.get("path_code") or current["code"]
    new_path_code = old_path_code

    if body.code is not None and body.code != current["code"]:
        try:
            code = validate_code(body.code)
        except ResourceInvariantError as exc:
            raise AppError(422, exc.code, str(exc), field_errors=[{"path": "code", "code": exc.code}]) from exc
        # Sibling duplicate check
        if current.get("parent_id") is None:
            dup = await fetch_one(session, "SELECT id FROM resources WHERE tenant_id = :tenant_id AND parent_id IS NULL AND lower(code) = lower(:code) AND archived_at IS NULL AND id <> :id", {"tenant_id": tenant_id, "code": code, "id": resource_id})
        else:
            dup = await fetch_one(session, "SELECT id FROM resources WHERE tenant_id = :tenant_id AND parent_id = :parent_id AND lower(code) = lower(:code) AND archived_at IS NULL AND id <> :id", {"tenant_id": tenant_id, "parent_id": current["parent_id"], "code": code, "id": resource_id})
        if dup:
            parent_row = await fetch_one(session, "SELECT name FROM resources WHERE id = :id", {"id": current["parent_id"]}) if current.get("parent_id") else None
            pname = parent_row["name"] if parent_row else "root"
            raise AppError(409, "DUPLICATE", f'Another resource under {pname} already uses the code "{code}".', field_errors=[{"path": "code", "code": "DUPLICATE"}])

        if current.get("parent_id"):
            parent_row = await fetch_one(session, "SELECT path_code, code FROM resources WHERE id = :id", {"id": current["parent_id"]})
            ppath = (parent_row.get("path_code") or parent_row["code"]) if parent_row else ""
            new_path_code = f"{ppath}/{code}" if ppath else code
        else:
            new_path_code = code

    current_props = dict(current.get("properties_json") or {})
    if body.attributes is not None:
        try:
            normalized_attrs = _normalize_typed_attributes(body.attributes) or {}
        except ResourceInvariantError as exc:
            raise _as_app_error(exc) from exc
        properties = {k: v for k, v in current_props.items() if str(k).startswith("_") and k != "_attributes"}
        if body.properties is not None:
            for key, value in body.properties.items():
                if not str(key).startswith("_"):
                    properties[key] = value
        if normalized_attrs:
            properties["_attributes"] = normalized_attrs
    elif body.properties is not None:
        properties = dict(body.properties)
        for key, value in current_props.items():
            if str(key).startswith("_") and key not in properties:
                properties[key] = value
    else:
        properties = current_props
    tags = body.tags if body.tags is not None else current["tags_json"]
    updated_rows = await execute_rowcount(
        session,
        """
        UPDATE resources
        SET name = :name, description = :description, code = :code, path_code = :path_code,
            properties_json = CAST(:properties AS jsonb), tags_json = CAST(:tags AS jsonb),
            version = version + 1, updated_at = :now
        WHERE id = :id AND tenant_id = :tenant_id AND version = :version
        """,
        {
            "name": name,
            "description": description,
            "code": code,
            "path_code": new_path_code,
            "properties": jsonb(properties),
            "tags": jsonb(tags),
            "now": utcnow(),
            "id": resource_id,
            "tenant_id": tenant_id,
            "version": body.version,
        },
    )
    if updated_rows != 1:
        raise AppError(409, "RESOURCE_VERSION_CONFLICT", "This resource was modified elsewhere. Reload it and try again.")
    if new_path_code != old_path_code:
        # Only after the version-guarded update succeeded. Prefix match with left() instead of
        # LIKE so "_" or "%" in a code cannot act as a wildcard and rewrite a sibling subtree.
        await execute(
            session,
            """
            UPDATE resources
            SET path_code = CAST(:new_prefix AS text) || SUBSTRING(path_code FROM CAST(:pos AS integer))
            WHERE tenant_id = :tenant_id AND left(path_code, CAST(:prefix_len AS integer)) = CAST(:old_prefix AS text)
            """,
            {
                "new_prefix": new_path_code,
                "pos": len(old_path_code) + 1,
                "tenant_id": tenant_id,
                "prefix_len": len(old_path_code) + 1,
                "old_prefix": f"{old_path_code}/",
            },
        )
    updated = await get_resource(session, tenant_id, resource_id)
    before, after = resource_changes(current, {"name": name, "code": code, "description": description, "properties": properties, "tags": tags})
    before["version"] = int(current["version"])
    after["version"] = int(current["version"]) + 1
    if new_path_code != old_path_code:
        before["path_code"] = old_path_code
        after["path_code"] = new_path_code
    await audit(session, tenant_id=tenant_id, event_type="RESOURCE_UPDATE", actor_id=actor, entity_type="resource", entity_id=resource_id, before=before, after=after, correlation_id=correlation_id)
    return updated


async def move_resource(session: AsyncSession, tenant_id: UUID, actor: UUID, resource_id: UUID, body: MoveIn, correlation_id: str) -> dict[str, Any]:
    current = await _resource(session, tenant_id, resource_id)
    if int(current["version"]) != body.version:
        raise AppError(409, "RESOURCE_VERSION_CONFLICT", "This resource was modified elsewhere.")
    if current.get("archived_at") is not None or str(current.get("status") or "ACTIVE") == "ARCHIVED":
        raise AppError(409, "ARCHIVED", "Archived resources are read-only.")
    if str(body.parent_id) == str(resource_id):
        raise AppError(422, "CYCLE", "Cannot move a resource into itself.")
    parent = await _resource(session, tenant_id, parse_uuid(body.parent_id))
    if parent.get("archived_at") is not None or str(parent.get("status") or "ACTIVE") == "ARCHIVED":
        raise AppError(409, "ARCHIVED_PARENT", "Cannot move a resource under an archived parent.")
    
    curr_path = current.get("path_code") or current["code"]
    parent_path = parent.get("path_code") or parent["code"]
    if parent_path == curr_path or parent_path.startswith(f"{curr_path}/"):
        raise AppError(422, "CYCLE", "Cannot move a resource into itself or one of its descendants.")
    
    tenant_row = await fetch_one(session, "SELECT hierarchy_mode FROM tenants WHERE id = :id", {"id": tenant_id})
    hierarchy_mode = (tenant_row.get("hierarchy_mode") if tenant_row else None) or "guided"
    if str(hierarchy_mode).lower() == "strict":
        await _assert_contains(session, tenant_id, parent["type_key"], current["type_key"], parent, "CONTAINS")

    dup = await fetch_one(
        session,
        "SELECT id FROM resources WHERE tenant_id = :tenant_id AND parent_id = :parent_id AND lower(code) = lower(:code) AND archived_at IS NULL AND id <> :id",
        {"tenant_id": tenant_id, "parent_id": as_uuid(parent["id"]), "code": current["code"], "id": resource_id},
    )
    if dup:
        raise AppError(409, "DUPLICATE", f'Another resource under {parent["name"]} already uses the code "{current["code"]}".', field_errors=[{"path": "code", "code": "DUPLICATE"}])
    await assert_unique_sibling_name(session, tenant_id, parent["id"], current["name"], exclude_id=resource_id, parent_name=parent["name"])

    old_path_code = current.get("path_code") or current["code"]
    new_path_code = f"{parent_path}/{current['code']}"
    old_len_plus_one = len(old_path_code) + 1
    curr_site_id = current.get("site_id")
    target_site_id = as_uuid(parent.get("site_id")) if parent.get("site_id") else curr_site_id

    if curr_site_id and target_site_id and curr_site_id != target_site_id:
        active_bindings = await fetch_all(
            session,
            """
            SELECT sb.id, sd.id AS signal_id, sd.key, c.id AS connection_id, c.name AS connection_name
            FROM signal_bindings sb
            JOIN signal_definitions sd ON sd.id = sb.signal_id
            JOIN resources r ON r.id = sd.resource_id
            JOIN source_fields sf ON sf.id = sb.source_field_id
            JOIN acquisition_jobs aj ON aj.id = sf.acquisition_job_id
            JOIN connections c ON c.id = aj.connection_id
            WHERE r.tenant_id = :tenant_id
              AND (r.id = :resource_id OR left(r.path_code, CAST(:prefix_len AS integer)) = CAST(:old_prefix AS text))
              AND sb.enabled = TRUE AND sb.valid_to IS NULL
            """,
            {"tenant_id": tenant_id, "resource_id": resource_id, "prefix_len": len(old_path_code) + 1, "old_prefix": f"{old_path_code}/"},
        )
        if active_bindings:
            raise AppError(
                409,
                "CROSS_SITE_BINDINGS",
                f"Cannot move resource across sites because {len(active_bindings)} active signal binding(s) exist. Disconnect or remap signals first.",
            )
    new_site_id = target_site_id

    moment = _aware(body.at)
    relation = await fetch_one(
        session,
        "SELECT id FROM relation_types WHERE tenant_id = :tenant_id AND code = 'CONTAINS'",
        {"tenant_id": tenant_id},
    )
    assert relation is not None
    edges = await fetch_all(
        session,
        """
        SELECT to_id AS child_id, from_id AS parent_id
        FROM resource_relations
        WHERE tenant_id = :tenant_id AND relation_type_id = :relation_type_id AND valid_to IS NULL AND to_id <> :self
        """,
        {"tenant_id": tenant_id, "relation_type_id": as_uuid(relation["id"]), "self": resource_id},
    )
    pairs = [(as_uuid(item["child_id"]), as_uuid(item["parent_id"])) for item in edges]
    try:
        assert_no_cycle(pairs, resource_id, as_uuid(parent["id"]))
    except ResourceInvariantError as exc:
        raise AppError(422, exc.code, str(exc)) from exc

    await execute(
        session,
        """
        UPDATE resource_relations
        SET valid_to = :moment, revision = revision + 1
        WHERE tenant_id = :tenant_id AND to_id = :self AND relation_type_id = :relation_type_id AND valid_to IS NULL
        """,
        {"moment": moment, "tenant_id": tenant_id, "self": resource_id, "relation_type_id": as_uuid(relation["id"])},
    )
    await _link(session, tenant_id, as_uuid(parent["id"]), resource_id, "CONTAINS", moment)

    await execute(
        session,
        """
        UPDATE resources
        SET parent_id = :parent_id, path_code = :new_path, site_id = :site_id, version = version + 1, updated_at = :now
        WHERE id = :id AND tenant_id = :tenant_id
        """,
        {
            "parent_id": as_uuid(parent["id"]),
            "new_path": new_path_code,
            "site_id": new_site_id,
            "now": utcnow(),
            "id": resource_id,
            "tenant_id": tenant_id,
        },
    )
    await execute(
        session,
        """
        UPDATE resources
        SET path_code = CAST(:new_prefix AS text) || SUBSTRING(path_code FROM CAST(:pos AS integer)), site_id = :site_id
        WHERE tenant_id = :tenant_id AND left(path_code, CAST(:prefix_len AS integer)) = CAST(:old_prefix AS text)
        """,
        {
            "new_prefix": new_path_code,
            "pos": old_len_plus_one,
            "site_id": new_site_id,
            "tenant_id": tenant_id,
            # Exact prefix match: "_" or "%" in a code must not act as a LIKE wildcard.
            "prefix_len": len(old_path_code) + 1,
            "old_prefix": f"{old_path_code}/",
        },
    )
    from factorix.modules import collect
    await collect._notify_config_changed(session, tenant_id)

    await audit(session, tenant_id=tenant_id, event_type="RESOURCE_MOVE", actor_id=actor, entity_type="resource", entity_id=resource_id, before={"parent_id": current.get("parent_id")}, after={"parent_id": str(parent["id"]), "path_code": new_path_code, "at": moment.isoformat()}, correlation_id=correlation_id)
    return await get_resource(session, tenant_id, resource_id)


class ArchiveIn(BaseModel):
    # Archive the data models that read this resource's signals together with it (R3-HS-01).
    # Without it, a resource whose signals feed active models is not archived (409 RESOURCE_HAS_MODELS).
    archive_models: bool = False


async def _active_children(session: AsyncSession, tenant_id: UUID, resource_id: UUID) -> int:
    row = await fetch_one(
        session,
        "SELECT count(*) AS count FROM resources WHERE tenant_id = :tenant_id AND parent_id = :id AND archived_at IS NULL",
        {"tenant_id": tenant_id, "id": resource_id},
    )
    return int(row["count"]) if row else 0


async def archive_impact(session: AsyncSession, tenant_id: UUID, resource_id: UUID) -> dict[str, Any]:
    """What archiving the resource affects, shown by the archive dialog before it is confirmed.

    ``signals`` are the active signals of the resource (they stop collecting); ``models`` are the
    active data models that read any of them (``usage.models_using_signals``).
    """
    current = await _resource(session, tenant_id, resource_id)
    children = await _active_children(session, tenant_id, resource_id)
    signals = await fetch_all(
        session,
        """
        SELECT sd.id, sd.key, sd.display_name,
               EXISTS (SELECT 1 FROM signal_bindings b WHERE b.signal_id = sd.id AND b.valid_to IS NULL AND b.enabled) AS collecting
        FROM signal_definitions sd
        WHERE sd.tenant_id = :tenant_id AND sd.resource_id = :id AND sd.status = 'ACTIVE'
        ORDER BY sd.key
        """,
        {"tenant_id": tenant_id, "id": resource_id},
    )
    # Signals of the resource and resource attributes (e.g. ``.@zone.@name``) both count (Data Model v2).
    models = await usage.models_using_resource(session, tenant_id, resource_id)
    return {
        "resource_id": str(resource_id),
        "resource_name": current.get("name"),
        "child_count": children,
        "can_archive": children == 0,
        "signal_count": len(signals),
        "collecting_signal_count": sum(1 for row in signals if row.get("collecting")),
        "signals": [{"id": str(row["id"]), "key": row["key"], "display_name": row["display_name"]} for row in signals[:200]],
        "models": models,
    }


async def archive_resource(
    session: AsyncSession, tenant_id: UUID, actor: UUID, resource_id: UUID, correlation_id: str, *, archive_models: bool = False
) -> dict[str, Any]:
    current = await _resource(session, tenant_id, resource_id)
    if await _active_children(session, tenant_id, resource_id) > 0:
        raise AppError(409, "HAS_CHILDREN", "Archive child resources first.")

    now = utcnow()
    sig_rows = await fetch_all(
        session,
        """
        SELECT sd.id, sb.enabled
        FROM signal_definitions sd
        LEFT JOIN signal_bindings sb ON sb.signal_id = sd.id AND sb.valid_to IS NULL
        WHERE sd.tenant_id = :tenant_id AND sd.resource_id = :id AND sd.status = 'ACTIVE'
        """,
        {"tenant_id": tenant_id, "id": resource_id},
    )
    affected_count = len(sig_rows)
    active_sig_ids = [as_uuid(r["id"]) for r in sig_rows if r["id"]]
    enabled_binding_sig_ids = [as_uuid(r["id"]) for r in sig_rows if r.get("enabled")]

    # R3-HS-01: archiving must not leave models publishing frozen values from archived signals.
    models = await usage.models_using_resource(session, tenant_id, resource_id)
    if models and not archive_models:
        names = ", ".join(str(m.get("display_name") or m["id"]) for m in models[:5])
        raise AppError(
            409,
            "RESOURCE_HAS_MODELS",
            f"{len(models)} data model(s) use signals of this resource ({names}). Archive them too or change them first.",
            extra={"models": models},
        )
    archived_models = await usage.archive_models(session, tenant_id, actor, models, correlation_id) if models else []

    if active_sig_ids:
        await execute(
            session,
            "UPDATE signal_definitions SET status = 'ARCHIVED', archived_at = :now, updated_at = :now WHERE id = ANY(:ids)",
            {"now": now, "ids": active_sig_ids},
        )
        if enabled_binding_sig_ids:
            await execute(
                session,
                "UPDATE signal_bindings SET enabled = FALSE WHERE signal_id = ANY(:ids)",
                {"ids": enabled_binding_sig_ids},
            )
        from factorix.modules import collect
        await collect._notify_config_changed(session, tenant_id)

    props = dict(current.get("properties_json") or {})
    props["_prior_archive_state"] = {
        "active_signals": [str(sid) for sid in active_sig_ids],
        "enabled_bindings": [str(sid) for sid in enabled_binding_sig_ids],
    }

    await execute(
        session,
        """
        UPDATE resources SET status = 'ARCHIVED', archived_at = :now, version = version + 1, updated_at = :now, properties_json = CAST(:props AS jsonb)
        WHERE id = :id AND tenant_id = :tenant_id
        """,
        {"now": now, "props": jsonb(props), "id": resource_id, "tenant_id": tenant_id},
    )
    await audit(session, tenant_id=tenant_id, event_type="RESOURCE_ARCHIVE", actor_id=actor, entity_type="resource", entity_id=resource_id, before={"status": current["status"], "affected_signals": 0}, after={"status": "ARCHIVED", "affected_signals": affected_count, "archived_models": [str(m["id"]) for m in archived_models]}, correlation_id=correlation_id)
    res = await get_resource(session, tenant_id, resource_id)
    res["affected_signals"] = affected_count
    res["archived_models"] = archived_models
    return res


async def restore_resource(session: AsyncSession, tenant_id: UUID, actor: UUID, resource_id: UUID, correlation_id: str) -> dict[str, Any]:
    current = await _resource(session, tenant_id, resource_id)
    if current["archived_at"] is None and current["status"] == "ACTIVE":
        return current
    
    if current.get("parent_id"):
        parent = await fetch_one(
            session,
            "SELECT id, name, status, archived_at FROM resources WHERE id = :id AND tenant_id = :tenant_id",
            {"id": current["parent_id"], "tenant_id": tenant_id},
        )
        if parent and (parent.get("status") == "ARCHIVED" or parent.get("archived_at")):
            raise AppError(409, "ARCHIVED_PARENT", "Cannot restore resource when parent is archived.")
        dup = await fetch_one(
            session,
            "SELECT id FROM resources WHERE tenant_id = :tenant_id AND parent_id = :parent_id AND lower(code) = lower(:code) AND archived_at IS NULL AND id <> :id",
            {"tenant_id": tenant_id, "parent_id": current["parent_id"], "code": current["code"], "id": resource_id},
        )
        if dup:
            pname = parent["name"] if parent else "parent"
            raise AppError(409, "DUPLICATE", f'Another resource under {pname} already uses the code "{current["code"]}".')
        await assert_unique_sibling_name(session, tenant_id, current["parent_id"], current["name"], exclude_id=resource_id, parent_name=parent["name"] if parent else None)
    else:
        dup = await fetch_one(
            session,
            "SELECT id FROM resources WHERE tenant_id = :tenant_id AND parent_id IS NULL AND lower(code) = lower(:code) AND archived_at IS NULL AND id <> :id",
            {"tenant_id": tenant_id, "code": current["code"], "id": resource_id},
        )
        if dup:
            raise AppError(409, "DUPLICATE", f'A root resource already uses the code "{current["code"]}".')
        await assert_unique_sibling_name(session, tenant_id, None, current["name"], exclude_id=resource_id)
            
    now = utcnow()
    props = dict(current.get("properties_json") or {})
    prior_state = props.pop("_prior_archive_state", None)

    signals_to_restore: list[UUID]
    bindings_to_enable: list[UUID]
    if prior_state and isinstance(prior_state, dict):
        signals_to_restore = [as_uuid(sid) for sid in prior_state.get("active_signals", [])]
        bindings_to_enable = [as_uuid(sid) for sid in prior_state.get("enabled_bindings", [])]
    else:
        # Archived before the prior-state snapshot existed: restore exactly the signals the archive
        # action archived (same timestamp as the resource). Which bindings the user had disabled
        # is unknown, so no binding is re-enabled; the operator enables them explicitly.
        sig_rows = await fetch_all(
            session,
            """
            SELECT id FROM signal_definitions
            WHERE tenant_id = :tenant_id AND resource_id = :id AND status = 'ARCHIVED' AND updated_at = :archived_at
            """,
            {"tenant_id": tenant_id, "id": resource_id, "archived_at": current["archived_at"]},
        )
        signals_to_restore = [as_uuid(r["id"]) for r in sig_rows]
        bindings_to_enable = []
    restored, skipped = await _restore_signals(session, tenant_id, resource_id, signals_to_restore, now)
    enabled_now = [sid for sid in bindings_to_enable if sid in set(restored)]
    if enabled_now:
        # Only the current binding of each signal, and only if no other binding became active.
        await execute(
            session,
            """
            UPDATE signal_bindings SET enabled = TRUE
            WHERE id IN (
                SELECT DISTINCT ON (signal_id) id FROM signal_bindings
                WHERE signal_id = ANY(:ids) AND valid_to IS NULL
                ORDER BY signal_id, valid_from DESC, revision DESC
            )
            AND NOT EXISTS (
                SELECT 1 FROM signal_bindings other
                WHERE other.signal_id = signal_bindings.signal_id AND other.enabled = TRUE AND other.valid_to IS NULL
            )
            """,
            {"ids": enabled_now},
        )
    if restored:
        from factorix.modules import collect
        await collect._notify_config_changed(session, tenant_id)

    await execute(
        session,
        """
        UPDATE resources SET status = 'ACTIVE', archived_at = NULL, version = version + 1, updated_at = :now, properties_json = CAST(:props AS jsonb)
        WHERE id = :id AND tenant_id = :tenant_id
        """,
        {"now": now, "props": jsonb(props), "id": resource_id, "tenant_id": tenant_id},
    )
    await audit(
        session,
        tenant_id=tenant_id,
        event_type="RESOURCE_RESTORE",
        actor_id=actor,
        entity_type="resource",
        entity_id=resource_id,
        before={"status": "ARCHIVED"},
        after={"status": "ACTIVE", "restored_signals": len(restored), "skipped_signals": [str(sid) for sid in skipped]},
        correlation_id=correlation_id,
    )
    result = await get_resource(session, tenant_id, resource_id)
    result["restored_signals"] = len(restored)
    result["skipped_signals"] = [str(sid) for sid in skipped]
    return result


async def _restore_signals(
    session: AsyncSession,
    tenant_id: UUID,
    resource_id: UUID,
    signal_ids: list[UUID],
    now: datetime,
) -> tuple[list[UUID], list[UUID]]:
    """Re-activate archived signals unless an ACTIVE signal now uses the same key on the resource.

    Respects the partial unique index signal_key_active instead of failing with an IntegrityError.
    """
    if not signal_ids:
        return [], []
    rows = await fetch_all(
        session,
        """
        SELECT s.id, EXISTS (
            SELECT 1 FROM signal_definitions other
            WHERE other.resource_id = s.resource_id AND other.key = s.key AND other.status = 'ACTIVE' AND other.id <> s.id
        ) AS key_taken
        FROM signal_definitions s
        WHERE s.tenant_id = :tenant_id AND s.resource_id = :resource_id AND s.id = ANY(:ids) AND s.status = 'ARCHIVED'
        """,
        {"tenant_id": tenant_id, "resource_id": resource_id, "ids": signal_ids},
    )
    restore = [as_uuid(row["id"]) for row in rows if not row["key_taken"]]
    skipped = [as_uuid(row["id"]) for row in rows if row["key_taken"]]
    if restore:
        await execute(
            session,
            "UPDATE signal_definitions SET status = 'ACTIVE', archived_at = NULL, version = version + 1, updated_at = :now WHERE id = ANY(:ids)",
            {"now": now, "ids": restore},
        )
    return restore, skipped


async def create_type(session: AsyncSession, tenant_id: UUID, actor: UUID, body: TypeIn, correlation_id: str) -> dict[str, Any]:
    try:
        key = validate_code(body.key).lower()
    except ResourceInvariantError as exc:
        raise AppError(422, exc.code, str(exc)) from exc
    if body.category not in {"ENTERPRISE", "SITE", "AREA", "WORK_CENTER", "ASSET", "POSITION", "CUSTOM"}:
        raise AppError(422, "CATEGORY", "Invalid type category.")
    type_id = uuid4()
    await execute(
        session,
        """
        INSERT INTO resource_types (id, tenant_id, key, name, category, schema_json, is_system, revision)
        VALUES (:id, :tenant_id, :key, :name, :category, CAST(:schema AS jsonb), FALSE, 1)
        """,
        {"id": type_id, "tenant_id": tenant_id, "key": key, "name": body.name.strip(), "category": body.category, "schema": jsonb(body.properties_schema)},
    )
    for parent in body.parent_type_keys:
        await execute(
            session,
            """
            INSERT INTO type_adjacency (tenant_id, relation_code, parent_type_key, child_type_key)
            VALUES (:tenant_id, 'CONTAINS', :parent, :child)
            ON CONFLICT DO NOTHING
            """,
            {"tenant_id": tenant_id, "parent": parent, "child": key},
        )
    for child in body.child_type_keys:
        await execute(
            session,
            """
            INSERT INTO type_adjacency (tenant_id, relation_code, parent_type_key, child_type_key)
            VALUES (:tenant_id, 'CONTAINS', :parent, :child)
            ON CONFLICT DO NOTHING
            """,
            {"tenant_id": tenant_id, "parent": key, "child": child},
        )
    created = await fetch_one(session, "SELECT * FROM resource_types WHERE id = :id", {"id": type_id})
    await audit(session, tenant_id=tenant_id, event_type="TYPE_CREATE", actor_id=actor, entity_type="resource_type", entity_id=type_id, before=None, after={"key": key}, correlation_id=correlation_id)
    assert created is not None
    return created


async def list_types(session: AsyncSession, tenant_id: UUID) -> list[dict[str, Any]]:
    types = await fetch_all(
        session,
        """
        SELECT * FROM resource_types
        WHERE tenant_id = :tenant_id
        ORDER BY
            CASE category
                WHEN 'ENTERPRISE' THEN 1
                WHEN 'SITE' THEN 2
                WHEN 'AREA' THEN 3
                WHEN 'WORK_CENTER' THEN 4
                WHEN 'ASSET' THEN 5
                WHEN 'POSITION' THEN 6
                ELSE 7
            END, key
        """,
        {"tenant_id": tenant_id},
    )
    adjacencies = await fetch_all(
        session,
        "SELECT parent_type_key, child_type_key FROM type_adjacency WHERE tenant_id = :tenant_id AND relation_code = 'CONTAINS'",
        {"tenant_id": tenant_id},
    )
    children_map: dict[str, list[str]] = {}
    for adj in adjacencies:
        children_map.setdefault(adj["parent_type_key"], []).append(adj["child_type_key"])
    for parent_key, child_key in STRUCTURAL_CONTAINS_PAIRS:
        children = children_map.setdefault(parent_key, [])
        if child_key not in children:
            children.append(child_key)
    for t in types:
        t["recommended_children"] = children_map.get(t["key"], [])
    return types


async def neighbors(
    session: AsyncSession,
    tenant_id: UUID,
    resource_id: UUID,
    *,
    depth: int,
    relation_codes: list[str],
    as_of: datetime | None,
    include_data: bool = False,
) -> dict[str, Any]:
    depth = min(max(depth, 1), 3)
    root_raw = await _resource(session, tenant_id, resource_id)
    root = dict(root_raw)
    root["kind"] = "resource"
    root["label"] = root.get("display_name") or root.get("name") or root.get("code") or ""
    moment = _aware(as_of) if as_of else utcnow()
    codes = relation_codes or ["CONTAINS", "INSTALLED_AT", "FEEDS", "CONNECTED_TO", "MONITORED_BY", "PART_OF", REFERENCE_RELATION]
    seen = {str(resource_id)}
    frontier = [resource_id]
    nodes = [root]
    edges: list[dict[str, Any]] = []

    # 1. Structural traversal
    for _ in range(depth):
        if not frontier or len(nodes) >= 200:
            break
        found = await fetch_all(
            session,
            """
            SELECT rr.id, rr.from_id, rr.to_id, rr.valid_from, rr.valid_to, rt.code AS relation_code
            FROM resource_relations rr
            JOIN relation_types rt ON rt.id = rr.relation_type_id
            WHERE rr.tenant_id = :tenant_id
              AND rt.code = ANY(:codes)
              AND rr.valid_from <= :moment
              AND (rr.valid_to IS NULL OR rr.valid_to > :moment)
              AND (rr.from_id = ANY(:frontier) OR rr.to_id = ANY(:frontier))
            """,
            {"tenant_id": tenant_id, "codes": codes, "moment": moment, "frontier": frontier},
        )
        next_frontier: list[UUID] = []
        for edge in found:
            edge["since"] = edge["valid_from"].isoformat() if edge.get("valid_from") else None
            edge["from"] = str(edge["from_id"])
            edge["to"] = str(edge["to_id"])
            edges.append(edge)
            for endpoint in (edge["from_id"], edge["to_id"]):
                ep_str = str(endpoint)
                if ep_str not in seen and len(nodes) < 200:
                    seen.add(ep_str)
                    next_frontier.append(as_uuid(endpoint))
                    raw_res = await _resource(session, tenant_id, as_uuid(endpoint))
                    r_node = dict(raw_res)
                    r_node["kind"] = "resource"
                    r_node["label"] = r_node.get("display_name") or r_node.get("name") or r_node.get("code") or ""
                    nodes.append(r_node)
        frontier = next_frontier

    # 2. Data traversal (signals -> connections -> edges -> models) if include_data
    if include_data and len(nodes) < 200:
        res_ids = [as_uuid(n["id"]) for n in nodes if n.get("kind") == "resource" or n.get("type_key")]
        if res_ids:
            if not relation_codes or "HAS_SIGNAL" in relation_codes:
                signals = await fetch_all(
                    session,
                    """
                    SELECT s.id, s.key, s.display_name, s.data_type, s.resource_id,
                           l.value_json, l.quality, l.received_time
                    FROM signal_definitions s
                    LEFT JOIN latest_signal_state l ON l.signal_id = s.id
                    WHERE s.tenant_id = :tenant_id AND s.resource_id = ANY(:res_ids) AND s.status = 'ACTIVE'
                    """,
                    {"tenant_id": tenant_id, "res_ids": res_ids},
                )
                sig_ids: list[UUID] = []
                for sig in signals:
                    s_id = str(sig["id"])
                    if s_id not in seen and len(nodes) < 200:
                        seen.add(s_id)
                        sig_ids.append(as_uuid(sig["id"]))
                        nodes.append({
                            "id": s_id,
                            "kind": "signal",
                            "type": "signal",
                            "key": sig["key"],
                            "label": sig["display_name"] or sig["key"],
                            "name": sig["display_name"] or sig["key"],
                            "quality": sig.get("quality") or "UNKNOWN",
                            "value": sig.get("value_json"),
                            "data_type": sig.get("data_type"),
                            "freshness": "REALTIME" if sig.get("received_time") else "UNKNOWN",
                        })
                        edges.append({
                            "id": str(uuid4()),
                            "from_id": str(sig["resource_id"]),
                            "to_id": s_id,
                            "from": str(sig["resource_id"]),
                            "to": s_id,
                            "relation_code": "HAS_SIGNAL",
                            "since": moment.isoformat(),
                        })

                if depth >= 2 and sig_ids and (not relation_codes or "COLLECTED_VIA" in relation_codes):
                    conns = await fetch_all(
                        session,
                        """
                        SELECT b.signal_id, c.id AS connection_id, c.name AS connection_name,
                               c.protocol, c.health, c.site_id
                        FROM signal_bindings b
                        JOIN source_fields sf ON sf.id = b.source_field_id
                        JOIN acquisition_jobs j ON j.id = sf.acquisition_job_id
                        JOIN connections c ON c.id = j.connection_id
                        WHERE b.signal_id = ANY(:sig_ids) AND b.enabled = TRUE
                        """,
                        {"sig_ids": sig_ids},
                    )
                    conn_ids: list[UUID] = []
                    for conn in conns:
                        c_id = str(conn["connection_id"])
                        if c_id not in seen and len(nodes) < 200:
                            seen.add(c_id)
                            conn_ids.append(as_uuid(conn["connection_id"]))
                            nodes.append({
                                "id": c_id,
                                "kind": "connection",
                                "type": "connection",
                                "label": conn["connection_name"],
                                "name": conn["connection_name"],
                                "protocol": conn["protocol"],
                                "health": conn["health"],
                            })
                        edges.append({
                            "id": str(uuid4()),
                            "from_id": str(conn["signal_id"]),
                            "to_id": c_id,
                            "from": str(conn["signal_id"]),
                            "to": c_id,
                            "relation_code": "COLLECTED_VIA",
                            "since": moment.isoformat(),
                        })



                if depth >= 2 and sig_ids and (not relation_codes or "USED_IN" in relation_codes):
                    models = await fetch_all(
                        session,
                        """
                        SELECT m.ref_id AS signal_id, og.id AS model_id, og.display_name AS model_name, og.state AS status
                        FROM model_refs m
                        JOIN output_groups og ON og.id = m.model_id
                        WHERE m.ref_kind = 'signal' AND m.ref_id = ANY(:sig_ids) AND og.status <> 'ARCHIVED'
                        """,
                        {"sig_ids": sig_ids},
                    )
                    for mod in models:
                        m_id = str(mod["model_id"])
                        if m_id not in seen and len(nodes) < 200:
                            seen.add(m_id)
                            nodes.append({
                                "id": m_id,
                                "kind": "model",
                                "type": "model",
                                "label": mod["model_name"],
                                "name": mod["model_name"],
                                "status": mod["status"],
                            })
                        edges.append({
                            "id": str(uuid4()),
                            "from_id": str(mod["signal_id"]),
                            "to_id": m_id,
                            "from": str(mod["signal_id"]),
                            "to": m_id,
                            "relation_code": "USED_IN",
                            "since": moment.isoformat(),
                        })

    if relation_codes:
        edges = [e for e in edges if e.get("relation_code") in relation_codes]

    return {"nodes": nodes[:200], "edges": edges, "truncated": len(nodes) >= 200, "as_of": moment.isoformat().replace("+00:00", "Z")}


async def import_resources(session: AsyncSession, tenant_id: UUID, actor: UUID, body: ImportIn, correlation_id: str) -> dict[str, Any]:
    if len(body.rows) > 2000:
        raise AppError(422, "LIMIT", "Import is limited to 2000 rows at a time.")
    errors: list[dict[str, str]] = []
    planned: list[dict[str, str]] = []
    seen: set[str] = set()
    for index, row in enumerate(body.rows, start=1):
        code = str(row.get("code", "")).strip()
        name = str(row.get("name", "")).strip()
        type_key = str(row.get("type_key", "")).strip()
        parent_code = str(row.get("parent_code", "")).strip()
        try:
            validate_code(code)
            if not name:
                raise ResourceInvariantError("NAME", "Name is required.")
            await _type_by_key(session, tenant_id, type_key)
        except (ResourceInvariantError, AppError) as exc:
            errors.append({"row": str(index), "code": getattr(exc, "code", "INVALID"), "message": str(exc)})
            continue
        if code in seen:
            errors.append({"row": str(index), "code": "DUPLICATE", "message": "Duplicate code in the import file."})
            continue
        seen.add(code)
        planned.append({"code": code, "name": name, "type_key": type_key, "parent_code": parent_code})
    if errors:
        raise AppError(422, "IMPORT_INVALID", "The import file has invalid rows.", extra={"row_errors": errors})
    if body.dry_run:
        return {"dry_run": True, "accepted": len(planned), "created": 0}
    created = 0
    for row in planned:
        parent_id = None
        if row["parent_code"]:
            parent = await fetch_one(
                session,
                "SELECT id FROM resources WHERE tenant_id = :tenant_id AND code = :code",
                {"tenant_id": tenant_id, "code": row["parent_code"]},
            )
            if parent is None:
                raise AppError(422, "MISSING_PARENT", f"Parent not found: {row['parent_code']}.")
            parent_id = parent["id"]
        await create_resource(
            session,
            tenant_id,
            actor,
            ResourceIn(
                type_key=row["type_key"],
                code=row["code"],
                name=row["name"],
                site_id=body.site_id,
                parent_id=parent_id,
            ),
            correlation_id,
        )
        created += 1
    return {"dry_run": False, "accepted": created, "created": created}


async def import_from_topics(session: AsyncSession, tenant_id: UUID, actor: UUID, body: TopicImportIn, correlation_id: str) -> dict[str, Any]:
    prefix_skip = max(0, body.prefix_levels)
    suffix_skip = max(0, body.skip_suffix_levels)

    unique_paths: set[tuple[str, ...]] = set()
    for topic in body.topics:
        cleaned = topic.strip().strip("/")
        if not cleaned:
            continue
        parts = cleaned.split("/")
        if len(parts) <= prefix_skip:
            continue
        parts = parts[prefix_skip:]
        if suffix_skip > 0 and len(parts) > suffix_skip:
            parts = parts[:-suffix_skip]
        # Ignore production noise like "production", "order", "output"
        filtered_parts = []
        for p in parts:
            if p.lower() in {"production", "order", "output"}:
                break
            filtered_parts.append(p)
        if not filtered_parts:
            continue
        for i in range(1, len(filtered_parts) + 1):
            unique_paths.add(tuple(filtered_parts[:i]))

    sorted_paths = sorted(unique_paths, key=lambda p: (len(p), p))
    to_create: list[dict[str, Any]] = []
    existing: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []

    level_types = body.level_types or ["enterprise", "site", "area", "zone", "line", "machine"]
    default_site_id = parse_uuid(body.site_id) if body.site_id else None
    created_map: dict[tuple[str, ...], dict[str, Any]] = {}

    for path_tuple in sorted_paths:
        depth = len(path_tuple) - 1
        type_key = level_types[depth] if depth < len(level_types) else level_types[-1]
        code = path_tuple[-1]
        name = code.replace("-", " ").replace("_", " ")
        parent_tuple = path_tuple[:-1] if len(path_tuple) > 1 else None
        expected_path_code = "/".join(path_tuple)

        db_row = await fetch_one(
            session,
            "SELECT id, code, name, type_id, parent_id, path_code, site_id FROM resources WHERE tenant_id = :tenant_id AND (path_code = :path OR (parent_id IS NULL AND :parent_is_null AND lower(code) = lower(:code))) AND archived_at IS NULL",
            {"tenant_id": tenant_id, "path": expected_path_code, "parent_is_null": parent_tuple is None, "code": code},
        )
        if db_row is None and parent_tuple and parent_tuple in created_map:
            parent_id_val = created_map[parent_tuple]["id"]
            db_row = await fetch_one(
                session,
                "SELECT id, code, name, type_id, parent_id, path_code, site_id FROM resources WHERE tenant_id = :tenant_id AND parent_id = :parent_id AND lower(code) = lower(:code) AND archived_at IS NULL",
                {"tenant_id": tenant_id, "parent_id": parent_id_val, "code": code},
            )

        if db_row is not None:
            created_map[path_tuple] = db_row
            existing.append({
                "code": code,
                "name": db_row["name"],
                "type_key": type_key,
                "path_code": db_row["path_code"] or expected_path_code,
                "parent_code": parent_tuple[-1] if parent_tuple else None,
            })
            continue

        item_spec = {
            "code": code,
            "name": name,
            "type_key": type_key,
            "path_code": expected_path_code,
            "parent_code": parent_tuple[-1] if parent_tuple else None,
        }
        to_create.append(item_spec)

        if not body.dry_run:
            parent_id = created_map[parent_tuple]["id"] if parent_tuple and parent_tuple in created_map else None
            site_id_to_use = default_site_id
            if parent_tuple and parent_tuple in created_map:
                site_id_to_use = created_map[parent_tuple].get("site_id") or default_site_id

            if type_key == "site" and site_id_to_use is None:
                site_row = await fetch_one(session, "SELECT id FROM sites WHERE tenant_id = :tenant_id AND lower(code) = lower(:code)", {"tenant_id": tenant_id, "code": code})
                if site_row is None:
                    site_row = await create_site(session, tenant_id, actor, SiteIn(code=code, name=name), correlation_id)
                site_id_to_use = site_row["id"]
                default_site_id = site_id_to_use

            created_res = await create_resource(
                session,
                tenant_id,
                actor,
                ResourceIn(
                    type_key=type_key,
                    code=code,
                    name=name,
                    site_id=str(site_id_to_use) if site_id_to_use else None,
                    parent_id=str(parent_id) if parent_id else None,
                ),
                correlation_id,
            )
            created_map[path_tuple] = created_res

    return {
        "dry_run": body.dry_run,
        "create": to_create,
        "existing": existing,
        "conflicts": conflicts,
    }


def hierarchy_presets() -> dict[str, Any]:
    return {"items": [{"name": name, "levels": levels} for name, levels in HIERARCHY_PRESETS.items()]}


async def create_hierarchy(session: AsyncSession, tenant_id: UUID, actor: UUID, body: HierarchyIn, correlation_id: str) -> dict[str, Any]:
    errors = validate_levels(body.level_rules)
    if errors:
        raise AppError(422, "HIERARCHY", "Invalid hierarchy template.", extra={"level_errors": errors})
    row_id = uuid4()
    await execute(
        session,
        """
        INSERT INTO hierarchy_views (
            id, tenant_id, name, relation_filter, root_selector, level_rules_json, revision, status
        ) VALUES (
            :id, :tenant_id, :name, :relation_filter, CAST(:root AS jsonb), CAST(:levels AS jsonb), 1, 'DRAFT'
        )
        """,
        {
            "id": row_id,
            "tenant_id": tenant_id,
            "name": body.name.strip(),
            "relation_filter": body.relation_filter,
            "root": jsonb(body.root_selector),
            "levels": jsonb(body.level_rules),
        },
    )
    await audit(session, tenant_id=tenant_id, event_type="HIERARCHY_DRAFT", actor_id=actor, entity_type="hierarchy_view", entity_id=row_id, before=None, after={"name": body.name.strip()}, correlation_id=correlation_id)
    row = await fetch_one(session, "SELECT * FROM hierarchy_views WHERE id = :id", {"id": row_id})
    assert row is not None
    return row


def validate_levels(levels: list[dict[str, Any]]) -> list[str]:
    if not levels:
        return ["At least one level is required."]
    errors: list[str] = []
    keys = [str(level.get("type_key", "")) for level in levels]
    if keys != list(dict.fromkeys(keys)):
        errors.append("Duplicate resource type in the template.")
    rank = {key: index for index, key in enumerate(["enterprise", "site", "plant", "area", "zone", "workshop", "line", "cell", "utility_system", "machine", "sensor", "physical_asset", "functional_position"])}
    previous = -1
    for key in keys:
        current = rank.get(key, previous + 1)
        if current < previous:
            errors.append("Parent-child order is inverted.")
        previous = current
    return errors


def sanitize_svg(payload: str) -> str:
    if len(payload.encode("utf-8")) > 2_000_000:
        raise AppError(422, "UPLOAD", "SVG exceeds 2 MB.")
    lowered = payload.lower()
    banned = ("<script", "foreignobject", "javascript:", "onload=", "onclick=", "onerror=", "<iframe", "xlink:href=\"http", "href=\"http")
    if any(token in lowered for token in banned) or not payload.strip().lower().startswith("<svg"):
        raise AppError(422, "UPLOAD", "SVG failed the safety check.")
    return payload

# ================================================================================================
# Cross-cutting references, typed attribute reset and duplicate discovery
# ================================================================================================


async def _active_relation_rows(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    resource_id: UUID | None = None,
    relation_code: str | None = None,
    relation_id: UUID | None = None,
    exclude_contains: bool = False,
) -> list[dict[str, Any]]:
    where = ["rr.tenant_id = :tenant_id", "rr.valid_to IS NULL"]
    params: dict[str, Any] = {"tenant_id": tenant_id}
    if relation_code:
        where.append("rt.code = :relation_code")
        params["relation_code"] = relation_code
    elif exclude_contains:
        where.append("rt.code <> 'CONTAINS'")
    if resource_id is not None:
        where.append("(rr.from_id = :resource_id OR rr.to_id = :resource_id)")
        params["resource_id"] = resource_id
    if relation_id is not None:
        where.append("rr.id = :relation_id")
        params["relation_id"] = relation_id
    sql = f"""
        SELECT rr.id, rr.from_id, rr.to_id, rr.valid_from, rr.valid_to, rr.revision,
               rt.code AS relation_code,
               rf.name AS from_name, rf.code AS from_code, rf.path_code AS from_path, rf.parent_id AS from_parent_id,
               rtgt.name AS to_name, rtgt.code AS to_code, rtgt.path_code AS to_path, rtgt.parent_id AS to_parent_id,
               rtfk.key AS from_type_key, rttk.key AS to_type_key
        FROM resource_relations rr
        JOIN relation_types rt ON rt.id = rr.relation_type_id
        JOIN resources rf ON rf.id = rr.from_id AND rf.tenant_id = rr.tenant_id
        JOIN resources rtgt ON rtgt.id = rr.to_id AND rtgt.tenant_id = rr.tenant_id
        JOIN resource_types rtfk ON rtfk.id = rf.type_id
        JOIN resource_types rttk ON rttk.id = rtgt.type_id
        WHERE {' AND '.join(where)}
        ORDER BY rr.valid_from DESC, rr.id
    """
    rows = await fetch_all(session, sql, params)
    return [_enrich_relation_row(row) for row in rows]


def _enrich_relation_row(row: Mapping[str, Any]) -> dict[str, Any]:
    from_path = str(row.get("from_path") or row.get("from_code") or "")
    to_path = str(row.get("to_path") or row.get("to_code") or "")
    from_id = str(row.get("from_id") or "")
    to_id = str(row.get("to_id") or "")
    valid_from = row.get("valid_from")
    valid_to = row.get("valid_to")
    return {
        "id": str(row.get("id") or ""),
        "from_id": from_id,
        "to_id": to_id,
        "relation_code": str(row.get("relation_code") or ""),
        "valid_from": valid_from.isoformat() if hasattr(valid_from, "isoformat") else valid_from,
        "valid_to": valid_to.isoformat() if hasattr(valid_to, "isoformat") else valid_to,
        "revision": int(row.get("revision") or 1),
        "from_name": str(row.get("from_name") or ""),
        "from_code": str(row.get("from_code") or ""),
        "from_path": from_path,
        "from_parent_id": str(row["from_parent_id"]) if row.get("from_parent_id") else None,
        "from_type_key": str(row.get("from_type_key") or ""),
        "to_name": str(row.get("to_name") or ""),
        "to_code": str(row.get("to_code") or ""),
        "to_path": to_path,
        "to_parent_id": str(row["to_parent_id"]) if row.get("to_parent_id") else None,
        "to_type_key": str(row.get("to_type_key") or ""),
        "reference_path": f"{from_path} -> {row.get('to_code') or to_id}" if from_path else "",
    }


async def _resource_references_summary(session: AsyncSession, tenant_id: UUID, resource_id: UUID) -> dict[str, Any]:
    rows = await _active_relation_rows(session, tenant_id, resource_id=resource_id, relation_code=REFERENCE_RELATION)
    incoming: list[dict[str, Any]] = []
    outgoing: list[dict[str, Any]] = []
    rid = str(resource_id)
    for row in rows:
        if str(row.get("to_id")) == rid:
            incoming.append(
                {
                    **row,
                    "direction": "incoming",
                    "anchor_id": row["from_id"],
                    "anchor_name": row["from_name"],
                    "anchor_code": row["from_code"],
                    "anchor_path": row["from_path"],
                    "target_id": row["to_id"],
                    "target_name": row["to_name"],
                    "target_code": row["to_code"],
                    "target_path": row["to_path"],
                }
            )
        if str(row.get("from_id")) == rid:
            outgoing.append(
                {
                    **row,
                    "direction": "outgoing",
                    "anchor_id": row["from_id"],
                    "anchor_name": row["from_name"],
                    "anchor_code": row["from_code"],
                    "anchor_path": row["from_path"],
                    "target_id": row["to_id"],
                    "target_name": row["to_name"],
                    "target_code": row["to_code"],
                    "target_path": row["to_path"],
                }
            )
    return {"resource_id": rid, "incoming": incoming, "outgoing": outgoing, "items": incoming + outgoing}


async def list_relations(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    relation_code: str | None = None,
    resource_id: str | None = None,
) -> dict[str, Any]:
    rid = parse_uuid(resource_id) if resource_id else None
    rows = await _active_relation_rows(session, tenant_id, relation_code=relation_code, resource_id=rid)
    return {"items": rows}


async def list_references(session: AsyncSession, tenant_id: UUID, resource_id: UUID) -> dict[str, Any]:
    return await _resource_references_summary(session, tenant_id, resource_id)


async def assert_no_active_references(session: AsyncSession, tenant_id: UUID, resource_id: UUID) -> None:
    rows = await _active_relation_rows(session, tenant_id, resource_id=resource_id, relation_code=REFERENCE_RELATION)
    if rows:
        raise AppError(
            409,
            "HAS_REFERENCES",
            f"Cannot archive this resource because {len(rows)} active reference(s) still point to or from it. Remove those references first.",
            extra={"references": rows},
        )


async def assert_no_active_mounts(session: AsyncSession, tenant_id: UUID, resource_id: UUID) -> None:
    rows = await fetch_all(
        session,
        """
        SELECT em.id, fi.label AS edge_label
        FROM edge_mounts em
        JOIN fleet_installations fi ON fi.id = em.fleet_installation_id AND fi.tenant_id = em.tenant_id
        WHERE em.tenant_id = :tenant_id AND em.center_parent_id = :resource_id AND em.status <> 'DETACHED'
        ORDER BY fi.label
        """,
        {"tenant_id": tenant_id, "resource_id": resource_id},
    )
    if rows:
        raise AppError(
            409,
            "HAS_MOUNTS",
            f"Cannot archive this resource because {len(rows)} Edge mount(s) still attach mirrored subtrees under it. Detach or move them first.",
            extra={"mounts": [{"id": str(row["id"]), "edge_label": row.get("edge_label")} for row in rows]},
        )


async def create_reference(
    session: AsyncSession,
    tenant_id: UUID,
    actor: UUID,
    anchor_id: UUID,
    body: ReferenceIn,
    correlation_id: str,
) -> dict[str, Any]:
    anchor = await _resource(session, tenant_id, anchor_id)
    if anchor.get("archived_at") is not None or str(anchor.get("status") or "ACTIVE") == "ARCHIVED":
        raise AppError(409, "ARCHIVED", "Archived resources are read-only.")
    await _assert_not_mirrored(session, tenant_id, anchor_id)

    target_id = parse_uuid(body.target_id)
    if target_id == anchor_id:
        raise AppError(422, "CYCLE", "A resource cannot reference itself.")
    target = await _resource(session, tenant_id, target_id)
    if target.get("archived_at") is not None or str(target.get("status") or "ACTIVE") == "ARCHIVED":
        raise AppError(409, "ARCHIVED", "Archived resources cannot be referenced.")
    await _assert_not_mirrored(session, tenant_id, target_id)

    relation = await _relation_type_row(session, tenant_id, REFERENCE_RELATION, ensure_reference=True)
    if relation is None:
        raise AppError(422, "RELATION", "Relation type does not exist.")
    duplicate = await fetch_one(
        session,
        """
        SELECT id FROM resource_relations
        WHERE tenant_id = :tenant_id AND from_id = :from_id AND to_id = :to_id
          AND relation_type_id = :relation_type_id AND valid_to IS NULL
        LIMIT 1
        """,
        {"tenant_id": tenant_id, "from_id": anchor_id, "to_id": target_id, "relation_type_id": as_uuid(relation["id"])},
    )
    if duplicate:
        raise AppError(409, "REFERENCE_EXISTS", f'"{anchor["name"]}" already references "{target["name"]}".')

    moment = _aware(body.valid_from)
    relation_id = await _link(session, tenant_id, anchor_id, target_id, REFERENCE_RELATION, moment)
    await audit(
        session,
        tenant_id=tenant_id,
        event_type="RESOURCE_REFERENCE_ADD",
        actor_id=actor,
        entity_type="resource",
        entity_id=anchor_id,
        before=None,
        after={
            "relation_id": str(relation_id),
            "anchor_id": str(anchor_id),
            "anchor_name": anchor["name"],
            "target_id": str(target_id),
            "target_name": target["name"],
            "relation_code": REFERENCE_RELATION,
        },
        correlation_id=correlation_id,
    )
    return {
        "status": "created",
        "relation_id": str(relation_id),
        "from_id": str(anchor_id),
        "to_id": str(target_id),
        "anchor_id": str(anchor_id),
        "target_id": str(target_id),
        "anchor_name": anchor["name"],
        "target_name": target["name"],
        "relation_code": REFERENCE_RELATION,
        "valid_from": moment.isoformat(),
    }


async def unlink_reference(
    session: AsyncSession,
    tenant_id: UUID,
    actor: UUID,
    resource_id: UUID,
    reference_id: UUID,
    correlation_id: str,
) -> dict[str, Any]:
    relation = await fetch_one(
        session,
        """
        SELECT rr.id, rr.from_id, rr.to_id, rr.valid_from
        FROM resource_relations rr
        JOIN relation_types rt ON rt.id = rr.relation_type_id
        WHERE rr.tenant_id = :tenant_id AND rr.id = :id AND rt.code = :code AND rr.valid_to IS NULL
          AND (rr.from_id = :resource_id OR rr.to_id = :resource_id)
        LIMIT 1
        """,
        {"tenant_id": tenant_id, "id": reference_id, "code": REFERENCE_RELATION, "resource_id": resource_id},
    )
    if relation is None:
        raise AppError(404, "NOT_FOUND", "Reference not found.")
    if str(relation["from_id"]) != str(resource_id):
        await _assert_not_mirrored(session, tenant_id, as_uuid(relation["from_id"]))
    if str(relation["to_id"]) != str(resource_id):
        await _assert_not_mirrored(session, tenant_id, as_uuid(relation["to_id"]))
    now = utcnow()
    await execute(
        session,
        """
        UPDATE resource_relations
        SET valid_to = :now, revision = revision + 1
        WHERE id = :id AND tenant_id = :tenant_id AND valid_to IS NULL
        """,
        {"now": now, "id": reference_id, "tenant_id": tenant_id},
    )
    await audit(
        session,
        tenant_id=tenant_id,
        event_type="RESOURCE_REFERENCE_REMOVE",
        actor_id=actor,
        entity_type="resource",
        entity_id=resource_id,
        before={"relation_id": str(reference_id), "from_id": str(relation["from_id"]), "to_id": str(relation["to_id"])},
        after=None,
        correlation_id=correlation_id,
    )
    return {
        "status": "removed",
        "relation_id": str(reference_id),
        "from_id": str(relation["from_id"]),
        "to_id": str(relation["to_id"]),
    }


async def reset_attribute(
    session: AsyncSession,
    tenant_id: UUID,
    actor: UUID,
    resource_id: UUID,
    body: ResetAttributeIn,
    correlation_id: str,
) -> dict[str, Any]:
    current = await _resource(session, tenant_id, resource_id)
    if int(current["version"]) != body.version:
        raise AppError(409, "RESOURCE_VERSION_CONFLICT", "This resource was modified elsewhere.")
    if current.get("archived_at") is not None or str(current.get("status") or "ACTIVE") == "ARCHIVED":
        raise AppError(409, "ARCHIVED", "Archived resources are read-only.")
    await _assert_not_mirrored(session, tenant_id, resource_id)
    try:
        key = validate_attribute_key(body.key)
    except ResourceInvariantError as exc:
        raise _as_app_error(exc) from exc
    props = dict(current.get("properties_json") or {})
    local = extract_local_attributes(current)
    if key not in local:
        raise AppError(404, "ATTRIBUTE_NOT_FOUND", f'The attribute "{key}" is not set on this resource.')
    old_value = local[key].get("value") if local[key].get("has_value") else None
    changed = False
    if key in props and not key.startswith("_"):
        props.pop(key, None)
        changed = True
    typed = props.get("_attributes")
    if isinstance(typed, dict) and key in typed and isinstance(typed[key], dict):
        record = dict(typed[key])
        if "value" in record:
            record.pop("value", None)
            props["_attributes"] = {**{k: v for k, v in typed.items() if k != key}, key: record}
            changed = True
    if not changed:
        return await get_resource(session, tenant_id, resource_id)
    now = utcnow()
    updated = await execute_rowcount(
        session,
        """
        UPDATE resources
        SET properties_json = CAST(:props AS jsonb), version = version + 1, updated_at = :now
        WHERE id = :id AND tenant_id = :tenant_id AND version = :version
        """,
        {"props": jsonb(props), "now": now, "id": resource_id, "tenant_id": tenant_id, "version": body.version},
    )
    if updated != 1:
        raise AppError(409, "RESOURCE_VERSION_CONFLICT", "This resource was modified elsewhere. Reload it and try again.")
    await audit(
        session,
        tenant_id=tenant_id,
        event_type="RESOURCE_ATTRIBUTE_RESET",
        actor_id=actor,
        entity_type="resource",
        entity_id=resource_id,
        before={"attribute": key, "value": old_value},
        after={"attribute": key, "reset_to_inherited": True},
        correlation_id=correlation_id,
    )
    return await get_resource(session, tenant_id, resource_id)


async def find_duplicate_candidates(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    name: str | None = None,
    code: str | None = None,
    parent_id: str | None = None,
    exclude_id: str | None = None,
) -> list[dict[str, Any]]:
    name_key = sibling_name_key(name) if name and name.strip() else ""
    code_key = code.strip().lower() if code and code.strip() else ""
    if not name_key and not code_key:
        return []
    conditions: list[str] = []
    params: dict[str, Any] = {"tenant_id": tenant_id}
    if name_key:
        conditions.append("lower(btrim(r.name)) = :name_key")
        params["name_key"] = name_key
    if code_key:
        conditions.append("lower(r.code) = :code_key")
        params["code_key"] = code_key
    if exclude_id:
        params["exclude_id"] = parse_uuid(exclude_id)
        exclude_sql = " AND r.id <> :exclude_id"
    else:
        exclude_sql = ""
    rows = await fetch_all(
        session,
        f"""
        SELECT r.id, r.name, r.code, r.parent_id, r.path_code, r.site_id, r.description, r.version,
               t.key AS type_key, t.name AS type_name, p.name AS parent_name,
               (SELECT count(*) FROM signal_definitions sd WHERE sd.resource_id = r.id AND sd.status = 'ACTIVE') AS signal_count,
               (SELECT count(*) FROM output_groups og WHERE og.resource_id = r.id AND og.status = 'ACTIVE') AS model_count
        FROM resources r
        JOIN resource_types t ON t.id = r.type_id
        LEFT JOIN resources p ON p.id = r.parent_id
        WHERE r.tenant_id = :tenant_id AND r.archived_at IS NULL AND ({' OR '.join(conditions)}){exclude_sql}
        ORDER BY r.name, r.code
        LIMIT 20
        """,
        params,
    )
    target_parent = str(parse_uuid(parent_id)) if parent_id else None
    out: list[dict[str, Any]] = []
    for row in rows:
        row_parent = str(row["parent_id"]) if row.get("parent_id") else None
        out.append(
            {
                "id": str(row["id"]),
                "name": row["name"],
                "code": row["code"],
                "type_key": str(row.get("type_key") or ""),
                "type_name": str(row.get("type_name") or ""),
                "parent_id": row_parent,
                "parent_name": row.get("parent_name"),
                "path_code": row.get("path_code") or row["code"],
                "same_parent": row_parent == target_parent,
                "signal_count": int(row.get("signal_count") or 0),
                "model_count": int(row.get("model_count") or 0),
                "mirrored": False,
                "read_only": False,
                "can_link": True,
                "can_clone": True,
            }
        )
    for mounted in await _load_mounted_rows_safe(session, tenant_id):
        if exclude_id and str(mounted.get("id")) == str(parse_uuid(exclude_id)):
            continue
        name_match = bool(name_key) and sibling_name_key(mounted.get("name") or "") == name_key
        code_match = bool(code_key) and str(mounted.get("code") or "").strip().lower() == code_key
        if not (name_match or code_match):
            continue
        row_parent = str(mounted["parent_id"]) if mounted.get("parent_id") else None
        out.append(
            {
                "id": str(mounted["id"]),
                "name": mounted.get("name") or "",
                "code": mounted.get("code") or "",
                "type_key": mounted.get("type_key") or "",
                "type_name": mounted.get("type_key") or "",
                "parent_id": row_parent,
                "parent_name": None,
                "path_code": mounted.get("path_code") or mounted.get("code") or "",
                "same_parent": row_parent == target_parent,
                "signal_count": 0,
                "model_count": 0,
                "mirrored": True,
                "read_only": True,
                "can_link": False,
                "can_clone": False,
                "origin_id": mounted.get("origin_id"),
                "origin_installation_id": mounted.get("origin_installation_id"),
                "fleet_installation_id": mounted.get("fleet_installation_id"),
                "edge_label": mounted.get("edge_label"),
                "link_status": mounted.get("link_status"),
            }
        )
    return out

# ================================================================================================
# Atomic hierarchy mutations: insert level, promote children (+ soft archive), clone config
# ================================================================================================


async def _active_child_rows(session: AsyncSession, tenant_id: UUID, parent_id: UUID) -> list[dict[str, Any]]:
    return await fetch_all(
        session,
        """
        SELECT r.*, t.key AS type_key, t.name AS type_name, t.category AS type_category
        FROM resources r JOIN resource_types t ON t.id = r.type_id
        WHERE r.tenant_id = :tenant_id AND r.parent_id = :parent_id AND r.archived_at IS NULL
        ORDER BY r.code
        """,
        {"tenant_id": tenant_id, "parent_id": parent_id},
    )


async def _hierarchy_mode(session: AsyncSession, tenant_id: UUID) -> str:
    row = await fetch_one(session, "SELECT hierarchy_mode FROM tenants WHERE id = :id", {"id": tenant_id})
    return str((row or {}).get("hierarchy_mode") or "guided").lower()


async def _resolve_new_resource_site(
    session: AsyncSession,
    tenant_id: UUID,
    type_key: str,
    parent: Mapping[str, Any] | None,
    fallback_site: Any = None,
) -> UUID | None:
    if str(type_key) == "enterprise":
        return None
    if parent is not None:
        if parent.get("site_id"):
            return as_uuid(parent["site_id"])
        if str(parent.get("type_key") or "") == "site":
            site_row = await fetch_one(
                session,
                "SELECT id FROM sites WHERE tenant_id = :tenant_id AND (code = :code OR id = :id)",
                {"tenant_id": tenant_id, "code": parent["code"], "id": as_uuid(parent["id"])},
            )
            if site_row:
                return as_uuid(site_row["id"])
    if fallback_site:
        try:
            return as_uuid(fallback_site)
        except AppError:
            pass
    first = await fetch_one(
        session,
        "SELECT id FROM sites WHERE tenant_id = :tenant_id ORDER BY created_at ASC LIMIT 1",
        {"tenant_id": tenant_id},
    )
    return as_uuid(first["id"]) if first else None


async def _promote_dependency_blockers(
    session: AsyncSession,
    tenant_id: UUID,
    resource: Mapping[str, Any],
) -> list[dict[str, Any]]:
    bid = as_uuid(resource["id"])
    blockers: list[dict[str, Any]] = []

    signal_rows = await fetch_all(
        session,
        """
        SELECT sd.id, sd.key, sd.display_name, sd.status,
               EXISTS (
                 SELECT 1 FROM signal_bindings sb
                 WHERE sb.signal_id = sd.id AND sb.enabled = TRUE AND sb.valid_to IS NULL
               ) AS active_binding
        FROM signal_definitions sd
        WHERE sd.tenant_id = :tenant_id AND sd.resource_id = :resource_id
        ORDER BY sd.key
        """,
        {"tenant_id": tenant_id, "resource_id": bid},
    )
    signal_ids = [as_uuid(row["id"]) for row in signal_rows]
    if signal_rows:
        blockers.append(
            {
                "code": "HAS_SIGNALS",
                "message": f"{len(signal_rows)} signal(s) belong directly to this resource. Archive or move them first.",
                "count": len(signal_rows),
                "items": [
                    {"id": str(row["id"]), "label": row.get("display_name") or row.get("key"), "status": row.get("status")}
                    for row in signal_rows[:20]
                ],
            }
        )
    active_bindings = [row for row in signal_rows if row.get("active_binding")]
    if active_bindings:
        blockers.append(
            {
                "code": "HAS_ACTIVE_BINDINGS",
                "message": f"{len(active_bindings)} active signal binding(s) still point to this resource. Disconnect them first.",
                "count": len(active_bindings),
                "items": [
                    {"id": str(row["id"]), "label": row.get("display_name") or row.get("key")}
                    for row in active_bindings[:20]
                ],
            }
        )

    model_rows = await fetch_all(
        session,
        """
        SELECT DISTINCT g.id, g.display_name, g.state, g.status
        FROM output_groups g
        WHERE g.tenant_id = :tenant_id AND g.status <> 'ARCHIVED'
          AND (
            g.resource_id = :resource_id
            OR g.id IN (
              SELECT mr.model_id FROM model_refs mr
              WHERE mr.tenant_id = :tenant_id AND mr.ref_kind = 'resource' AND mr.ref_id = :resource_id
              UNION
              SELECT mr.model_id FROM model_refs mr
              JOIN signal_definitions sd ON sd.id = mr.ref_id AND sd.tenant_id = mr.tenant_id
              WHERE mr.tenant_id = :tenant_id AND mr.ref_kind = 'signal' AND sd.resource_id = :resource_id
            )
          )
        ORDER BY g.display_name
        """,
        {"tenant_id": tenant_id, "resource_id": bid},
    )
    if model_rows:
        blockers.append(
            {
                "code": "HAS_MODELS",
                "message": f"{len(model_rows)} data model(s) use this resource directly. Update or archive them first.",
                "count": len(model_rows),
                "items": [
                    {"id": str(row["id"]), "label": row.get("display_name"), "status": row.get("state") or row.get("status")}
                    for row in model_rows[:20]
                ],
            }
        )

    needles = [str(bid).lower()] + [str(sid).lower() for sid in signal_ids]
    patterns = [f"%{needle}%" for needle in needles if needle]
    dashboard_rows = await fetch_all(
        session,
        """
        SELECT DISTINCT d.id, d.name
        FROM dashboards d
        WHERE d.tenant_id = :tenant_id AND d.archived_at IS NULL
          AND (
            LOWER(COALESCE(d.draft_json::text, '')) LIKE ANY(CAST(:patterns AS text[]))
            OR EXISTS (
              SELECT 1 FROM dashboard_revisions r
              WHERE r.dashboard_id = d.id
                AND LOWER(COALESCE(r.document_json::text, r.widget_configs_json::text, '')) LIKE ANY(CAST(:patterns AS text[]))
            )
          )
        ORDER BY d.name
        """,
        {"tenant_id": tenant_id, "patterns": patterns},
    )
    if dashboard_rows:
        blockers.append(
            {
                "code": "HAS_DASHBOARD_DEPENDENCY",
                "message": f"{len(dashboard_rows)} dashboard(s) reference this resource or its signals. Update them first.",
                "count": len(dashboard_rows),
                "items": [{"id": str(row["id"]), "label": row.get("name")} for row in dashboard_rows[:20]],
            }
        )

    if signal_ids:
        storage_rows = await fetch_all(
            session,
            """
            SELECT DISTINCT sfb.id, sfb.field_key, sfb.dataset_id
            FROM storage_field_bindings sfb
            WHERE sfb.tenant_id = :tenant_id
              AND (sfb.resource_id = :resource_id OR sfb.signal_id = ANY(:signal_ids))
            ORDER BY sfb.field_key
            """,
            {"tenant_id": tenant_id, "resource_id": bid, "signal_ids": signal_ids},
        )
    else:
        storage_rows = await fetch_all(
            session,
            """
            SELECT DISTINCT sfb.id, sfb.field_key, sfb.dataset_id
            FROM storage_field_bindings sfb
            WHERE sfb.tenant_id = :tenant_id AND sfb.resource_id = :resource_id
            ORDER BY sfb.field_key
            """,
            {"tenant_id": tenant_id, "resource_id": bid},
        )
    if storage_rows:
        blockers.append(
            {
                "code": "HAS_STORAGE_DEPENDENCY",
                "message": f"{len(storage_rows)} storage field binding(s) read this resource or its signals. Update them first.",
                "count": len(storage_rows),
                "items": [{"id": str(row["id"]), "label": row.get("field_key")} for row in storage_rows[:20]],
            }
        )

    mount_rows = await fetch_all(
        session,
        """
        SELECT em.id, fi.label AS edge_label
        FROM edge_mounts em
        JOIN fleet_installations fi ON fi.id = em.fleet_installation_id AND fi.tenant_id = em.tenant_id
        WHERE em.tenant_id = :tenant_id AND em.center_parent_id = :resource_id AND em.status <> 'DETACHED'
        ORDER BY fi.label
        """,
        {"tenant_id": tenant_id, "resource_id": bid},
    )
    if mount_rows:
        blockers.append(
            {
                "code": "HAS_MOUNTS",
                "message": f"{len(mount_rows)} Edge mount(s) attach mirrored subtrees under this resource. Detach or move them first.",
                "count": len(mount_rows),
                "items": [{"id": str(row["id"]), "label": row.get("edge_label")} for row in mount_rows[:20]],
            }
        )

    relation_rows = await _active_relation_rows(session, tenant_id, resource_id=bid, exclude_contains=True)
    if relation_rows:
        blockers.append(
            {
                "code": "HAS_REFERENCES",
                "message": f"{len(relation_rows)} active reference/relation(s) touch this resource. Remove them first.",
                "count": len(relation_rows),
                "items": [
                    {
                        "id": row["id"],
                        "label": f"{row.get('relation_code')}: {row.get('from_name')} -> {row.get('to_name')}",
                    }
                    for row in relation_rows[:20]
                ],
            }
        )
    return blockers


async def _promotion_conflicts(
    session: AsyncSession,
    tenant_id: UUID,
    current: Mapping[str, Any],
    children: list[dict[str, Any]],
    parent: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    bid = as_uuid(current["id"])
    if parent is None:
        existing = await fetch_all(
            session,
            """
            SELECT id, name, code FROM resources
            WHERE tenant_id = :tenant_id AND parent_id IS NULL AND archived_at IS NULL AND id <> :resource_id
            ORDER BY code
            """,
            {"tenant_id": tenant_id, "resource_id": bid},
        )
    else:
        existing = await fetch_all(
            session,
            """
            SELECT id, name, code FROM resources
            WHERE tenant_id = :tenant_id AND parent_id = :parent_id AND archived_at IS NULL AND id <> :resource_id
            ORDER BY code
            """,
            {"tenant_id": tenant_id, "parent_id": as_uuid(parent["id"]), "resource_id": bid},
        )
    codes = {str(row["code"]).lower(): row for row in existing}
    names = {sibling_name_key(str(row["name"])): row for row in existing}
    conflicts: list[dict[str, Any]] = []
    child_codes: dict[str, dict[str, Any]] = {}
    child_names: dict[str, dict[str, Any]] = {}
    for child in children:
        code_key = str(child["code"]).lower()
        name_key = sibling_name_key(str(child["name"]))
        if code_key in codes:
            other = codes[code_key]
            conflicts.append(
                {
                    "kind": "code",
                    "code": "DUPLICATE",
                    "child_id": str(child["id"]),
                    "child_name": child["name"],
                    "child_code": child["code"],
                    "existing_id": str(other["id"]),
                    "existing_name": other["name"],
                    "existing_code": other["code"],
                    "message": f'Code "{child["code"]}" is already used under the target parent by "{other["name"]}".',
                }
            )
        elif code_key in child_codes:
            other = child_codes[code_key]
            conflicts.append(
                {
                    "kind": "code",
                    "code": "DUPLICATE",
                    "child_id": str(child["id"]),
                    "child_name": child["name"],
                    "child_code": child["code"],
                    "existing_id": str(other["id"]),
                    "existing_name": other["name"],
                    "existing_code": other["code"],
                    "message": f'Two promoted children use code "{child["code"]}".',
                }
            )
        if name_key in names:
            other = names[name_key]
            conflicts.append(
                {
                    "kind": "name",
                    "code": "DUPLICATE_NAME",
                    "child_id": str(child["id"]),
                    "child_name": child["name"],
                    "child_code": child["code"],
                    "existing_id": str(other["id"]),
                    "existing_name": other["name"],
                    "existing_code": other["code"],
                    "message": f'Another resource under the target parent is already named "{child["name"]}".',
                }
            )
        elif name_key in child_names:
            other = child_names[name_key]
            conflicts.append(
                {
                    "kind": "name",
                    "code": "DUPLICATE_NAME",
                    "child_id": str(child["id"]),
                    "child_name": child["name"],
                    "child_code": child["code"],
                    "existing_id": str(other["id"]),
                    "existing_name": other["name"],
                    "existing_code": other["code"],
                    "message": f'Two promoted children are named "{child["name"]}".',
                }
            )
        if parent is not None and str(child.get("type_key") or "") == "enterprise":
            conflicts.append(
                {
                    "kind": "root_only",
                    "code": "ROOT_ONLY",
                    "child_id": str(child["id"]),
                    "child_name": child["name"],
                    "child_code": child["code"],
                    "existing_id": None,
                    "existing_name": None,
                    "existing_code": None,
                    "message": "Enterprise resources can only exist at the top level.",
                }
            )
        child_codes[code_key] = child
        child_names[name_key] = child
    return conflicts


async def _promotion_strict_violations(
    session: AsyncSession,
    tenant_id: UUID,
    parent: Mapping[str, Any] | None,
    children: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if parent is None:
        return []
    if await _hierarchy_mode(session, tenant_id) != "strict":
        return []
    out: list[dict[str, Any]] = []
    parent_type = str(parent.get("type_key") or "")
    for child in children:
        child_type = str(child.get("type_key") or "")
        ok = await _is_standard_containment(session, tenant_id, parent_type, child_type, "CONTAINS")
        if not ok:
            out.append(
                {
                    "child_id": str(child["id"]),
                    "child_name": child["name"],
                    "child_code": child["code"],
                    "child_type_key": child_type,
                    "parent_type_key": parent_type,
                    "message": f"{child_type} cannot be placed under {parent_type} in strict hierarchy mode.",
                }
            )
    return out


async def _compute_promote_plan(
    session: AsyncSession,
    tenant_id: UUID,
    current: Mapping[str, Any],
) -> tuple[dict[str, Any], Mapping[str, Any] | None, list[dict[str, Any]]]:
    bid = as_uuid(current["id"])
    parent = await _resource(session, tenant_id, as_uuid(current["parent_id"])) if current.get("parent_id") else None
    children = await _active_child_rows(session, tenant_id, bid)
    blockers = await _promote_dependency_blockers(session, tenant_id, current)
    if parent is not None and (parent.get("archived_at") is not None or str(parent.get("status") or "ACTIVE") == "ARCHIVED"):
        blockers.append(
            {
                "code": "ARCHIVED_PARENT",
                "message": "The parent resource is archived; restore it or move the parent before promoting children.",
                "count": 1,
                "items": [{"id": str(parent["id"]), "label": parent.get("name")}],
            }
        )
    conflicts = await _promotion_conflicts(session, tenant_id, current, children, parent)
    strict_violations = await _promotion_strict_violations(session, tenant_id, parent, children)
    parent_path = (parent.get("path_code") or parent["code"]) if parent is not None else None
    moves: list[dict[str, Any]] = []
    for child in children:
        old_path = child.get("path_code") or child["code"]
        new_path = join_path_code(parent_path, child["code"])
        moves.append(
            {
                "id": str(child["id"]),
                "name": child["name"],
                "code": child["code"],
                "type_key": child.get("type_key"),
                "old_parent_id": str(bid),
                "new_parent_id": str(parent["id"]) if parent is not None else None,
                "old_path_code": old_path,
                "new_path_code": new_path,
                "version": int(child["version"]),
            }
        )
    can_promote = not blockers and not conflicts and not strict_violations
    plan = {
        "resource_id": str(bid),
        "resource_name": current.get("name"),
        "resource_code": current.get("code"),
        "parent_id": str(parent["id"]) if parent is not None else None,
        "parent_name": parent.get("name") if parent is not None else None,
        "direct_children": [
            {"id": str(child["id"]), "name": child["name"], "code": child["code"], "type_key": child.get("type_key")}
            for child in children
        ],
        "child_count": len(children),
        "moves": moves,
        "blockers": blockers,
        "conflicts": conflicts,
        "strict_violations": strict_violations,
        "can_promote": can_promote,
    }
    return plan, parent, children


async def promote_impact(session: AsyncSession, tenant_id: UUID, resource_id: UUID) -> dict[str, Any]:
    current = await _resource(session, tenant_id, resource_id)
    plan, _parent, _children = await _compute_promote_plan(session, tenant_id, current)
    return plan


async def permanent_delete_impact(session: AsyncSession, tenant_id: UUID, resource_id: UUID, *, pending_blockers: dict[UUID, set[str]] | None = None) -> dict[str, Any]:
    import hashlib
    current = await _resource(session, tenant_id, resource_id)
    plan, parent, children = await _compute_promote_plan(session, tenant_id, current)
    params = {"tenant_id":tenant_id,"resource_id":resource_id,"needle":f"%{resource_id}%"}
    # Include archived dependencies and non-FK references: deletion must not implicitly SET NULL or cascade.
    checks = (
        ("STORAGE_REFERENCE", "SELECT id FROM storage_dependencies WHERE tenant_id=:tenant_id AND target_id=:resource_id"),
        ("PENDING_CAPTURE", "SELECT id FROM replication_capture_intents WHERE tenant_id=:tenant_id AND resource_id=:resource_id AND state='PENDING'"),
        ("PENDING_REPLICATION", "SELECT id FROM replication_outbox WHERE tenant_id=:tenant_id AND resource_id=:resource_id AND state IN ('PREPARED','READY','IN_FLIGHT','RECEIPTED','REPAIR','GAP')"),
        ("ARCHIVED_CHILD", "SELECT id FROM resources WHERE tenant_id=:tenant_id AND parent_id=:resource_id AND archived_at IS NOT NULL"),
        ("MODEL_REFERENCE", "SELECT id FROM output_groups WHERE tenant_id=:tenant_id AND resource_id=:resource_id"),
        ("MODEL_REFERENCE", "SELECT model_id AS id FROM model_refs WHERE tenant_id=:tenant_id AND ref_kind='resource' AND ref_id=:resource_id"),
        ("LAYOUT_REFERENCE", "SELECT id FROM layout_definitions WHERE tenant_id=:tenant_id AND (scope_resource_id=:resource_id OR draft_json::text ILIKE :needle)"),
        ("LAYOUT_HISTORY", "SELECT lr.id FROM layout_revisions lr JOIN layout_definitions l ON l.id=lr.layout_id WHERE l.tenant_id=:tenant_id AND lr.elements_json::text ILIKE :needle"),
        ("DASHBOARD_REFERENCE", "SELECT id FROM dashboards WHERE tenant_id=:tenant_id AND draft_json::text ILIKE :needle"),
        ("DASHBOARD_HISTORY", "SELECT r.id FROM dashboard_revisions r JOIN dashboards d ON d.id=r.dashboard_id WHERE d.tenant_id=:tenant_id AND COALESCE(r.document_json::text,r.widget_configs_json::text) ILIKE :needle"),
        ("TEMPLATE_REFERENCE", "SELECT id FROM dashboard_templates WHERE tenant_id=:tenant_id AND document_json::text ILIKE :needle"),
        ("DRAFT_REFERENCE", "SELECT id FROM storage_object_drafts WHERE tenant_id=:tenant_id AND spec_json::text ILIKE :needle"),
        ("MOUNT_REFERENCE", "SELECT id FROM edge_mounts WHERE tenant_id=:tenant_id AND center_parent_id=:resource_id"),
        ("HISTORICAL_RELATION", "SELECT rr.id FROM resource_relations rr JOIN relation_types rt ON rt.id=rr.relation_type_id WHERE rr.tenant_id=:tenant_id AND (rr.from_id=:resource_id OR rr.to_id=:resource_id) AND rt.code<>'CONTAINS'"),
    )
    for code, sql in checks:
        if pending_blockers is not None and code in {"PENDING_CAPTURE","PENDING_REPLICATION"}:
            found = code in pending_blockers.get(resource_id,set())
        else:
            found = await fetch_one(session, sql+" LIMIT 1", params)
        if found:
            plan["blockers"].append({"code":code,"message":"A retained dependency prevents permanent deletion."})
    relation_rows = await _active_relation_rows(session,tenant_id,resource_id=resource_id,relation_code="CONTAINS")
    expected = {(str(resource_id),str(child["id"])) for child in children}
    if parent:
        expected.add((str(parent["id"]),str(resource_id)))
    actual = [(str(row["from_id"]),str(row["to_id"])) for row in relation_rows]
    if set(actual) != expected or len(actual) != len(expected):
        plan["blockers"].append({"code":"CONTAINMENT_CONFLICT","message":"Containment relations and parent links disagree."})
    if current.get("archived_at") is not None:
        plan["blockers"].append({"code":"ARCHIVED","message":"Restore the archived resource before permanent deletion."})
    for child in children:
        if parent and child.get("site_id") != parent.get("site_id"):
            plan["blockers"].append({"code":"CROSS_SITE","message":"Deletion would change an operational site."})
    plan["can_promote"] = not (plan["blockers"] or plan["conflicts"] or plan["strict_violations"])
    plan["version"] = int(current["version"])
    plan["impact_token"] = hashlib.sha256(json.dumps({"id":str(resource_id),"version":plan["version"],"parent_id":str(parent["id"]) if parent else None,"type_key":current["type_key"],"parent_version":parent.get("version") if parent else None,"moves":plan["moves"]},sort_keys=True,default=str).encode()).hexdigest()
    return plan


async def promote_resource(
    session: AsyncSession,
    tenant_id: UUID,
    actor: UUID,
    resource_id: UUID,
    body: PromoteIn,
    correlation_id: str,
    *, permanent: bool = False, impact_token: str | None = None,
) -> dict[str, Any]:
    if permanent:
        # Lock resource rows in stable order before recomputing impact. FK-backed
        # concurrent inserts against the target cannot pass the deletion lock.
        await fetch_all(session, "SELECT id FROM resources WHERE tenant_id=:tenant_id AND (id=:resource_id OR parent_id=:resource_id OR id=(SELECT parent_id FROM resources WHERE id=:resource_id AND tenant_id=:tenant_id)) ORDER BY id FOR UPDATE", {"tenant_id":tenant_id,"resource_id":resource_id})
        impact = await permanent_delete_impact(session, tenant_id, resource_id)
        if not impact["can_promote"] or impact["impact_token"] != impact_token:
            raise AppError(409,"DELETE_BLOCKED","Deletion impact changed or has dependencies.",extra={"promote_impact":impact})
    current = await _resource(session, tenant_id, resource_id)
    if int(current["version"]) != body.version:
        raise AppError(409, "RESOURCE_VERSION_CONFLICT", "This resource was modified elsewhere.")
    if current.get("archived_at") is not None or str(current.get("status") or "ACTIVE") == "ARCHIVED":
        raise AppError(409, "ARCHIVED", "This resource is already archived.")
    await _assert_not_mirrored(session, tenant_id, resource_id)

    plan, parent, children = await _compute_promote_plan(session, tenant_id, current)
    if body.preview:
        return {"preview": True, "valid": plan["can_promote"], **plan}
    if not plan["can_promote"]:
        details = plan["blockers"] + plan["conflicts"] + plan["strict_violations"]
        first_message = next((str(item.get("message")) for item in details if item.get("message")), "Resource cannot be removed because dependencies or conflicts remain.")
        raise AppError(409, "PROMOTE_BLOCKED", first_message, extra={"promote_impact": plan})

    contains = await _relation_type_row(session, tenant_id, "CONTAINS")
    if contains is None:
        raise AppError(422, "RELATION", "CONTAINS relation type does not exist.")
    contains_id = as_uuid(contains["id"])
    moment = _aware(body.at)
    now = utcnow()
    parent_id = as_uuid(parent["id"]) if parent is not None else None
    parent_path = (parent.get("path_code") or parent["code"]) if parent is not None else None
    parent_site = as_uuid(parent["site_id"]) if parent is not None and parent.get("site_id") else None
    moved: list[dict[str, Any]] = []
    catalog_children: list[dict[str, Any]] = []

    for child in children:
        child_id = as_uuid(child["id"])
        old_path = child.get("path_code") or child["code"]
        new_path = join_path_code(parent_path, child["code"])
        child_site = as_uuid(child["site_id"]) if child.get("site_id") else None
        new_site = child_site if permanent else parent_site or child_site
        if child_site and new_site and child_site != new_site:
            await _assert_no_cross_site_bindings(session, tenant_id, child_id, old_path)
        await _close_incoming_contains(session, tenant_id, child_id, contains_id, moment)
        if parent is not None and parent_id is not None:
            await _link(session, tenant_id, parent_id, child_id, "CONTAINS", moment)
        updated_rows = await execute_rowcount(
            session,
            """
            UPDATE resources
            SET parent_id = :parent_id, path_code = :path_code, site_id = :site_id,
                version = version + 1, updated_at = :now
            WHERE id = :id AND tenant_id = :tenant_id AND version = :expected_version AND archived_at IS NULL
            """,
            {
                "parent_id": parent_id,
                "path_code": new_path,
                "site_id": new_site,
                "now": now,
                "id": child_id,
                "tenant_id": tenant_id,
                "expected_version": int(child["version"]),
            },
        )
        if updated_rows != 1:
            raise AppError(409, "RESOURCE_VERSION_CONFLICT", "This resource was modified elsewhere. Reload it and try again.")
        await _rewrite_subtree_paths(
            session,
            tenant_id,
            old_path_code=old_path,
            new_path_code=new_path,
            site_id=None if permanent else new_site,
            now=now,
        )
        moved.append(
            {
                "id": str(child_id),
                "name": child["name"],
                "code": child["code"],
                "type_key": child.get("type_key"),
                "old_parent_id": str(resource_id),
                "new_parent_id": str(parent_id) if parent_id else None,
                "old_path_code": old_path,
                "new_path_code": new_path,
                "version": int(child["version"]) + 1,
            }
        )
        catalog_children.append(
            {
                "id": str(child_id),
                "name": child["name"],
                "code": child["code"],
                "description": child.get("description") or "",
                "status": "ACTIVE",
                "type_key": child.get("type_key"),
                "parent_id": str(parent_id) if parent_id else None,
            }
        )

    await execute(
        session,
        """
        UPDATE resource_relations
        SET valid_to = :moment, revision = revision + 1
        WHERE tenant_id = :tenant_id AND relation_type_id = :relation_type_id AND valid_to IS NULL
          AND (from_id = :resource_id OR to_id = :resource_id)
        """,
        {"moment": moment, "tenant_id": tenant_id, "relation_type_id": contains_id, "resource_id": resource_id},
    )
    if permanent:
        # Preserve containment lineage in audit before removing the FK-owned relation records.
        lineage = await fetch_all(session, """SELECT id,from_id,to_id,valid_from,valid_to,revision
            FROM resource_relations WHERE tenant_id=:tenant_id AND relation_type_id=:relation_type_id
              AND (from_id=:resource_id OR to_id=:resource_id)""",{"tenant_id":tenant_id,"relation_type_id":contains_id,"resource_id":resource_id})
        await audit(session,tenant_id=tenant_id,event_type="RESOURCE_DELETE_LINEAGE",actor_id=actor,
                    entity_type="resource",entity_id=resource_id,before=[{k:str(v) for k,v in row.items()} for row in lineage],after={"deleted":True},correlation_id=correlation_id)
        await execute(session,"DELETE FROM resource_relations WHERE tenant_id=:tenant_id AND relation_type_id=:relation_type_id AND (from_id=:resource_id OR to_id=:resource_id)",{"tenant_id":tenant_id,"relation_type_id":contains_id,"resource_id":resource_id})
        archived_rows = await execute_rowcount(session,"DELETE FROM resources WHERE tenant_id=:tenant_id AND id=:id AND version=:version",{"tenant_id":tenant_id,"id":resource_id,"version":body.version})
    else:
        archived_rows = await execute_rowcount(
            session,
            """
            UPDATE resources
            SET status = 'ARCHIVED', archived_at = :now, parent_id = NULL, path_code = code,
                version = version + 1, updated_at = :now
            WHERE id = :id AND tenant_id = :tenant_id AND version = :expected_version AND archived_at IS NULL
            """,
            {"now": now, "id": resource_id, "tenant_id": tenant_id, "expected_version": int(current["version"])},
        )
    if archived_rows != 1:
        raise AppError(409, "RESOURCE_VERSION_CONFLICT", "This resource was modified elsewhere. Reload it and try again.")
    await _notify_tree_changed(session, tenant_id)
    await audit(
        session,
        tenant_id=tenant_id,
        event_type="RESOURCE_DELETE" if permanent else "RESOURCE_PROMOTE",
        actor_id=actor,
        entity_type="resource",
        entity_id=resource_id,
        before={"status": current.get("status") or "ACTIVE", "parent_id": str(parent_id) if parent_id else None, "children": [str(child["id"]) for child in children]},
        after={"status": "DELETED" if permanent else "ARCHIVED", "parent_id": None, "promoted_children": moved},
        correlation_id=correlation_id,
    )
    result = {"id":str(resource_id),"deleted":True} if permanent else await get_resource(session, tenant_id, resource_id)
    result["preview"] = False
    result["valid"] = True
    result["previous_parent_id"] = str(parent_id) if parent_id else None
    result["promoted_children"] = moved
    result["new_parent"] = {"id": str(parent_id), "name": parent.get("name")} if parent is not None and parent_id else None
    result["catalog_events"] = [
        {"entity_id": str(resource_id), "operation": "TOMBSTONE", "payload": {"status": "DELETED" if permanent else "ARCHIVED"}},
        *[
            {"entity_id": child["id"], "operation": "UPSERT", "payload": _catalog_payload(child)}
            for child in catalog_children
        ],
    ]
    if permanent:
        from factorix.application.replication.catalog_export import record_catalog_change
        # Child UPSERTs precede the tombstone; all are in this transaction, and any journal failure rolls back.
        events = result.pop("catalog_events")
        for event in [*events[1:], events[0]]:
            await record_catalog_change(session,tenant_id=tenant_id,entity_kind="resource",entity_id=as_uuid(event["entity_id"]),operation=event["operation"],payload=event["payload"])
    return result


async def _factory_restructure_inventory(session: AsyncSession, tenant_id: UUID, factory_id: UUID) -> dict[str, Any]:
    """Read-only preview of promoting Cell children within one selected subtree."""
    import hashlib

    factory = await _resource(session, tenant_id, factory_id)
    if (factory["type_key"] not in {"site", "plant"} or not factory.get("parent_id")
            or factory.get("archived_at") or factory.get("status") != "ACTIVE"):
        raise AppError(409, "INVALID_FACTORY", "Select an active site or plant below an enterprise.")
    parent = await _resource(session, tenant_id, as_uuid(factory["parent_id"]))
    ancestors = await _ancestor_chain(session, tenant_id, parent)
    root = ancestors[-1]
    if root.get("parent_id"):
        raise AppError(409, "INVALID_FACTORY", "The parent chain is incomplete or cyclic.")
    enterprise = parent if len(ancestors) == 1 else await _resource(session, tenant_id, as_uuid(root["id"]))
    if enterprise["type_key"] != "enterprise":
        raise AppError(409, "INVALID_FACTORY", "Select a site or plant below an enterprise.")
    params={"tid":tenant_id,"fid":factory_id}
    rows=await fetch_all(session,"""WITH RECURSIVE subtree(id,path) AS (
        SELECT id,ARRAY[id] FROM resources WHERE tenant_id=:tid AND id=:fid
        UNION ALL SELECT r.id,s.path||r.id FROM resources r JOIN subtree s ON r.parent_id=s.id
          WHERE r.tenant_id=:tid AND NOT r.id=ANY(s.path))
        SELECT r.id,r.parent_id,r.site_id,r.code,r.name,r.version,r.status,r.archived_at,t.key AS type_key,r.path_code
        FROM subtree s JOIN resources r ON r.id=s.id LEFT JOIN resource_types t ON t.id=r.type_id
        WHERE r.tenant_id=:tid ORDER BY r.id""",params)
    ids=[as_uuid(row["id"]) for row in rows]
    signals=await fetch_all(session,"""SELECT id,resource_id,version,status FROM signal_definitions
        WHERE tenant_id=:tid AND resource_id=ANY(CAST(:ids AS uuid[])) ORDER BY id""",{"tid":tenant_id,"ids":ids})
    bindings=await fetch_all(session,"""SELECT sb.id,sb.signal_id,sb.source_field_id,sb.revision,sb.enabled,sb.valid_to,sf.acquisition_job_id,aj.config_revision
        FROM signal_bindings sb JOIN signal_definitions sd ON sd.id=sb.signal_id
        LEFT JOIN source_fields sf ON sf.id=sb.source_field_id LEFT JOIN acquisition_jobs aj ON aj.id=sf.acquisition_job_id
        WHERE sd.tenant_id=:tid AND sd.resource_id=ANY(CAST(:ids AS uuid[])) ORDER BY sb.id""",{"tid":tenant_id,"ids":ids})
    cells=[]
    blockers=[]
    by_id={str(row["id"]):row for row in rows}
    # The scope is the selected branch. Other plants can have their own Cells.
    policy = await _hierarchy_mode(session, tenant_id)
    allowed = set(STRUCTURAL_CONTAINS_PAIRS)
    if policy == "strict":
        pairs = await fetch_all(
            session,
            """SELECT parent_type_key, child_type_key FROM type_adjacency
               WHERE tenant_id = :tenant_id AND relation_code = 'CONTAINS'""",
            {"tenant_id": tenant_id},
        )
        allowed.update((pair["parent_type_key"], pair["child_type_key"]) for pair in pairs)
    for row in rows:
        owner = parent if str(row["id"]) == str(factory_id) else by_id.get(str(row["parent_id"]))
        if (owner is None or not row["type_key"]
                or (policy == "strict" and (owner["type_key"], row["type_key"]) not in allowed)
                or row["path_code"] != join_path_code(owner["path_code"], row["code"])
                or row["site_id"] != factory["site_id"] or row["status"] != "ACTIVE" or row.get("archived_at")):
            blockers.append({"code": "INVALID_GRAPH", "message": "Hierarchy type, path, status or operational site is inconsistent."})
    edges = await fetch_all(session,"""SELECT rr.id,rr.from_id,rr.to_id,rr.revision FROM resource_relations rr JOIN relation_types rt ON rt.id=rr.relation_type_id
        WHERE rr.tenant_id=:tid AND rt.code='CONTAINS' AND rr.valid_to IS NULL
        AND (rr.from_id=ANY(CAST(:ids AS uuid[])) OR rr.to_id=ANY(CAST(:ids AS uuid[]))) ORDER BY rr.id""",{"tid":tenant_id,"ids":ids})
    expected={(str(row["parent_id"]),str(row["id"])) for row in rows}
    actual=[(str(row["from_id"]),str(row["to_id"])) for row in edges]
    if set(actual)!=expected or len(actual)!=len(expected):
        blockers.append({"code":"CONTAINMENT_CONFLICT","message":"Containment relations and parent links disagree."})
    prefix=str(factory["path_code"])+"/"
    if await fetch_one(session,"SELECT id FROM resources WHERE tenant_id=:tid AND left(path_code,CAST(:n AS integer))=:prefix AND NOT id=ANY(CAST(:ids AS uuid[])) LIMIT 1",{"tid":tenant_id,"n":len(prefix),"prefix":prefix,"ids":ids}):
        blockers.append({"code":"PATH_CONFLICT","message":"Unrelated resources share the factory path."})
    if (any(row.get("archived_at") or row.get("status") != "ACTIVE" for row in ancestors)
            or any(not row.get("acquisition_job_id") for row in bindings)):
        blockers.append({"code": "INVALID_DEPENDENCY", "message": "An ancestor or a source binding is inconsistent."})
    final_siblings=set()
    for row in rows:
        if row["type_key"]=="cell": continue
        owner=by_id.get(str(row["parent_id"]))
        final_parent=owner["parent_id"] if owner and owner["type_key"]=="cell" else row["parent_id"]
        for kind in ("code","name"):
            key=(str(final_parent),kind,str(row[kind]).casefold())
            if key in final_siblings:
                blockers.append({"code":"DUPLICATE","message":"The final hierarchy would contain duplicate siblings."})
            final_siblings.add(key)

    cell_ids=[as_uuid(row["id"]) for row in rows if row["type_key"]=="cell"]
    pending_blockers: dict[UUID,set[str]] = {}
    if cell_ids:
        for code,query in (
            ("PENDING_CAPTURE","SELECT DISTINCT resource_id FROM replication_capture_intents WHERE tenant_id=:tid AND resource_id=ANY(CAST(:ids AS uuid[])) AND state='PENDING'"),
            ("PENDING_REPLICATION","SELECT DISTINCT resource_id FROM replication_outbox WHERE tenant_id=:tid AND resource_id=ANY(CAST(:ids AS uuid[])) AND state IN ('PREPARED','READY','IN_FLIGHT','RECEIPTED','REPAIR','GAP')"),
        ):
            for pending in await fetch_all(session,query,{"tid":tenant_id,"ids":cell_ids}):
                pending_blockers.setdefault(as_uuid(pending["resource_id"]),set()).add(code)
    for row in rows:
        if row["type_key"] != "cell":
            continue
        impact = await permanent_delete_impact(
            session, tenant_id, as_uuid(row["id"]), pending_blockers=pending_blockers,
        )
        # Independent promotion plans cannot model multiple removed levels.
        owner = by_id.get(str(row["parent_id"]))
        if not owner or owner["type_key"] == "cell":
            impact["blockers"].append({"code": "INVALID_CELL_PARENT", "message": "Review nested Cells separately."})
        blockers.extend(impact["blockers"]+impact["conflicts"]+impact["strict_violations"])
        cells.append(impact)
    digest = hashlib.sha256(json.dumps({
        "factory": factory_id, "enterprise": enterprise["id"], "parent": parent["id"],
        "parent_version": parent["version"], "resources": rows, "signals": signals,
        "bindings": bindings, "edges": edges, "hierarchy_mode": policy,
        "cell_tokens": [cell["impact_token"] for cell in cells], "blockers": blockers,
    }, sort_keys=True, default=str).encode()).hexdigest()
    return {
        "factory_id": str(factory_id), "factory_name": factory["name"], "enterprise_id": str(enterprise["id"]),
        "cell_ids": [cell["resource_id"] for cell in cells], "cells": cells,
        "machine_ids": [str(row["id"]) for row in rows if row["type_key"] == "machine"],
        "resources": rows, "signals": signals, "bindings": bindings, "factory_code": factory["code"],
        "version": factory["version"], "inventory_digest": digest, "blockers": blockers,
        "can_apply": bool(cells) and not blockers, "target": factory["path_code"],
    }


async def factory_restructure_impact(session: AsyncSession, tenant_id: UUID, factory_id: UUID) -> dict[str, Any]:
    inventory = await _factory_restructure_inventory(session, tenant_id, factory_id)
    result = {key: value for key,value in inventory.items() if key not in {"resources","signals","bindings"}}
    result["signal_count"] = len(inventory["signals"])
    result["binding_count"] = len(inventory["bindings"])
    result["archived_count"] = sum(row.get("archived_at") is not None for row in inventory["resources"])
    return result


async def insert_resource(
    session: AsyncSession,
    tenant_id: UUID,
    actor: UUID,
    resource_id: UUID,
    body: InsertResourceIn,
    correlation_id: str,
) -> dict[str, Any]:
    target = await _resource(session, tenant_id, resource_id)
    if int(target["version"]) != body.version:
        raise AppError(409, "RESOURCE_VERSION_CONFLICT", "This resource was modified elsewhere.")
    if target.get("archived_at") is not None or str(target.get("status") or "ACTIVE") == "ARCHIVED":
        raise AppError(409, "ARCHIVED", "Archived resources are read-only.")
    await _assert_not_mirrored(session, tenant_id, resource_id)

    name = str(body.name or "").strip()
    if len(name) > 200:
        raise AppError(422, "NAME_LENGTH", "Name must be at most 200 characters.", field_errors=[{"path": "name", "code": "NAME_LENGTH"}])
    if FORBIDDEN_NAME.search(name):
        raise AppError(422, "NAME_CHARS", "Names cannot contain / # + $ or control characters.", field_errors=[{"path": "name", "code": "NAME_CHARS"}])
    try:
        code = validate_code(body.code)
    except ResourceInvariantError as exc:
        raise AppError(422, exc.code, str(exc), field_errors=[{"path": "code", "code": exc.code}]) from exc
    type_row = await _type_by_key(session, tenant_id, body.type_key)
    type_key = str(type_row["key"])

    if body.child_ids is not None:
        if not body.child_ids:
            raise AppError(422, "NO_CHILDREN_SELECTED", "Select at least one sub-unit to move under the inserted level.")
        mode = "under_parent"
        anchor = target
        if body.anchor_version is not None and int(anchor["version"]) != body.anchor_version:
            raise AppError(409, "RESOURCE_VERSION_CONFLICT", "The target resource was modified elsewhere.")
        children: list[dict[str, Any]] = []
        seen_children: set[str] = set()
        for raw_child_id in body.child_ids:
            child_id = parse_uuid(raw_child_id)
            key = str(child_id)
            if key in seen_children:
                continue
            seen_children.add(key)
            if child_id == resource_id:
                raise AppError(422, "CYCLE", "A resource cannot be inserted around itself.")
            child = await _resource(session, tenant_id, child_id)
            await _assert_not_mirrored(session, tenant_id, child_id)
            if child.get("archived_at") is not None or str(child.get("status") or "ACTIVE") == "ARCHIVED":
                raise AppError(409, "ARCHIVED", "Archived resources cannot be moved.")
            if str(child.get("parent_id") or "") != str(resource_id):
                raise AppError(422, "NOT_DIRECT_CHILD", "Selected resources must be direct children of the target resource.")
            if body.child_versions is not None and key in body.child_versions:
                if int(child["version"]) != int(body.child_versions[key]):
                    raise AppError(409, "RESOURCE_VERSION_CONFLICT", "A selected sub-unit was modified elsewhere.")
            children.append(child)
        target_parent = anchor
        old_parent = anchor
    else:
        mode = "wrap_resource"
        child = target
        old_parent_valid = child.get("parent_id")
        old_parent = await _resource(session, tenant_id, as_uuid(old_parent_valid)) if old_parent_valid else None
        if old_parent is not None:
            await _assert_not_mirrored(session, tenant_id, as_uuid(old_parent["id"]))
            if old_parent.get("archived_at") is not None or str(old_parent.get("status") or "ACTIVE") == "ARCHIVED":
                raise AppError(409, "ARCHIVED_PARENT", "Cannot insert a level under an archived parent.")
            if body.anchor_version is not None and int(old_parent["version"]) != body.anchor_version:
                raise AppError(409, "RESOURCE_VERSION_CONFLICT", "The parent resource was modified elsewhere.")
        children = [child]
        target_parent = old_parent
        anchor = old_parent
    if type_key == "enterprise" and target_parent is not None:
        raise AppError(422, "ROOT_ONLY", "Enterprise cannot have a parent.", field_errors=[{"path": "parent_id", "code": "ROOT_ONLY"}])

    parent_type_key = str(target_parent.get("type_key") or await _type_key(session, target_parent)) if target_parent is not None else None
    converted_type = None
    if body.child_type_key is not None:
        if not (mode == "wrap_resource" and parent_type_key == "enterprise"
                and type_key == "area" and target.get("type_key") == "site"
                and body.child_type_key == "plant"):
            raise AppError(422, "INVALID_TYPE_CHANGE", "Only wrapping an Enterprise's Site with an Area and converting that Site to Plant is supported.")
        if not target.get("site_id"):
            raise AppError(422, "SITE_REQUIRED", "The existing Site must have an operational site.")
        converted_type = await _type_by_key(session, tenant_id, "plant")
        # Serialize conversion against changes to the resource and its direct containment.
        if not body.preview:
            await fetch_all(session, "SELECT id FROM resources WHERE tenant_id=:tenant_id AND (id=:id OR parent_id=:id OR id=:parent_id) ORDER BY id FOR UPDATE",
                            {"tenant_id": tenant_id, "id": resource_id, "parent_id": target_parent["id"]})
            locked = await _resource(session, tenant_id, resource_id)
            if locked["version"] != target["version"] or locked["type_key"] != "site" or locked["parent_id"] != target["parent_id"] or locked["site_id"] != target["site_id"]:
                raise AppError(409, "RESOURCE_VERSION_CONFLICT", "This resource was modified elsewhere.")
            locked_parent = await _resource(session, tenant_id, as_uuid(target_parent["id"]))
            if locked_parent["version"] != target_parent["version"] or locked_parent.get("archived_at"):
                raise AppError(409, "RESOURCE_VERSION_CONFLICT", "The parent resource was modified elsewhere.")
        for descendant in await _active_child_rows(session, tenant_id, resource_id):
            if not await _is_standard_containment(session, tenant_id, "plant", descendant["type_key"], "CONTAINS"):
                raise AppError(422, "ADJACENCY", "Plant cannot contain one of the existing direct children.")
    placement = "recommended"
    hierarchy_mode = await _hierarchy_mode(session, tenant_id)
    if target_parent is not None and parent_type_key is not None:
        is_std = await _is_standard_containment(session, tenant_id, parent_type_key, type_key, "CONTAINS")
        if is_std:
            placement = "recommended"
        elif hierarchy_mode == "strict":
            raise AppError(422, "ADJACENCY", "This resource type cannot be placed under the selected parent in strict mode.")
        else:
            placement = "non_standard"
    for child in children:
        child_type = "plant" if converted_type is not None else str(child.get("type_key") or await _type_key(session, child))
        if child_type == "enterprise":
            raise AppError(422, "ROOT_ONLY", "Enterprise cannot be placed inside another resource.")
        if hierarchy_mode == "strict":
            is_std_child = await _is_standard_containment(session, tenant_id, type_key, child_type, "CONTAINS")
            if not is_std_child:
                raise AppError(422, "ADJACENCY", "This resource type cannot contain the selected sub-units in strict mode.")

    target_parent_id = as_uuid(target_parent["id"]) if target_parent is not None else None
    siblings = await fetch_all(
        session,
        """
        SELECT id, name, code FROM resources
        WHERE tenant_id = :tenant_id AND archived_at IS NULL
          AND parent_id IS NOT DISTINCT FROM CAST(:parent_id AS uuid)
        ORDER BY code
        """,
        {"tenant_id": tenant_id, "parent_id": target_parent_id},
    )
    for sibling in siblings:
        if str(sibling["code"]).lower() == code.lower():
            parent_name = target_parent.get("name") if target_parent is not None else "root"
            raise AppError(409, "DUPLICATE", f'Another resource under {parent_name} already uses the code "{code}".', field_errors=[{"path": "code", "code": "DUPLICATE"}])
        if sibling_name_key(str(sibling["name"])) == sibling_name_key(name):
            parent_label = f"under {target_parent['name']}" if target_parent is not None else "at the top level"
            raise AppError(
                409,
                "DUPLICATE_NAME",
                f'Another resource {parent_label} is already named "{name}". Use a different name.',
                field_errors=[{"path": "name", "code": "DUPLICATE_NAME"}],
            )

    fallback_site = children[0].get("site_id") if children else None
    resolved_site_id = await _resolve_new_resource_site(session, tenant_id, type_key, target_parent, fallback_site)
    if converted_type is not None and str(resolved_site_id) != str(target["site_id"]):
        raise AppError(422, "CROSS_SITE", "Conversion must preserve the existing operational site.")
    if type_key != "enterprise" and resolved_site_id is None and str(type_row.get("category") or "").upper() != "CUSTOM":
        raise AppError(422, "SITE_REQUIRED", "This resource requires a site.")
    parent_path = (target_parent.get("path_code") or target_parent["code"]) if target_parent is not None else None
    b_path = join_path_code(parent_path, code)
    moved_preview: list[dict[str, Any]] = []
    for child in children:
        old_path = child.get("path_code") or child["code"]
        new_path = join_path_code(b_path, child["code"])
        child_site = as_uuid(child["site_id"]) if child.get("site_id") else None
        if child_site and resolved_site_id and child_site != resolved_site_id:
            await _assert_no_cross_site_bindings(session, tenant_id, as_uuid(child["id"]), old_path)
        moved_preview.append(
            {
                "id": str(child["id"]),
                "name": child["name"],
                "code": child["code"],
                "type_key": "plant" if converted_type is not None else child.get("type_key"),
                **({"old_type_key": child["type_key"]} if converted_type is not None else {}),
                "old_parent_id": str(child.get("parent_id")) if child.get("parent_id") else None,
                "new_parent_id": None,
                "old_path_code": old_path,
                "new_path_code": new_path,
                "version": int(child["version"]),
            }
        )
    unchanged_children: list[dict[str, Any]] = []
    if mode == "under_parent" and anchor is not None:
        selected_ids = {str(child["id"]) for child in children}
        siblings = await _active_child_rows(session, tenant_id, as_uuid(anchor["id"]))
        unchanged_children = [
            {"id": str(row["id"]), "name": row["name"], "code": row["code"], "type_key": row.get("type_key")}
            for row in siblings
            if str(row["id"]) not in selected_ids
        ]
    new_preview = {
        "id": None,
        "type_key": type_key,
        "code": code,
        "name": name,
        "path_code": b_path,
        "parent_id": str(target_parent_id) if target_parent_id else None,
        "parent_name": target_parent.get("name") if target_parent is not None else None,
        "site_id": str(resolved_site_id) if resolved_site_id else None,
        "placement": placement,
    }
    if body.preview:
        return {
            "preview": True,
            "valid": True,
            "mode": mode,
            "placement": placement,
            "new_resource": new_preview,
            "moved": moved_preview,
            "unchanged_children": unchanged_children,
            "before": [{"id": item["id"], "name": item["name"], "path_code": item["old_path_code"]} for item in moved_preview],
            "after": [{"id": None, "name": name, "path_code": b_path}] + [{"id": item["id"], "name": item["name"], "path_code": item["new_path_code"]} for item in moved_preview],
        }

    create_body = ResourceIn(
        type_key=type_key,
        code=code,
        name=name,
        site_id=str(resolved_site_id) if resolved_site_id else None,
        parent_id=str(target_parent_id) if target_parent_id else None,
        relation_code="CONTAINS",
        description=body.description,
        tags=body.tags,
        properties=body.properties,
        attributes=body.attributes,
    )
    created = await create_resource(session, tenant_id, actor, create_body, correlation_id)
    new_id = as_uuid(created["id"])
    actual_b_path = created.get("path_code") or b_path
    contains = await _relation_type_row(session, tenant_id, "CONTAINS")
    if contains is None:
        raise AppError(422, "RELATION", "CONTAINS relation type does not exist.")
    contains_id = as_uuid(contains["id"])
    moment = _aware(body.at)
    now = utcnow()
    moved_actual: list[dict[str, Any]] = []
    catalog_children: list[dict[str, Any]] = []
    for child in children:
        child_id = as_uuid(child["id"])
        old_path = child.get("path_code") or child["code"]
        new_path = join_path_code(actual_b_path, child["code"])
        child_site = as_uuid(child["site_id"]) if child.get("site_id") else None
        new_site = resolved_site_id or child_site
        await _close_incoming_contains(session, tenant_id, child_id, contains_id, moment)
        await _link(session, tenant_id, new_id, child_id, "CONTAINS", moment)
        updated_rows = await execute_rowcount(
            session,
            """
            UPDATE resources
            SET parent_id = :parent_id, path_code = :path_code, site_id = :site_id,
                type_id = COALESCE(CAST(:new_type_id AS uuid), type_id),
                version = version + 1, updated_at = :now
            WHERE id = :id AND tenant_id = :tenant_id AND version = :expected_version AND archived_at IS NULL
            """,
            {
                "parent_id": new_id,
                "path_code": new_path,
                "site_id": new_site,
                "new_type_id": converted_type["id"] if converted_type is not None else None,
                "now": now,
                "id": child_id,
                "tenant_id": tenant_id,
                "expected_version": int(child["version"]),
            },
        )
        if updated_rows != 1:
            raise AppError(409, "RESOURCE_VERSION_CONFLICT", "This resource was modified elsewhere. Reload it and try again.")
        await _rewrite_subtree_paths(
            session,
            tenant_id,
            old_path_code=old_path,
            new_path_code=new_path,
            site_id=None if converted_type is not None else new_site,
            now=now,
        )
        moved_actual.append(
            {
                "id": str(child_id),
                "name": child["name"],
                "code": child["code"],
                "type_key": "plant" if converted_type is not None else child.get("type_key"),
                **({"old_type_key": child["type_key"]} if converted_type is not None else {}),
                "old_parent_id": str(child.get("parent_id")) if child.get("parent_id") else None,
                "new_parent_id": str(new_id),
                "old_path_code": old_path,
                "new_path_code": new_path,
                "version": int(child["version"]) + 1,
            }
        )
        catalog_children.append(
            {
                "id": str(child_id),
                "name": child["name"],
                "code": child["code"],
                "description": child.get("description") or "",
                "status": "ACTIVE",
                "type_key": "plant" if converted_type is not None else child.get("type_key"),
                "parent_id": str(new_id),
            }
        )
    await _notify_tree_changed(session, tenant_id)
    await audit(
        session,
        tenant_id=tenant_id,
        event_type="RESOURCE_INSERT",
        actor_id=actor,
        entity_type="resource",
        entity_id=resource_id,
        before={"mode": mode, "parent_id": str(old_parent["id"]) if old_parent is not None else None, "moved": moved_preview},
        after={"new_resource_id": str(new_id), "new_resource_name": name, "new_resource_code": code, "path_code": actual_b_path, "moved": moved_actual},
        correlation_id=correlation_id,
    )
    refreshed = await get_resource(session, tenant_id, new_id)
    result = {
        **refreshed,
        "preview": False,
        "valid": True,
        "mode": mode,
        "placement": placement,
        "new_resource": new_preview | {
            "id": str(new_id),
            "path_code": actual_b_path,
            "version": int(created.get("version") or 1),
        },
        "moved": moved_actual,
        "unchanged_children": unchanged_children,
        "catalog_events": [
            {"entity_id": str(new_id), "operation": "UPSERT", "payload": _catalog_payload(created)},
            *[
                {"entity_id": child["id"], "operation": "UPSERT", "payload": _catalog_payload(child)}
                for child in catalog_children
            ],
        ],
    }
    if converted_type is not None:
        from factorix.application.replication.catalog_export import record_catalog_change
        for event in result.pop("catalog_events"):
            await record_catalog_change(session, tenant_id=tenant_id, entity_kind="resource",
                                        entity_id=as_uuid(event["entity_id"]), operation=event["operation"],
                                        payload=event["payload"])
    return result


def _filtered_clone_properties(raw: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    typed = raw.get("_attributes")
    if isinstance(typed, Mapping):
        clean_attrs: dict[str, Any] = {}
        for key, record in typed.items():
            name = str(key)
            if is_sensitive_attribute_key(name) or not isinstance(record, Mapping):
                continue
            cleaned = {k: record[k] for k in ("type", "inherit", "unit", "options", "value") if k in record}
            if cleaned:
                clean_attrs[name] = cleaned
        if clean_attrs:
            out["_attributes"] = clean_attrs
    for key, value in raw.items():
        name = str(key)
        if name.startswith("_") or is_sensitive_attribute_key(name):
            continue
        out[name] = value
    return out


async def _sibling_name_taken(session: AsyncSession, tenant_id: UUID, parent_id: UUID | None, name: str) -> bool:
    row = await fetch_one(
        session,
        """
        SELECT id FROM resources
        WHERE tenant_id = :tenant_id AND archived_at IS NULL
          AND parent_id IS NOT DISTINCT FROM CAST(:parent_id AS uuid)
          AND lower(btrim(name)) = :name_key
        LIMIT 1
        """,
        {"tenant_id": tenant_id, "parent_id": parent_id, "name_key": sibling_name_key(name)},
    )
    return row is not None


async def _sibling_code_taken(session: AsyncSession, tenant_id: UUID, parent_id: UUID | None, code: str) -> bool:
    row = await fetch_one(
        session,
        """
        SELECT id FROM resources
        WHERE tenant_id = :tenant_id AND archived_at IS NULL
          AND parent_id IS NOT DISTINCT FROM CAST(:parent_id AS uuid)
          AND lower(code) = lower(:code)
        LIMIT 1
        """,
        {"tenant_id": tenant_id, "parent_id": parent_id, "code": code},
    )
    return row is not None


async def _unique_clone_name(session: AsyncSession, tenant_id: UUID, parent_id: UUID | None, source_name: str) -> str:
    base = f"{source_name} copy"
    if len(base) > 200:
        base = f"{source_name[:194]} copy"
    candidate = base
    index = 2
    while await _sibling_name_taken(session, tenant_id, parent_id, candidate):
        suffix = f" {index}"
        candidate = f"{base[: 200 - len(suffix)]}{suffix}"
        index += 1
        if index > 1000:
            return f"{base[:190]}-{uuid4().hex[:8]}"
    return candidate


async def _unique_clone_code(session: AsyncSession, tenant_id: UUID, parent_id: UUID | None, source_code: str) -> str:
    base = re.sub(r"(?:-copy\d*)+$", "", source_code, flags=re.I) or source_code
    base = base[:56]
    candidate = validate_code(f"{base}-copy")
    index = 2
    while await _sibling_code_taken(session, tenant_id, parent_id, candidate):
        suffix = f"-copy{index}"
        trimmed = base[: max(1, 64 - len(suffix))]
        candidate = validate_code(f"{trimmed}{suffix}")
        index += 1
        if index > 1000:
            tail = uuid4().hex[:8]
            return validate_code(f"{base[: 64 - 1 - len(tail)]}-{tail}")
    return candidate


async def clone_resource(
    session: AsyncSession,
    tenant_id: UUID,
    actor: UUID,
    resource_id: UUID,
    body: CloneResourceIn,
    correlation_id: str,
) -> dict[str, Any]:
    source = await _resource(session, tenant_id, resource_id)
    if int(source["version"]) != body.version:
        raise AppError(409, "RESOURCE_VERSION_CONFLICT", "This resource was modified elsewhere.")
    if source.get("archived_at") is not None or str(source.get("status") or "ACTIVE") == "ARCHIVED":
        raise AppError(409, "ARCHIVED", "Archived resources cannot be cloned.")
    await _assert_not_mirrored(session, tenant_id, resource_id)

    fields_set = getattr(body, "model_fields_set", set())
    if "parent_id" in fields_set:
        target_parent_id = parse_uuid(body.parent_id) if body.parent_id else None
    else:
        target_parent_id = as_uuid(source["parent_id"]) if source.get("parent_id") else None
    target_parent = await _resource(session, tenant_id, target_parent_id) if target_parent_id else None
    if target_parent is not None:
        await _assert_not_mirrored(session, tenant_id, target_parent_id)
        if target_parent.get("archived_at") is not None or str(target_parent.get("status") or "ACTIVE") == "ARCHIVED":
            raise AppError(409, "ARCHIVED_PARENT", "Cannot clone into an archived parent.")
    if str(source.get("type_key") or "") == "enterprise" and target_parent is not None:
        raise AppError(422, "ROOT_ONLY", "Enterprise cannot have a parent.")
    if not str(source.get("type_key") or "").strip():
        source = {**source, "type_key": await _type_key(session, source)}

    if body.name is not None and str(body.name).strip():
        clone_name = str(body.name).strip()
        if len(clone_name) > 200:
            raise AppError(422, "NAME_LENGTH", "Name must be at most 200 characters.", field_errors=[{"path": "name", "code": "NAME_LENGTH"}])
        if FORBIDDEN_NAME.search(clone_name):
            raise AppError(422, "NAME_CHARS", "Names cannot contain / # + $ or control characters.", field_errors=[{"path": "name", "code": "NAME_CHARS"}])
    else:
        clone_name = await _unique_clone_name(session, tenant_id, target_parent_id, str(source["name"]))
    if body.code is not None and str(body.code).strip():
        try:
            clone_code = validate_code(str(body.code))
        except ResourceInvariantError as exc:
            raise AppError(422, exc.code, str(exc), field_errors=[{"path": "code", "code": exc.code}]) from exc
    else:
        clone_code = await _unique_clone_code(session, tenant_id, target_parent_id, str(source["code"]))

    descendant_specs: list[tuple[dict[str, Any], str]] = []
    if body.include_descendants:
        visited: set[str] = {str(source["id"])}
        depth_by_id: dict[str, int] = {str(source["id"]): 0}
        frontier: list[dict[str, Any]] = [source]
        while frontier:
            parent_node = frontier.pop(0)
            depth = depth_by_id[str(parent_node["id"])]
            children_rows = await _active_child_rows(session, tenant_id, as_uuid(parent_node["id"]))
            if children_rows and depth >= 10:
                raise AppError(422, "CLONE_LIMIT", "Subtree is too deep to clone (max 10 levels).")
            for child in children_rows:
                child_key = str(child["id"])
                if child_key in visited:
                    continue
                visited.add(child_key)
                if len(descendant_specs) >= 200:
                    raise AppError(422, "CLONE_LIMIT", "Subtree is too large to clone (max 200 resources).")
                descendant_specs.append((child, str(parent_node["id"])))
                depth_by_id[child_key] = depth + 1
                frontier.append(child)

    fallback_site = target_parent.get("site_id") if target_parent is not None and target_parent.get("site_id") else (source.get("site_id") if target_parent is None else None)
    root_body = ResourceIn(
        type_key=str(source["type_key"]),
        code=clone_code,
        name=clone_name,
        site_id=str(fallback_site) if fallback_site and str(source["type_key"]) != "enterprise" else None,
        parent_id=str(target_parent_id) if target_parent_id else None,
        relation_code="CONTAINS",
        description=str(source.get("description") or ""),
        tags=[str(tag) for tag in (source.get("tags_json") or source.get("tags") or [])][:32],
        properties=_filtered_clone_properties(source.get("properties_json") or source.get("properties") or {}),
        attributes=None,
    )
    created_root = await create_resource(session, tenant_id, actor, root_body, correlation_id)
    root_id = as_uuid(created_root["id"])
    created_map: dict[str, UUID] = {str(source["id"]): root_id}
    cloned_snapshots: list[dict[str, Any]] = [
        {
            "id": str(root_id),
            "name": clone_name,
            "code": clone_code,
            "description": str(source.get("description") or ""),
            "status": "ACTIVE",
            "type_key": str(source["type_key"]),
            "parent_id": str(target_parent_id) if target_parent_id else None,
        }
    ]
    for child, parent_source_key in descendant_specs:
        new_parent_id = created_map[parent_source_key]
        child_body = ResourceIn(
            type_key=str(child["type_key"]),
            code=str(child["code"]),
            name=str(child["name"]),
            parent_id=str(new_parent_id),
            relation_code="CONTAINS",
            description=str(child.get("description") or ""),
            tags=[str(tag) for tag in (child.get("tags_json") or [])][:32],
            properties=_filtered_clone_properties(child.get("properties_json") or {}),
            attributes=None,
        )
        created_child = await create_resource(session, tenant_id, actor, child_body, correlation_id)
        created_map[str(child["id"])] = as_uuid(created_child["id"])
        cloned_snapshots.append(
            {
                "id": str(created_child["id"]),
                "name": str(child["name"]),
                "code": str(child["code"]),
                "description": str(child.get("description") or ""),
                "status": "ACTIVE",
                "type_key": str(child["type_key"]),
                "parent_id": str(new_parent_id),
            }
        )
    await _notify_tree_changed(session, tenant_id)
    cloned_ids = [item["id"] for item in cloned_snapshots]
    await audit(
        session,
        tenant_id=tenant_id,
        event_type="RESOURCE_CLONE",
        actor_id=actor,
        entity_type="resource",
        entity_id=root_id,
        before={"source_id": str(source["id"]), "source_version": int(source["version"])},
        after={"source_id": str(source["id"]), "cloned_ids": cloned_ids, "include_descendants": bool(body.include_descendants)},
        correlation_id=correlation_id,
    )
    result = dict(created_root)
    result["source_id"] = str(source["id"])
    result["include_descendants"] = bool(body.include_descendants)
    result["cloned_ids"] = cloned_ids
    result["cloned_resources"] = cloned_snapshots
    result["catalog_events"] = [
        {"entity_id": item["id"], "operation": "UPSERT", "payload": _catalog_payload(item)}
        for item in cloned_snapshots
    ]
    return result
