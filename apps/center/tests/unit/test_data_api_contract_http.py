"""Wire-level behavior of the isolated public subapplication, using scoped in-memory test doubles."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from factorix.application.data_api.contracts_v1 import (
    LatestBatch, LatestBatchRequest, PointCapabilities, PointMetadata,
)
from factorix.application.integration_access.contracts import Principal
from factorix.platform.errors import AppError
from factorix.transport.http import data_api_v1 as api
from factorix.transport.http.data_api_v1 import paging


def point(index):
    return PointMetadata(id=str(UUID(int=index)), origin_id="edge", source_type="signal", source_id=str(UUID(int=index)),
                         name="Temperature", code="temp", data_type="float64", schema_revision=1,
                         capabilities=PointCapabilities(latest=True, history=False, history_modes=[]))


@pytest.fixture
def environment(monkeypatch):
    principal = Principal(uuid4(), uuid4(), uuid4(), uuid4(), 7)
    scope = SimpleNamespace(permissions={"signals.read"})
    access = SimpleNamespace(repository=SimpleNamespace(role="EDGE"),
                             revalidate=AsyncMock(return_value=SimpleNamespace(scope=scope)))
    ctx = api.Context(object(), access, principal)
    monkeypatch.setattr(paging, "catalog_snapshot", AsyncMock(return_value="revision1"))
    api.public_api.dependency_overrides[api.authenticated] = lambda: ctx
    try:
        with TestClient(api.public_api, base_url="https://testserver", raise_server_exceptions=False) as client:
            yield client, ctx
    finally:
        api.public_api.dependency_overrides.pop(api.authenticated, None)


def test_bearer_auth_never_uses_internal_cookies(monkeypatch):
    async def session():
        yield object()

    api.public_api.dependency_overrides[api.db_session] = session
    lookup = AsyncMock(side_effect=AssertionError("invalid credential must not look up a key"))
    monkeypatch.setattr(api, "access_for_key", lookup)
    try:
        with TestClient(api.public_api, base_url="https://testserver") as client:
            client.cookies.set("session", "fake-cookie")
            for headers in ({}, {"Authorization": "Basic invalid"}, {"Authorization": "Bearer invalid"}):
                response = client.get("/info", headers=headers)
                assert response.status_code == 401 and response.headers["WWW-Authenticate"] == "Bearer"
                assert response.json()["request_id"] == response.headers["X-Request-ID"]
                assert response.headers["Cache-Control"] == "private, no-store"
            lookup.assert_not_awaited()
    finally:
        api.public_api.dependency_overrides.pop(api.db_session, None)


def test_real_bearer_routes_to_owner_then_verifies_full_credential(monkeypatch):
    async def session():
        yield object()

    key_id = uuid4()
    token = "fx_app_" + key_id.hex + "." + "A" * 43
    access = SimpleNamespace(authenticate=AsyncMock(side_effect=AppError(401, "INTEGRATION_UNAUTHORIZED", "Invalid credential.")))
    lookup = AsyncMock(return_value=access)
    monkeypatch.setattr(api, "access_for_key", lookup)
    api.public_api.dependency_overrides[api.db_session] = session
    try:
        with TestClient(api.public_api, base_url="https://testserver") as client:
            response = client.get("/info", headers={"Authorization": "Bearer " + token})
            assert response.status_code == 401 and token not in response.text
            assert lookup.await_args.args[1] == key_id
            access.authenticate.assert_awaited_once_with(token)
    finally:
        api.public_api.dependency_overrides.pop(api.db_session, None)


def test_discovery_has_only_public_routes_and_permissions(environment):
    client, _ = environment
    response = client.get("/info")
    assert response.status_code == 200 and response.json()["role"] == "EDGE"
    assert response.json()["capabilities"] == ["signals.read"] and response.json()["write"] is False
    assert client.get("/capabilities").json() == response.json()
    document = client.get("/openapi.json").json()
    assert document["servers"] == [{"url": "/api/integration/v1"}]
    assert set(document["paths"]) == {"/points", "/points/{point_id}", "/points/latest", "/points/{point_id}/latest",
                                       "/alarms/active", "/alarms/history",
                                       "/reports", "/reports/{run_id}", "/reports/{run_id}/download",
                                       "/asset-types", "/assets/{asset_id}/relations", "/history/aggregate", "/history/aggregate/details",
                                       "/points/{point_id}/history", "/points/{point_id}/history/availability",
                                       "/assets", "/origins", "/assets/{asset_id}", "/assets/{asset_id}/children",
                                       "/assets/{asset_id}/points", "/assets/{asset_id}/ancestors",
                                       "/models", "/models/{model_id}", "/models/{model_id}/fields",
                                       "/models/{model_id}/schema", "/models/{model_id}/latest",
                                       "/dashboards", "/dashboards/{dashboard_id}", "/dashboards/{dashboard_id}/sources",
                                       "/edges", "/edges/{edge_id}/health", "/edges/{edge_id}/sync", "/sync/status",
                                       "/connections", "/connections/{connection_id}/health", "/system/health",
                                       "/system/storage", "/system/statistics", "/signals", "/signals/{signal_id}", "/history/query", "/info", "/search", "/capabilities", "/openapi.json"}
    assert document["paths"]["/points"]["get"]["security"] == [{"ApplicationBearer": []}]
    assert "401" in document["paths"]["/points"]["get"]["responses"]
    for path, permission in {
        "/alarms/active": "alarms.read",
        "/alarms/history": "alarms.read",
        "/reports": "reports.read",
        "/reports/{run_id}": "reports.read",
        "/reports/{run_id}/download": "reports.download",
    }.items():
        assert set(document["paths"][path]) == {"get"}
        operation = document["paths"][path]["get"]
        assert operation["x-required-permission"] == permission
        assert operation["security"] == [{"ApplicationBearer": []}]
        assert {"401", "403", "429", "503"} <= operation["responses"].keys()
    download = document["paths"]["/reports/{run_id}/download"]["get"]["responses"]["200"]
    assert {"text/csv", "application/pdf"} <= download["content"].keys()


def test_all_public_operations_document_their_request_ids_and_error_headers():
    for methods in api.public_schema()["paths"].values():
        for operation in methods.values():
            responses = operation["responses"]
            for status, response in responses.items():
                headers = response["headers"]
                assert headers["X-Request-ID"]["schema"]["format"] == "uuid"
                assert ("Retry-After" in headers) == (status in {"429", "503"})
                if status != "200":
                    assert response["content"]["application/json"]["schema"]["$ref"].endswith("/ErrorResponse")
            assert "500" in responses
            assert responses["401"]["headers"]["WWW-Authenticate"]["schema"]["const"] == "Bearer"


@pytest.mark.parametrize(("failure", "status", "code"), [
    (SQLAlchemyError("private-marker"), 503, "PROVIDER_UNAVAILABLE"),
    (RuntimeError("private-marker"), 500, "INTERNAL_ERROR"),
])
def test_documented_data_api_provider_errors_match_wire(environment, monkeypatch, failure, status, code):
    client, _ = environment
    monkeypatch.setattr(api.PointReader, "latest", AsyncMock(side_effect=failure))
    response = client.post("/points/latest", json={"point_ids": ["sample"]})
    assert response.status_code == status and "private-marker" not in response.text
    body = api.ErrorResponse.model_validate(response.json())
    assert body.error.code == code and body.error.retryable == (status == 503)
    assert str(UUID(body.request_id)) == response.headers["X-Request-ID"]
    assert response.headers.get("Retry-After") == ("1" if status == 503 else None)


def test_list_cursor_is_bound_to_caller_filters_route_and_revision(environment, monkeypatch):
    client, ctx = environment
    records = [point(1), point(2)]

    async def search(_self, _principal, *, after, limit, **_kwargs):
        return (records[:1], UUID(records[0].id)) if after is None else (records[1:], None)

    monkeypatch.setattr(api.SignalReader, "search", search)
    first = client.get("/points", params={"q": "t", "limit": 1})
    assert first.status_code == 200
    cursor = first.json()["next_cursor"]
    assert cursor and records[0].id not in cursor
    params = {"cursor": cursor, "q": "t", "limit": 1}
    next_page = client.get("/points", params=params)
    assert next_page.json()["items"][0]["id"] == records[1].id
    assert next_page.json()["next_cursor"] is None
    for path, changes in (("/search", {}), ("/points", {"q": "other"}), ("/points", {"cursor": "bad"})):
        assert client.get(path, params={**params, **changes}).status_code == 409
    changed = Principal(uuid4(), ctx.principal.key_id, ctx.principal.tenant_id, ctx.principal.installation_id, 7)
    api.public_api.dependency_overrides[api.authenticated] = lambda: api.Context(ctx.session, ctx.access, changed)
    assert client.get("/points", params=params).status_code == 409
    api.public_api.dependency_overrides[api.authenticated] = lambda: ctx
    paging.catalog_snapshot.return_value = "revision2"
    assert client.get("/points", params=params).status_code == 409


def test_validation_errors_never_echo_original_content(environment):
    client, _ = environment
    for response in (client.post("/points/latest", json={"password": "private-marker"}),
                     client.get("/points?q=a&q=b"), client.get("/points?limit=201"),
                     client.get("/info?extra=private-marker")):
        assert response.status_code == 422
        assert set(response.json()) == {"error", "request_id"}
        assert response.json()["error"]["code"] == "INVALID_REQUEST" and "private-marker" not in response.text


@pytest.mark.asyncio
async def test_preview_uses_same_batch_and_no_network(environment, monkeypatch):
    client, ctx = environment
    request = LatestBatchRequest(point_ids=["hidden", "hidden"])
    result = LatestBatch.from_visible(request, {})
    monkeypatch.setattr(api.PointReader, "latest", AsyncMock(return_value=result))
    http = client.post("/points/latest", json=request.model_dump())
    preview = await api.preview(ctx.session, ctx.access, ctx.principal, "POST", "/points/latest", {}, request.model_dump())
    assert http.status_code == 200 and http.json() == preview
    assert client.get("/points/hidden/latest").status_code == 404
    for path in ("https://fixture.invalid/points", "/../internal", "//host.invalid"):
        with pytest.raises(AppError) as failure:
            await api.preview(ctx.session, ctx.access, ctx.principal, "GET", path, {}, None)
        assert failure.value.status == 404


def test_untrusted_http_denied_before_credential_lookup(monkeypatch):
    lookup = AsyncMock()
    monkeypatch.setattr(api, "access_for_key", lookup)
    with TestClient(api.public_api, base_url="http://example.invalid") as client:
        response = client.get("/info", headers={"X-Forwarded-Proto": "https"})
    assert response.status_code == 403 and response.json()["error"]["code"] == "HTTPS_REQUIRED"
    lookup.assert_not_awaited()


@pytest.mark.asyncio
async def test_history_uses_same_grants_and_snapshot_for_preview_and_wire(environment, monkeypatch):
    client, ctx = environment
    body = {"series": [{"point_id": str(uuid4()), "mode": "operational"}], "limit": 20,
            "from": "2026-12-24T00:00:00Z", "to": "2026-12-24T00:01:00Z"}
    query = AsyncMock(return_value=api.HistoryResponse(series=[]))
    monkeypatch.setattr(api.HistoryReader, "query", query)
    response = client.post("/history/query", json=body)
    assert response.status_code == 200
    result = await api.preview(ctx.session, ctx.access, ctx.principal, "POST", "/history/query", {}, body)
    assert result == response.json() == {"series": []}
    assert query.await_count == 2 and query.await_args.args[0] == ctx.principal
    assert client.post("/history/query", json={**body, "limit": 1001}).status_code == 422
    monkeypatch.setattr(paging, "catalog_snapshot", AsyncMock(side_effect=["revision1", "revision2"]))
    assert client.post("/history/query", json=body).status_code == 409


@pytest.mark.asyncio
async def test_history_wire_preserves_int64_and_text_in_http_and_explorer(environment, monkeypatch):
    client, ctx = environment
    sid = str(uuid4())
    start, end = "2026-12-24T00:00:00Z", "2026-12-24T00:01:00Z"
    body = {"series": [{"point_id": sid, "mode": "operational"}], "from": start, "to": end}
    values = [2**53 - 1, 2**53 + 1, -(2**63), "0012", False]
    result = api.HistoryResponse(series=[dict(
        point_id=sid, origin_id=str(ctx.principal.installation_id), epoch=1, mode="operational",
        fidelity="operational_full", unit=None, page_from=start, page_to=end, good_count=len(values),
        points=[dict(id=str(i), value=v, timestamp=start, quality="GOOD", source_time=None, unit=None)
                for i, v in enumerate(values)],
        gaps=dict(gap_count=0, longest_gap_ms=0, max_silence_ms=1, coverage_pct=100, threshold_ms=1000),
        next_cursor=None,
    )])
    monkeypatch.setattr(api.HistoryReader, "query", AsyncMock(return_value=result))
    response = client.post("/history/query", json=body)
    preview = await api.preview(ctx.session, ctx.access, ctx.principal, "POST", "/history/query", {}, body)
    assert response.status_code == 200 and response.json() == preview
    assert [p["value"] for p in preview["series"][0]["points"]] == [
        9007199254740991, "9007199254740993", "-9223372036854775808", "0012", False,
    ]


def test_scoped_asset_paths_cannot_be_redirected_by_query(environment, monkeypatch):
    client, ctx = environment
    asset_id = uuid4()
    search = AsyncMock(return_value=([], None))
    monkeypatch.setattr(api.AssetReader, "search", search)
    path = f"/assets/{asset_id}/children"
    assert client.get(path + "?limit=3").json() == {"items": [], "next_cursor": None}
    assert search.await_args.kwargs["parent_id"] == asset_id
    assert search.await_args.kwargs["limit"] == 3
    assert client.get(path, params={"parent_id": str(uuid4())}).status_code == 422
    assert client.get("/assets/unknown").status_code == 404
    assert search.await_count == 1


def test_body_size_guards_before_json_validation(environment):
    client, _ = environment
    for data in [b"a" * 65537, iter([b"a" * 40000, b"b" * 40000])]:
        response = client.post("/points/latest", content=data)
        assert response.status_code == 413
        assert response.json()["error"]["code"] == "REQUEST_TOO_LARGE"
        assert len(response.content) < 512


def test_read_budget_error_and_recovery(environment, monkeypatch):
    client, _ = environment
    clock = [0.0]
    monkeypatch.setattr(api.admission, "admission", api.admission.Admission(lambda: clock[0]))
    for _ in range(api.admission.BUDGETS["catalog"].burst):
        assert client.get("/info").status_code == 200
    response = client.get("/capabilities")
    assert response.status_code == 429
    assert response.json()["error"]["retryable"]
    clock[0] += int(response.headers["Retry-After"])
    assert client.get("/info").status_code == 200


def test_opt_in_counts_preserve_closed_aggregate_schema(environment, monkeypatch):
    from datetime import datetime, timedelta, timezone

    from factorix.application.data_api.history import _bucket
    from factorix.application.data_api.history_contracts import (
        AggregateResponse, AggregateSeries, HistoryPoint,
    )

    client, ctx = environment
    point_id = str(uuid4())
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end = start + timedelta(minutes=1)
    points = [
        HistoryPoint(id=str(i), timestamp=start + timedelta(seconds=i), source_time=None, value=v,
                     quality=q, unit=None)
        for i, (v, q) in enumerate([(10, "GOOD"), (20, "GOOD"), (80, "BAD")])
    ]
    series = AggregateSeries(point_id=point_id, origin_id="station", mode="operational", epoch=1,
                             unit=None, buckets=[_bucket(points, start, end, None, "avg")])
    original = AggregateResponse(method="avg", bucket_ms=60000, series=[series])
    read = AsyncMock(return_value=original)
    monkeypatch.setattr(api.HistoryReader, "aggregate", read)
    args = {"series": [{"point_id": point_id, "mode": "operational"}], "from": start.isoformat(),
            "to": end.isoformat(), "bucket_ms": 60000, "method": "avg"}
    old = client.post("/history/aggregate", json=args)
    assert old.status_code == 200
    assert AggregateResponse.model_validate_json(old.content) == original
    detail = "/history/aggregate/details"
    response = client.post(detail, json=args)
    assert response.status_code == 200
    row = response.json()["series"][0]["buckets"][0]
    assert (row["sample_count"], row["good_count"], row["ineligible_count"]) == (3, 2, 1)
    assert (row["used_count"], row["excluded_count"], row["value"]) == (0, 3, None)
    assert api.public_schema()["paths"][detail]["post"]["x-required-permission"] == "history.read"
    assert client.post(detail, json={**args, "ignore_gaps": True}).status_code == 422
    assert client.get(detail).status_code == 405
    assert read.await_count == 2
    monkeypatch.setattr(api, "MAX_BYTES", len(old.content))
    assert client.post(detail, json=args).status_code == 422


def test_detailed_history_propagates_scope_denial(environment, monkeypatch):
    client, _ = environment
    blocked = AsyncMock(side_effect=AppError(403, "FORBIDDEN", "Access denied."))
    monkeypatch.setattr(api.HistoryReader, "aggregate", blocked)
    args = {"series": [{"point_id": str(uuid4()), "mode": "operational"}],
            "from": "2026-01-01T00:00:00Z", "to": "2026-01-01T00:01:00Z",
            "bucket_ms": 60000, "method": "sum"}
    assert client.post("/history/aggregate/details", json=args).status_code == 403
    blocked.assert_awaited_once()
