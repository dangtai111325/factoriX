"""Browser trace is opt-in, bounded and contains no business values."""

from datetime import datetime, timezone
from uuid import uuid4

import pytest

from factorix.application import browser_trace as trace, live_trace
from factorix.platform.errors import AppError


@pytest.fixture(autouse=True)
def reset(monkeypatch):
    trace._CAPTURES.clear()
    monkeypatch.setattr(live_trace, "ENABLED", True)
    yield
    trace._CAPTURES.clear()


def test_session_scope_idempotency_and_privacy():
    tenant, actor, signal = uuid4(), uuid4(), uuid4()
    session = trace.start(tenant, actor, [signal])
    assert trace.wants(tenant, signal)
    assert not trace.wants(uuid4(), signal)
    row = {"stage": "T6", "event": "a" * 24, "us": 100, "visible": True}
    batch = uuid4()
    trace.append(session["id"], tenant, actor, batch, [row], 0)
    trace.append(session["id"], tenant, actor, batch, [row], 0)
    with pytest.raises(AppError):
        trace.append(session["id"], tenant, actor, uuid4(), [{**row, "value": 12}], 0)
    with pytest.raises(AppError):
        trace.read(session["id"], tenant, uuid4(), 0, 10)
    assert len(trace.read(session["id"], tenant, actor, 0, 10)["items"]) == 1
    trace.stop(session["id"], tenant, actor)
    assert not trace.wants(tenant, signal)
    with pytest.raises(AppError):
        trace.renew(session["id"], tenant, actor)


def test_event_digest_matches_live_evidence():
    tenant, signal = uuid4(), uuid4()
    received = datetime(2026, 1, 1, tzinfo=timezone.utc)
    row = {"signal_id": signal, "data_epoch": 2, "received_time": received, "source_sequence": 7, "event_uid": "uid"}
    signal_digest = live_trace._digest(str(tenant), str(signal))
    expected = live_trace._digest(signal_digest, 2, live_trace._us(received), 7, "uid")
    assert live_trace.local_event(tenant, row) == expected
    evidence = {"live_version": 1, "source_sequence": 7, "event_uid": "uid"}
    assert live_trace.replica_event(tenant, signal, 2, received, evidence) == expected
    assert live_trace.replica_event(tenant, signal, 2, received, {}) is None


def test_disabled_and_expired_sessions(monkeypatch):
    tenant, actor, signal = uuid4(), uuid4(), uuid4()
    monkeypatch.setattr(live_trace, "ENABLED", False)
    with pytest.raises(AppError):
        trace.start(tenant, actor, [signal])
    monkeypatch.setattr(live_trace, "ENABLED", True)
    now = [1000.0]
    monkeypatch.setattr(trace, "time", lambda: now[0])
    session = trace.start(tenant, actor, [signal])
    now[0] += trace.TTL
    assert not trace.wants(tenant, signal)
    with pytest.raises(AppError):
        trace.renew(session["id"], tenant, actor)
