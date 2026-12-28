"""Pure derived Fleet sync state/progress helpers shared by Fleet and Replication adapters."""

from __future__ import annotations

import json
from typing import Any


# Shared by list, detail and Overview. This matches ix_replication_inbox_pending.
# The local read must not infer work from historical gaps in a checkpoint.
SYNC_DELAY_SECONDS = 12
_PENDING_ROWS = """
        SELECT 1 FROM replication_inbox i
        WHERE i.tenant_id=fi.tenant_id AND i.origin_installation_id=fi.origin_installation_id
          AND i.origin_tenant_id=fi.origin_tenant_id
          AND i.state IN ('RECEIVED', 'WAITING_METADATA', 'APPLYING')
"""
FLEET_HAS_PENDING_SQL = f"""
    EXISTS ({_PENDING_ROWS}) AS center_pending,
    EXISTS ({_PENDING_ROWS}
        AND i.received_at < statement_timestamp() - INTERVAL '{SYNC_DELAY_SECONDS} seconds'
    ) AS center_delayed
"""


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
    if (row.get("center_delayed") or (age is not None and age > SYNC_DELAY_SECONDS)
            or (pending is not None and pending > 500)):
        return "CATCHING_UP"
    # A Center row may arrive after an empty heartbeat. Positive evidence
    # also wins over contradictory legacy counters within one heartbeat.
    if row.get("center_pending") or age is not None or pending or streams:
        return "TRANSMITTING"
    if pending == 0 or streams == 0:
        return "EMPTY"
    return "UNKNOWN"


def policy_behind(row: dict[str, Any]) -> bool:
    desired = optional_nonneg_int(row.get("desired_policy_revision"))
    applied = optional_nonneg_int(row.get("applied_policy_revision"))
    return desired is not None and applied is not None and applied < desired


def counts_as_catching_up(row: dict[str, Any]) -> bool:
    """Count effective Fleet rows without treating normal delivery as a backlog."""
    state = row.get("sync_state")
    if state == "INITIAL_SYNC":
        return True
    if state != "CATCHING_UP":
        return False
    # Older clients still receive CATCHING_UP for a batch in transit.
    # Suppress only the online, measured case with no known policy lag.
    return (row.get("sync_progress") != "TRANSMITTING"
            or row.get("link_status") != "ONLINE" or policy_behind(row))


def fleet_sync_state(row: dict[str, Any]) -> str:
    progress = fleet_sync_progress(row)
    if progress in {"REVOKED", "PAUSED"}:
        return progress
    stored = str(row.get("sync_state") or "IDLE")
    if stored in {"BLOCKED", "DEGRADED", "PAUSED", "REVOKED"}:
        return stored
    if progress == "CATCHING_UP":
        return "CATCHING_UP"
    if stored == "UP_TO_DATE":
        # Preserve the existing state enum. sync_progress still distinguishes
        # healthy in-flight delivery from an aging queue.
        if progress == "TRANSMITTING":
            return "CATCHING_UP"
        if progress == "UNKNOWN" or row.get("link_status", "ONLINE") != "ONLINE":
            return "UNKNOWN"
        if policy_behind(row):
            return "CATCHING_UP"
    return stored
