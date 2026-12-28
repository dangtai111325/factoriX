"""RabbitMQ queue depth / DLQ for the API's health surfaces (CT-20, B-11 / OP-13).

The API process probes the broker read-only (``platform.broker.probe_broker_health``: passive queue
declares + management HTTP GETs) from its background health loop every ``PROBE_EVERY_S`` and keeps the
last answer here; ``/health/ready?verbose=1`` and ``/api/v1/edges`` show it (additive keys). A probe never
declares or changes topology (the ingestion worker owns it, R2-E C9) and never blocks a request.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from pathlib import Path
import time
from datetime import datetime, timezone
from typing import Any

from factorix.platform.broker import BrokerConfig, BrokerHealthSnapshot, probe_broker_health

logger = logging.getLogger(__name__)

PROBE_EVERY_S = 30.0
PROBE_TIMEOUT_S = 12.0
SCHEMA_VERSION = 1

_latest: dict[str, Any] | None = None
_latest_mono: float = 0.0


def snapshot_to_dict(snap: BrokerHealthSnapshot) -> dict[str, Any]:
    """Stable, secret-free view of one probe (``None`` = not measured, never a guessed 0)."""
    return {
        "schema_version": SCHEMA_VERSION,
        "broker_ok": bool(snap.broker_ok),
        "live_q_depth": snap.live_ready_count,
        "ingest_q_depth": snap.legacy_ready_count,
        "live_q_unacked": snap.live_unacked_count,
        "ingest_q_unacked": snap.legacy_unacked_count,
        "dlq_depth": snap.dlq_count,
        "oldest_age_s": snap.oldest_queued_age_s,
        "checked_at": snap.checked_at.isoformat().replace("+00:00", "Z") if snap.checked_at else None,
        "error": snap.error,
        "warnings": list(snap.warnings or [])[:5],
    }


def _publish() -> None:
    root = os.getenv("FACTORIX_PROBE_DIR")
    if not root or _latest is None:
        return
    try:
        tmp = Path(root) / "broker.tmp"
        tmp.write_text(json.dumps([_latest_mono, _latest], allow_nan=False), encoding="utf-8")
        tmp.replace(Path(root) / "broker.json")
    except (OSError, ValueError, TypeError):
        logger.warning("Broker depth snapshot could not be shared with the other listener.")


def _read_shared() -> None:
    global _latest, _latest_mono
    root = os.getenv("FACTORIX_PROBE_DIR")
    if not root:
        return
    try:
        with (Path(root) / "broker.json").open("rb") as fh:
            stamp, snapshot = json.loads(fh.read(16384))
        if (isinstance(stamp, (int, float)) and math.isfinite(stamp)
                and _latest_mono <= stamp <= time.monotonic() and isinstance(snapshot, dict)
                and snapshot.get("schema_version") == SCHEMA_VERSION
                and isinstance(snapshot.get("broker_ok"), bool)
                and {"checked_at", "dlq_depth", "oldest_age_s"} <= snapshot.keys()):
            _latest_mono, _latest = stamp, snapshot
    except (OSError, TypeError, ValueError, RecursionError):
        return  # Never turn an incomplete snapshot into an empty queue.


def latest() -> dict[str, Any] | None:
    """The last probe result with its age, or ``None`` before the first probe / without a broker."""
    _read_shared()
    if _latest is None:
        return None
    return {**_latest, "age_s": round(max(0.0, time.monotonic() - _latest_mono), 1)}


def queue_totals(snapshot: dict[str, Any] | None = None) -> tuple[int | None, int | None]:
    """Ready and in-flight RabbitMQ messages across both lanes, or unknown if not measured."""
    snapshot = latest() if snapshot is None else snapshot
    if not snapshot or snapshot.get("refresh_failed") or not snapshot["broker_ok"] or snapshot["age_s"] > 2 * PROBE_EVERY_S:
        return None, None

    def total(live: str, ingest: str) -> int | None:
        live_count, ingest_count = snapshot.get(live), snapshot.get(ingest)
        if snapshot.get("shared_queue"):
            return live_count if live_count is not None else ingest_count
        if live_count is None or ingest_count is None:
            return None
        return live_count + ingest_count

    return total("live_q_depth", "ingest_q_depth"), total("live_q_unacked", "ingest_q_unacked")


def due(now_mono: float | None = None) -> bool:
    now_mono = time.monotonic() if now_mono is None else now_mono
    return _latest is None or (now_mono - _latest_mono) >= PROBE_EVERY_S


async def refresh(settings: Any, *, probe: Any = probe_broker_health) -> dict[str, Any] | None:
    """Probe now when a broker is configured (acquisition appliance); keeps the previous value on failure."""
    global _latest, _latest_mono
    if not getattr(settings, "rabbitmq_url", ""):
        return None
    try:
        cfg = BrokerConfig.from_settings(settings)
        snap = await asyncio.wait_for(probe(cfg), timeout=PROBE_TIMEOUT_S)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - observability must never break the health loop
        logger.debug("Broker depth probe failed: %s", type(exc).__name__)
        previous = latest()
        if previous is None:
            _latest_mono = time.monotonic()
            _latest = {"schema_version": SCHEMA_VERSION, "broker_ok": False, "dlq_depth": None,
                       "oldest_age_s": None, "checked_at": datetime.now(timezone.utc).isoformat()}
        _latest = {**_latest, "refresh_failed": True}
        _publish()
        return latest() if previous else None
    _latest = {**snapshot_to_dict(snap), "shared_queue": cfg.queue_name == cfg.live_queue_name}
    _latest_mono = time.monotonic()
    _publish()
    return latest()


def reset_for_tests() -> None:
    global _latest, _latest_mono
    _latest = None
    _latest_mono = 0.0
