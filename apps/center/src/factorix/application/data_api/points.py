"""Single projected batch for REST, Explorer and the external live feed."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.data_api.contracts_v1 import LatestBatch, LatestBatchRequest, PointMetadata
from factorix.application.data_api.model_reader import ModelReader
from factorix.application.data_api.signal_reader import SignalReader
from factorix.application.integration_access import IntegrationAccess, Principal
from factorix.platform.errors import AppError


class PointReader:
    def __init__(self, session: AsyncSession, access: IntegrationAccess):
        self.access = access
        self.signals = SignalReader(session, access)
        self.models = ModelReader(session, access)

    async def latest(self, principal: Principal, request: LatestBatchRequest) -> LatestBatch:
        app = await self.access.revalidate(principal)
        if "values.read" not in app.scope.permissions:
            raise AppError(403, "INTEGRATION_FORBIDDEN", "Application access denied.")
        kinds = {grant.source_kind for grant in app.scope.grants}
        # One application snapshot for this batch. Readers still fence source visibility
        # and epochs around provider I/O. Recheck the credential before exposing any rows.
        batches = []
        if kinds & {"signal", "asset"}:
            batches.append(await self.signals._project_latest(app, request))
        if kinds & {"model", "model_field"}:
            batches.append(await self.models._project_latest(app, request))
        await self.access.revalidate(principal)
        if len(batches) == 1:
            return batches[0]
        # Select only unambiguous IDs, preserving duplicates and caller order.
        by_id = [{item.point_id: item for item in batch.items if item.status == "OK"} for batch in batches]
        visible = {}
        for point_id in dict.fromkeys(request.point_ids):
            found = [values[point_id] for values in by_id if point_id in values]
            if len(found) == 1:
                visible[point_id] = found[0]
        return LatestBatch.from_visible(request, visible)

    async def metadata(self, principal: Principal, point_id: str) -> PointMetadata | None:
        app = await self.access.revalidate(principal)
        items = []
        if "signals.read" in app.scope.permissions:
            items.append(await self.signals.metadata(principal, point_id))
        if "models.read" in app.scope.permissions:
            items.append(await self.models.point_metadata(principal, point_id))
        if not items:
            raise AppError(403, "INTEGRATION_FORBIDDEN", "Application access denied.")
        await self.access.revalidate(principal)
        available = [item for item in items if item is not None]
        return available[0] if len(available) == 1 else None

    async def search(self, principal: Principal, *, q: str = "", origin_id: UUID | None = None,
                     asset_id: UUID | None = None, source_type: str | None = None,
                     after: UUID | None = None, limit: int = 50) -> tuple[list[PointMetadata], UUID | None]:
        app = await self.access.revalidate(principal)
        searches = []
        options = dict(q=q, origin_id=origin_id, after=after, limit=limit)
        if source_type in {None, "signal"} and "signals.read" in app.scope.permissions:
            searches.append(await self.signals.search(principal, asset_id=asset_id, **options))
        if source_type in {None, "model_field"} and asset_id is None and "models.read" in app.scope.permissions:
            searches.append(await self.models.points(principal, **options))
        if not searches:
            raise AppError(403, "INTEGRATION_FORBIDDEN", "Application access denied.")
        await self.access.revalidate(principal)
        rows = sorted((row for items, _ in searches for row in items), key=lambda item: item.id)
        if len({item.id for item in rows}) != len(rows):
            raise AppError(409, "POINT_ID_CONFLICT", "Multiple sources have the same point identifier.")
        more = len(rows) > limit or any(cursor for _, cursor in searches)
        return rows[:limit], UUID(rows[limit-1].id) if more else None
