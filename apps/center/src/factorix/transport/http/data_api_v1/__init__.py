"""External read-only FastAPI subapplication and in-process Explorer dispatcher."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Security
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.exceptions import HTTPException as StarletteHTTPException

from factorix.application.data_api.assets import (
    Asset, AssetQuery, AssetReader, AssetRelation, AssetType, Origin, OriginQuery,
)
from factorix.application.data_api.contracts_v1 import (
    ErrorResponse, LatestBatch, LatestBatchRequest, LatestValue, Page, PointMetadata,
)
from factorix.application.data_api.history import HistoryReader, HistoryRequest, HistoryResponse
from factorix.application.data_api.history_contracts import (
    MAX_LIMIT, MAX_ROWS, MAX_SERIES, MAX_WINDOW, AggregateRequest, AggregateResponse,
    HistoryAvailability, HistoryQuery, HistorySeries,
)
from factorix.application.data_api.signal_reader import SignalReader
from factorix.application.integration_access.contracts import Principal
from factorix.application.integration_access.postgres import access_for_key
from factorix.application.integration_access.service import IntegrationAccess, token_key_id
from factorix.platform.errors import AppError
from factorix.transport.http.deps import db_session
from factorix.transport.http.integration_transport import require_protected_transport

from . import paging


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
    source_type: Literal["signal"] = "signal"
    sort: Literal["id"] = "id"
    limit: int = Field(default=50, ge=1, le=200)
    cursor: str | None = Field(default=None, min_length=1, max_length=2048)


def public_info(role: str) -> dict:
    return Info(role=role, capabilities=["assets.read", "signals.read", "values.read", "history.read"],
                limits={"page_default": 50, "page_max": 200, "latest_batch_max": 200,
                        "history_series_max": MAX_SERIES, "history_limit_max": MAX_LIMIT,
                        "history_rows_max": MAX_ROWS, "history_days_max": MAX_WINDOW.days}).model_dump()


public_api = FastAPI(title="FactoriX Data API", version="1.0.0", docs_url=None, redoc_url=None,
                     openapi_url=None, redirect_slashes=False,
                     servers=[{"url": "/api/integration/v1"}],
                     responses={code: {"model": ErrorResponse} for code in (401, 403, 404, 409, 422, 503)})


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
    if exc.status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse({"error": details, "request_id": request_id}, status_code=exc.status, headers=headers)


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
    return Context(session, access, await access.authenticate(token))


Auth = Annotated[Context, Depends(authenticated)]


async def preview(session: AsyncSession, access: IntegrationAccess, principal: Principal,
                  method: str, path: str, query: dict[str, Any], body: dict | None) -> dict:
    """Dispatch the allowlisted read operation directly, using the same grants and response as HTTP."""
    if method not in {"GET", "POST"} or not isinstance(query, dict) or (method == "GET" and body is not None):
        raise _invalid()
    if method == "GET" and path in {"/info", "/capabilities", "/openapi.json"}:
        if query:
            raise _invalid()
        app = await access.revalidate(principal)
        if path == "/openapi.json":
            return public_schema()
        result = public_info(access.repository.role)
        result["capabilities"] = [p for p in result["capabilities"] if p in app.scope.permissions]
        return result

    reader = SignalReader(session, access)
    parts = path.split("/")
    is_asset = parts[:2] == ["", "assets"] and len(parts) in {3, 4} and bool(parts[2])
    if method == "GET" and is_asset:
        try:
            asset_id = UUID(parts[2])
        except ValueError:
            raise _not_found() from None
        operation = parts[3] if len(parts) == 4 else "detail"
        if operation in {"detail", "ancestors"}:
            if query:
                raise _invalid()
            assets = AssetReader(session, access)
            if operation == "ancestors":
                ancestors = await assets.ancestors(principal, str(asset_id))
                return Page[Asset](items=ancestors, next_cursor=None).model_dump(mode="json")
            item = await assets.metadata(principal, str(asset_id))
            if not item:
                raise _not_found()
            return item.model_dump(mode="json")
        if operation not in {"children", "points", "relations"}:
            raise _not_found()
        if operation != "relations":
            key = "parent_id" if operation == "children" else "asset_id"
            if key in query:
                raise _invalid()
            query = {**query, key: asset_id}
    if method == "GET" and (is_asset or path in {"/points", "/signals", "/search", "/assets", "/origins", "/asset-types"}):
        if path == "/asset-types":
            query_type = OriginQuery
            read = AssetReader(session, access).types
            result_type = Page[AssetType]
        elif is_asset and parts[3] == "relations":
            query_type = OriginQuery
            read = partial(AssetReader(session, access).relations, asset_id=str(asset_id))
            result_type = Page[AssetRelation]
        elif path == "/origins":
            query_type = OriginQuery
            read = AssetReader(session, access).origins
            result_type = Page[Origin]
        elif path == "/assets" or (is_asset and parts[3] == "children"):
            query_type = AssetQuery
            read = AssetReader(session, access).search
            result_type = Page[Asset]
        else:
            query_type = ListQuery
            read = reader.search
            result_type = Page[PointMetadata]
        try:
            args = query_type.model_validate(query)
        except ValidationError as exc:
            raise _invalid() from exc
        await access.revalidate(principal)
        snapshot = await paging.catalog_snapshot(session, principal.tenant_id)
        binding = paging.context(principal, path, args.model_dump(mode="json", exclude={"cursor"}), snapshot)
        after = paging.decode(args.cursor, binding) if args.cursor else None
        filters = args.model_dump(exclude={"cursor", "source_type", "sort"})
        items, tail = await read(principal, after=after, **filters)
        if args.cursor or tail:
            if await paging.catalog_snapshot(session, principal.tenant_id) != snapshot:
                raise AppError(409, "INVALID_CURSOR", "Catalog changed. Restart at the first page.")
        return result_type(items=items, next_cursor=paging.encode(tail, binding) if tail else None).model_dump(mode="json")

    single_history = (method == "GET" and parts[:2] == ["", "points"]
                      and parts[3:] in (["history"], ["history", "availability"]))
    batch_history = method == "POST" and path in {"/history/query", "/history/aggregate"}
    if query and not (single_history and len(parts) == 4):
        raise _invalid()
    if single_history or batch_history:
        await access.revalidate(principal)
        snapshot = await paging.catalog_snapshot(session, principal.tenant_id)
        history_reader = HistoryReader(session, access, snapshot=snapshot)
        try:
            if single_history and len(parts) == 5:
                result = await history_reader.availability(principal, parts[2])
            elif single_history:
                history = HistoryQuery.model_validate(query).request(parts[2])
                result = (await history_reader.query(principal, history)).series[0]
            elif path == "/history/aggregate":
                result = await history_reader.aggregate(principal, AggregateRequest.model_validate(body))
            else:
                result = await history_reader.query(principal, HistoryRequest.model_validate(body))
        except ValidationError as exc:
            raise _invalid() from exc
        if await paging.catalog_snapshot(session, principal.tenant_id) != snapshot:
            raise AppError(409, "HISTORY_CHANGED", "Catalog changed. Restart the query.")
        await access.revalidate(principal)
        return result.model_dump(mode="json", by_alias=True)
    if method == "POST" and path == "/points/latest":
        try:
            request = LatestBatchRequest.model_validate(body)
        except ValidationError as exc:
            raise _invalid() from exc
        return (await reader.latest(principal, request)).model_dump(mode="json")
    if method == "GET" and parts[:2] == ["", "signals"] and len(parts) == 3 and parts[2]:
        point = await reader.metadata(principal, parts[2])
        if point is not None:
            return point.model_dump(mode="json")
    if method == "GET" and parts[:2] == ["", "points"] and len(parts) in {3, 4} and parts[2]:
        if len(parts) == 3:
            point = await reader.metadata(principal, parts[2])
            if point is not None:
                return point.model_dump(mode="json")
        elif parts[3] == "latest":
            item = (await reader.latest(principal, LatestBatchRequest(point_ids=[parts[2]]))).items[0]
            if item.status == "OK":
                return item.model_dump(mode="json", exclude={"status"})
    raise _not_found()


async def _dispatch(ctx: Context, method: str, path: str, query: dict, body: dict | None = None) -> dict:
    return await preview(ctx.session, ctx.access, ctx.principal, method, path, query, body)


@public_api.get("/info", response_model=Info, operation_id="dataInfo")
async def info(ctx: Auth, request: Request):
    return await _dispatch(ctx, "GET", "/info", dict(request.query_params))


@public_api.get("/capabilities", response_model=Info, operation_id="dataCapabilities")
async def capabilities(ctx: Auth, request: Request):
    return await _dispatch(ctx, "GET", "/capabilities", dict(request.query_params))


@public_api.get("/openapi.json", operation_id="dataOpenapi")
async def schema(ctx: Auth, request: Request):
    return await _dispatch(ctx, "GET", "/openapi.json", dict(request.query_params))


@public_api.get("/asset-types", response_model=Page[AssetType], operation_id="listAssetTypes")
async def asset_types(ctx: Auth, args: Annotated[OriginQuery, Query()]):
    return await _dispatch(ctx, "GET", "/asset-types", args.model_dump(exclude_unset=True))


@public_api.get("/assets/{asset_id}/relations", response_model=Page[AssetRelation], operation_id="listAssetRelations")
async def relations(ctx: Auth, asset_id: str, args: Annotated[OriginQuery, Query()]):
    return await _dispatch(ctx, "GET", f"/assets/{asset_id}/relations", args.model_dump(exclude_unset=True))


@public_api.get("/points/{point_id}/history/availability", response_model=HistoryAvailability,
                operation_id="getHistoryAvailability")
async def history_availability(ctx: Auth, request: Request, point_id: str):
    return await _dispatch(ctx, "GET", f"/points/{point_id}/history/availability", dict(request.query_params))


@public_api.get("/points/{point_id}/history", response_model=HistorySeries, operation_id="getPointHistory")
async def point_history(ctx: Auth, point_id: str, args: Annotated[HistoryQuery, Query()]):
    return await _dispatch(ctx, "GET", f"/points/{point_id}/history", args.model_dump(by_alias=True))


@public_api.post("/history/aggregate", response_model=AggregateResponse, operation_id="aggregateHistory")
async def aggregate_history(ctx: Auth, request: Request, body: AggregateRequest):
    return await _dispatch(ctx, "POST", "/history/aggregate", dict(request.query_params), body.model_dump(by_alias=True))


@public_api.get("/origins", response_model=Page[Origin], operation_id="listOrigins")
async def origins(ctx: Auth, args: Annotated[OriginQuery, Query()]):
    return await _dispatch(ctx, "GET", "/origins", args.model_dump(exclude_unset=True))


@public_api.get("/assets", response_model=Page[Asset], operation_id="listAssets")
async def assets(ctx: Auth, args: Annotated[AssetQuery, Query()]):
    return await _dispatch(ctx, "GET", "/assets", args.model_dump(exclude_unset=True))


@public_api.get("/assets/{asset_id}", response_model=Asset, operation_id="getAsset")
async def asset(ctx: Auth, request: Request, asset_id: str):
    return await _dispatch(ctx, "GET", "/assets/" + asset_id, dict(request.query_params))


@public_api.get("/assets/{asset_id}/ancestors", response_model=Page[Asset], operation_id="getAssetAncestors")
async def ancestors(ctx: Auth, request: Request, asset_id: str):
    return await _dispatch(ctx, "GET", f"/assets/{asset_id}/ancestors", dict(request.query_params))


@public_api.get("/assets/{asset_id}/children", response_model=Page[Asset], operation_id="listAssetChildren")
async def children(ctx: Auth, asset_id: str, args: Annotated[OriginQuery, Query()]):
    return await _dispatch(ctx, "GET", f"/assets/{asset_id}/children", args.model_dump(exclude_unset=True))


@public_api.get("/assets/{asset_id}/points", response_model=Page[PointMetadata], operation_id="listAssetPoints")
async def asset_points(ctx: Auth, asset_id: str, args: Annotated[OriginQuery, Query()]):
    return await _dispatch(ctx, "GET", f"/assets/{asset_id}/points", args.model_dump(exclude_unset=True))


@public_api.get("/signals", response_model=Page[PointMetadata], operation_id="listSignals")
async def signals(ctx: Auth, args: Annotated[ListQuery, Query()]):
    return await _dispatch(ctx, "GET", "/signals", args.model_dump(exclude_unset=True))


@public_api.get("/signals/{signal_id}", response_model=PointMetadata, operation_id="getSignal")
async def signal(ctx: Auth, request: Request, signal_id: str):
    return await _dispatch(ctx, "GET", "/signals/" + signal_id, dict(request.query_params))


@public_api.get("/points", response_model=Page[PointMetadata], operation_id="listDataPoints")
async def points(ctx: Auth, args: Annotated[ListQuery, Query()]):
    return await _dispatch(ctx, "GET", "/points", args.model_dump(exclude_unset=True))


@public_api.get("/search", response_model=Page[PointMetadata], operation_id="searchDataPoints")
async def search(ctx: Auth, args: Annotated[ListQuery, Query()]):
    return await _dispatch(ctx, "GET", "/search", args.model_dump(exclude_unset=True))


@public_api.post("/history/query", response_model=HistoryResponse, operation_id="queryHistory")
async def query_history(ctx: Auth, request: Request, body: HistoryRequest):
    return await _dispatch(ctx, "POST", "/history/query", dict(request.query_params), body.model_dump(by_alias=True))


@public_api.post("/points/latest", response_model=LatestBatch, operation_id="readLatestBatch")
async def batch(ctx: Auth, request: Request, body: LatestBatchRequest):
    return await _dispatch(ctx, "POST", "/points/latest", dict(request.query_params), body.model_dump())


@public_api.get("/points/{point_id}", response_model=PointMetadata, operation_id="getDataPoint")
async def point(ctx: Auth, request: Request, point_id: str):
    return await _dispatch(ctx, "GET", "/points/" + point_id, dict(request.query_params))


@public_api.get("/points/{point_id}/latest", response_model=LatestValue, operation_id="readLatestPoint")
async def latest(ctx: Auth, request: Request, point_id: str):
    return await _dispatch(ctx, "GET", "/points/" + point_id + "/latest", dict(request.query_params))


__all__ = ["preview", "public_api", "public_info", "public_schema"]
