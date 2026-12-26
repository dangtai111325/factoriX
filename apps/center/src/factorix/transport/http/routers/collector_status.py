"""Collector status (``/api/v1/edges``, the UI's collector health API), edge fleet and configuration releases. Moved verbatim from ``factorix.transport.app`` (R2-E B2, move-only)."""

from __future__ import annotations

from datetime import datetime
import json
from typing import Any

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.modules import collect
from factorix.application.health import broker_depth
from factorix.application.health.health_service import collector_report_state
from factorix.application.live.freshness_service import FreshnessService
from factorix.modules.live_state import get_pipeline_evidence
from factorix.domain.health import edge_config_state, effective_edge_health, heartbeat_fresh
from factorix.modules.common import fetch_all, iso_ms, utcnow
from factorix.platform.errors import AppError

from factorix.transport.http.routing import RouteTable

from factorix.transport.http.deps import _settings, admin, db_session

router = RouteTable()


def _legacy_edge_retired() -> None:
    raise AppError(410, "LEGACY_EDGE_RETIRED", "Legacy Edge fleet/release endpoints are retired; use local acquisition or Edge-Center v1.")


@router.post("/api/v1/edges", status_code=201)
async def create_edge() -> dict[str, Any]:
    _legacy_edge_retired()
    return {}


def _runtime_info(queues: Any) -> dict[str, Any]:
    if isinstance(queues, str):
        try:
            queues = json.loads(queues)
        except ValueError:
            return {}
    info = queues.get("runtime") if isinstance(queues, dict) else None
    return info if isinstance(info, dict) else {}


def _normalize_edge(row: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """Edge view with the single server-side health rule (domain.health.effective_edge_health).

    ``health`` and ``effective_health`` are NOT_ENROLLED | OFFLINE | DEGRADED | ONLINE; a release
    being applied is ONLINE with ``config_state`` PENDING. ``health_raw`` keeps the stored value.
    """
    item = dict(row)
    item.pop("credential_hash", None)
    effective = effective_edge_health(item, now or utcnow())
    item["health_raw"] = item.get("health")
    item["health"] = effective
    item["effective_health"] = effective
    item["config_state"] = edge_config_state(item)
    item["last_heartbeat"] = iso_ms(item.get("last_heartbeat"))
    return item


@router.get("/api/v1/edges")
async def edges(principal: dict[str, Any] = Depends(admin), session: AsyncSession = Depends(db_session, scope="function")) -> dict[str, Any]:
    del principal
    cfg = _settings()
    run_status = await fetch_all(
        session,
        """
        SELECT instance_id, role, health, software_version, config_revision,
               spool_pending, fast_buffered, broker_ok, last_heartbeat, diagnostic, queues_json
        FROM collector_runtime_status
        WHERE role = 'acquisition'
        ORDER BY last_heartbeat DESC NULLS LAST
        """,
        {},
    )
    items = []
    now = utcnow()
    pipeline = get_pipeline_evidence().pipeline_summary(now)
    lags = [int(v["delivery_lag_ms"]) for v in pipeline.values() if v.get("delivery_lag_ms") is not None]
    max_lag_ms = max(lags) if lags else None
    delayed = FreshnessService(get_pipeline_evidence()).delayed_connections(now)
    delayed_note = (
        f"Data delayed {max(delayed.values()) // 1000} s: {len(delayed)} "
        f"{'connection is' if len(delayed) == 1 else 'connections are'} read normally, but values reach the appliance late."
        if delayed
        else None
    )
    for r in run_status:
        last_hb = r.get("last_heartbeat")
        is_fresh = heartbeat_fresh(last_hb, now)
        raw = str(r.get("health") or "HEALTHY").upper()
        report = collector_report_state(last_hb, _runtime_info(r.get("queues_json")), now)
        effective = (
            "OFFLINE"
            if not is_fresh
            else ("DEGRADED" if raw == "DEGRADED" or delayed or report.state == "REPORT_LATE" else "ONLINE")
        )
        items.append({
            "id": str(r["instance_id"]),
            "name": "Data Collector (Acquisition Runtime)",
            "site_id": None,
            "enrollment_status": "ENROLLED",
            "desired_revision": int(r.get("config_revision") or 1),
            "active_revision": int(r.get("config_revision") or 1),
            "last_heartbeat": iso_ms(last_hb),
            "health": "ONLINE" if is_fresh else "OFFLINE",
            "effective_health": effective,
            "health_raw": str(r.get("health") or "HEALTHY"),
            "diagnostic": (report.diagnostic() if is_fresh and report.state == "REPORT_LATE" else None)
            or r.get("diagnostic")
            or (delayed_note if is_fresh else None),
            "report_state": report.state,
            "delayed_connections": len(delayed),
            "delivery_lag_ms": max_lag_ms,
            "software_version": str(r.get("software_version") or "").strip() or "Unknown",
            "outbox_pending": int(r.get("spool_pending") or 0),
            "queues": {},
            "config_state": "IN_SYNC",
            "broker": broker_depth.latest() if getattr(cfg, "collector_mode", "acquisition") == "acquisition" else {},
        })
    return {"items": items}


@router.get("/api/v1/edges/{edge_id}")
async def edge_detail(edge_id: str) -> dict[str, Any]:
    del edge_id
    _legacy_edge_retired()
    return {}


@router.get("/api/v1/edges/{edge_id}/health")
async def edge_health(edge_id: str) -> dict[str, Any]:
    del edge_id
    _legacy_edge_retired()
    return {}


@router.patch("/api/v1/edges/{edge_id}")
async def patch_edge(edge_id: str) -> dict[str, Any]:
    del edge_id
    _legacy_edge_retired()
    return {}


@router.delete("/api/v1/edges/{edge_id}")
async def delete_edge(edge_id: str) -> dict[str, Any]:
    del edge_id
    _legacy_edge_retired()
    return {}


@router.post("/api/v1/edges/{edge_id}/enrollment-token", status_code=201)
async def enrollment(edge_id: str) -> dict[str, Any]:
    del edge_id
    _legacy_edge_retired()
    return {}


@router.post("/api/v1/edges/{edge_id}/appliance", status_code=201)
async def appliance_enrollment(edge_id: str) -> dict[str, str]:
    del edge_id
    _legacy_edge_retired()
    return {}


@router.get("/api/v1/edges/{edge_id}/deployments")
async def deployments(edge_id: str) -> dict[str, Any]:
    del edge_id
    _legacy_edge_retired()
    return {}


@router.post("/api/v1/config-releases/publish", status_code=201)
async def publish_release() -> dict[str, Any]:
    _legacy_edge_retired()
    return {}


@router.get("/api/v1/config-releases")
async def config_releases() -> dict[str, Any]:
    _legacy_edge_retired()
    return {}
