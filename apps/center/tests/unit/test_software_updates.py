"""Focused tests for Demo V1 software update admin API and signed agent polling IPC."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from factorix.application import software_updates as U
from factorix.modules.identity import CSRF_COOKIE, SESSION_COOKIE
from factorix.platform import permissions as P
from factorix.platform.errors import AppError
from factorix.platform.security import hash_token
from factorix.transport.http import deps as deps_mod

SECRET = "0123456789abcdef" * 4
INSTANCE = "11111111-2222-4333-8444-555555555555"
KEY = SECRET.encode("ascii")


@pytest.fixture(autouse=True)
def _update_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("FACTORIX_DATA_DIR", str(tmp_path))
    monkeypatch.delenv(U.SECRET_FILE_ENV, raising=False)
    monkeypatch.delenv(U.INSTANCE_ID_ENV, raising=False)
    monkeypatch.delenv("FACTORIX_RELEASE_VERSION", raising=False)
    monkeypatch.delenv("FACTORIX_RELEASE_COMMIT", raising=False)


def _configure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, secret: str = SECRET, suffix: str = "\n") -> Path:
    path = tmp_path / "update-secret"
    path.write_bytes(secret.encode("ascii") + suffix.encode("ascii"))
    monkeypatch.setenv(U.SECRET_FILE_ENV, str(path))
    monkeypatch.setenv(U.INSTANCE_ID_ENV, INSTANCE)
    return path


def _status_body(phase: str = "idle", **extra: Any) -> bytes:
    payload: dict[str, Any] = {
        "current_version": "1.0.0",
        "current_commit": "abc123",
        "phase": phase,
    }
    payload.update(extra)
    return json.dumps(payload, separators=(",", ":")).encode("utf-8")


def _signed_request_headers(
    body: bytes,
    *,
    nonce: str | None = None,
    timestamp: int | None = None,
    instance: str = INSTANCE,
    key: bytes = KEY,
) -> tuple[dict[str, str], str]:
    nonce_value = nonce or secrets.token_hex(16)
    ts_value = str(int(time.time()) if timestamp is None else timestamp)
    signature = U.sign_poll(key, "request", instance, ts_value, nonce_value, body)
    headers = {
        "Content-Type": "application/json",
        U.HEADER_INSTANCE: instance,
        U.HEADER_TIMESTAMP: ts_value,
        U.HEADER_NONCE: nonce_value,
        U.HEADER_SIGNATURE: signature,
    }
    return headers, nonce_value


def _assert_signed_response(response: Any, nonce: str, *, key: bytes = KEY, instance: str = INSTANCE) -> None:
    assert response.headers[U.HEADER_INSTANCE] == instance
    assert response.headers[U.HEADER_NONCE] == nonce
    timestamp = response.headers[U.HEADER_TIMESTAMP]
    expected = U.sign_poll(key, "response", instance, timestamp, nonce, response.content)
    assert hmac.compare_digest(expected, response.headers[U.HEADER_SIGNATURE])


def test_unmanaged_without_valid_secret_or_instance(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert U.admin_status() == {
        "managed": False,
        "agent_online": False,
        "current_version": "dev",
        "current_commit": "unknown",
        "phase": "idle",
    }
    monkeypatch.setenv("FACTORIX_RELEASE_VERSION", "1.0.0-beta.1")
    monkeypatch.setenv("FACTORIX_RELEASE_COMMIT", "deadbeef")
    status = U.admin_status()
    assert status["current_version"] == "1.0.0-beta.1"
    assert status["current_commit"] == "deadbeef"
    assert status["managed"] is False

    secret_path = tmp_path / "secret-only"
    secret_path.write_text(SECRET, encoding="ascii")
    monkeypatch.setenv(U.SECRET_FILE_ENV, str(secret_path))
    assert U.admin_status()["managed"] is False

    monkeypatch.setenv(U.INSTANCE_ID_ENV, "not-a-uuid")
    assert U.admin_status()["managed"] is False

    monkeypatch.setenv(U.INSTANCE_ID_ENV, INSTANCE)
    assert U.admin_status()["managed"] is True

    monkeypatch.delenv(U.SECRET_FILE_ENV)
    assert U.admin_status()["managed"] is False


@pytest.mark.parametrize(
    "bad_secret",
    ["A" * 64, "0" * 63, "0" * 65, "g" * 64, "0123456789ABCDEF" * 4],
)
def test_invalid_secret_file_is_unmanaged(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    bad_secret: str,
) -> None:
    monkeypatch.setenv(U.INSTANCE_ID_ENV, INSTANCE)
    path = tmp_path / "bad-secret"
    path.write_text(bad_secret, encoding="ascii")
    monkeypatch.setenv(U.SECRET_FILE_ENV, str(path))
    assert U.admin_status()["managed"] is False
    with pytest.raises(AppError) as exc:
        U.queue_check()
    assert (exc.value.status, exc.value.code) == (409, "UPDATE_UNMANAGED")


def test_secret_file_whitespace_is_stripped_and_key_is_literal_ascii(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _configure(monkeypatch, tmp_path, suffix=" \t\r\n")
    identity = U.resolve_identity()
    assert identity is not None
    assert identity.instance_id == INSTANCE
    assert identity.key == KEY and len(identity.key) == 64

    body = _status_body("available", target_version="1.1.0")
    headers, nonce = _signed_request_headers(body)
    response_bytes, response_headers = U.handle_agent_poll(headers=headers, raw_body=body)
    assert response_headers[U.HEADER_NONCE] == nonce
    assert response_headers[U.HEADER_SIGNATURE] == U.sign_poll(
        KEY,
        "response",
        INSTANCE,
        response_headers[U.HEADER_TIMESTAMP],
        nonce,
        response_bytes,
    )
    assert SECRET not in response_bytes.decode("utf-8")


def test_admin_routes_are_administrator_rbac_allowlisted() -> None:
    routes = (
        ("GET", "/api/software-updates/status"),
        ("POST", "/api/software-updates/check"),
        ("POST", "/api/software-updates/apply"),
    )
    for method, path in routes:
        assert P.permission_for_route(method, path) == P.ADMIN_SYSTEM
        assert P.authorize_request({"role": P.ADMINISTRATOR}, method, path) == P.ADMIN_SYSTEM
        with pytest.raises(AppError) as exc:
            P.authorize_request({"role": P.VIEWER}, method, path)
        assert (exc.value.status, exc.value.code) == (403, "FORBIDDEN")
        with pytest.raises(AppError) as exc:
            P.authorize_request({"role": P.ADMINISTRATOR}, method, "/api/software-updates/not-allowed")
        assert exc.value.code == "FORBIDDEN"
    assert P.permission_for_route("POST", "/api/software-updates/agent/poll") is None


async def test_admin_guard_requires_session_csrf_and_administrator(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _configure(monkeypatch, tmp_path)
    from factorix.transport import app as app_mod

    csrf_token = "csrf-token-value"
    principal = {
        "session_id": uuid4(),
        "tenant_id": uuid4(),
        "admin_id": uuid4(),
        "login": "admin",
        "email": "admin@example.com",
        "full_name": "Admin",
        "locale": "en",
        "timezone": "UTC",
        "csrf_hash": hash_token(csrf_token),
        "role": P.ADMINISTRATOR,
    }

    async def fake_principal(_session: Any, token: str | None) -> dict[str, Any]:
        if token != "session-token":
            raise AppError(401, "UNAUTHENTICATED", "Authentication required.")
        return principal

    async def no_db():
        yield object()

    monkeypatch.setattr(deps_mod, "principal_from_token", fake_principal)
    monkeypatch.setitem(app_mod.app.dependency_overrides, deps_mod.db_session, no_db)
    headers = {"cookie": f"{SESSION_COOKIE}=session-token; {CSRF_COOKIE}=csrf-token-value"}

    async with AsyncClient(transport=ASGITransport(app=app_mod.app), base_url="http://test") as client:
        assert (await client.get("/api/software-updates/status")).status_code == 401
        bad_cookie = await client.get("/api/software-updates/status", headers={"cookie": f"{SESSION_COOKIE}=bad"})
        assert (bad_cookie.status_code, bad_cookie.json()["error"]["code"]) == (401, "UNAUTHENTICATED")
        missing_csrf = await client.post("/api/software-updates/check", json={}, headers=headers)
        assert (missing_csrf.status_code, missing_csrf.json()["error"]["code"]) == (403, "CSRF")
        _poll_direct("idle")
        ok = await client.post(
            "/api/software-updates/check",
            json={},
            headers={**headers, "x-csrf-token": csrf_token},
        )
        assert ok.status_code == 200 and ok.json()["managed"] is True

        principal["role"] = P.VIEWER
        forbidden = await client.get("/api/software-updates/status", headers=headers)
        assert (forbidden.status_code, forbidden.json()["error"]["code"]) == (403, "FORBIDDEN")


async def test_admin_queue_poll_redelivery_ack_and_apply(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _configure(monkeypatch, tmp_path)
    from factorix.transport import app as app_mod

    async def fake_admin() -> dict[str, Any]:
        return {"role": P.ADMINISTRATOR, "tenant_id": str(uuid4()), "admin_id": str(uuid4())}

    monkeypatch.setitem(app_mod.app.dependency_overrides, deps_mod.admin, fake_admin)
    async with AsyncClient(transport=ASGITransport(app=app_mod.app), base_url="http://test") as client:
        status = await client.get("/api/software-updates/status")
        assert status.status_code == 200
        assert status.json() == {
            "managed": True,
            "agent_online": False,
            "current_version": "dev",
            "current_commit": "unknown",
            "phase": "idle",
        }
        offline_check = await client.post("/api/software-updates/check", json={})
        assert offline_check.status_code == 409
        assert offline_check.json()["error"]["code"] == "UPDATE_AGENT_OFFLINE"

        body_ready = _status_body("idle")
        headers_ready, nonce_ready = _signed_request_headers(body_ready)
        poll_ready = await client.post("/api/software-updates/agent/poll", content=body_ready, headers=headers_ready)
        assert poll_ready.status_code == 200 and poll_ready.json()["operation"] is None
        _assert_signed_response(poll_ready, nonce_ready)

        checked = await client.post("/api/software-updates/check", json={})
        assert checked.status_code == 200
        checked_body = checked.json()
        check_op = checked_body["operation_id"]
        assert checked_body["phase"] == "checking"

        conflict = await client.post("/api/software-updates/check", json={})
        assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "UPDATE_OPERATION_PENDING"

        body_one = _status_body("idle")
        headers_one, nonce_one = _signed_request_headers(body_one)
        poll_one = await client.post("/api/software-updates/agent/poll", content=body_one, headers=headers_one)
        assert poll_one.status_code == 200
        _assert_signed_response(poll_one, nonce_one)
        assert poll_one.json()["operation"] == {"operation_id": check_op, "type": "check"}

        # Response lost: same pending operation is redelivered with the same operation_id.
        body_two = _status_body("idle")
        headers_two, nonce_two = _signed_request_headers(body_two)
        poll_two = await client.post("/api/software-updates/agent/poll", content=body_two, headers=headers_two)
        assert poll_two.status_code == 200
        _assert_signed_response(poll_two, nonce_two)
        assert poll_two.json()["operation"] == {"operation_id": check_op, "type": "check"}
        assert (await client.get("/api/software-updates/status")).json()["phase"] == "checking"

        # Agent reports the operation id: pending is acknowledged and no longer redelivered.
        body_ack = _status_body(
            "available",
            target_version="1.1.0",
            release_id="rel-1",
            plan_id="plan-1",
            release_notes="Security fixes",
            operation_id=check_op,
            updated_at="2026-12-16T08:30:00Z",
        )
        headers_ack, nonce_ack = _signed_request_headers(body_ack)
        poll_ack = await client.post("/api/software-updates/agent/poll", content=body_ack, headers=headers_ack)
        assert poll_ack.status_code == 200 and poll_ack.json()["operation"] is None
        _assert_signed_response(poll_ack, nonce_ack)

        status_after = (await client.get("/api/software-updates/status")).json()
        assert status_after["agent_online"] is True
        assert status_after["phase"] == "available"
        assert status_after["current_version"] == "1.0.0"
        assert status_after["current_commit"] == "abc123"
        assert status_after["target_version"] == "1.1.0"
        assert status_after["operation_id"] == check_op
        assert status_after["updated_at"] == "2026-12-16T08:30:00Z"

        invalid_apply = await client.post(
            "/api/software-updates/apply",
            json={"release_id": "rel-1", "plan_id": "plan-1", "confirm_downtime": False},
        )
        assert invalid_apply.status_code == 422

        applied = await client.post(
            "/api/software-updates/apply",
            json={"release_id": "rel-1", "plan_id": "plan-1", "confirm_downtime": True},
        )
        assert applied.status_code == 200
        apply_body = applied.json()
        apply_op = apply_body["operation_id"]
        assert apply_body["phase"] == "preparing"

        body_apply = _status_body("available", target_version="1.1.0", release_id="rel-1", plan_id="plan-1")
        headers_apply, nonce_apply = _signed_request_headers(body_apply)
        poll_apply = await client.post("/api/software-updates/agent/poll", content=body_apply, headers=headers_apply)
        assert poll_apply.status_code == 200
        _assert_signed_response(poll_apply, nonce_apply)
        assert poll_apply.json()["operation"] == {
            "operation_id": apply_op,
            "type": "apply",
            "release_id": "rel-1",
            "plan_id": "plan-1",
            "confirm_downtime": True,
        }

        body_done = _status_body("applying", target_version="1.1.0", operation_id=apply_op)
        headers_done, nonce_done = _signed_request_headers(body_done)
        poll_done = await client.post("/api/software-updates/agent/poll", content=body_done, headers=headers_done)
        assert poll_done.status_code == 200 and poll_done.json()["operation"] is None
        _assert_signed_response(poll_done, nonce_done)

        busy_check = await client.post("/api/software-updates/check", json={})
        assert busy_check.status_code == 409
        assert busy_check.json()["error"]["code"] == "UPDATE_AGENT_BUSY"
        busy_apply = await client.post(
            "/api/software-updates/apply",
            json={"release_id": "rel-1", "plan_id": "plan-1", "confirm_downtime": True},
        )
        assert busy_apply.status_code == 409
        assert busy_apply.json()["error"]["code"] == "UPDATE_AGENT_BUSY"


async def test_poll_auth_expiry_replay_instance_and_body_validation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from factorix.transport import app as app_mod

    # Unmanaged poll has no key and is rejected cleanly.
    body = _status_body("idle")
    headers, _nonce = _signed_request_headers(body)
    async with AsyncClient(transport=ASGITransport(app=app_mod.app), base_url="http://test") as client:
        unmanaged = await client.post("/api/software-updates/agent/poll", content=body, headers=headers)
        assert unmanaged.status_code == 409 and unmanaged.json()["error"]["code"] == "UPDATE_UNMANAGED"

    _configure(monkeypatch, tmp_path)

    async with AsyncClient(transport=ASGITransport(app=app_mod.app), base_url="http://test") as client:
        bad_sig_headers, _ = _signed_request_headers(body, key=b"f" * 64)
        bad_sig = await client.post("/api/software-updates/agent/poll", content=body, headers=bad_sig_headers)
        assert bad_sig.status_code == 401 and bad_sig.json()["error"]["code"] == "UPDATE_AUTH_FAILED"

        wrong_instance = str(uuid4())
        wrong_headers, _ = _signed_request_headers(body, instance=wrong_instance)
        wrong = await client.post("/api/software-updates/agent/poll", content=body, headers=wrong_headers)
        assert wrong.status_code == 401

        expired_headers, _ = _signed_request_headers(body, timestamp=int(time.time()) - U.POLL_WINDOW_S - 1)
        expired = await client.post("/api/software-updates/agent/poll", content=body, headers=expired_headers)
        assert expired.status_code == 401

        future_headers, _ = _signed_request_headers(body, timestamp=int(time.time()) + U.POLL_WINDOW_S + 5)
        future = await client.post("/api/software-updates/agent/poll", content=body, headers=future_headers)
        assert future.status_code == 401

        missing_headers = dict(headers)
        missing_headers.pop(U.HEADER_SIGNATURE)
        missing = await client.post("/api/software-updates/agent/poll", content=body, headers=missing_headers)
        assert missing.status_code == 401

        # A valid signed poll consumes its nonce once.
        valid_headers, valid_nonce = _signed_request_headers(body)
        first = await client.post("/api/software-updates/agent/poll", content=body, headers=valid_headers)
        assert first.status_code == 200
        _assert_signed_response(first, valid_nonce)
        replay = await client.post("/api/software-updates/agent/poll", content=body, headers=valid_headers)
        assert replay.status_code == 401 and replay.json()["error"]["code"] == "UPDATE_AUTH_FAILED"

        # HMAC covers the exact bytes, including whitespace.
        spaced_body = (
            b'{ "current_version" : "2.0.0" , "current_commit" : "def456" , "phase" : "available" }'
        )
        spaced_headers, spaced_nonce = _signed_request_headers(spaced_body)
        spaced = await client.post("/api/software-updates/agent/poll", content=spaced_body, headers=spaced_headers)
        assert spaced.status_code == 200
        _assert_signed_response(spaced, spaced_nonce)
        assert U.admin_status()["current_version"] == "2.0.0"

        # Valid signature over invalid status payload is a 422, not an auth bypass.
        bad_body = b'{"current_version":"1.0.0","current_commit":"abc","phase":"IDLE"}'
        bad_body_headers, _ = _signed_request_headers(bad_body)
        bad = await client.post("/api/software-updates/agent/poll", content=bad_body, headers=bad_body_headers)
        assert bad.status_code == 422 and bad.json()["error"]["code"] == "INVALID_UPDATE_STATUS"


def test_pending_operation_expires_with_failure_status(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _configure(monkeypatch, tmp_path)
    ready = _status_body("idle")
    ready_headers, _ = _signed_request_headers(ready)
    U.handle_agent_poll(headers=ready_headers, raw_body=ready)
    queued = U.queue_check()
    operation_id = queued["operation_id"]
    state_path = tmp_path / "software-updates" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["pending_operation"]["created_at"] = time.time() - U.PENDING_TTL_S - 5
    state_path.write_text(json.dumps(state, separators=(",", ":")), encoding="utf-8")

    expired_status = U.admin_status()
    assert expired_status["phase"] == "failed"
    assert expired_status["operation_id"] == operation_id
    assert "expired" in expired_status["error"].lower()

    body = _status_body("idle")
    headers, nonce = _signed_request_headers(body)
    response_bytes, response_headers = U.handle_agent_poll(headers=headers, raw_body=body)
    assert response_headers[U.HEADER_NONCE] == nonce
    response = json.loads(response_bytes)
    assert response["operation"] is None
    after = U.admin_status()
    assert after["phase"] == "failed"
    assert after["operation_id"] == operation_id
    assert "expired" in after["error"].lower()


def test_secret_never_logged_or_returned(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    _configure(monkeypatch, tmp_path)
    body = _status_body("idle")
    bad_headers, _ = _signed_request_headers(body, key=b"0" * 64)
    with caplog.at_level("DEBUG"):
        with pytest.raises(AppError) as exc:
            U.handle_agent_poll(headers=bad_headers, raw_body=body)
        status = U.admin_status()
    assert exc.value.code == "UPDATE_AUTH_FAILED"
    assert SECRET not in caplog.text
    assert SECRET not in str(exc.value)
    assert SECRET not in json.dumps(status)
    assert hashlib.sha256(KEY).hexdigest() not in json.dumps(status)


def _poll_direct(phase: str, **extra: Any) -> dict[str, Any]:
    body = _status_body(phase, **extra)
    headers, nonce = _signed_request_headers(body)
    response_bytes, response_headers = U.handle_agent_poll(headers=headers, raw_body=body)
    assert response_headers[U.HEADER_NONCE] == nonce
    return json.loads(response_bytes)


def test_managed_agent_revision_is_distinct_from_running_image(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _configure(monkeypatch, tmp_path)
    monkeypatch.setenv("FACTORIX_RELEASE_COMMIT", "a" * 40)
    monkeypatch.setenv("FACTORIX_RELEASE_VERSION", "dev")
    _poll_direct("available", current_commit="b" * 40, target_version="1.1.0", release_id="r", plan_id="p")
    status = U.admin_status()
    assert status["current_commit"] == "b" * 40
    assert status["running_commit"] == "a" * 40
    assert status["running_version"] == "dev"
    with pytest.raises(AppError) as mismatch:
        U.queue_apply("r", "p")
    assert mismatch.value.code == "UPDATE_RUNTIME_MISMATCH"
    monkeypatch.setenv("FACTORIX_RELEASE_COMMIT", "b" * 40)
    assert "running_commit" not in U.admin_status()
    assert U.queue_apply("r", "p")["phase"] == "preparing"


def test_queue_eligibility_online_available_busy_and_exact_plan(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _configure(monkeypatch, tmp_path)
    with pytest.raises(AppError) as offline:
        U.queue_check()
    assert (offline.value.status, offline.value.code) == (409, "UPDATE_AGENT_OFFLINE")
    with pytest.raises(AppError) as offline_apply:
        U.queue_apply("rel-1", "plan-1")
    assert (offline_apply.value.status, offline_apply.value.code) == (409, "UPDATE_AGENT_OFFLINE")

    _poll_direct("available", target_version="1.1.0", release_id="rel-1", plan_id="plan-1")
    with pytest.raises(AppError) as wrong_release:
        U.queue_apply("rel-2", "plan-1")
    assert (wrong_release.value.status, wrong_release.value.code) == (409, "UPDATE_PLAN_MISMATCH")
    with pytest.raises(AppError) as wrong_plan:
        U.queue_apply("rel-1", "plan-2")
    assert (wrong_plan.value.status, wrong_plan.value.code) == (409, "UPDATE_PLAN_MISMATCH")

    applied = U.queue_apply("rel-1", "plan-1")
    apply_op = applied["operation_id"]
    assert applied["phase"] == "preparing"

    # The agent acknowledges the operation while still busy; pending is gone but duplicates stay blocked.
    acked = _poll_direct("checking", release_id="rel-1", plan_id="plan-1", operation_id=apply_op)
    assert acked["operation"] is None
    with pytest.raises(AppError) as busy_check:
        U.queue_check()
    assert (busy_check.value.status, busy_check.value.code) == (409, "UPDATE_AGENT_BUSY")
    with pytest.raises(AppError) as busy_apply:
        U.queue_apply("rel-1", "plan-1")
    assert (busy_apply.value.status, busy_apply.value.code) == (409, "UPDATE_AGENT_BUSY")

    for phase in sorted(U.BUSY_PHASES):
        _poll_direct(phase, release_id="rel-1", plan_id="plan-1")
        with pytest.raises(AppError) as busy:
            U.queue_check()
        assert (busy.value.status, busy.value.code) == (409, "UPDATE_AGENT_BUSY")

    _poll_direct("idle")
    with pytest.raises(AppError) as not_available:
        U.queue_apply("rel-1", "plan-1")
    assert (not_available.value.status, not_available.value.code) == (409, "UPDATE_NOT_AVAILABLE")

    _poll_direct("available", release_id="rel-1", plan_id="plan-1")
    retried = U.queue_check()
    assert retried["phase"] == "checking"


def test_timeout_and_disconnect_allow_retry_check_after_fresh_idle_poll(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure(monkeypatch, tmp_path)
    _poll_direct("idle")
    queued = U.queue_check()
    old_op = queued["operation_id"]

    state_path = tmp_path / "software-updates" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["pending_operation"]["created_at"] = time.time() - U.PENDING_TTL_S - 5
    state["last_poll_at"] = time.time() - U.AGENT_ONLINE_WINDOW_S - 5
    state_path.write_text(json.dumps(state, separators=(",", ":")), encoding="utf-8")

    with pytest.raises(AppError) as disconnected:
        U.queue_check()
    assert (disconnected.value.status, disconnected.value.code) == (409, "UPDATE_AGENT_OFFLINE")

    fresh = _poll_direct("idle")
    assert fresh["operation"] is None
    retried = U.queue_check()
    assert retried["operation_id"] != old_op
    assert retried["phase"] == "checking"


class _FakePollRequest:
    def __init__(self, headers: dict[str, str], chunks: list[bytes]) -> None:
        self.headers = headers
        self._chunks = chunks
        self.consumed = False

    async def stream(self):
        self.consumed = True
        for chunk in self._chunks:
            yield chunk


async def test_poll_body_is_bounded_before_buffering(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from factorix.transport import app as app_mod
    from factorix.transport.http.routers import software_updates as router_mod

    limit = U.MAX_POLL_BODY_BYTES
    declared = _FakePollRequest({"content-length": str(limit + 1)}, [b"x" * (limit + 1)])
    with pytest.raises(AppError) as too_large:
        await router_mod._read_bounded_poll_body(declared)
    assert (too_large.value.status, too_large.value.code) == (413, "UPDATE_PAYLOAD_TOO_LARGE")
    assert declared.consumed is False

    streamed = _FakePollRequest({}, [b"a" * (limit // 2), b"b" * (limit // 2 + 1)])
    with pytest.raises(AppError) as streamed_large:
        await router_mod._read_bounded_poll_body(streamed)
    assert (streamed_large.value.status, streamed_large.value.code) == (413, "UPDATE_PAYLOAD_TOO_LARGE")

    exact = _FakePollRequest({}, [b"ok" * (limit // 2)])
    assert await router_mod._read_bounded_poll_body(exact) == b"ok" * (limit // 2)

    negative = _FakePollRequest({"content-length": "-1"}, [])
    with pytest.raises(AppError) as bad_length:
        await router_mod._read_bounded_poll_body(negative)
    assert bad_length.value.status == 400

    _configure(monkeypatch, tmp_path)
    async with AsyncClient(transport=ASGITransport(app=app_mod.app), base_url="http://test") as client:
        oversized = await client.post(
            "/api/software-updates/agent/poll",
            content=b"x" * (limit + 1),
            headers={"content-type": "application/json"},
        )
        assert oversized.status_code == 413
        assert oversized.json()["error"]["code"] == "UPDATE_PAYLOAD_TOO_LARGE"
    with pytest.raises(AppError) as direct:
        U.handle_agent_poll(headers={}, raw_body=b"x" * (limit + 1))
    assert direct.value.status == 413


def test_busy_heartbeats_retain_operation_progress_and_replay_defense(monkeypatch, tmp_path):
    from types import SimpleNamespace

    _configure(monkeypatch, tmp_path)
    now = int(time.time())
    monkeypatch.setattr(U, "time", SimpleNamespace(time=lambda: now))

    def send(body, nonce):
        headers, _ = _signed_request_headers(body, nonce=nonce, timestamp=now)
        response, _ = U.handle_agent_poll(headers=headers, raw_body=body)
        return json.loads(response)["operation"]

    ready = _status_body("available", release_id="release", plan_id="plan")
    assert send(ready, "a" * 32) is None
    queued = U.queue_apply("release", "plan")
    op = send(ready, "b" * 32)
    assert op["operation_id"] == queued["operation_id"]
    stamp = U._iso_now(now)
    busy = _status_body("downloading", operation_id=op["operation_id"], updated_at=stamp)
    for n in range(16):
        if n:
            now += 6
        if n not in {6, 7}:  # Two missed notifications must not imply a disconnected Agent.
            assert send(busy, f"{n:032x}") is None
        status = U.admin_status()
        assert status["agent_online"] and status["phase"] == "downloading"
        assert status["updated_at"] == stamp and status["operation_id"] == op["operation_id"]
        with pytest.raises(AppError) as blocked:
            U.queue_check()
        assert blocked.value.code == "UPDATE_AGENT_BUSY"
    with pytest.raises(AppError) as repeated:
        send(busy, "0" * 32)
    assert repeated.value.code == "UPDATE_AUTH_FAILED"
    now += 31
    assert not U.admin_status()["agent_online"]
    assert send(busy, "c" * 32) is None
    assert U.admin_status()["agent_online"]


async def test_slow_state_fsync_does_not_block_async_routes(monkeypatch, tmp_path):
    import asyncio
    import threading

    from factorix.transport.http.routers import software_updates as routes

    _configure(monkeypatch, tmp_path)
    loop_thread = threading.get_ident()
    release, entered = threading.Event(), threading.Event()
    write = U._write_state

    def slow_write(path, state):
        assert threading.get_ident() != loop_thread
        entered.set()
        assert release.wait(3)
        write(path, state)

    monkeypatch.setattr(U, "_write_state", slow_write)
    body = _status_body()
    headers, _ = _signed_request_headers(body)
    task = asyncio.create_task(routes.software_update_agent_poll(_FakePollRequest(headers, [body])))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        assert not task.done()
    finally:
        release.set()
    assert (await task).status_code == 200
    assert (await routes.software_update_status({}))["agent_online"]
