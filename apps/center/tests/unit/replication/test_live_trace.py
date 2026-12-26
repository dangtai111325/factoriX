"""No DB, sockets, values, or raw identities in Live timing records."""
import json
from dataclasses import replace
from datetime import datetime, timezone
from uuid import uuid4

from factorix.application import live_trace as trace
from factorix.application.replication.live_sender import signal_row_to_live_sample
from factorix_core.contracts.replication_live import Delta, decode_live_message, encode_live_message


def _row():
    stamp = datetime(2026, 12, 21, 10, 15, 30, 123456, tzinfo=timezone.utc)
    return dict(signal_id=uuid4(), data_epoch=2, source_sequence=42, event_uid="private-event" * 26,
                source_time=None, received_time=stamp, last_acquired_at=stamp,
                quality="GOOD", value_json={"v": "private-value"})


def _records(text):
    return [json.loads(line.removeprefix("FACTORIX_LIVE_TRACE_V1 ")) for line in text.splitlines()]


def test_trace_correlates_canonical_wire_with_committed_versions(monkeypatch, capsys):
    monkeypatch.setattr(trace, "ENABLED", True)
    tenant, mapped = uuid4(), uuid4()
    row = _row()
    other = _row()
    trace.edge_commit(tenant, [row, other], {row["signal_id"]})
    # Match the PostgreSQL event_uid bound and WSS timestamp formatting.
    sample = signal_row_to_live_sample(dict(row, event_uid=row["event_uid"][:256]))
    frame = Delta("s", 1, 1, 1, (sample,))
    trace.frame(str(tenant), frame.items, snapshot=False, sent_us=123)
    decoded = decode_live_message(encode_live_message(frame))
    trace.frame(tenant, decoded.items, snapshot=False, received=sample.received_time)
    stale = replace(sample, sample_seq=41)
    trace.center_commit(tenant, [(mapped, sample, "number", None), (uuid4(), stale, "number", None)],
                        (mapped,), snapshot=False)
    output = capsys.readouterr().out
    assert all(raw not in output for raw in [str(tenant), str(mapped), str(row["signal_id"]), "private"])
    records = _records(output)
    assert [r["stage"] for r in records] == ["T2", "D2", "T3", "T4", "T5", "D5", "K5"]
    key, _, source, acquired = records[0]["rows"][0]
    assert len(key) == 24 and source is None and acquired % 1_000_000 == 123456
    assert records[1]["rows"][0][0] != key
    assert records[2]["us"] == 123 and records[3]["us"] == acquired
    assert all(r["rows"] == [key] for r in records[2:5])
    assert records[5]["rows"][0] != key


def test_trace_disabled_bounded_and_best_effort(monkeypatch, capsys):
    rows = [_row() for _ in range(450)]
    tenant = uuid4()
    changed = {r["signal_id"] for r in rows}
    monkeypatch.setattr(trace, "ENABLED", False)
    trace.edge_commit(tenant, rows, changed)
    assert not capsys.readouterr().out
    monkeypatch.setattr(trace, "ENABLED", True)
    trace.edge_commit(tenant, rows, changed)
    records = _records(capsys.readouterr().out)
    assert sum(len(r["rows"]) for r in records) == 450
    assert all(len(r["rows"]) <= 32 for r in records)

    def fail(*args):
        raise OSError("logging unavailable")

    monkeypatch.setattr(trace, "_write", fail)
    trace.edge_commit(tenant, rows, changed)
    sample = signal_row_to_live_sample(rows[0])
    trace.frame(tenant, [sample], snapshot=True, sent_us=123)
    trace.center_commit(tenant, [(tenant, sample, "", None)], (tenant,), snapshot=True)
    assert not capsys.readouterr().out

def test_client_keys_bind_exact_local_or_replica_sample(monkeypatch, capsys):
    monkeypatch.setattr(trace, "ENABLED", True)
    tenant, mapped = uuid4(), uuid4()
    row = _row()
    row["observation_id"] = uuid4()
    trace.edge_commit(tenant, [row], {row["signal_id"]})
    local = {r["stage"]: r for r in _records(capsys.readouterr().out)}
    assert local["K2"]["rows"] == [[
        trace.client_key(row["signal_id"], 2, row["observation_id"]), local["T2"]["rows"][0][0]
    ]]
    sample = signal_row_to_live_sample(dict(row, event_uid=row["event_uid"][:256]))
    trace.center_commit(tenant, [(mapped, sample, "float64", None)], (mapped,), snapshot=False)
    remote = {r["stage"]: r for r in _records(capsys.readouterr().out)}
    assert remote["K5"]["rows"] == [[
        trace.client_key(mapped, 2, sample.event_uid, version=sample.sample_seq,
                         acquired_at=sample.acquired_at, replica=True), remote["T5"]["rows"][0]
    ]]
    assert trace.client_key(mapped, 2, sample.event_uid, version=None, acquired_at=sample.acquired_at,
                            replica=True) is None
    assert trace.client_key(mapped, 2, sample.event_uid, version=42, acquired_at=None, replica=True) is None
    assert trace.client_key(mapped, 2, "not-a-uuid", replica=False) is None
    assert trace.client_key(mapped, 2, sample.event_uid, version=41, acquired_at=sample.acquired_at,
                            replica=True) != remote["K5"]["rows"][0][0]
    assert trace.client_key(mapped, 3, sample.event_uid, version=42, acquired_at=sample.acquired_at,
                            replica=True) != remote["K5"]["rows"][0][0]
