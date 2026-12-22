"""Pure derived Fleet sync state/progress helpers shared by Fleet and Replication adapters."""

from __future__ import annotations

import json
from typing import Any


def fleet_revoked(row: dict[str, Any]) -> bool:
    return (
        str(row.get("enrollment_state") or "").upper() == "REVOKED"
        or str(row.get("link_status") or "").upper() == "REVOKED"
        or row.get("revoked_at") is not None
    )


def fleet_sync_health(row: dict[str, Any]) -> dict[str, Any]:
    summary = row.get("health_summary_json") or {}
    if isinstance(summary, str):
        try:
            summary = json.loads(summary)
        except (TypeError, ValueError):
            summary = {}
    if not isinstance(summary, dict):
        return {}
    axes = summary.get("axes") or {}
    sync = axes.get("sync_health") if isinstance(axes, dict) else None
    return sync if isinstance(sync, dict) else {}


def optional_nonneg_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return int(value)


def optional_age_seconds(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value < 0 or value in (float("inf"), float("-inf")):
        return None
    return float(value)


def fleet_sync_progress(row: dict[str, Any]) -> str:
    if fleet_revoked(row):
        return "REVOKED"
    if row.get("desired_paused"):
        return "PAUSED"
    sync = fleet_sync_health(row)
    pending = optional_nonneg_int(sync.get("pending_outbox"))
    streams = optional_nonneg_int(sync.get("pending_streams"))
    age = optional_age_seconds(sync.get("oldest_pending_s"))
    # Pending bytes alone cannot establish empty, light, or delayed delivery.
    if (age is not None and age > 12) or (pending is not None and pending > 500):
        return "CATCHING_UP"
    if pending == 0 or streams == 0:
        return "EMPTY"
    if age is not None or (pending is not None and pending > 0) or (streams is not None and streams > 0):
        return "TRANSMITTING"
    return "UNKNOWN"


def fleet_sync_state(row: dict[str, Any]) -> str:
    progress = fleet_sync_progress(row)
    if progress in {"REVOKED", "PAUSED"}:
        return progress
    if progress == "CATCHING_UP":
        return "CATCHING_UP"
    stored = str(row.get("sync_state") or "IDLE")
    if stored == "UP_TO_DATE" and progress == "UNKNOWN":
        return "UNKNOWN"
    return stored
