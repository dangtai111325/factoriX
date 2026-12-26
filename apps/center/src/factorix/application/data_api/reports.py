"""Read-only published report runs. Every disclosure rechecks all current contributors.

A run grant authorizes the authored artifact itself. It never grants its inputs.
Alarm journals and operational metrics lack per-contributor artifact proofs and are
therefore ineligible for external publication.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from uuid import UUID

from factorix.application.data_api.assets import AssetReader
from factorix.application.data_api.contracts_v1 import Contract
from factorix.application.data_api.model_reader import ModelReader
from factorix.application.data_api.signal_reader import SignalReader
from factorix.application.integration_access import Grant
from factorix.application.reports import catalog
from factorix.application.reports.contracts import Template
from factorix.modules.common import fetch_all, fetch_one
from factorix.platform.errors import AppError


class ReportSummary(Contract):
    id: UUID
    origin_id: UUID
    name: str
    template_revision: int
    version: int
    state: str
    start: datetime
    end: datetime
    timezone: str
    formats: list[str]


def unavailable():
    return AppError(404, "NOT_AVAILABLE", "The requested resource is unavailable.")


class ReportReader:
    def __init__(self, session, access):
        self.session, self.access = session, access

    async def _proof(self, row, app=None):
        """Fail closed for unknown evidence, stale revisions, or any hidden contributor."""
        try:
            snapshot = row["snapshot"]
            draft = Template.model_validate(snapshot["template"])
            bindings = draft.bindings()
            if not bindings or any(b.kind not in {"signal", "model_field"} for b in bindings):
                return None
            # Scope identifiers appear in PDF. Require independent access to each below.
            ctx = catalog.Access(
                self.access.tenant_id, self.access.tenant_id, self.access.installation_id, "", frozenset()
            )
            sources = await catalog.resolve(self.session, ctx, draft)
            if not sources or catalog.fingerprint(sources) != snapshot["proof"]:
                return None
            if app is not None:
                if "history.read" not in app.scope.permissions:
                    return None
                signals = {b.source_id for b in bindings if b.kind == "signal"}
                fields = {b.source_id for b in bindings if b.kind == "model_field"}
                if signals:
                    allowed = await SignalReader(self.session, self.access)._rows(
                        app, "history.read", ids=list(signals), count=len(signals)
                    )
                    if {r["id"] for r in allowed} != signals:
                        return None
                if fields:
                    allowed = await ModelReader(self.session, self.access)._read(
                        app, "history.read", points=list(fields), count=len(fields)
                    )
                    if {
                        r["point_id"]
                        for r in allowed
                        if not r.get("offline_redacted") and not r.get("aggregate_projection")
                    } != fields:
                        return None
                scope = draft.scope
                if not set(scope.origin_ids) <= {r["origin_id"] for r in sources.values()}:
                    return None
                assets = set(scope.factory_ids + scope.area_ids + scope.line_ids + scope.equipment_ids)
                if assets:
                    if "assets.read" not in app.scope.permissions:
                        return None
                    visible = await AssetReader(self.session, self.access)._rows(
                        app, ids=list(assets), count=len(assets)
                    )
                    if {r["id"] for r in visible} != assets:
                        return None
                models = set(scope.model_ids)
                if models:
                    if "models.read" not in app.scope.permissions:
                        return None
                    visible = await ModelReader(self.session, self.access)._read(
                        app, "models.read", models=list(models), count=200, group_models=True
                    )
                    if {
                        r["model_id"]
                        for r in visible
                        if not r.get("offline_redacted") and not r.get("aggregate_projection")
                    } != models:
                        return None
            return draft
        except (AppError, KeyError, TypeError, ValueError):
            return None

    async def _rows(self, *, ids=None, after=None, q="", limit=50):
        return await fetch_all(
            self.session,
            """
            SELECT id,template_name,template_revision,version,status, snapshot
            FROM report_runs WHERE tenant_id=:tenant AND status IN ('COMPLETED','PARTIAL')
              AND (CAST(:ids AS uuid[]) IS NULL OR id=ANY(CAST(:ids AS uuid[])))
              AND (CAST(:after AS uuid) IS NULL OR id>:after)
              AND (:q='' OR strpos(lower(template_name),lower(:q))>0)
            ORDER BY id LIMIT :limit
        """,
            dict(tenant=self.access.tenant_id, ids=ids, after=after, q=q.strip(), limit=limit),
        )

    async def _artifacts(self, rid):
        return await fetch_all(
            self.session,
            """
            SELECT format FROM report_artifacts WHERE tenant_id=:tenant AND run_id=:id AND expires_at>now()
            ORDER BY format
        """,
            dict(tenant=self.access.tenant_id, id=rid),
        )

    async def _visible(self, row, app):
        if app is not None:
            grant = Grant(self.access.installation_id, "report", row["id"])
            if "reports.read" not in app.scope.permissions or grant not in app.scope.grants:
                return None
        draft = await self._proof(row, app)
        if draft is None:
            return None
        window = row["snapshot"]["range"]
        artifacts = await self._artifacts(row["id"])
        formats = [r["format"] for r in artifacts if r["format"] in {"pdf", "csv"}]
        if not formats:
            return None
        return ReportSummary(
            id=row["id"],
            origin_id=self.access.installation_id,
            name=row["template_name"],
            template_revision=row["template_revision"],
            version=row["version"],
            state=row["status"],
            start=window["from"],
            end=window["to"],
            timezone=window["timezone"],
            formats=formats if app is None or "reports.download" in app.scope.permissions else [],
        )

    async def search(self, principal, *, q="", after=None, limit=50):
        if not 1 <= limit <= 200:
            raise AppError(422, "INVALID_LIMIT", "Invalid report page size.")
        app = await self.access.revalidate(principal)
        if "reports.read" not in app.scope.permissions:
            raise AppError(403, "INTEGRATION_FORBIDDEN", "Application access denied.")
        ids = [
            g.source_id
            for g in app.scope.grants
            if g.source_kind == "report" and g.origin_id == self.access.installation_id
        ]
        if not ids:
            return [], None
        found = []
        while len(found) <= limit:
            rows = await self._rows(ids=ids, after=after, q=q, limit=50)
            for row in rows:
                item = await self._visible(row, app)
                if item:
                    found.append(item)
                    if len(found) > limit:
                        break
            if len(found) > limit or len(rows) < 50:
                break
            after = rows[-1]["id"]
        await self.access.revalidate(principal)
        return found[:limit], found[limit - 1].id if len(found) > limit else None

    async def _one(self, principal, rid):
        app = await self.access.revalidate(principal)
        if "reports.read" not in app.scope.permissions:
            raise AppError(403, "INTEGRATION_FORBIDDEN", "Application access denied.")
        if Grant(self.access.installation_id, "report", rid) not in app.scope.grants:
            raise unavailable()
        rows = await self._rows(ids=[rid], limit=1)
        item = await self._visible(rows[0], app) if rows else None
        await self.access.revalidate(principal)
        if not item:
            raise unavailable()
        return item

    async def metadata(self, principal, rid):
        return await self._one(principal, rid)

    async def download(self, principal, rid, fmt):
        if fmt not in {"pdf", "csv"}:
            raise unavailable()
        app = await self.access.revalidate(principal)
        if "reports.download" not in app.scope.permissions:
            raise AppError(403, "INTEGRATION_FORBIDDEN", "Application access denied.")
        item = await self._one(principal, rid)
        if fmt not in item.formats:
            raise unavailable()
        artifact = await fetch_one(
            self.session,
            """
            SELECT content,sha256 FROM report_artifacts
            WHERE tenant_id=:tenant AND run_id=:id AND format=:fmt AND expires_at>now()
        """,
            dict(tenant=self.access.tenant_id, id=rid, fmt=fmt),
        )
        if not artifact:
            raise unavailable()
        content = bytes(artifact["content"])
        if hashlib.sha256(content).hexdigest() != artifact["sha256"]:
            raise AppError(503, "ARTIFACT_DAMAGED", "The report artifact is unavailable.")
        # Check again after reading bytes, including key and all contributor permissions.
        app = await self.access.revalidate(principal)
        if "reports.download" not in app.scope.permissions or fmt not in (await self._one(principal, rid)).formats:
            raise unavailable()
        return content

    async def grant_candidates(self, *, q="", limit=50, after=None):
        found = []
        while len(found) < limit:
            rows = await self._rows(after=after, q=q, limit=50)
            for row in rows:
                item = await self._visible(row, None)
                if item:
                    found.append(
                        {
                            "cursor_id": str(item.id),
                            "grant": Grant(self.access.installation_id, "report", item.id).to_dict(),
                            "label": item.name,
                            "path": f"v{item.version} · {item.start.isoformat()}",
                            "origin_name": str(item.origin_id),
                            "permissions": ["reports.read", "reports.download"],
                        }
                    )
                    if len(found) >= limit:
                        break
            if len(rows) < 50:
                break
            after = rows[-1]["id"]
        return found

    async def grants_available(self, grants):
        if not grants or any(
            g.source_kind != "report"
            or g.origin_id != self.access.installation_id
            or not g.valid_for(self.access.installation_id)
            for g in grants
        ):
            return False
        rows = await self._rows(ids=[g.source_id for g in grants], limit=len(grants))
        if {r["id"] for r in rows} != {g.source_id for g in grants}:
            return False
        return all([await self._visible(r, None) is not None for r in rows])
