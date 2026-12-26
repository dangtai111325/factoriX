"""Exact opt-in dirty replacement evidence; no delivery claims."""
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from factorix.application import live_trace as trace
from factorix.application.replication.live_sender import (
    DirtyKey, EdgeLiveSender, LiveSenderCallbacks,
)
from factorix_core.contracts.replication_live import LiveSample


async def _context():
    return None


def _sample():
    at = datetime(2026, 12, 26, tzinfo=timezone.utc)
    return LiveSample(source_kind="signal", source_id=str(uuid4()), source_epoch=1,
                      sample_seq=1, event_uid="private-first", source_time=at,
                      received_time=at, acquired_at=at, value="private-value", quality="GOOD")


def _next(sample, seq):
    at = sample.received_time + timedelta(seconds=1)
    return replace(sample, sample_seq=seq, event_uid="private-" + str(seq), received_time=at, acquired_at=at)


def _records(output):
    return [json.loads(line.removeprefix("FACTORIX_LIVE_TRACE_V1 ")) for line in output.splitlines()]


def test_replacement_links_exact_events_and_current_session_state(monkeypatch, capsys):
    monkeypatch.setattr(trace, "ENABLED", True)
    sender = EdgeLiveSender(LiveSenderCallbacks(load_context=_context))
    tenant = str(uuid4())
    sender._trace_tenant = tenant
    sender._trace_state = SimpleNamespace(in_flight_versions=set())
    first = _sample()
    second = _next(first, 2)
    third = _next(second, 3)
    assert sender.mark_dirty(first)
    assert sender.mark_dirty(second)
    key = (DirtyKey.from_sample(second), sender.dirty.entries()[0].version)
    # A send started but has not completed. This is not proof of delivery.
    sender._trace_sending.add(key)
    assert sender.mark_dirty(third)
    sender._trace_sending.clear()
    trace.frame(tenant, [first, second, third], snapshot=False, sent_us=123)
    output = capsys.readouterr().out
    assert tenant not in output and first.source_id not in output and "private" not in output
    records = _records(output)
    assert [r["stage"] for r in records] == ["C3", "C3", "T3"]
    a, b, c = records[2]["rows"]
    assert records[0]["rows"] == [[a, b, "PENDING"]]
    assert records[1]["rows"] == [[b, c, "IN_FLIGHT"]]
    assert records[0]["tenant"] == records[2]["tenant"]


def test_disabled_or_failed_trace_never_changes_marking(monkeypatch, capsys):
    monkeypatch.setattr(trace, "ENABLED", False)
    sender = EdgeLiveSender(LiveSenderCallbacks(load_context=_context))
    first = _sample()
    assert sender.mark_dirty(first) and sender.mark_dirty(_next(first, 2))
    assert sender.dirty._trace_replace is None
    assert not capsys.readouterr().out

    monkeypatch.setattr(trace, "ENABLED", True)
    sender = EdgeLiveSender(LiveSenderCallbacks(load_context=_context))
    sender._trace_tenant = str(uuid4())
    sender._trace_state = SimpleNamespace(in_flight_versions=set())
    def fail(*args):
        raise OSError("unavailable")
    monkeypatch.setattr(trace, "_write", fail)
    assert sender.mark_dirty(first) and sender.mark_dirty(_next(first, 2))
    assert not capsys.readouterr().out


def test_duplicates_old_versions_and_models_do_not_emit_replacement(monkeypatch, capsys):
    monkeypatch.setattr(trace, "ENABLED", True)
    sender = EdgeLiveSender(LiveSenderCallbacks(load_context=_context))
    sender._trace_tenant = str(uuid4())
    sender._trace_state = SimpleNamespace(in_flight_versions=set())
    first = _sample()
    newer = _next(first, 2)
    sender.mark_dirty(newer)
    assert not sender.mark_dirty(newer)
    assert not sender.mark_dirty(first)
    model = replace(first, source_kind="model", field_path="value")
    sender.mark_dirty(model)
    sender.mark_dirty(_next(model, 2))
    assert not capsys.readouterr().out
