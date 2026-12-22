"""Demo V1 software update admin state and authenticated agent polling IPC.

State is intentionally process-shared through one locked JSON file under
``FACTORIX_DATA_DIR/software-updates`` because the appliance serves the same app
from both the HTTP (:8080) and HTTPS (:8443) uvicorn processes. No database or
schema change is involved, and this module never invokes Docker.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from factorix_core.secret_files import SecretError, read_secret_file

from factorix.platform.errors import AppError
from factorix.platform.settings import get_settings

try:
    import fcntl
except ImportError:  # pragma: no cover - appliance/tests run on POSIX
    fcntl = None  # type: ignore[assignment]

SECRET_FILE_ENV = "FACTORIX_UPDATE_SECRET_FILE"
INSTANCE_ID_ENV = "FACTORIX_UPDATE_INSTANCE_ID"

HEADER_INSTANCE = "X-Factorix-Update-Instance"
HEADER_TIMESTAMP = "X-Factorix-Update-Timestamp"
HEADER_NONCE = "X-Factorix-Update-Nonce"
HEADER_SIGNATURE = "X-Factorix-Update-Signature"

SIGNATURE_PREFIX = "factorix-software-update-poll-v1"
POLL_WINDOW_S = 300
NONCE_RETENTION_S = 600
AGENT_ONLINE_WINDOW_S = 30.0
PENDING_TTL_S = 120.0
MAX_POLL_BODY_BYTES = 64 * 1024

BUSY_PHASES = frozenset({"checking", "downloading", "verifying", "preparing", "applying", "restarting"})

PHASES = frozenset(
    {
        "idle",
        "checking",
        "available",
        "up_to_date",
        "downloading",
        "verifying",
        "preparing",
        "applying",
        "restarting",
        "committed",
        "rolled_back",
        "failed",
        "manual_recovery_required",
    }
)
Phase = Literal[
    "idle",
    "checking",
    "available",
    "up_to_date",
    "downloading",
    "verifying",
    "preparing",
    "applying",
    "restarting",
    "committed",
    "rolled_back",
    "failed",
    "manual_recovery_required",
]

_OPTIONAL_STATUS_FIELDS = (
    "target_version",
    "release_id",
    "plan_id",
    "release_notes",
    "operation_id",
    "message",
    "error",
    "updated_at",
)
_THREAD_LOCK = threading.RLock()


@dataclass(frozen=True)
class UpdateIdentity:
    instance_id: str
    key: bytes


class AgentPollIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_version: str = Field(min_length=1, max_length=200)
    current_commit: str = Field(min_length=1, max_length=200)
    phase: Phase
    target_version: str | None = Field(default=None, max_length=200)
    release_id: str | None = Field(default=None, max_length=200)
    plan_id: str | None = Field(default=None, max_length=200)
    release_notes: str | None = Field(default=None, max_length=8000)
    operation_id: str | None = Field(default=None, max_length=200)
    message: str | None = Field(default=None, max_length=4000)
    error: str | None = Field(default=None, max_length=4000)
    updated_at: str | None = Field(default=None, max_length=64)

    @field_validator("current_version", "current_commit", mode="before")
    @classmethod
    def _strip_required(cls, value: Any) -> Any:
        if isinstance(value, str):
            cleaned = value.strip()
            if not cleaned:
                raise ValueError("must not be empty")
            return cleaned
        return value


class UpdateCheckIn(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UpdateApplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    release_id: str = Field(min_length=1, max_length=200)
    plan_id: str = Field(min_length=1, max_length=200)
    confirm_downtime: Literal[True]

    @field_validator("release_id", "plan_id", mode="before")
    @classmethod
    def _strip_id(cls, value: Any) -> Any:
        if isinstance(value, str):
            cleaned = value.strip()
            if not cleaned:
                raise ValueError("must not be empty")
            return cleaned
        return value


def resolve_identity(environ: Mapping[str, str] | None = None) -> UpdateIdentity | None:
    """Return the configured instance id + literal HMAC key bytes, or None when unmanaged."""
    env = os.environ if environ is None else environ
    raw_instance = env.get(INSTANCE_ID_ENV, "")
    if not isinstance(raw_instance, str):
        return None
    try:
        instance_id = str(UUID(raw_instance.strip()))
    except (ValueError, AttributeError):
        return None
    secret_path = env.get(SECRET_FILE_ENV, "")
    if not isinstance(secret_path, str) or not secret_path.strip():
        return None
    try:
        secret = read_secret_file(secret_path.strip(), env_name=SECRET_FILE_ENV)
    except (SecretError, OSError):
        return None
    if len(secret) != 64 or any(ch not in "0123456789abcdef" for ch in secret):
        return None
    return UpdateIdentity(instance_id=instance_id, key=secret.encode("ascii"))


def _env_release_version() -> str:
    return (os.environ.get("FACTORIX_RELEASE_VERSION") or "").strip() or "dev"


def _env_release_commit() -> str:
    return (os.environ.get("FACTORIX_RELEASE_COMMIT") or "").strip() or "unknown"


def _iso_now(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _state_directory() -> Path:
    raw = (os.environ.get("FACTORIX_DATA_DIR") or "").strip()
    if not raw:
        try:
            raw = (get_settings().data_dir or "").strip()
        except Exception:  # noqa: BLE001 - keep status available without full settings
            raw = ""
    base = Path(raw) if raw else Path(tempfile.gettempdir()) / "factorix"
    return base / "software-updates"


def _empty_state() -> dict[str, Any]:
    return {
        "version": 1,
        "instance_id": None,
        "status": None,
        "last_poll_at": None,
        "pending_operation": None,
        "nonces": {},
    }


def _read_state(path: Path) -> dict[str, Any]:
    state = _empty_state()
    if not path.is_file():
        return state
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return state
    if isinstance(loaded, dict):
        for key in state:
            if key in loaded:
                state[key] = loaded[key]
    if not isinstance(state.get("nonces"), dict):
        state["nonces"] = {}
    return state


def _write_state(path: Path, state: dict[str, Any]) -> None:
    data = json.dumps(state, separators=(",", ":"), sort_keys=True).encode("utf-8")
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


@contextmanager
def _state_tx(*, write: bool = False) -> Iterator[dict[str, Any]]:
    directory = _state_directory()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = directory / "state.lock"
    state_path = directory / "state.json"
    with _THREAD_LOCK:
        with open(lock_path, "a+b") as lock_file:
            if fcntl is not None:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                state = _read_state(state_path)
                yield state
                if write:
                    _write_state(state_path, state)
            finally:
                if fcntl is not None:
                    try:
                        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass


def _ensure_instance(state: dict[str, Any], instance_id: str) -> None:
    if state.get("instance_id") == instance_id:
        return
    state.clear()
    state.update(_empty_state())
    state["instance_id"] = instance_id


def _prune_nonces(state: dict[str, Any], now: float) -> None:
    nonces = state.get("nonces")
    if not isinstance(nonces, dict):
        state["nonces"] = {}
        return
    state["nonces"] = {
        key: value
        for key, value in nonces.items()
        if isinstance(key, str) and isinstance(value, (int, float)) and float(value) > now
    }


def _pending_expired(pending: Mapping[str, Any], now: float) -> bool:
    created = pending.get("created_at")
    return not isinstance(created, (int, float)) or now - float(created) > PENDING_TTL_S


def _expire_pending(state: dict[str, Any], now: float) -> dict[str, Any] | None:
    pending = state.get("pending_operation")
    if isinstance(pending, dict) and _pending_expired(pending, now):
        state["pending_operation"] = None
        return pending
    return None


def _base_status() -> dict[str, Any]:
    return {
        "current_version": _env_release_version(),
        "current_commit": _env_release_commit(),
        "phase": "idle",
    }


def _agent_online(state: Mapping[str, Any], now: float) -> bool:
    last_poll = state.get("last_poll_at")
    return isinstance(last_poll, (int, float)) and now - float(last_poll) <= AGENT_ONLINE_WINDOW_S


def _runtime_mismatch(status: Mapping[str, Any]) -> bool:
    """Compare full Git revisions only. Legacy or missing metadata is inconclusive."""
    reported = str(status.get("current_commit") or "").lower()
    running = _env_release_commit().lower()
    return bool(
        reported != running
        and re.fullmatch(r"[0-9a-f]{40}", reported)
        and re.fullmatch(r"[0-9a-f]{40}", running)
    )


def _admin_response(state: Mapping[str, Any], *, managed: bool, now: float) -> dict[str, Any]:
    if not managed:
        return {
            "managed": False,
            "agent_online": False,
            "current_version": _env_release_version(),
            "current_commit": _env_release_commit(),
            "phase": "idle",
        }
    raw_status = state.get("status")
    status = dict(raw_status) if isinstance(raw_status, dict) else _base_status()
    response: dict[str, Any] = {
        "managed": True,
        "agent_online": _agent_online(state, now),
        "current_version": str(status.get("current_version") or _env_release_version()),
        "current_commit": str(status.get("current_commit") or _env_release_commit()),
        "phase": str(status.get("phase") or "idle"),
    }
    if _runtime_mismatch(status):
        response.update(running_version=_env_release_version(), running_commit=_env_release_commit())
    for key in _OPTIONAL_STATUS_FIELDS:
        value = status.get(key)
        if value is not None and value != "":
            response[key] = value
    pending = state.get("pending_operation")
    if isinstance(pending, dict) and isinstance(pending.get("operation_id"), str):
        op_id = pending["operation_id"]
        if _pending_expired(pending, now):
            response["phase"] = "failed"
            response["operation_id"] = op_id
            response["error"] = "Update operation expired before the agent acknowledged it."
            response["updated_at"] = _iso_now(now)
        elif response.get("operation_id") != op_id:
            response["phase"] = "checking" if pending.get("type") == "check" else "preparing"
            response["operation_id"] = op_id
            response.pop("error", None)
    return response


def admin_status(environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    identity = resolve_identity(environ)
    now = time.time()
    if identity is None:
        return _admin_response(_empty_state(), managed=False, now=now)
    with _state_tx(write=False) as state:
        current = state if state.get("instance_id") == identity.instance_id else _empty_state()
        return _admin_response(current, managed=True, now=now)


def _queue_operation(
    kind: Literal["check", "apply"],
    *,
    release_id: str | None = None,
    plan_id: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    identity = resolve_identity(environ)
    if identity is None:
        raise AppError(409, "UPDATE_UNMANAGED", "Software updates are not managed on this installation.")
    now = time.time()
    with _state_tx(write=True) as state:
        _ensure_instance(state, identity.instance_id)
        _expire_pending(state, now)
        _prune_nonces(state, now)
        if isinstance(state.get("pending_operation"), dict):
            raise AppError(409, "UPDATE_OPERATION_PENDING", "An update operation is already pending.")
        if not _agent_online(state, now):
            raise AppError(409, "UPDATE_AGENT_OFFLINE", "The update agent is not online.")
        raw_status = state.get("status")
        status = dict(raw_status) if isinstance(raw_status, dict) else _base_status()
        phase = str(status.get("phase") or "idle")
        if phase in BUSY_PHASES:
            raise AppError(409, "UPDATE_AGENT_BUSY", "The update agent is busy with an update operation.")
        if kind == "apply":
            if _runtime_mismatch(status):
                raise AppError(409, "UPDATE_RUNTIME_MISMATCH", "The running image differs from the installed release.")
            if phase != "available":
                raise AppError(409, "UPDATE_NOT_AVAILABLE", "No checked update is available to apply.")
            if status.get("release_id") != release_id or status.get("plan_id") != plan_id:
                raise AppError(
                    409,
                    "UPDATE_PLAN_MISMATCH",
                    "The update release or plan does not match the checked update.",
                )
        operation_id = str(uuid.uuid4())
        pending: dict[str, Any] = {
            "operation_id": operation_id,
            "type": kind,
            "created_at": now,
        }
        if kind == "apply":
            pending.update(
                {
                    "release_id": release_id,
                    "plan_id": plan_id,
                    "confirm_downtime": True,
                }
            )
        state["pending_operation"] = pending
        status["phase"] = "checking" if kind == "check" else "preparing"
        status["operation_id"] = operation_id
        status["updated_at"] = _iso_now(now)
        status.pop("error", None)
        state["status"] = status
        return _admin_response(state, managed=True, now=now)


def queue_check(environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    return _queue_operation("check", environ=environ)


def queue_apply(
    release_id: str,
    plan_id: str,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    return _queue_operation("apply", release_id=release_id, plan_id=plan_id, environ=environ)


def _is_lower_hex(value: str, length: int) -> bool:
    return len(value) == length and all(ch in "0123456789abcdef" for ch in value)


def signed_message(
    direction: Literal["request", "response"],
    instance_id: str,
    timestamp: str,
    nonce: str,
    body: bytes,
) -> bytes:
    prefix = f"{SIGNATURE_PREFIX}\n{direction}\n{instance_id}\n{timestamp}\n{nonce}\n".encode("ascii")
    return prefix + body


def sign_poll(
    key: bytes,
    direction: Literal["request", "response"],
    instance_id: str,
    timestamp: str,
    nonce: str,
    body: bytes,
) -> str:
    return hmac.new(key, signed_message(direction, instance_id, timestamp, nonce, body), hashlib.sha256).hexdigest()


def _auth_failure() -> AppError:
    return AppError(401, "UPDATE_AUTH_FAILED", "Invalid update poll credentials.")


def verify_poll_request(
    headers: Mapping[str, str],
    raw_body: bytes,
    identity: UpdateIdentity,
    *,
    now: float | None = None,
) -> tuple[str, str]:
    instance = (headers.get(HEADER_INSTANCE) or "").strip()
    timestamp = (headers.get(HEADER_TIMESTAMP) or "").strip()
    nonce = (headers.get(HEADER_NONCE) or "").strip()
    signature = (headers.get(HEADER_SIGNATURE) or "").strip()
    if instance != identity.instance_id:
        raise _auth_failure()
    if not timestamp.isascii() or not timestamp.isdigit() or len(timestamp) > 12:
        raise _auth_failure()
    if not _is_lower_hex(nonce, 32) or not _is_lower_hex(signature, 64):
        raise _auth_failure()
    current = time.time() if now is None else now
    if abs(int(current) - int(timestamp)) > POLL_WINDOW_S:
        raise _auth_failure()
    expected = sign_poll(identity.key, "request", instance, timestamp, nonce, raw_body)
    if not hmac.compare_digest(expected, signature):
        raise _auth_failure()
    return timestamp, nonce


def _apply_agent_status(state: dict[str, Any], payload: AgentPollIn, now: float) -> None:
    status: dict[str, Any] = {
        "current_version": payload.current_version,
        "current_commit": payload.current_commit,
        "phase": payload.phase,
    }
    for key in _OPTIONAL_STATUS_FIELDS:
        value = getattr(payload, key)
        if value is not None and value != "":
            status[key] = value
    if not status.get("updated_at"):
        status["updated_at"] = _iso_now(now)
    state["status"] = status


def _wire_operation(pending: Mapping[str, Any]) -> dict[str, Any]:
    operation: dict[str, Any] = {
        "operation_id": str(pending["operation_id"]),
        "type": str(pending["type"]),
    }
    if pending.get("type") == "apply":
        operation["release_id"] = str(pending.get("release_id") or "")
        operation["plan_id"] = str(pending.get("plan_id") or "")
        operation["confirm_downtime"] = True
    return operation


def _mark_expired_failure(state: dict[str, Any], expired: Mapping[str, Any], now: float) -> None:
    raw_status = state.get("status")
    status = dict(raw_status) if isinstance(raw_status, dict) else _base_status()
    status["phase"] = "failed"
    status["error"] = "Update operation expired before the agent acknowledged it."
    status["operation_id"] = str(expired["operation_id"])
    status["updated_at"] = _iso_now(now)
    state["status"] = status


def handle_agent_poll(
    *,
    headers: Mapping[str, str],
    raw_body: bytes,
    environ: Mapping[str, str] | None = None,
) -> tuple[bytes, dict[str, str]]:
    if len(raw_body) > MAX_POLL_BODY_BYTES:
        raise AppError(413, "UPDATE_PAYLOAD_TOO_LARGE", "Update poll payload is too large.")
    identity = resolve_identity(environ)
    if identity is None:
        raise AppError(409, "UPDATE_UNMANAGED", "Software updates are not managed on this installation.")
    request_time = time.time()
    verify_poll_request(headers, raw_body, identity, now=request_time)
    nonce = (headers.get(HEADER_NONCE) or "").strip()
    try:
        payload = AgentPollIn.model_validate_json(raw_body)
    except ValidationError as exc:
        raise AppError(422, "INVALID_UPDATE_STATUS", "Invalid update status payload.") from exc

    now = time.time()
    with _state_tx(write=True) as state:
        _ensure_instance(state, identity.instance_id)
        _prune_nonces(state, now)
        if nonce in state["nonces"]:
            raise _auth_failure()
        state["nonces"][nonce] = now + NONCE_RETENTION_S
        pending = state.get("pending_operation")
        expired: dict[str, Any] | None = None
        if isinstance(pending, dict):
            if payload.operation_id == pending.get("operation_id"):
                state["pending_operation"] = None
                pending = None
            elif _pending_expired(pending, now):
                state["pending_operation"] = None
                expired = pending
                pending = None
        _apply_agent_status(state, payload, now)
        state["last_poll_at"] = now
        if expired is not None:
            _mark_expired_failure(state, expired, now)
        operation = _wire_operation(pending) if isinstance(pending, dict) else None
        response_body = {
            "ok": True,
            "server_time": _iso_now(now),
            "operation": operation,
        }
        body_bytes = json.dumps(response_body, separators=(",", ":"), sort_keys=True).encode("utf-8")
        response_timestamp = str(int(now))
        response_signature = sign_poll(
            identity.key,
            "response",
            identity.instance_id,
            response_timestamp,
            nonce,
            body_bytes,
        )
    response_headers = {
        HEADER_INSTANCE: identity.instance_id,
        HEADER_TIMESTAMP: response_timestamp,
        HEADER_NONCE: nonce,
        HEADER_SIGNATURE: response_signature,
    }
    return body_bytes, response_headers
