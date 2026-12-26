"""Bounded, opt-in browser timing observations. Never accepts business values.

Sessions live in the serving process. Poll by sequence to avoid ring overwrite.
A stopped, expired or restarted process cannot resume a capture.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from threading import RLock
from time import time
from typing import Any
from uuid import UUID, uuid4

from factorix.application import live_trace
from factorix.platform.errors import AppError

TTL = 300
MAX_DURATION = 7800
MAX_SIGNALS = 32
MAX_ROWS = 50000
MAX_SESSIONS = 4
_LOCK = RLock()


@dataclass
class Capture:
    id: str
    tenant: str
    actor: str
    signals: frozenset[str]
    started: float
    expires: float
    rows: deque = field(default_factory=lambda: deque(maxlen=MAX_ROWS))
    batches: deque = field(default_factory=lambda: deque(maxlen=4096))
    sequence: int = 0
    client_dropped: int = 0
    stopped: bool = False


_CAPTURES: dict[str, Capture] = {}


def _prune(now: float) -> None:
    # Retain a short readout window after expiry, bounded by MAX_SESSIONS.
    for key, capture in list(_CAPTURES.items()):
        if now > capture.expires + TTL or (capture.stopped and now > capture.expires + 60):
            del _CAPTURES[key]


def _get(key: str, tenant: Any, actor: Any) -> Capture:
    capture = _CAPTURES.get(key)
    if not capture or capture.tenant != str(tenant) or capture.actor != str(actor):
        raise AppError(404, "TRACE_NOT_FOUND", "Browser trace session was not found.")
    return capture


def start(tenant: Any, actor: Any, signals: list[UUID]) -> dict:
    if not live_trace.ENABLED:
        raise AppError(409, "TRACE_DISABLED", "Live tracing is disabled on this instance.")
    ids = frozenset(map(str, signals))
    if not 1 <= len(ids) <= MAX_SIGNALS or len(ids) != len(signals):
        raise AppError(422, "TRACE_SCOPE", "Select 1 to 32 distinct signals.")
    now = time()
    with _LOCK:
        _prune(now)
        if len(_CAPTURES) >= MAX_SESSIONS:
            raise AppError(429, "TRACE_LIMIT", "Browser trace capacity is full.")
        c = Capture(str(uuid4()), str(tenant), str(actor), ids, now, now + TTL)
        _CAPTURES[c.id] = c
        return _info(c)


def _info(c: Capture) -> dict:
    return {
        "id": c.id,
        "signal_ids": sorted(c.signals),
        "started_at_ms": round(c.started * 1000),
        "expires_at_ms": round(c.expires * 1000),
        "hard_end_ms": round((c.started + MAX_DURATION) * 1000),
        "stopped": c.stopped,
        "sequence": c.sequence,
        "client_dropped": c.client_dropped,
    }


def renew(key: str, tenant: Any, actor: Any) -> dict:
    now = time()
    with _LOCK:
        c = _get(key, tenant, actor)
        if c.stopped or now >= c.expires or now >= c.started + MAX_DURATION:
            raise AppError(409, "TRACE_EXPIRED", "The browser trace session has expired.")
        c.expires = min(now + TTL, c.started + MAX_DURATION)
        return _info(c)


def stop(key: str, tenant: Any, actor: Any) -> dict:
    with _LOCK:
        c = _get(key, tenant, actor)
        c.stopped = True
        c.expires = min(c.expires, time())
        return _info(c)


def wants(tenant: Any, signal: Any) -> bool:
    if not live_trace.ENABLED or not _CAPTURES:
        return False
    now = time()
    with _LOCK:
        return any(
            not c.stopped and now < c.expires and c.tenant == str(tenant) and str(signal) in c.signals
            for c in _CAPTURES.values()
        )


def append(key: str, tenant: Any, actor: Any, batch_id: UUID, rows: list[dict], dropped: int) -> dict:
    import re

    if not 0 <= dropped <= 1000000 or len(rows) > 64:
        raise AppError(422, "TRACE_BATCH", "Invalid browser trace batch.")
    for row in rows:
        if (
            set(row) != {"stage", "event", "us", "visible"}
            or row["stage"] not in {"T6", "T7"}
            or not isinstance(row["event"], str)
            or not re.fullmatch(r"[0-9a-f]{24}", row["event"])
            or type(row["us"]) is not int
            or not 0 < row["us"] < 2**53
            or type(row["visible"]) is not bool
        ):
            raise AppError(422, "TRACE_ROW", "Invalid browser trace row.")
    with _LOCK:
        c = _get(key, tenant, actor)
        if c.stopped or time() >= c.expires:
            raise AppError(409, "TRACE_EXPIRED", "The browser trace session has expired.")
        if str(batch_id) in c.batches:
            return {"accepted": len(rows)}
        c.batches.append(str(batch_id))
        c.client_dropped += dropped
        for row in rows:
            c.sequence += 1
            c.rows.append({"seq": c.sequence, **row})
        return {"accepted": len(rows)}


def read(key: str, tenant: Any, actor: Any, after: int, limit: int) -> dict:
    with _LOCK:
        c = _get(key, tenant, actor)
        if after < 0 or limit < 1 or limit > 1000:
            raise AppError(422, "TRACE_CURSOR", "Invalid trace cursor or limit.")
        first = c.rows[0]["seq"] if c.rows else c.sequence + 1
        rows = [r for r in c.rows if r["seq"] > after][:limit]
        return {
            **_info(c),
            "first_available": first,
            "lost_before": max(0, first - after - 1),
            "items": rows,
            "next_after": rows[-1]["seq"] if rows else after,
            "has_more": bool(rows and rows[-1]["seq"] < c.sequence),
        }
