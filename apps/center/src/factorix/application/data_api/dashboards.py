"""Expose published dashboard metadata only after resolving all visible dependencies."""

from __future__ import annotations

from uuid import UUID

from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.dashboards import documents, registry
from factorix.application.data_api.contracts_v1 import Contract, Timestamp
from factorix.application.data_api.model_reader import ModelReader
from factorix.application.data_api.signal_reader import SignalReader, _uuid
from factorix.application.integration_access import Application, Grant, IntegrationAccess, Principal, Target
from factorix.modules.common import fetch_all
from factorix.platform.errors import AppError


class DashboardQuery(Contract):
    q: str = Field(default="", max_length=256)
    limit: int = Field(default=50, ge=1, le=200)
    cursor: str | None = Field(default=None, min_length=1, max_length=2048)


class Dashboard(Contract):
    id: str
    origin_id: str
    name: str
    revision: int
    published_at: Timestamp
    view_url: str
    requires_login: bool = True


class DashboardSource(Contract):
    point_id: str
    origin_id: str


_PUBLISHED = """
SELECT d.id, d.name, r.revision, r.published_at, r.document_json
  FROM dashboards d JOIN dashboard_revisions r ON r.dashboard_id=d.id AND r.revision=d.published_revision
 WHERE d.tenant_id=:tenant AND d.archived_at IS NULL AND d.published_revision IS NOT NULL
   AND r.document_json IS NOT NULL AND r.published_at IS NOT NULL
   AND (CAST(:ids AS uuid[]) IS NULL OR d.id=ANY(CAST(:ids AS uuid[])))
   AND (CAST(:after AS uuid) IS NULL OR d.id>:after)
   AND (:q='' OR strpos(lower(d.name),lower(:q))>0)
 ORDER BY d.id LIMIT :limit
"""


def _sources(raw: dict) -> list[dict] | None:
    """Only fixed direct bindings are eligible. Never infer access from a variable, key or formula."""
    document, issues = documents.validate_structure(raw)
    if document is None or documents.has_errors(issues) or document.get("variables"):
        return None
    for widget in document.get("widgets", []):
        # This widget reads installation-wide alarm counts rather than fixed
        # signal bindings, so dashboard grants cannot authorize its contents.
        if widget["type"] == "alarm_summary":
            return None
        options = widget["options"]
        if any(
            spec.type in {"resource_ref", "dashboard_ref"} and options.get(spec.key) is not None
            for spec in registry.WIDGET_TYPES[widget["type"]].all_options
        ):
            return None
    for item in document.get("objects", []):
        if item.get("action", {}).get("kind") not in {None, "none", "inspect", "trend"}:
            return None
    sources = {}
    for _, binding in documents.iter_bindings(document):
        src = binding["source"]
        if src["kind"] == "signal":
            point = UUID(src["signal_id"])
        elif src["kind"] == "model_field" and src.get("point_id"):
            point = UUID(src["point_id"])
        else:
            return None
        if point in sources and sources[point] != src:
            return None
        sources[point] = src
    return list(sources.values()) if len(sources) <= 200 else None


class DashboardReader:
    def __init__(self, session: AsyncSession, access: IntegrationAccess):
        self.session = session
        self.access = access
        self.signals = SignalReader(session, access)

    async def _authorized_sources(self, app, dependencies):
        signals = [UUID(s["signal_id"]) for s in dependencies if s["kind"] == "signal"]
        fields = {UUID(s["point_id"]): s for s in dependencies if s["kind"] == "model_field"}
        origins = {}
        if signals:
            if app and "signals.read" not in app.scope.permissions:
                return None
            rows = await self.signals._rows(app, "signals.read", ids=signals, count=len(signals))
            origins.update({r["id"]: r["origin_id"] for r in rows})
        if fields:
            if app and "models.read" not in app.scope.permissions:
                return None
            rows = await ModelReader(self.session, self.access)._read(
                app, "models.read", points=list(fields), count=len(fields))
            for row in rows:
                ref = fields[row["point_id"]]
                if str(row["model_id"]) == ref["model_id"] and str(row["field_id"]) == ref["field_id"]:
                    origins[row["point_id"]] = row["origin_id"]
        if len(origins) != len(dependencies):
            return None
        point_ids = [UUID(s.get("signal_id") or s["point_id"]) for s in dependencies]
        return [DashboardSource(point_id=str(point), origin_id=str(origins[point])) for point in point_ids]

    async def _visible(
        self, app: Application | None, *, ids: list[UUID] | None, q: str = "", after: UUID | None = None,
        count: int,
    ) -> list[tuple[Dashboard, list[DashboardSource]]]:
        if app and "dashboards.read" not in app.scope.permissions:
            raise AppError(403, "INTEGRATION_FORBIDDEN", "Application access denied.")
        if ids == []:
            return []
        visible = []
        while len(visible) < count:
            rows = await fetch_all(self.session, _PUBLISHED, {
                "tenant": self.access.tenant_id, "ids": ids, "q": q.strip(), "after": after, "limit": 50,
            })
            for row in rows:
                grant = Grant(self.access.installation_id, "dashboard", row["id"])
                if app and grant not in app.scope.grants:
                    continue
                dependencies = _sources(row["document_json"])
                if dependencies is None:
                    continue
                points = await self._authorized_sources(app, dependencies)
                if points is None:
                    continue
                if app and not Target(
                    grant, app.tenant_id, app.installation_id, active=True, shared=True, export_allowed=True,
                    published=True, dependencies_allowed=True,
                ).allowed_by(app, "dashboards.read"):
                    continue
                header = Dashboard(
                    id=str(row["id"]), origin_id=str(self.access.installation_id), name=row["name"],
                    revision=row["revision"], published_at=row["published_at"], view_url=f"/dashboards/{row['id']}",
                )
                visible.append((header, points))
                if len(visible) == count:
                    return visible
            if len(rows) < 50:
                break
            after = rows[-1]["id"]
        return visible

    async def search(
        self, principal: Principal, *, q: str = "", after: UUID | None = None, limit: int = 50,
    ) -> tuple[list[Dashboard], UUID | None]:
        if not 1 <= limit <= 200:
            raise AppError(422, "INVALID_LIMIT", "Page size must be between 1 and 200.")
        app = await self.access.revalidate(principal)
        ids = [grant.source_id for grant in app.scope.grants if grant.source_kind == "dashboard"]
        rows = await self._visible(app, ids=ids, q=q, after=after, count=limit + 1)
        await self.access.revalidate(principal)
        return [row[0] for row in rows[:limit]], UUID(rows[limit - 1][0].id) if len(rows) > limit else None

    async def _one(self, principal: Principal, dashboard_id: str) -> tuple[Dashboard, list[DashboardSource]] | None:
        app = await self.access.revalidate(principal)
        sid = _uuid(dashboard_id)
        rows = await self._visible(app, ids=[sid] if sid else [], count=1)
        await self.access.revalidate(principal)
        return rows[0] if rows else None

    async def metadata(self, principal: Principal, dashboard_id: str) -> Dashboard | None:
        row = await self._one(principal, dashboard_id)
        return row[0] if row else None

    async def sources(self, principal: Principal, dashboard_id: str) -> list[DashboardSource]:
        row = await self._one(principal, dashboard_id)
        if row is None:
            raise AppError(404, "NOT_AVAILABLE", "The requested resource is unavailable.")
        return row[1]

    async def grant_candidates(self, *, q: str = "", limit: int = 50, after: UUID | None = None) -> list[dict]:
        rows = await self._visible(None, ids=None, q=q, after=after, count=limit)
        return [{"cursor_id": str(item.id),
            "grant": Grant(self.access.installation_id, "dashboard", UUID(item.id)).to_dict(),
            "label": item.name, "path": item.name, "origin_name": str(self.access.installation_id),
            "permissions": ["dashboards.read"],
        } for item, _ in rows]

    async def grants_available(self, grants: frozenset[Grant]) -> bool:
        if not grants or any(g.source_kind != "dashboard" or g.origin_id != self.access.installation_id
                             or not g.valid_for(self.access.installation_id) for g in grants):
            return False
        rows = await self._visible(None, ids=[g.source_id for g in grants], count=len(grants))
        return {UUID(header.id) for header, _ in rows} == {g.source_id for g in grants}
