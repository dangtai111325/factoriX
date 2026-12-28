"""External read-only FastAPI subapplication and in-process Explorer dispatcher."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, Literal, get_type_hints
from contextlib import asynccontextmanager
from starlette.routing import compile_path
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Security
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.exceptions import HTTPException as StarletteHTTPException

from factorix.application.data_api.alarms import AlarmHistoryItem,AlarmItem,AlarmReader
from factorix.application.data_api.assets import (
    Asset, AssetQuery, AssetReader, AssetRelation, AssetType, Origin, OriginQuery,
)
from factorix.application.data_api.contracts_v1 import (
    ErrorResponse, LatestBatch, LatestBatchRequest, LatestValue, Page, PointMetadata,
)
from factorix.application.data_api.dashboards import Dashboard, DashboardQuery, DashboardReader, DashboardSource
from factorix.application.data_api.model_contracts import ModelSummary, ModelField, ModelSchema, ModelEvaluation
from factorix.application.data_api.model_reader import ModelReader
from factorix.application.data_api.monitoring import (
    MonitoringQuery, MonitoringPageQuery, MonitoringReader, EdgeStatus, ConnectionStatus,
    SystemHealth, Statistics, StorageStatus, SyncStatus,
)
from factorix.application.data_api.points import PointReader
from factorix.application.data_api.history import HistoryReader, HistoryRequest, HistoryResponse
from factorix.application.data_api.history_contracts import (
    MAX_BYTES, MAX_LIMIT, MAX_ROWS, MAX_SERIES, MAX_WINDOW, AggregateRequest, AggregateResponse,
    DetailedAggregateResponse,
    HistoryAvailability, HistoryQuery, HistorySeries,
)
from factorix.application.data_api.signal_reader import SignalReader
from factorix.application.data_api.reports import ReportReader, ReportSummary
from factorix.application.integration_access.contracts import Principal
from factorix.application.integration_access.postgres import access_for_key
from factorix.application.integration_access.service import IntegrationAccess, token_key_id
from factorix.platform.errors import AppError
from factorix.transport.http.deps import db_session
from factorix.transport.http.integration_transport import require_protected_transport

from . import admission, paging
from .stream import STREAM_LIMITS, integration_stream


class Info(BaseModel):
    version: Literal["v1"] = "v1"
    role: Literal["EDGE", "CENTER"]
    capabilities: list[str]
    limits: dict[str, int]
    write: Literal[False] = False


class ListQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: str = Field(default="", max_length=256)
    origin_id: UUID | None = None
    asset_id: UUID | None = None
    source_type: Literal["signal", "model_field"] | None = None
    sort: Literal["id"] = "id"
    limit: int = Field(default=50, ge=1, le=200)
    cursor: str | None = Field(default=None, min_length=1, max_length=2048)


class SignalQuery(ListQuery):
    source_type: Literal["signal"] = "signal"


class ReportQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: str = Field(default="", max_length=256)
    limit: int = Field(default=50, ge=1, le=200)
    cursor: str | None = Field(default=None, min_length=1, max_length=2048)


class ReportDownloadQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: Literal["pdf", "csv"] = "pdf"


class ModelQuery(OriginQuery):
    q: str = Field(default="", max_length=256)
    origin_id: UUID | None = None


def public_info(role: str) -> dict:
    return Info(role=role, capabilities=["assets.read", "signals.read", "values.read", "history.read",
                                         "models.read", "dashboards.read", "monitoring.read", "alarms.read", "reports.read", "reports.download"],
                limits={**admission.limits(), **STREAM_LIMITS, "page_default": 50, "page_max": 200, "latest_batch_max": 200,
                        "history_series_max": MAX_SERIES, "history_limit_max": MAX_LIMIT,
                        "history_rows_max": MAX_ROWS, "history_days_max": MAX_WINDOW.days}).model_dump()


_REQUEST_HEADERS = {
    "X-Request-ID": {
        "description": "Server request identifier. Matches request_id in an error response.",
        "schema": {"type": "string", "format": "uuid"},
    }
}


def _error_contract(code: int) -> dict[str, Any]:
    headers = dict(_REQUEST_HEADERS)
    if code in (429, 503):
        headers["Retry-After"] = {
            "description": "Minimum delay in seconds before a retry. Check error.retryable and bound the retry count.",
            "schema": {"type": "integer", "minimum": 0},
        }
    if code == 401:
        headers["WWW-Authenticate"] = {"schema": {"type": "string", "const": "Bearer"}}
    return {"model": ErrorResponse, "headers": headers}


public_api = FastAPI(
    title="FactoriX Data API", version="1.0.0", docs_url=None, redoc_url=None,
    description=(
        "The v1 Latest batch schema is closed. Check each status before using values. "
        "A new response field requires compatibility review for clients enforcing that schema."
    ),
    openapi_url=None, redirect_slashes=False,
    servers=[{"url": "/api/integration/v1"}],
    responses={
        200: {"headers": _REQUEST_HEADERS},
        **{code: _error_contract(code) for code in (401, 403, 404, 409, 413, 422, 429, 500, 503)},
    },
)


def public_schema() -> dict:
    return public_api.openapi()


def _not_found() -> AppError:
    return AppError(404, "NOT_AVAILABLE", "The requested resource is unavailable.")


def _invalid() -> AppError:
    return AppError(422, "INVALID_REQUEST", "Invalid request parameters or body.")


def _error_response(request: Request, exc: AppError) -> JSONResponse:
    request_id = getattr(request.state, "data_api_request_id", None) or str(uuid4())
    details = {"code": exc.code, "message": exc.message, "retryable": exc.retryable}
    # Do not echo raw inputs, validation contexts, internal exception text, URLs or credentials.
    headers = {"X-Request-ID": request_id, "Cache-Control": "private, no-store"}
    if exc.status in (429, 503):
        headers["Retry-After"] = str(exc.extra.get("retry_after_seconds", 1))
    if exc.status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse({"error": details, "request_id": request_id}, status_code=exc.status, headers=headers)


public_api.add_middleware(admission.ReadGuard, error_response=_error_response)


@public_api.middleware("http")
async def response_headers(request: Request, call_next):
    request.state.data_api_request_id = str(uuid4())
    try:
        require_protected_transport(request)
    except AppError as exc:
        return _error_response(request, exc)
    if len(request.query_params.multi_items()) != len(request.query_params):
        return _error_response(request, _invalid())
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.data_api_request_id
    response.headers["Cache-Control"] = "private, no-store"
    return response


@public_api.exception_handler(AppError)
async def app_error(request: Request, exc: AppError):
    return _error_response(request, exc)


@public_api.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError):
    return _error_response(request, _invalid())


@public_api.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: HTTPException):
    if exc.status_code == 404:
        return _error_response(request, _not_found())
    return _error_response(request, AppError(exc.status_code, "HTTP_ERROR", "The requested operation is unavailable."))


@public_api.exception_handler(SQLAlchemyError)
async def provider_error(request: Request, exc: SQLAlchemyError):
    return _error_response(request, AppError(503, "PROVIDER_UNAVAILABLE", "The data provider is unavailable.", retryable=True))


@public_api.exception_handler(Exception)
async def internal_error(request: Request, exc: Exception):
    return _error_response(request, AppError(500, "INTERNAL_ERROR", "The request could not be completed."))


@dataclass(frozen=True)
class Context:
    session: AsyncSession
    access: IntegrationAccess
    principal: Principal


_bearer = HTTPBearer(auto_error=False, scheme_name="ApplicationBearer", description="External application credential.")


async def authenticated(request: Request,
                        session: Annotated[AsyncSession, Depends(db_session, scope="function")],
                        credentials: Annotated[HTTPAuthorizationCredentials | None, Security(_bearer)]) -> Context:
    if len(request.headers.getlist("authorization")) != 1 or credentials is None:
        raise AppError(401, "INTEGRATION_UNAUTHORIZED", "Invalid or inactive application credential.")
    token = credentials.credentials
    access = await access_for_key(session, token_key_id(token))
    principal = await access.authenticate(token)
    request.state.integration_principal = principal
    return Context(session, access, principal)


Auth = Annotated[Context, Depends(authenticated)]


# Explorer runs only registered read handlers. It cannot construct a network request
# or reach any administrative endpoint. FastAPI and preview share the input models.
_reads: list[tuple] = []


def read(path: str, operation: str, *, post: bool = False, permission: str | None = None, previewable: bool = True, binary: bool = False):
    def register(handler):
        method = "POST" if post else "GET"
        args_type = get_type_hints(handler).get("args")
        regex, _, _ = compile_path(path)

        async def guard(request: Request, ctx: Auth):
            if (post or args_type is None) and request.query_params:
                raise _invalid()
            with admission.admission.client(ctx.principal, admission.lane_for(path)):
                yield

        public_api.add_api_route(
            path, handler, methods=[method], operation_id=operation,
            dependencies=[Depends(guard, scope="function")],
            openapi_extra={"x-required-permission": permission} if permission else None,
            **({"response_class": Response, "responses": {200: {"headers": _REQUEST_HEADERS, "content": {
                "application/pdf": {"schema": {"type": "string", "format": "binary"}},
                "text/csv": {"schema": {"type": "string", "format": "binary"}},
            }}}} if binary else {}),
        )
        if previewable:
            _reads.append((method, regex, args_type, handler))
        return handler
    return register


async def preview(session: AsyncSession, access: IntegrationAccess, principal: Principal,
                  method: str, path: str, query: dict[str, Any], body: dict | None) -> dict:
    if method not in {"GET", "POST"} or not isinstance(query, dict) or (method == "GET" and body is not None):
        raise _invalid()
    for verb, regex, model, handler in _reads:
        if verb != method or not (match := regex.fullmatch(path)):
            continue
        if (method == "POST" or model is None) and query:
            raise _invalid()
        kwargs = match.groupdict()
        if model is not None:
            try:
                kwargs["args"] = model.model_validate(body if method == "POST" else query)
            except ValidationError as exc:
                raise _invalid() from exc
        result = await handler(Context(session, access, principal), **kwargs)
        return result.model_dump(mode="json", by_alias=True) if isinstance(result, BaseModel) else result
    raise _not_found()


def _required(item):
    if item is None:
        raise _not_found()
    return item


def _identifier(raw: str) -> UUID:
    try:
        return UUID(raw)
    except ValueError:
        raise _not_found() from None


async def _page(ctx: Context, path: str, args: BaseModel, operation, response_type, **extra):
    principal = ctx.principal
    await ctx.access.revalidate(principal)
    revision = await paging.catalog_snapshot(ctx.session, principal.tenant_id)
    binding = paging.context(principal, path, args.model_dump(mode="json", exclude={"cursor"}), revision)
    after = paging.decode(args.cursor, binding) if args.cursor else None
    filters = args.model_dump(exclude={"cursor", "sort"})
    items, tail = await operation(principal, after=after, **filters, **extra)
    if (args.cursor or tail) and await paging.catalog_snapshot(ctx.session, principal.tenant_id) != revision:
        raise AppError(409, "INVALID_CURSOR", "Catalog changed. Restart at the first page.")
    return Page[response_type](items=items, next_cursor=paging.encode(tail, binding) if tail else None)


@read("/info", "dataInfo")
@read("/capabilities", "dataCapabilities")
async def info(ctx: Auth) -> Info:
    app = await ctx.access.revalidate(ctx.principal)
    result = public_info(ctx.access.repository.role)
    result["capabilities"] = [p for p in result["capabilities"] if p in app.scope.permissions]
    return Info(**result)


@read("/openapi.json", "dataOpenapi")
async def schema(ctx: Auth) -> dict:
    await ctx.access.revalidate(ctx.principal)
    return public_schema()


@read("/origins", "listOrigins")
async def origins(ctx: Auth, args: Annotated[OriginQuery, Query()]) -> Page[Origin]:
    return await _page(ctx, "/origins", args, AssetReader(ctx.session, ctx.access).origins, Origin)


@read("/asset-types", "listAssetTypes", permission="assets.read")
async def asset_types(ctx: Auth, args: Annotated[OriginQuery, Query()]) -> Page[AssetType]:
    return await _page(ctx, "/asset-types", args, AssetReader(ctx.session, ctx.access).types, AssetType)


@read("/assets", "listAssets", permission="assets.read")
async def assets(ctx: Auth, args: Annotated[AssetQuery, Query()]) -> Page[Asset]:
    return await _page(ctx, "/assets", args, AssetReader(ctx.session, ctx.access).search, Asset)


@read("/assets/{asset_id}", "getAsset", permission="assets.read")
async def asset(ctx: Auth, asset_id: str) -> Asset:
    return _required(await AssetReader(ctx.session, ctx.access).metadata(ctx.principal, str(_identifier(asset_id))))


@read("/assets/{asset_id}/ancestors", "getAssetAncestors", permission="assets.read")
async def ancestors(ctx: Auth, asset_id: str) -> Page[Asset]:
    items = await AssetReader(ctx.session, ctx.access).ancestors(ctx.principal, str(_identifier(asset_id)))
    return Page[Asset](items=items, next_cursor=None)


@read("/assets/{asset_id}/children", "listAssetChildren", permission="assets.read")
async def children(ctx: Auth, asset_id: str, args: Annotated[OriginQuery, Query()]) -> Page[Asset]:
    return await _page(ctx, f"/assets/{asset_id}/children", args, AssetReader(ctx.session, ctx.access).search,
                       Asset, parent_id=_identifier(asset_id))


@read("/assets/{asset_id}/points", "listAssetPoints", permission="assets.read")
async def asset_points(ctx: Auth, asset_id: str, args: Annotated[OriginQuery, Query()]) -> Page[PointMetadata]:
    return await _page(ctx, f"/assets/{asset_id}/points", args, SignalReader(ctx.session, ctx.access).search,
                       PointMetadata, asset_id=_identifier(asset_id))


@read("/assets/{asset_id}/relations", "listAssetRelations", permission="assets.read")
async def relations(ctx: Auth, asset_id: str, args: Annotated[OriginQuery, Query()]) -> Page[AssetRelation]:
    return await _page(ctx, f"/assets/{asset_id}/relations", args, AssetReader(ctx.session, ctx.access).relations,
                       AssetRelation, asset_id=str(_identifier(asset_id)))


@read("/signals", "listSignals", permission="signals.read")
async def signals(ctx: Auth, args: Annotated[SignalQuery, Query()]) -> Page[PointMetadata]:
    return await _page(ctx, "/signals", args, PointReader(ctx.session, ctx.access).search, PointMetadata)


@read("/signals/{signal_id}", "getSignal", permission="signals.read")
async def signal(ctx: Auth, signal_id: str) -> PointMetadata:
    return _required(await SignalReader(ctx.session, ctx.access).metadata(ctx.principal, signal_id))


@read("/points", "listDataPoints")
async def points(ctx: Auth, args: Annotated[ListQuery, Query()]) -> Page[PointMetadata]:
    return await _page(ctx, "/points", args, PointReader(ctx.session, ctx.access).search, PointMetadata)


@read("/search", "searchDataPoints")
async def search(ctx: Auth, args: Annotated[ListQuery, Query()]) -> Page[PointMetadata]:
    return await _page(ctx, "/search", args, PointReader(ctx.session, ctx.access).search, PointMetadata)


@read("/points/latest", "readLatestBatch", post=True, permission="values.read")
async def batch(ctx: Auth, args: LatestBatchRequest) -> LatestBatch:
    return await PointReader(ctx.session, ctx.access).latest(ctx.principal, args)


@read("/points/{point_id}", "getDataPoint")
async def point(ctx: Auth, point_id: str) -> PointMetadata:
    return _required(await PointReader(ctx.session, ctx.access).metadata(ctx.principal, point_id))


@read("/points/{point_id}/latest", "readLatestPoint", permission="values.read")
async def latest(ctx: Auth, point_id: str) -> LatestValue:
    item = (await batch(ctx, LatestBatchRequest(point_ids=[point_id]))).items[0]
    if item.status != "OK":
        raise _not_found()
    return LatestValue.model_validate(item.model_dump(exclude={"status"}))


@asynccontextmanager
async def _history(ctx: Context):
    await ctx.access.revalidate(ctx.principal)
    revision = await paging.catalog_snapshot(ctx.session, ctx.principal.tenant_id)
    yield HistoryReader(ctx.session, ctx.access, snapshot=revision)
    if await paging.catalog_snapshot(ctx.session, ctx.principal.tenant_id) != revision:
        raise AppError(409, "HISTORY_CHANGED", "Catalog changed. Restart the query.")
    await ctx.access.revalidate(ctx.principal)


@read("/history/query", "queryHistory", post=True, permission="history.read")
async def query_history(ctx: Auth, args: HistoryRequest) -> HistoryResponse:
    async with _history(ctx) as reader:
        return await reader.query(ctx.principal, args)


@read("/history/aggregate", "aggregateHistory", post=True, permission="history.read")
async def aggregate_history(ctx: Auth, args: AggregateRequest) -> AggregateResponse:
    async with _history(ctx) as reader:
        return await reader.aggregate(ctx.principal, args)


@read("/history/aggregate/details", "aggregateHistoryWithCounts", post=True, permission="history.read")
async def aggregate_history_with_counts(ctx: Auth, args: AggregateRequest) -> DetailedAggregateResponse:
    """Aggregate with separate quality and contribution counts. The original aggregate schema is unchanged."""
    async with _history(ctx) as reader:
        base = await reader.aggregate(ctx.principal, args)
        result = DetailedAggregateResponse.model_validate(base, from_attributes=True)
        if len(result.model_dump_json().encode("utf-8")) > MAX_BYTES:
            raise AppError(422, "HISTORY_TOO_LARGE", "Reduce the window or increase the bucket size to fit 1 MiB.")
        return result


@read("/points/{point_id}/history/availability", "getHistoryAvailability", permission="history.read")
async def history_availability(ctx: Auth, point_id: str) -> HistoryAvailability:
    async with _history(ctx) as reader:
        return await reader.availability(ctx.principal, point_id)


@read("/points/{point_id}/history", "getPointHistory", permission="history.read")
async def point_history(ctx: Auth, point_id: str, args: Annotated[HistoryQuery, Query()]) -> HistorySeries:
    try:
        query = args.request(point_id)
    except ValidationError as exc:
        raise _invalid() from exc
    return (await query_history(ctx, query)).series[0]


@read("/models", "listModels", permission="models.read")
async def models(ctx: Auth, args: Annotated[ModelQuery, Query()]) -> Page[ModelSummary]:
    return await _page(ctx, "/models", args, ModelReader(ctx.session, ctx.access).search, ModelSummary)


@read("/models/{model_id}", "getModel", permission="models.read")
async def model(ctx: Auth, model_id: str) -> ModelSummary:
    return _required(await ModelReader(ctx.session, ctx.access).metadata(ctx.principal, model_id))


@read("/models/{model_id}/fields", "listModelFields", permission="models.read")
async def fields(ctx: Auth, model_id: str, args: Annotated[OriginQuery, Query()]) -> Page[ModelField]:
    return await _page(ctx, f"/models/{model_id}/fields", args, ModelReader(ctx.session, ctx.access).fields,
                       ModelField, model_id=model_id)


@read("/models/{model_id}/schema", "getModelSchema", permission="models.read")
async def model_schema(ctx: Auth, model_id: str) -> ModelSchema:
    return await ModelReader(ctx.session, ctx.access).schema(ctx.principal, model_id)


@read("/models/{model_id}/latest", "getModelLatest", permission="values.read")
async def model_latest(ctx: Auth, model_id: str) -> ModelEvaluation:
    return _required(await ModelReader(ctx.session, ctx.access).latest(ctx.principal, model_id))


@read("/alarms/active", "activeAlarms", permission="alarms.read")
async def active_alarms(ctx: Auth,args: Annotated[OriginQuery,Query()]) -> Page[AlarmItem]:
    return await _page(ctx,"/alarms/active",args,AlarmReader(ctx.session,ctx.access).active,AlarmItem)


@read("/alarms/history", "alarmHistory", permission="alarms.read")
async def alarm_history(ctx: Auth,args: Annotated[OriginQuery,Query()]) -> Page[AlarmHistoryItem]:
    return await _page(ctx,"/alarms/history",args,AlarmReader(ctx.session,ctx.access).history,AlarmHistoryItem)


@read("/dashboards", "listDashboards", permission="dashboards.read")
async def dashboards(ctx: Auth, args: Annotated[DashboardQuery, Query()]) -> Page[Dashboard]:
    return await _page(ctx, "/dashboards", args, DashboardReader(ctx.session, ctx.access).search, Dashboard)


@read("/dashboards/{dashboard_id}", "getDashboard", permission="dashboards.read")
async def dashboard(ctx: Auth, dashboard_id: str) -> Dashboard:
    return _required(await DashboardReader(ctx.session, ctx.access).metadata(ctx.principal, dashboard_id))


@read("/dashboards/{dashboard_id}/sources", "dashboardSources", permission="dashboards.read")
async def dashboard_sources(ctx: Auth, dashboard_id: str) -> Page[DashboardSource]:
    items = await DashboardReader(ctx.session, ctx.access).sources(ctx.principal, dashboard_id)
    return Page[DashboardSource](items=items, next_cursor=None)


@read("/system/health", "getSystemHealth", permission="monitoring.read")
async def system_health(ctx: Auth, args: Annotated[MonitoringQuery, Query()]) -> SystemHealth:
    return await MonitoringReader(ctx.session, ctx.access).health(ctx.principal, origin_id=args.origin_id)


@read("/system/statistics", "getSystemStatistics", permission="monitoring.read")
async def statistics(ctx: Auth, args: Annotated[MonitoringQuery, Query()]) -> Statistics:
    return await MonitoringReader(ctx.session, ctx.access).statistics(ctx.principal, origin_id=args.origin_id)


@read("/system/storage", "getSystemStorage", permission="monitoring.read")
async def storage(ctx: Auth, args: Annotated[MonitoringQuery, Query()]) -> StorageStatus:
    return await MonitoringReader(ctx.session, ctx.access).storage(ctx.principal, origin_id=args.origin_id)


@read("/edges", "listEdges", permission="monitoring.read")
async def edges(ctx: Auth, args: Annotated[MonitoringPageQuery, Query()]) -> Page[EdgeStatus]:
    return await _page(ctx, "/edges", args, MonitoringReader(ctx.session, ctx.access).edges, EdgeStatus)


@read("/edges/{edge_id}/health", "getEdgeHealth", permission="monitoring.read")
async def edge_health(ctx: Auth, edge_id: str) -> EdgeStatus:
    return _required(await MonitoringReader(ctx.session, ctx.access).edge(ctx.principal, edge_id))


@read("/edges/{edge_id}/sync", "getEdgeSync", permission="monitoring.read")
async def edge_sync(ctx: Auth, edge_id: str) -> SyncStatus:
    reader = MonitoringReader(ctx.session, ctx.access)
    _required(await reader.edge(ctx.principal, edge_id))
    return await reader.sync(ctx.principal, origin_id=_identifier(edge_id))


@read("/connections", "listConnections", permission="monitoring.read")
async def connections(ctx: Auth, args: Annotated[MonitoringPageQuery, Query()]) -> Page[ConnectionStatus]:
    return await _page(ctx, "/connections", args, MonitoringReader(ctx.session, ctx.access).connections, ConnectionStatus)


@read("/connections/{connection_id}/health", "getConnectionHealth", permission="monitoring.read")
async def connection_health(ctx: Auth, connection_id: str) -> ConnectionStatus:
    return _required(await MonitoringReader(ctx.session, ctx.access).connection(ctx.principal, connection_id))


@read("/sync/status", "getSyncStatus", permission="monitoring.read")
async def sync_status(ctx: Auth, args: Annotated[MonitoringQuery, Query()]) -> SyncStatus:
    return await MonitoringReader(ctx.session, ctx.access).sync(ctx.principal, origin_id=args.origin_id)


public_api.websocket("/stream")(integration_stream)

__all__ = ["preview", "public_api", "public_info", "public_schema"]


@read("/reports", "listReports", permission="reports.read")
async def reports(ctx: Auth, args: Annotated[ReportQuery, Query()]) -> Page[ReportSummary]:
    return await _page(ctx, "/reports", args, ReportReader(ctx.session, ctx.access).search, ReportSummary)


@read("/reports/{run_id}", "getReport", permission="reports.read")
async def report(ctx: Auth, run_id: UUID) -> ReportSummary:
    return await ReportReader(ctx.session, ctx.access).metadata(ctx.principal, run_id)


# Binary artifacts cannot be previewed as JSON by the console dispatcher.
@read("/reports/{run_id}/download", "downloadReport", permission="reports.download", previewable=False, binary=True)
async def report_download(ctx: Auth, run_id: UUID, args: Annotated[ReportDownloadQuery, Query()]) -> Response:
    content = await ReportReader(ctx.session, ctx.access).download(ctx.principal, run_id, args.format)
    media_type = "application/pdf" if args.format == "pdf" else "text/csv; charset=utf-8"
    return Response(content=content, media_type=media_type,
                    headers={"Content-Disposition": f'attachment; filename="report-{run_id}.{args.format}"',
                             "X-Content-Type-Options": "nosniff"})
