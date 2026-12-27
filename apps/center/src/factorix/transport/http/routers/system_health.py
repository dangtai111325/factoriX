"""System administrator diagnostics. No user-supplied filenames, logs, provider errors or endpoints."""

from __future__ import annotations

from datetime import datetime
from math import isfinite
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import Depends, Query, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.health.system import release_label, system_health
from factorix.modules.common import audit
from factorix.platform.errors import AppError
from factorix.platform.permissions import ADMINISTRATOR
from factorix.transport.http.deps import _ids, admin, db_session
from factorix.transport.http.routing import RouteTable

router = RouteTable()
Auth = Annotated[dict, Depends(admin)]
Session = Annotated[AsyncSession, Depends(db_session, scope="function")]


class Window(BaseModel):
    model_config = ConfigDict(extra="forbid")
    minutes: int = Field(default=60, strict=True, ge=1, le=1440)


def _administrator(principal: dict) -> tuple[UUID, UUID]:
    if principal.get("role") != ADMINISTRATOR or principal.get("is_admin") is not True:
        raise AppError(403, "ADMIN_REQUIRED", "Administrator access required.")
    return _ids(principal)


def _numbers(row: dict, fields: tuple[str, ...]) -> dict:
    values = {}
    for key in fields:
        value = row.get(key)
        if type(value) in (int, datetime) or (type(value) is float and isfinite(value)):
            values[key] = value
        else:
            values[key] = None
    return values


def _state(row: dict) -> str:
    state = row.get("state")
    return state if state in (
        "HEALTHY", "DEGRADED", "DOWN", "ONLINE", "OFFLINE", "PAUSED", "IDLE", "DELAYED", "SCHEDULED",
        "ACTIVE", "DRAFT", "REVOKED", "WARNING", "CRITICAL", "NORMAL", "AUTH_ERROR", "INCOMPATIBLE",
    ) else "UNKNOWN"


def _limit_state(row: dict) -> str:
    state = row.get("limit_state")
    return state if state in ("LIMITED", "UNLIMITED", "UNKNOWN") else "UNKNOWN"


def _freshness_summary(sample: dict) -> dict:
    return {
        **_numbers(sample, ("sampled",)),
        "truncated": sample["truncated"] is True,
        "states": _numbers(sample["states"], ("FRESH", "STALE", "DELAYED", "NO_DATA", "UNKNOWN")),
    }


def _coverage(scope: str, returned: int, total: object, *, limited: bool = False) -> dict:
    # Counts can be absent on older health snapshots. Do not turn unknown into zero.
    known = type(total) is int and total >= returned
    return {"scope": scope, "returned": returned, "total": total if known else None,
            "truncated": limited or (known and returned < total)}


def _bundle(health: dict, request_id: UUID) -> dict:
    """Rebuild a narrow export. Unknown fields and arbitrary strings never pass through."""
    host, traffic = health["host"], health["integration"]
    channels = []
    for row in traffic["channels"]:
        if row["channel"] not in ("api", "wss", "mqtt", "webhook"):
            continue
        if row["category"] not in ("latest", "history", "catalog", "monitoring", "other", "frame", "session", "attempt"):
            continue
        channels.append({
            "channel": row["channel"], "category": row["category"], "anonymous": row["anonymous"] is True,
            **_numbers(row, ("succeeded", "failed", "retries", "bytes_sent", "observed_minutes", "p95_upper_ms")),
        })
    coverage = {
        "connections": _coverage("tenant_unarchived", len(health["connections"]["items"]),
                                 health["connections"].get("total"), limited=health["connections"].get("truncated") is True),
        "peers": _coverage("tenant_linked", len(health["peers"]), health.get("peer_total")),
        "outputs": _coverage("tenant_installation", min(len(traffic["outputs"]), 200), len(traffic["outputs"])),
        "channels": _coverage("window_supported_categories", len(channels), len(traffic["channels"])),
    }
    protocol = health["protocol"]
    if not isinstance(protocol, list) or len(protocol) != 2 or any(type(v) is not int for v in protocol):
        protocol = None
    return {
        "schema_version": 1, "request_id": request_id, "generated_at": _numbers(health, ("at",))["at"],
        "installation_id": health["installation_id"] if isinstance(health["installation_id"], UUID) else None,
        "role": health["role"] if health["role"] in ("EDGE", "CENTER") else "UNKNOWN",
        "version": release_label("FACTORIX_RELEASE_VERSION", health["version"]),
        "build": release_label("FACTORIX_RELEASE_COMMIT", health["build"]), "protocol": protocol,
        "window": {"start": _numbers(traffic, ("window_start",))["window_start"],
                   "end": _numbers(traffic, ("generated_at",))["generated_at"],
                   "minutes": _numbers(traffic, ("window_minutes",))["window_minutes"]},
        "resources": {
            **_numbers(host, ("cpu_percent", "process_uptime_s")),
            "disk": _numbers(host["disk"] or {}, ("total", "used", "free")),
            "memory": {**_numbers(host["memory"] or {}, ("limit", "used")),
                       "limit_state": _limit_state(host["memory"] or {})},
            "cpu": {**_numbers(host.get("cpu") or {}, ("used_cores", "limit_cores", "percent")),
                    "limit_state": _limit_state(host.get("cpu") or {})},
        },
        "services": {
            key: {"state": _state(health[key]), **_numbers(health[key], ("bytes",))}
            for key in ("postgres", "historian")
        },
        "broker": {"state": _state(health["broker"]),
                   **_numbers(health["broker"], ("ready", "unacked", "dead_letters", "oldest_s"))},
        "collector": {
            **_numbers(health["collector"], ("pending", "ingest_per_minute")),
            "workers": {
                key: {"state": _state(row), **_numbers(row, ("last_heartbeat",))}
                for key, row in health["collector"]["processes"].items() if key in ("acquisition", "ingestion")
            },
        },
        "connections": [{"state": _state(row), **_numbers(row, ("active_bindings", "last_success_at", "live_lag_ms"))}
                        for row in health["connections"]["items"]],
        "freshness": _freshness_summary(health["freshness"]),
        "replica_freshness": _freshness_summary(health["replica_freshness"]) if health.get("replica_freshness") else None,
        "peers": [{"state": _state(row), **_numbers(row, (
            "heartbeat", "pending_bytes", "catalog_revision", "latest_at", "history_at",
        ))} for row in health["peers"]],
        "alarm": {"state": _state(health["alarm"]), **_numbers(health["alarm"], ("enabled", "next_due"))},
        "storage": _numbers(health["storage"]["postgres_groups"], (
            "managed", "alarm", "audit", "delivery", "report", "backlog", "metrics",
        )),
        "channels": channels,
        "local_open_sockets": _numbers(traffic, ("local_open_sockets",))["local_open_sockets"],
        "outputs": [{"state": _state(row), **_numbers(row, ("pending", "failed", "oldest_pending_at", "last_success_at"))}
                    for row in traffic["outputs"][:200]],
        "outputs_truncated": coverage["outputs"]["truncated"],
        "coverage": coverage,
    }


@router.get("/api/v1/system/health")
async def health(principal: Auth, session: Session, response: Response,
                 minutes: int = Query(60, ge=1, le=1440)) -> dict:
    tenant, _ = _administrator(principal)
    response.headers["Cache-Control"] = "private, no-store"
    return await system_health(session, tenant, minutes)


@router.post("/api/v1/system/diagnostics")
async def diagnostics(body: Window, principal: Auth, session: Session) -> JSONResponse:
    tenant, actor = _administrator(principal)
    request_id = uuid4()
    health = await system_health(session, tenant, body.minutes)
    bundle = _bundle(health, request_id)
    await audit(session, tenant_id=tenant, actor_id=actor, entity_type="installation",
                entity_id=health["installation_id"], event_type="SYSTEM_DIAGNOSTICS_DOWNLOADED",
                before=None, after={"minutes": body.minutes, "schema_version": 1}, correlation_id=request_id.hex)
    return JSONResponse(jsonable_encoder(bundle), headers={
        "Cache-Control": "private, no-store", "Content-Disposition": 'attachment; filename="factorix-diagnostics.json"',
    })
