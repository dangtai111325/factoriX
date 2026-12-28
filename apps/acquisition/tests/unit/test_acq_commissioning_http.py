"""HTTP connection test: authentication is proven on a real data path and the
overall result always agrees with the stages (factorix_acquisition.commissioning)."""

from __future__ import annotations

from typing import Any

import pytest

import factorix_acquisition.commissioning as commissioning
from factorix_acquisition.commissioning import Commissioner, Stages, overall_status
from factorix_acquisition.config_provider import endpoints_for
from factorix_acquisition.connectors.errors import ConnectorError

GOOD_KEY = "right-key"


class FakeHttp:
    """Source that requires X-API-Key on /api/* and serves a public non-JSON root page."""

    calls: list[tuple[str, dict[str, str]]] = []
    requests: list[tuple[str, str, Any]] = []

    async def request_json(self, method: str, path: str, headers: Any, body: Any = None, **kwargs: Any) -> Any:
        self.requests.append((method, path, body))
        return await self.get_json(path, headers, **kwargs)

    async def request_json_text(self, *args: Any, **kwargs: Any) -> tuple[Any, str]:
        import json
        result = await self.request_json(*args, **kwargs)
        return result, json.dumps(result)

    def __init__(self, base_url: str, allow: Any, timeout_s: float = 5.0, **_: Any) -> None:
        self.base_url = base_url

    async def get_json(self, path: str, headers: dict[str, str] | None = None, *, max_wait_s: float | None = None) -> Any:
        headers = headers or {}
        FakeHttp.calls.append((path, headers))
        if path in {"", "/"}:
            raise ConnectorError("DECODE", "HTTP response is not JSON.")
        if path.startswith("/api/"):
            if headers.get("X-API-Key") != GOOD_KEY:
                raise ConnectorError("AUTH", "HTTP authentication failed (status 401).")
            return {"employee": "E1", "program_no": 7}
        raise ConnectorError("PROTOCOL", "HTTP returned status code 404.")

    async def close(self) -> None:
        return None


class Reports:
    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}

    async def report(self, job_id: str, body: dict[str, Any]) -> None:
        self.items[str(job_id)] = body


def _commissioner(key: str) -> tuple[Commissioner, Reports]:
    async def secret(ref: str) -> str:
        return key

    reports = Reports()
    return Commissioner(reports.report, lambda p, c: endpoints_for(p, c), secret), reports


CONFIG = {"base_url": "http://127.0.0.1:8443", "auth": "api_key", "header_name": "X-API-Key"}


async def _run(monkeypatch: pytest.MonkeyPatch, job: dict[str, Any], key: str = GOOD_KEY) -> dict[str, Any]:
    monkeypatch.setattr(commissioning, "HttpPullConnector", FakeHttp)
    FakeHttp.calls = []
    FakeHttp.requests = []
    commissioner, reports = _commissioner(key)
    await commissioner.run({"id": "j", "protocol": "http", "secret_ref": "s1", "config_json": CONFIG, **job})
    return reports.items["j"]


def _stage(report: dict[str, Any], name: str) -> dict[str, Any]:
    return next(item for item in report["stages"] if item["stage"] == name)


@pytest.mark.asyncio
async def test_wrong_key_fails_auth_on_the_field_path(monkeypatch: pytest.MonkeyPatch) -> None:
    fields = [{"key": "employee", "address": {"method": "GET", "path": "/api/v1/machines/M1/operator", "jsonpath": "$.employee"}}]
    report = await _run(monkeypatch, {"mode": "CONNECTIVITY", "fields": fields}, key="wrong_key_123")
    assert report["status"] == "FAILED"
    assert _stage(report, "REACH")["status"] == "PASSED"
    auth = _stage(report, "AUTH")
    assert auth["status"] == "FAILED" and "401" in auth["detail"] and "API key" in auth["detail"]
    assert FakeHttp.calls[0][0] == "/api/v1/machines/M1/operator"


@pytest.mark.asyncio
async def test_right_key_passes_auth_on_the_test_path(monkeypatch: pytest.MonkeyPatch) -> None:
    report = await _run(monkeypatch, {"mode": "CONNECTIVITY", "fields": [], "test_path": "/api/v1/machines/M1/operator"})
    assert report["status"] == "PASSED"
    assert _stage(report, "AUTH")["status"] == "PASSED"
    assert "GET /api/v1/machines/M1/operator" in _stage(report, "AUTH")["detail"]


@pytest.mark.asyncio
async def test_without_any_path_auth_is_not_verified_and_result_is_consistent(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (GOOD_KEY, "wrong_key_123"):
        report = await _run(monkeypatch, {"mode": "CONNECTIVITY", "fields": []}, key=key)
        assert report["status"] == "PASSED", report
        assert report["diagnostic"] == "" and report["error_code"] is None
        auth = _stage(report, "AUTH")
        assert auth["status"] == "SKIPPED" and auth["detail"] == "Not verified — add a data path"


@pytest.mark.asyncio
async def test_full_test_without_fields_passes_when_its_stages_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    report = await _run(monkeypatch, {"mode": "FULL", "fields": []})
    assert report["status"] == "PASSED"
    assert {item["stage"]: item["status"] for item in report["stages"]} == {
        "REACH": "PASSED",
        "AUTH": "SKIPPED",
        "READ": "NOT_APPLICABLE",
        "SAMPLE": "NOT_APPLICABLE",
        "MAP": "NOT_APPLICABLE",
    }


@pytest.mark.asyncio
async def test_failing_data_path_in_connectivity_mode_shows_the_failed_stage(monkeypatch: pytest.MonkeyPatch) -> None:
    report = await _run(monkeypatch, {"mode": "CONNECTIVITY", "fields": [], "test_path": "/missing"})
    assert report["status"] == "FAILED"
    assert _stage(report, "AUTH")["status"] == "SKIPPED"
    assert _stage(report, "READ")["status"] == "FAILED"
    assert report["diagnostic"].startswith("GET /missing")


def test_overall_status_never_contradicts_the_stages() -> None:
    stages = Stages(["REACH", "AUTH"])
    stages.set("REACH", "PASSED")
    passed, diagnostic = overall_status(False, stages, "")
    assert not passed and stages.by_name["AUTH"]["status"] == "FAILED" and diagnostic
    ok = Stages(["REACH", "AUTH"])
    ok.set("REACH", "PASSED")
    ok.set("AUTH", "SKIPPED", "Not verified — add a data path")
    assert overall_status(True, ok, "") == (True, "")
    broken = Stages(["REACH"])
    broken.set("REACH", "FAILED", "down")
    assert overall_status(True, broken, "")[0] is False


STORED_CONFIG = {**CONFIG, "path": "/", "method": "GET", "rate_limit_per_min": 100, "timeout_ms": 5000}


async def _run_stored(monkeypatch: pytest.MonkeyPatch, job: dict[str, Any], key: str) -> dict[str, Any]:
    monkeypatch.setattr(commissioning, "HttpPullConnector", FakeHttp)
    FakeHttp.calls = []
    FakeHttp.requests = []
    commissioner, reports = _commissioner(key)
    await commissioner.run({"id": "j", "protocol": "http", "secret_ref": "s1", "config_json": STORED_CONFIG, **job})
    return reports.items["j"]


@pytest.mark.asyncio
async def test_test_path_wins_over_the_stored_root_path_wrong_key_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    job = {"mode": "CONNECTIVITY", "fields": [], "test_path": "/api/v1/machines/EQ47-01/operator-program"}
    report = await _run_stored(monkeypatch, job, key="wrong_key_123")
    assert FakeHttp.calls[0][0] == "/api/v1/machines/EQ47-01/operator-program"
    assert report["status"] == "FAILED"
    auth = _stage(report, "AUTH")
    assert auth["status"] == "FAILED" and "401" in auth["detail"]


@pytest.mark.asyncio
async def test_test_path_wins_over_the_stored_root_path_right_key_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    job = {"mode": "CONNECTIVITY", "fields": [], "test_path": "/api/v1/machines/EQ47-01/operator-program"}
    report = await _run_stored(monkeypatch, job, key=GOOD_KEY)
    assert report["status"] == "PASSED"
    assert _stage(report, "AUTH")["status"] == "PASSED"


@pytest.mark.asyncio
async def test_stored_root_path_alone_is_not_a_proof_of_authentication(monkeypatch: pytest.MonkeyPatch) -> None:
    report = await _run_stored(monkeypatch, {"mode": "CONNECTIVITY", "fields": []}, key=GOOD_KEY)
    assert report["status"] == "PASSED"
    assert _stage(report, "AUTH")["status"] == "SKIPPED"


def test_auth_probe_path_precedence() -> None:
    assert commissioning.auth_probe_path("/api/x", "/api/y") == "/api/x"
    assert commissioning.auth_probe_path(None, "/api/y") == "/api/y"
    assert commissioning.auth_probe_path("  ", "/") == ""
    assert commissioning.auth_probe_path(None, None) == ""


POST_CONFIG = {**CONFIG, "method": "POST", "path": "/api/status", "body": '{"view":"status"}'}


@pytest.mark.parametrize("command", ["COMMISSION", "CAPTURE"])
@pytest.mark.parametrize("approved", [None, False, True, 4, 7])
@pytest.mark.asyncio
async def test_read_only_post_requires_explicit_matching_connection_version(
    monkeypatch: pytest.MonkeyPatch, command: str, approved: Any,
) -> None:
    job = {"command_type": command, "config_json": POST_CONFIG, "connection_version": 7, "approved_post_version": approved}
    report = await _run(monkeypatch, job)
    if approved == 7:
        assert report["status"] == "PASSED"
        assert FakeHttp.requests == [("POST", "/api/status", POST_CONFIG["body"])]
    else:
        assert report["status"] == "FAILED" and "read-only" in report["diagnostic"]
        assert not FakeHttp.requests and not FakeHttp.calls


@pytest.mark.asyncio
async def test_same_plan_as_runtime_over_six_paths_and_same_path_both_methods(monkeypatch: pytest.MonkeyPatch) -> None:
    from factorix_acquisition.jobs import http_read_plan
    fields = [{"key": f"f{i}", "address": {"path": f"/api/{i}", "jsonpath": "$.program_no"}} for i in range(7)]
    fields += [
        {"key": "same", "address_json": {"path": "/api/0", "jsonpath": "$.employee"}},
        {"key": "get", "address": {"method": "get", "path": "/api/0", "jsonpath": "$.employee"}},
    ]
    cfg = {**POST_CONFIG, "method": "post"}
    job = {"fields": fields, "config_json": cfg, "connection_version": 3, "approved_post_version": 3}
    report = await _run(monkeypatch, job)
    assert report["status"] == "PASSED", report
    assert [(m, p) for m, p, _ in FakeHttp.requests] == list(http_read_plan(fields, cfg))
    assert FakeHttp.requests == [("POST", f"/api/{i}", cfg["body"]) for i in range(7)] + [("GET", "/api/0", None)]
    stage = _stage(report, "READ")
    assert "8/8 attempted" in stage["detail"] and len(stage["http_paths"]) == 8
    assert all(row["status"] == "PASSED" for row in stage["http_paths"])
    assert report["samples"]["same"] == "E1" and report["samples"]["f6"] == 7


@pytest.mark.asyncio
async def test_untested_and_failed_paths_are_explicit_and_query_is_private(monkeypatch: pytest.MonkeyPatch) -> None:
    fields = [{"key": f"f{i}", "address": {"path": f"/api/{i}?acting=test", "jsonpath": "$.program_no"}} for i in range(7)]
    report = await _run(monkeypatch, {"fields": fields}, key="wrong")
    assert report["status"] == "FAILED"
    assert "1/7 attempted, 6 untested" in report["diagnostic"]
    assert "acting" not in str(report)
    routes = _stage(report, "READ")["http_paths"]
    assert [r["status"] for r in routes] == ["FAILED"] + ["NOT_TESTED"] * 6
    fields[3]["address"]["path"] = "/missing"
    report = await _run(monkeypatch, {"fields": fields})
    assert report["status"] == "FAILED"
    stage = _stage(report, "READ")
    assert stage["status"] == "FAILED" and "7/7 attempted" in stage["detail"]
    assert stage["http_paths"][3] == {"request": "GET /missing", "status": "FAILED"}


@pytest.mark.asyncio
async def test_no_partial_requests_when_field_inherits_post_without_consent(monkeypatch: pytest.MonkeyPatch) -> None:
    fields = [{"key": "x", "address": {"method": "GET"}}, {"key": "y", "address_json": {"method": "POST"}}]
    report = await _run(monkeypatch, {"fields": fields, "connection_version": 1})
    assert report["status"] == "FAILED" and not FakeHttp.requests


def test_center_only_enqueues_post_after_read_approval_for_same_revision() -> None:
    from pydantic import ValidationError
    from factorix.application.collector.commissioning import TestIn, _approve_http_reads
    from factorix.application.collector.schemas import CaptureIn
    from factorix.platform.errors import AppError

    conn = {"version": 3, "protocol": "http", "config_json": CONFIG}
    for model in (TestIn, CaptureIn):
        with pytest.raises(ValidationError):
            model.model_validate({"approved_post_version": True})
    for meta in [
        {"fields": [{"address": {"method": "POST"}}]},
        {"fields": [{"address": {"method": "GET"}, "address_json": {"method": "post"}}]},
        {"config_override": POST_CONFIG},
    ]:
        with pytest.raises(AppError) as denied:
            _approve_http_reads(meta, conn, None)
        assert denied.value.code == "POST_READ_CONFIRMATION_REQUIRED"
        with pytest.raises(AppError) as stale:
            _approve_http_reads(meta, conn, 2)
        assert stale.value.code == "POST_READ_STALE"
        _approve_http_reads(meta, conn, 3)
        assert meta["approved_post_version"] == 3
    with pytest.raises(AppError):
        _approve_http_reads({"command_type": "CAPTURE"}, {**conn, "config_json": POST_CONFIG}, None)
    _approve_http_reads({"fields": [{"address": {"method": "GET"}}]}, {**conn, "config_json": POST_CONFIG}, None)
