"""Bound relative Edge/Center clock error using a previous pinned heartbeat round trip.

The Center took its timestamp somewhere between Edge send and receive. Do not
assume symmetric delays. Discard observations on peer rotation, a clock step,
an implausibly long round trip, or expiry. This is an estimate, not NTP.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import ceil
from time import monotonic

MAX_ERROR_MS = 250
MAX_SAMPLE_AGE = timedelta(seconds=30)
_STEP_TOLERANCE = 0.020


@dataclass(frozen=True)
class Observation:
    peer: tuple[str, int]
    start: datetime
    end: datetime
    server: datetime
    completed: float


class HeartbeatClock:
    """One volatile observation per Edge sender. Process restarts begin uncalibrated."""

    def __init__(self):
        self.previous: Observation | None = None

    def record(self, peer: tuple[str, int], start: datetime, started: float, end: datetime, server: object) -> None:
        self.previous = None
        if not isinstance(server, str) or len(server) > 48:
            return
        try:
            center = datetime.fromisoformat(server)
        except ValueError:
            return
        completed = monotonic()
        elapsed = (end - start).total_seconds()
        if center.tzinfo is None or elapsed < 0 or abs(elapsed - (completed - started)) > _STEP_TOLERANCE:
            return
        self.previous = Observation(peer, start, end, center, completed)

    def evidence(self, peer: tuple[str, int], now: datetime) -> dict | None:
        sample = self.previous
        if not sample or sample.peer != peer:
            return None
        age = now - sample.end
        if not timedelta(0) <= age <= MAX_SAMPLE_AGE:
            return None
        if abs(age.total_seconds() - (monotonic() - sample.completed)) > _STEP_TOLERANCE:
            return None
        return {"send": sample.start.isoformat(), "receive": sample.end.isoformat(),
                "server": sample.server.isoformat(), "current": now.isoformat()}


def error_bound(metadata: object, now: datetime) -> dict | None:
    evidence = metadata.get("clock") if isinstance(metadata, dict) else None
    if not isinstance(evidence, dict):
        return None
    try:
        start, end, center, sent = (datetime.fromisoformat(evidence[k]) for k in ("send", "receive", "server", "current"))
        if not start <= end <= sent or not timedelta(0) <= now - center <= MAX_SAMPLE_AGE:
            return None
        worst = max(abs(center - start), abs(center - end))
        # Include one millisecond for timestamp rounding. Bound a second inbound leg too.
        error_ms = ceil(worst / timedelta(milliseconds=1)) + 1
        if error_ms > MAX_ERROR_MS or not -error_ms <= (now - sent).total_seconds() * 1000 <= MAX_ERROR_MS:
            return None
        return {"error_ms": error_ms, "server": center.isoformat()}
    except (KeyError, ValueError, TypeError, OverflowError):
        return None


def current_error(proof: object, now: datetime) -> int | None:
    if not isinstance(proof, dict):
        return None
    error = proof.get("error_ms")
    try:
        age = now - datetime.fromisoformat(proof.get("server"))
    except (TypeError, ValueError, OverflowError):
        return None
    if type(error) is int and 0 < error <= MAX_ERROR_MS and timedelta(0) <= age <= MAX_SAMPLE_AGE:
        return error
    return None
