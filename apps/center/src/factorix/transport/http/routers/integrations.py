"""Administrative application credentials and an in-process, read-only Data API preview."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timezone
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import Depends, Query, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.data_api.assets import AssetReader
from factorix.application.data_api.dashboards import DashboardReader
from factorix.application.data_api.model_publication import set_model_publication
from factorix.application.data_api.model_reader import ModelReader
from factorix.application.data_api.reports import ReportReader
from factorix.application.data_api.signal_reader import SignalReader
from factorix.application.integration_access import Application, IntegrationAccess, Principal, Scope
from factorix.application.integration_access.postgres import access_for_admin
from factorix.application.replication.export_withdrawal import Withdrawal, recipient
from factorix.application.replication.external_export import list_owner_grants, set_owner_grant, set_signal_grants
from factorix.modules.common import audit
from factorix.platform.errors import AppError
from factorix.platform.http import correlation_id
from factorix.platform.permissions import ADMINISTRATOR
from factorix.transport.http import data_api_v1
from factorix.transport.http.deps import _commit_now, _ids, admin, db_session
from factorix.transport.http.integration_transport import require_protected_transport
from factorix.transport.http.routing import RouteTable

router = RouteTable()
_BASE = "/api/v1/integrations"
_APPS = _BASE + "/applications"
_APP = _APPS + "/{application_id}"
_KEYS = _APP + "/keys"
_SIGNAL_PERMISSIONS = {"signals.read", "values.read", "history.read","alarms.read"}


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ScopeInput(_Input):
    permissions: list[str] = Field(min_length=1, max_length=16)
    grants: list[dict[str, Any]] = Field(min_length=1, max_length=1000)


class KeyInput(_Input):
    expires_at: AwareDatetime


class ApplicationInput(KeyInput):
    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=2000)
    scope: ScopeInput


class RevisionInput(_Input):
    scope_revision: int = Field(strict=True, ge=1)


class ScopeUpdate(RevisionInput):
    scope: ScopeInput


class EnabledUpdate(RevisionInput):
    enabled: StrictBool


class ExportUpdate(_Input):
    enabled: StrictBool
    peer_installation_id: UUID
    origin_epoch: int = Field(strict=True, ge=1)
    policy_revision: int = Field(strict=True, ge=1)


class SignalBatchUpdate(ExportUpdate):
    signal_ids: list[UUID] = Field(min_length=1, max_length=100)


class FieldExportUpdate(ExportUpdate):
    expected_schema_revision: int = Field(strict=True, ge=0)


class PublicationUpdate(_Input):
    expected_revision: int = Field(strict=True, ge=0)
    enabled: StrictBool
    allow_aggregate_only: StrictBool = False


class PreviewInput(_Input):
    application_id: UUID
    method: Literal["GET", "POST"]
    path: str = Field(min_length=1, max_length=256, pattern=r"^/[a-z0-9._/-]+$")
    query: dict[str, str] = Field(default_factory=dict, max_length=16)
    body: dict[str, Any] | None = None


@dataclass(frozen=True)
class _Admin:
    session: AsyncSession
    access: IntegrationAccess
    actor: UUID
    correlation: str
    request: Request

    async def application(self, application_id: UUID, revision: int | None = None) -> Application:
        app = await self.access.repository.get_application_for_update(application_id)
        if (
            app is None or app.id != application_id or app.tenant_id != self.access.tenant_id
            or app.installation_id != self.access.installation_id
        ):
            raise AppError(404, "APPLICATION_NOT_FOUND", "Application not found.")
        if revision is not None and app.scope_revision != revision:
            raise AppError(409, "INTEGRATION_CONFLICT", "Application changed. Reload before retrying.")
        return app

    async def validate(self, scope: Scope) -> None:
        available = set()
        for grant in scope.grants:
            if grant.source_kind == "asset":
                available.update(("assets.read", "monitoring.read"))
            if grant.source_kind == "dashboard":
                available.add("dashboards.read")
            if grant.source_kind == "report":
                available.update(("reports.read", "reports.download"))
            if grant.source_kind in {"model", "model_field"}:
                available.add("models.read")
                available.update(("values.read", "history.read","alarms.read"))
            if grant.source_kind == "signal" or (grant.source_kind == "asset" and grant.include_descendants):
                available.update(_SIGNAL_PERMISSIONS)
        if not scope.permissions <= available:
            raise AppError(422, "INVALID_INTEGRATION_SCOPE", "Unsupported integration permission.")
        readers = {"signal": SignalReader, "asset": AssetReader, "dashboard": DashboardReader,
                   "model": ModelReader, "model_field": ModelReader, "report": ReportReader}
        if any(grant.source_kind not in readers for grant in scope.grants):
            raise AppError(422, "INVALID_INTEGRATION_SCOPE", "Unsupported source kind.")
        for kind, reader in readers.items():
            grants = frozenset(g for g in scope.grants if g.source_kind == kind)
            if grants and not await reader(self.session, self.access).grants_available(grants):
                raise AppError(422, "INVALID_INTEGRATION_SCOPE", "One or more sources are unavailable.")

    async def summary(self, app: Application) -> dict:
        keys = await self.access.repository.list_credentials(app.id)
        return {
            "id": app.id, "name": app.name, "description": app.description, "enabled": app.enabled,
            "scope_revision": app.scope_revision, "scope": app.scope.to_dict(),
            "credentials": [
                {"id": key.id, "prefix": key.prefix, "issued_at": key.issued_at, "expires_at": key.expires_at,
                 "revoked_at": key.revoked_at, "last_used_at": key.last_used_at}
                for key in keys if key.application_id == app.id
            ],
        }

    @asynccontextmanager
    async def mutation(
        self, operation: str, entity_id: UUID | None = None, *, entity_type: str = "integration_application",
    ) -> AsyncIterator[dict]:
        """Retain a failed attempt only after rolling back the operation's writes."""
        context = dict(
            tenant_id=self.access.tenant_id, actor_id=self.actor, entity_type=entity_type,
            correlation_id=self.correlation,
        )
        result: dict[str, Any] = {}
        try:
            async with self.session.begin_nested():
                yield result
        except AppError as exc:
            await audit(
                self.session, **context, entity_id=entity_id, event_type=operation + "_FAILED",
                before=None, after={"status": exc.status, "code": exc.code},
            )
            await _commit_now(self.session)
            raise
        await audit(
            self.session, **context, entity_id=entity_id or result.pop("application_id"),
            event_type=operation, before=result.pop("before", None), after=result,
        )


async def _management(
    request: Request, response: Response,
    principal: dict[str, Any] = Depends(admin),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> _Admin:
    if principal.get("role") != ADMINISTRATOR or principal.get("is_admin") is not True:
        raise AppError(403, "ADMIN_REQUIRED", "Administrator access required.")
    tenant_id, actor = _ids(principal)
    access = await access_for_admin(session, tenant_id)
    response.headers["Cache-Control"] = "private, no-store"
    # The request correlation header is client-controlled. Persist IDs only.
    try:
        cid = str(UUID(correlation_id(request)))
    except ValueError:
        cid = uuid4().hex
    return _Admin(session, access, actor, cid, request)


Management = Annotated[_Admin, Depends(_management, scope="function")]


@router.get(_APPS)
async def list_applications(ctx: Management) -> dict:
    apps = await ctx.access.repository.list_applications()
    return {"items": [await ctx.summary(app) for app in apps]}


class CatalogQuery(_Input):
    q: str = Field(default="", max_length=256)
    limit: int = Field(default=50, ge=1, le=200)
    cursor: str | None = Field(default=None, min_length=1, max_length=2048)


class GrantQuery(CatalogQuery):
    point_id: UUID | None = None
    kind: Literal["signal", "asset", "model", "model_field", "dashboard", "report"] = "signal"


async def _options(ctx: Management, args: CatalogQuery, kind: str, *, owner: bool) -> dict:
    from factorix.transport.http.data_api_v1 import paging

    snapshot = await paging.catalog_snapshot(ctx.session, ctx.access.tenant_id)
    binding = paging.admin_context(ctx.access.tenant_id, ctx.access.installation_id, ctx.actor, kind, owner,
                                   args.q.strip(), args.limit, snapshot)
    after = paging.decode(args.cursor, binding) if args.cursor else None
    params = dict(q=args.q.strip(), limit=args.limit + 1, after=after)
    if owner:
        rows = await list_owner_grants(ctx.session, tenant_id=ctx.access.tenant_id, kind=kind, **params)
        key = f"{kind}_id"
    else:
        reader = {"asset": AssetReader, "signal": SignalReader, "dashboard": DashboardReader,
                  "model": ModelReader, "model_field": ModelReader, "report": ReportReader}[kind](ctx.session, ctx.access)
        if kind in {"model", "model_field"}:
            params["kind"] = kind
        rows = await reader.grant_candidates(**params)
        key = "cursor_id"
    cursor = None
    if len(rows) > args.limit:
        cursor = paging.encode(UUID(rows[args.limit - 1][key]), binding)
    return {"items": [{k: v for k, v in row.items() if k != "cursor_id"} for row in rows[:args.limit]],
            "next_cursor": cursor}


@router.get(_BASE + "/grants")
async def grant_candidates(ctx: Management, args: Annotated[GrantQuery, Query()]) -> dict:
    if args.point_id is None:
        return await _options(ctx, args, args.kind, owner=False)
    # Resolve the serving point through the same export-policy filter as the picker.
    # A missing, stale or private point must never fall back to searching by name.
    if args.kind not in {"signal", "model_field"} or args.q.strip() or args.cursor:
        raise AppError(422, "INVALID_POINT_FILTER", "Use an exact point filter with signals or model fields only.")
    reader = SignalReader if args.kind == "signal" else ModelReader
    rows = await reader(ctx.session, ctx.access).grant_candidates(point_id=args.point_id, limit=1)
    return {"items": [{k: v for k, v in row.items() if k != "cursor_id"} for row in rows], "next_cursor": None}


@router.get(_BASE + "/external-exports")
async def owner_grants(ctx: Management, args: Annotated[CatalogQuery, Query()]) -> dict:
    return await _options(ctx, args, "signal", owner=True)


@router.get(_BASE + "/external-exports/assets")
async def owner_asset_grants(ctx: Management, args: Annotated[CatalogQuery, Query()]) -> dict:
    return await _options(ctx, args, "asset", owner=True)


@router.get(_BASE + "/external-exports/model-fields")
async def owner_field_grants(ctx: Management, args: Annotated[CatalogQuery, Query()]) -> dict:
    return await _options(ctx, args, "model_field", owner=True)


@router.get(_BASE + "/model-publications")
async def publications(ctx: Management, q: str = Query("", max_length=256),
                       limit: int = Query(50, ge=1, le=200)) -> dict:
    return {"items": await ModelReader(ctx.session, ctx.access).publication_candidates(q=q.strip(), limit=limit)}


@router.put(_BASE + "/model-publications/{model_id}/{field_id}")
async def publish(model_id: UUID, field_id: UUID, body: PublicationUpdate, ctx: Management) -> dict:
    async with ctx.mutation("INTEGRATION_PUBLICATION_CHANGED", field_id, entity_type="model_field") as event:
        require_protected_transport(ctx.request)
        result = await set_model_publication(ctx.session, tenant_id=ctx.access.tenant_id, model_id=model_id,
                                             field_id=field_id, **body.model_dump())
        event.update(model_id=str(model_id), enabled=body.enabled, schema_revision=body.expected_revision,
                     allow_aggregate_only=body.allow_aggregate_only)
        return result


async def _change_owner_grant(kind: str, source_id: UUID, body: ExportUpdate, ctx: Management) -> dict:
    async with ctx.mutation("INTEGRATION_EXPORT_CHANGED", source_id, entity_type=kind) as event:
        require_protected_transport(ctx.request)
        result = await set_owner_grant(
            ctx.session, tenant_id=ctx.access.tenant_id, **{f"{kind}_id": source_id}, enabled=body.enabled,
            expected_schema_revision=body.expected_schema_revision if isinstance(body, FieldExportUpdate) else None,
            expected_peer_installation_id=body.peer_installation_id, expected_origin_epoch=body.origin_epoch,
            expected_policy_revision=body.policy_revision,
        )
        event.update(result)
        if body.enabled or result["catalog_revision"] is None:
            return result
        target = await recipient(ctx.session, ctx.access.tenant_id, body.peer_installation_id)
    await _commit_now(ctx.session)
    notice = Withdrawal(source_kind=kind, source_id=source_id, origin_epoch=body.origin_epoch,
                        catalog_revision=result["catalog_revision"])
    result["center_confirmed"] = await target.notify(notice) if target else False
    return result


@router.post(_BASE + "/external-exports/signals/batch")
async def update_signal_exports(body: SignalBatchUpdate, ctx: Management) -> dict:
    async with ctx.mutation("INTEGRATION_EXPORT_CHANGED", body.peer_installation_id, entity_type="signal_batch") as event:
        require_protected_transport(ctx.request)
        result = await set_signal_grants(ctx.session, tenant_id=ctx.access.tenant_id, **body.model_dump())
        event.update(result)
        if body.enabled:
            return result
        target = await recipient(ctx.session, ctx.access.tenant_id, body.peer_installation_id)
    await _commit_now(ctx.session)
    notice = Withdrawal(source_kind="signal", source_id=body.signal_ids[0], additional_signal_ids=body.signal_ids[1:],
                        origin_epoch=body.origin_epoch, catalog_revision=result["catalog_revision"])
    result["center_confirmed"] = await target.notify(notice) if target else False
    return result


@router.put(_BASE + "/external-exports/assets/{asset_id}")
async def update_owner_asset_grant(asset_id: UUID, body: ExportUpdate, ctx: Management) -> dict:
    return await _change_owner_grant("asset", asset_id, body, ctx)


@router.put(_BASE + "/external-exports/model-fields/{model_field_id}")
async def update_owner_field(model_field_id: UUID, body: FieldExportUpdate, ctx: Management) -> dict:
    return await _change_owner_grant("model_field", model_field_id, body, ctx)


@router.put(_BASE + "/external-exports/{signal_id}")
async def update_owner_grant(signal_id: UUID, body: ExportUpdate, ctx: Management) -> dict:
    return await _change_owner_grant("signal", signal_id, body, ctx)


@router.post(_APPS)
async def create_application(body: ApplicationInput, ctx: Management) -> dict:
    async with ctx.mutation("INTEGRATION_APPLICATION_CREATED") as event:
        require_protected_transport(ctx.request)
        scope = Scope.from_dict(body.scope.model_dump())
        await ctx.validate(scope)
        key = await ctx.access.create(body.name, scope, body.expires_at, body.description)
        app = await ctx.application(key.application_id)
        event.update(application_id=app.id, scope_revision=app.scope_revision, key_id=key.key_id)
        return {"application": await ctx.summary(app), "token": key.token}


@router.put(_APP + "/scope")
async def update_scope(application_id: UUID, body: ScopeUpdate, ctx: Management) -> dict:
    async with ctx.mutation("INTEGRATION_SCOPE_UPDATED", application_id) as event:
        previous = await ctx.application(application_id, body.scope_revision)
        scope = Scope.from_dict(body.scope.model_dump())
        await ctx.validate(scope)
        app = await ctx.access.change_scope(application_id, scope)
        event.update(before={"scope_revision": previous.scope_revision}, scope_revision=app.scope_revision)
        return await ctx.summary(app)


@router.put(_APP + "/enabled")
async def set_enabled(application_id: UUID, body: EnabledUpdate, ctx: Management) -> dict:
    async with ctx.mutation("INTEGRATION_APPLICATION_STATE", application_id) as event:
        previous = await ctx.application(application_id, body.scope_revision)
        if body.enabled:
            await ctx.validate(previous.scope)
        app = await ctx.access.set_enabled(application_id, body.enabled)
        event.update(before={"enabled": previous.enabled, "scope_revision": previous.scope_revision},
                     enabled=app.enabled, scope_revision=app.scope_revision)
        return await ctx.summary(app)


async def _issue(ctx: _Admin, application_id: UUID, body: KeyInput, previous_key: UUID | None = None) -> dict:
    operation = "INTEGRATION_KEY_ISSUED" if previous_key is None else "INTEGRATION_KEY_ROTATED"
    async with ctx.mutation(operation, application_id) as event:
        require_protected_transport(ctx.request)
        app = await ctx.application(application_id)
        await ctx.validate(app.scope)
        if previous_key is None:
            key = await ctx.access.issue(application_id, body.expires_at)
        else:
            key = await ctx.access.rotate(application_id, previous_key, body.expires_at)
            event["before"] = {"key_id": previous_key}
        event.update(key_id=key.key_id, scope_revision=app.scope_revision)
        return {"application": await ctx.summary(app), "token": key.token}


@router.post(_KEYS)
async def issue_key(application_id: UUID, body: KeyInput, ctx: Management) -> dict:
    return await _issue(ctx, application_id, body)


@router.post(_KEYS + "/{key_id}/rotate")
async def rotate_key(application_id: UUID, key_id: UUID, body: KeyInput, ctx: Management) -> dict:
    return await _issue(ctx, application_id, body, key_id)


@router.post(_KEYS + "/{key_id}/revoke")
async def revoke_key(application_id: UUID, key_id: UUID, body: _Input, ctx: Management) -> dict:
    async with ctx.mutation("INTEGRATION_KEY_REVOKED", application_id) as event:
        app = await ctx.application(application_id)
        await ctx.access.revoke(application_id, key_id)
        event.update(key_id=key_id, scope_revision=app.scope_revision)
        return await ctx.summary(app)


@router.get(_BASE + "/explorer/info")
async def explorer_info(ctx: Management) -> dict:
    info = data_api_v1.public_info(ctx.access.repository.role)
    info["management_capabilities"] = ["outputs.manage", "deliveries.read"]
    if ctx.access.repository.role == "EDGE":
        info["management_capabilities"].append("model_result.manage")
    return info


@router.get(_BASE + "/explorer/openapi.json")
async def explorer_schema(ctx: Management) -> dict:
    return data_api_v1.public_schema()


@router.post(_BASE + "/explorer/query")
async def explorer_query(body: PreviewInput, ctx: Management) -> dict:
    """Delegate only to the public contract using an existing, active credential's identity."""
    access = ctx.access
    app = await access.repository.get_application(body.application_id)
    if (
        app is None or app.id != body.application_id or not app.enabled
        or app.tenant_id != access.tenant_id or app.installation_id != access.installation_id
    ):
        raise AppError(403, "INTEGRATION_FORBIDDEN", "Application unavailable.")
    now = access.clock().astimezone(timezone.utc)
    for key in await access.repository.list_credentials(app.id):
        if key.application_id == app.id and key.revoked_at is None and key.issued_at <= now < key.expires_at:
            principal = Principal(app.id, key.id, app.tenant_id, app.installation_id, app.scope_revision)
            await access.revalidate(principal)
            result = await data_api_v1.preview(
                ctx.session, access, principal, body.method, body.path, body.query, body.body,
            )
            await access.revalidate(principal)
            return result
    raise AppError(403, "INTEGRATION_FORBIDDEN", "Application requires an active key.")
