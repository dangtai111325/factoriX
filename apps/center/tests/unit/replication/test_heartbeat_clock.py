"""No sample is considered fresh solely because it arrived recently."""

from datetime import datetime, timedelta, timezone

import pytest

from factorix.application.fleet import clock

T = datetime(2026, 12, 26, tzinfo=timezone.utc)
PEER = ("trust", 1)


def test_bound_covers_asymmetric_latency_rotation_and_expiry(monkeypatch):
    sender = clock.HeartbeatClock()
    monkeypatch.setattr(clock, "monotonic", lambda: 10.080)
    sender.record(PEER, T, 10.0, T + timedelta(milliseconds=80), (T + timedelta(milliseconds=10)).isoformat())
    assert sender.evidence(("trust", 2), T) is None
    now = T + timedelta(seconds=5)
    monkeypatch.setattr(clock, "monotonic", lambda: 15.0)
    metadata = {"clock": sender.evidence(PEER, now)}
    bound = clock.error_bound(metadata, now + timedelta(milliseconds=10))
    assert clock.current_error(bound, now) == 71
    assert clock.current_error(bound, now + timedelta(seconds=31)) is None
    assert clock.error_bound(metadata, now + timedelta(seconds=1)) is None
    assert sender.evidence(PEER, now + timedelta(seconds=1)) is None


@pytest.mark.parametrize("sample", [None, "bad", (T + timedelta(seconds=1)).isoformat(),
                                   (T - timedelta(seconds=1)).isoformat(), "2026-12-26"])
def test_invalid_server_time_never_establishes_comparability(sample, monkeypatch):
    sender = clock.HeartbeatClock()
    monkeypatch.setattr(clock, "monotonic", lambda: 1.0)
    sender.record(PEER, T, 1.0, T, sample)
    assert clock.error_bound({"clock": sender.evidence(PEER, T)}, T) is None


def test_corrupt_or_unbounded_metadata():
    for item in (None, [], {}, {"clock": {"send": 3}}, {"clock": False}):
        assert clock.error_bound(item, T) is None
    for error in (0, -1, 251, True, "1"):
        assert clock.current_error({"server": T.isoformat(), "error_ms": error}, T) is None
