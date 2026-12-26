"""Read-only Asset and Origin projections under explicit application and owner grants."""

from __future__ import annotations

from typing import Literal
from uuid import UUID, uuid5

from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.data_api.contracts_v1 import Contract
from factorix.application.data_api.signal_catalog import CATALOG_TREE
from factorix.application.integration_access import Application, Grant, IntegrationAccess, Principal, Target
from factorix.application.replication.policy import resolve_effective_mode
from factorix.modules.common import fetch_all
from factorix.platform.errors import AppError


class OriginQuery(Contract):
    limit: int = Field(default=50, ge=1, le=200)
    cursor: str | None = Field(default=None, min_length=1, max_length=2048)


class AssetQuery(OriginQuery):
    q: str = Field(default="", max_length=256)
    origin_id: UUID | None = None
    parent_id: UUID | None = None


class Asset(Contract):
    id: str
    origin_id: str
    source_id: str
    code: str
    name: str
    type_key: str
    parent_id: str | None
    version: int


class AssetType(Contract):
    id: str
    origin_id: str
    type_key: str


class AssetRelation(Contract):
    id: str
    origin_id: str
    from_id: str
    to_id: str
    relation_code: str


class Origin(Contract):
    id: str
    name: str
    role: Literal["EDGE", "CENTER"]


_ASSETS = CATALOG_TREE + """,
visible AS (
    SELECT t.*, false AS replica, NULL::bigint AS epoch, p.display_name AS origin_name,
           NULL::jsonb AS export_scope_json, NULL::text AS default_mode, NULL::jsonb AS rules_json
      FROM tree t LEFT JOIN installation_profile p ON p.installation_id=t.origin_id
     WHERE t.origin_id=:installation AND t.otid=:tenant
       AND NOT EXISTS (SELECT 1 FROM replica_identity_map m WHERE m.tenant_id=:tenant AND m.center_id=t.id)
    UNION ALL
    SELECT t.*, true, x.epoch, x.origin_name, x.export_scope_json, x.default_mode, x.rules_json
      FROM tree t JOIN external x ON x.origin_id=t.origin_id AND x.otid=t.otid
          AND x.source_kind='asset' AND x.source_id=t.original_id
     WHERE t.origin_id<>:installation
       AND NOT EXISTS (SELECT 1 FROM resources local WHERE local.tenant_id=:tenant AND local.id=t.id)
)
SELECT * FROM visible v
WHERE (CAST(:ids AS uuid[]) IS NULL OR v.id=ANY(CAST(:ids AS uuid[])))
  AND (CAST(:origin AS uuid) IS NULL OR v.origin_id=:origin)
  AND (CAST(:parent AS uuid) IS NULL OR v.parent_id=:parent)
  AND (CAST(:after AS uuid) IS NULL OR v.id>:after)
  AND (CAST(:admin AS boolean) OR v.original_id=ANY(CAST(:direct AS uuid[])) OR v.ancestors && CAST(:roots AS uuid[]))
  AND (:q='' OR strpos(lower(v.name),lower(:q))>0 OR strpos(lower(v.code),lower(:q))>0)
ORDER BY v.id LIMIT :limit
"""


_RELATIONS = """
SELECT rr.id, rr.from_id, rr.to_id, rt.code AS relation_code
  FROM resource_relations rr JOIN relation_types rt ON rt.tenant_id=rr.tenant_id AND rt.id=rr.relation_type_id
 WHERE rr.tenant_id=:tenant AND :origin=:installation AND rr.valid_from<=now()
   AND (rr.valid_to IS NULL OR rr.valid_to>now())
   AND (rr.from_id=:id OR rr.to_id=:id)
   AND (CAST(:after AS uuid) IS NULL OR rr.id>:after)
UNION ALL
SELECT rr.center_id, rr.mapped_from_id, rr.mapped_to_id, rr.relation_code
  FROM replica_relations rr
 WHERE rr.tenant_id=:tenant AND :origin<>:installation AND rr.origin_installation_id=:origin
   AND (rr.valid_from IS NULL OR rr.valid_from<=now()) AND (rr.valid_to IS NULL OR rr.valid_to>now())
   AND (rr.mapped_from_id=:id OR rr.mapped_to_id=:id)
   AND (CAST(:after AS uuid) IS NULL OR rr.center_id>:after)
ORDER BY id LIMIT :limit
"""


def _grant(row: dict) -> Grant:
    return Grant(
        row["origin_id"], "asset", row["original_id"],
        origin_tenant_id=row["otid"] if row["replica"] else None,
        origin_epoch=row["epoch"] if row["replica"] else None,
    )


def _shareable(row: dict) -> bool:
    if not row["replica"]:
        return True
    scope = row["export_scope_json"]
    if not isinstance(scope, dict) or scope.get("mode", "ALL") not in {"ALL", "SELECTED"}:
        return False
    chain = [str(identifier) for identifier in reversed(row["ancestors"])]
    mode, _ = resolve_effective_mode(
        export_scope=scope, policy={**row, "origin_installation_id": str(row["origin_id"])},
        resource_id=chain[0], ancestor_resource_ids=chain[1:], source_kind="resource", source_id=chain[0],
    )
    return mode in {"LATEST", "FULL_HISTORY"}


def _visible(app: Application, row: dict) -> bool:
    return Target(
        _grant(row), app.tenant_id, app.installation_id, active=True, shared=True, export_allowed=True,
        ancestors=frozenset(row["ancestors"]),
    ).allowed_by(app, "assets.read")


def _asset(row: dict, visible_parents: set[UUID]) -> Asset:
    return Asset(
        id=str(row["id"]), origin_id=str(row["origin_id"]), source_id=str(row["original_id"]),
        name=row["name"], code=row["code"], type_key=row["type_key"], version=row["version"],
        parent_id=str(row["parent_id"]) if row["parent_id"] in visible_parents else None,
    )


def _validate_limit(limit: int) -> None:
    if not 1 <= limit <= 200:
        raise AppError(422, "INVALID_LIMIT", "Page size must be between 1 and 200.")


class AssetReader:
    def __init__(self, session: AsyncSession, access: IntegrationAccess):
        self.session = session
        self.access = access

    async def _rows(
        self, app: Application | None, *, ids: list[UUID] | None = None, origin_id: UUID | None = None,
        parent_id: UUID | None = None, q: str = "", after: UUID | None = None, count: int,
        roots: bool = False, exact: frozenset[Grant] | None = None,
    ) -> list[dict]:
        grants = app.scope.grants if app else exact or ()
        direct = [g.source_id for g in grants if g.source_kind == "asset"]
        subtrees = [g.source_id for g in grants if g.source_kind == "asset" and g.include_descendants]
        if app and "assets.read" not in app.scope.permissions:
            raise AppError(403, "INTEGRATION_FORBIDDEN", "Application access denied.")
        if ids == [] or (app and not direct):
            return []
        rows = []
        size = min(200, max(32, count))
        while len(rows) < count:
            chunk = await fetch_all(self.session, _ASSETS, {
                "tenant": self.access.tenant_id, "installation": self.access.installation_id, "ids": ids,
                "origin": origin_id, "parent": parent_id, "after": after, "q": q.strip(), "limit": size,
                "direct": direct, "roots": subtrees, "admin": app is None and exact is None,
            })
            eligible = [row for row in chunk if _shareable(row) and (app is None or _visible(app, row))]
            if exact is not None:
                eligible = [row for row in eligible if _grant(row) in exact]
            if roots and app:
                parents = await self._parents(app, eligible)
                eligible = [row for row in eligible if row["parent_id"] not in parents]
            rows.extend(eligible[:count - len(rows)])
            if len(chunk) < size:
                break
            after = chunk[-1]["id"]
        return rows

    async def _parents(self, app: Application, rows: list[dict]) -> set[UUID]:
        ids = list({row["parent_id"] for row in rows if row["parent_id"] is not None})
        parents = await self._rows(app, ids=ids, count=len(ids))
        return {row["id"] for row in parents}

    async def search(
        self, principal: Principal, *, q: str = "", origin_id: UUID | None = None,
        parent_id: UUID | None = None, after: UUID | None = None, limit: int = 50,
    ) -> tuple[list[Asset], UUID | None]:
        _validate_limit(limit)
        app = await self.access.revalidate(principal)
        if parent_id is not None and not await self._rows(app, ids=[parent_id], count=1):
            raise AppError(404, "NOT_AVAILABLE", "The requested resource is unavailable.")
        rows = await self._rows(
            app, parent_id=parent_id, origin_id=origin_id, q=q, after=after,
            count=limit + 1, roots=parent_id is None and not q.strip(),
        )
        visible = await self._parents(app, rows[:limit])
        await self.access.revalidate(principal)
        return [_asset(row, visible) for row in rows[:limit]], rows[limit - 1]["id"] if len(rows) > limit else None

    async def metadata(self, principal: Principal, asset_id: str) -> Asset | None:
        from .signal_reader import _uuid

        app = await self.access.revalidate(principal)
        sid = _uuid(asset_id)
        rows = await self._rows(app, ids=[sid] if sid else [], count=1)
        visible = await self._parents(app, rows)
        await self.access.revalidate(principal)
        return _asset(rows[0], visible) if rows else None

    async def ancestors(self, principal: Principal, asset_id: str) -> list[Asset]:
        from .signal_reader import _uuid

        app = await self.access.revalidate(principal)
        sid = _uuid(asset_id)
        rows = await self._rows(app, ids=[sid] if sid else [], count=1)
        if not rows:
            raise AppError(404, "NOT_AVAILABLE", "The requested resource is unavailable.")
        chain = []
        seen = {sid}
        parent_id = rows[0]["parent_id"]
        while parent_id is not None and parent_id not in seen:
            seen.add(parent_id)
            parents = await self._rows(app, ids=[parent_id], count=1)
            if not parents:
                break
            chain.append(parents[0])
            parent_id = parents[0]["parent_id"]
        await self.access.revalidate(principal)
        visible = {row["id"] for row in chain}
        return [_asset(row, visible) for row in reversed(chain)]

    async def relations(
        self, principal: Principal, asset_id: str, *, after: UUID | None = None, limit: int = 50,
    ) -> tuple[list[AssetRelation], UUID | None]:
        from .signal_reader import _uuid

        _validate_limit(limit)
        app = await self.access.revalidate(principal)
        sid = _uuid(asset_id)
        rows = await self._rows(app, ids=[sid] if sid else [], count=1)
        if not rows:
            raise AppError(404, "NOT_AVAILABLE", "The requested resource is unavailable.")
        origin = rows[0]["origin_id"]
        items = []
        while len(items) <= limit:
            chunk = await fetch_all(self.session, _RELATIONS, {
                "tenant": app.tenant_id, "installation": app.installation_id, "origin": origin,
                "id": sid, "after": after, "limit": 200,
            })
            endpoints = list({r[key] for r in chunk for key in ("from_id", "to_id")})
            visible = {r["id"] for r in await self._rows(app, ids=endpoints, origin_id=origin, count=len(endpoints))}
            for edge in chunk:
                if edge["from_id"] in visible and edge["to_id"] in visible:
                    items.append(AssetRelation(
                        id=str(edge["id"]), origin_id=str(origin), relation_code=edge["relation_code"],
                        from_id=str(edge["from_id"]), to_id=str(edge["to_id"]),
                    ))
                    if len(items) > limit:
                        break
            if len(chunk) < 200:
                break
            after = chunk[-1]["id"]
        await self.access.revalidate(principal)
        return items[:limit], UUID(items[limit - 1].id) if len(items) > limit else None

    async def types(
        self, principal: Principal, *, after: UUID | None = None, limit: int = 50,
    ) -> tuple[list[AssetType], UUID | None]:
        """Type identities belong to their origin and appear only with a visible instance."""
        _validate_limit(limit)
        app = await self.access.revalidate(principal)
        types: dict[UUID, AssetType] = {}
        position = None
        while True:
            chunk = await self._rows(app, after=position, count=200)
            for row in chunk:
                key = uuid5(row["origin_id"], row["type_key"])
                if after is None or key > after:
                    types[key] = AssetType(id=str(key), origin_id=str(row["origin_id"]), type_key=row["type_key"])
            if len(chunk) < 200:
                break
            position = chunk[-1]["id"]
        await self.access.revalidate(principal)
        ids = sorted(types)
        return [types[ident] for ident in ids[:limit]], ids[limit - 1] if len(ids) > limit else None

    async def origins(
        self, principal: Principal, *, after: UUID | None = None, limit: int = 50,
    ) -> tuple[list[Origin], UUID | None]:
        from .signal_reader import SignalReader

        _validate_limit(limit)
        app = await self.access.revalidate(principal)
        signals = SignalReader(self.session, self.access)
        items = []
        for origin_id in sorted({grant.origin_id for grant in app.scope.grants}):
            if after is not None and origin_id <= after:
                continue
            rows = await self._rows(app, origin_id=origin_id, count=1) if "assets.read" in app.scope.permissions else []
            if not rows:
                permission = next((p for p in ("signals.read", "values.read", "history.read") if p in app.scope.permissions), None)
                if permission:
                    rows = await signals._rows(app, permission, origin_id=origin_id, count=1)
            if rows:
                role = "EDGE" if rows[0]["replica"] else self.access.repository.role
                items.append(Origin(id=str(origin_id), name=rows[0]["origin_name"] or str(origin_id), role=role))
                if len(items) > limit:
                    break
        await self.access.revalidate(principal)
        return items[:limit], UUID(items[limit - 1].id) if len(items) > limit else None

    async def grants_available(self, grants: frozenset[Grant]) -> bool:
        if not grants or any(g.source_kind != "asset" or not g.valid_for(self.access.installation_id) for g in grants):
            return False
        exact = frozenset(Grant(
            grant.origin_id, "asset", grant.source_id, origin_tenant_id=grant.origin_tenant_id,
            origin_epoch=grant.origin_epoch,
        ) for grant in grants)
        rows = await self._rows(None, count=len(exact), exact=exact)
        return {_grant(row) for row in rows} == exact

    async def grant_candidates(self, *, q: str = "", limit: int = 50, after: UUID | None = None) -> list[dict]:
        if not 1 <= limit <= 201:
            raise AppError(422, "INVALID_LIMIT", "Invalid grant page size.")
        rows = await self._rows(None, q=q, after=after, count=limit)
        return [{"cursor_id": str(row["id"]),
            "grant": _grant(row).to_dict(), "label": row["name"],
            "path": row["name"] if row["replica"] else " / ".join(row["labels"]),
            "origin_name": row["origin_name"] or str(row["origin_id"]),
            "permissions": ["assets.read", "monitoring.read"],
            "subtree_permissions": ["signals.read", "values.read", "history.read"],
        } for row in rows]
