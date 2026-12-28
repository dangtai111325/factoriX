"""AcquisitionSpool lanes, pruning, dead letters and ObservationPublisher batch/replay handling."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pytest

from factorix.domain.canonical import CanonicalObservation, CanonicalProvenance, derive_event_uid
from factorix.domain.quality import Quality
from factorix.platform.broker import BrokerBackpressureError, BrokerError, BrokerUnavailableError
from factorix_acquisition.publisher import ObservationPublisher
from factorix_acquisition.spool import ROW_OVERHEAD_BYTES, AcquisitionSpool

TENANT_ID = uuid4()


def _sig_uuid(label: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"sig:{label}")


def _obs(uid: str, signal: str, *, epoch: int = 1, value: float = 1.0) -> CanonicalObservation:
    sig_id = _sig_uuid(signal)
    conn_id = uuid5(NAMESPACE_URL, "conn:1")
    return CanonicalObservation(
        event_uid=uid,
        tenant_id=TENANT_ID,
        connection_id=conn_id,
        acquisition_job_id=uuid5(NAMESPACE_URL, "job:1"),
        source_field_id=uuid5(NAMESPACE_URL, f"field:{signal}"),
        signal_id=sig_id,
        resource_id=uuid5(NAMESPACE_URL, "res:1"),
        acquired_at=datetime.now(timezone.utc),
        value_type="float64",
        value=value,
        quality=Quality.GOOD,
        data_epoch=epoch,
        config_revision=1,
        provenance=CanonicalProvenance(protocol="modbus_tcp", connection_id=conn_id, address_summary="127.0.0.1:502"),
    )


def _row(uid: str, signal: str, at: str = "2026-11-06T00:00:00.000Z", *, epoch: int = 1, raw: bytes | None = None) -> tuple:
    payload = raw if raw is not None else _obs(uid, signal, epoch=epoch).to_json_bytes()
    return (uid, str(TENANT_ID), epoch, at, payload, 1, at, str(_sig_uuid(signal)))


@pytest.fixture()
def spool(tmp_path: Path) -> AcquisitionSpool:
    box = AcquisitionSpool(tmp_path / "spool.sqlite")
    yield box
    box.close()


class FakeBroker:
    def __init__(self, handler) -> None:  # noqa: ANN001
        self.handler = handler
        self.batches: list[list[str]] = []

    async def publish_observations_partial(
        self,
        observations: list[CanonicalObservation],
    ) -> tuple[list[str], list[tuple[CanonicalObservation, BrokerError]]]:
        self.batches.append([obs.event_uid for obs in observations])
        return self.handler(observations)


def test_first_commit_with_retained_cursor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Profilers can keep SQLite cursors alive beyond the call that opened them.
    retained: list[sqlite3.Cursor] = []
    connect = sqlite3.connect

    class TracedConnection(sqlite3.Connection):
        def execute(self, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
            cursor = super().execute(*args, **kwargs)
            retained.append(cursor)
            return cursor

    def traced_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        return connect(*args, factory=TracedConnection, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", traced_connect)
    box = AcquisitionSpool(tmp_path / "spool.sqlite")
    try:
        assert box.add_many([_row("first", "A")]) == 1
        assert box.count_by_state() == {"PENDING": 1}
    finally:
        box.close()


def test_mixed_duplicates_charge_only_new_payloads(spool: AcquisitionSpool) -> None:
    existing = _row("existing", "A", raw=b"x" * 8192)
    new = _row("new", "B", raw=b"y")
    assert spool.add_many([existing]) == 1
    before = spool.occupied_bytes()
    assert spool.add_many([existing, new, new]) == 1
    assert spool.pending_count() == 2
    assert not spool.is_full(max_pending=0, max_bytes=before + 4096)
    assert spool.occupied_bytes() == before + ROW_OVERHEAD_BYTES + 1


def test_add_many_and_latest_lane(spool: AcquisitionSpool) -> None:
    spool.add_many([_row("a1", "A"), _row("b1", "B"), _row("a2", "A"), _row("a3", "A"), _row("b2", "B")])
    assert spool.pending_count() == 5
    assert [r["event_uid"] for r in spool.latest_pending(500)] == ["a3", "b2"]
    assert [r["event_uid"] for r in spool.pending(2)] == ["a1", "b1"]


def test_prune_keeps_recent_and_pending(spool: AcquisitionSpool) -> None:
    spool.add_many([_row("old", "A", "2026-11-06T00:00:00.000Z"), _row("new", "A", "2026-11-06T01:00:00.000Z"), _row("pend", "B", "2026-11-06T00:00:00.000Z")])
    spool.mark_sent(["old", "new"])
    assert spool.prune("2026-11-06T00:30:00.000Z") == 1
    assert spool.count_by_state() == {"ACKED": 1, "PENDING": 1}


def test_dead_letter_after_max_attempts(spool: AcquisitionSpool) -> None:
    spool.add_many([_row("x", "A")])
    for _ in range(2):
        assert spool.note_attempt(["x"], max_attempts=3) == 0
    assert spool.note_attempt(["x"], max_attempts=3) == 1
    assert spool.count_by_state() == {"DEAD": 1}


def test_count_cap_never_evicts_pending_and_reports_full(spool: AcquisitionSpool) -> None:
    spool.add_many([_row(f"r{i}", "A") for i in range(10)])
    assert spool.enforce_cap(4) == 0
    assert [r["event_uid"] for r in spool.pending(10)] == [f"r{i}" for i in range(10)]
    assert spool.is_full(4, 0) is True
    assert spool.is_full(11, 0) is False


@pytest.mark.asyncio
async def test_full_spool_rejects_new_spills_explicitly_without_dropping_pending(spool: AcquisitionSpool) -> None:
    spool.add_many([_row(f"r{i}", "A") for i in range(100)])
    pub = ObservationPublisher(None, spool, max_pending=100, max_memory_queue=100)
    batch = [_obs(f"new-{i}", "B") for i in range(150)]
    assert await pub._spill(batch) is None  # spool full: nothing written, nothing evicted
    assert spool.pending_count() == 100
    assert "spool full" in (pub.storage_error or "").lower()
    # Broker down + spool full: RAM absorbs up to its cap, the rest is a counted, alarmed gap.
    accepted = pub._admit_to_ram(batch, "modbus_tcp", "test")
    assert accepted == 100 and pub.fast_buffered == 100
    assert pub.gap_rejected == 50
    assert pub.publish_metrics()["gap_rejected_by_protocol"] == {"modbus_tcp": 50}


def test_expiry_updates_pending_index_and_keeps_terminal_rows(spool: AcquisitionSpool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FACTORIX_ENVIRONMENT", raising=False)
    now = datetime.now(timezone.utc)
    old = (now - timedelta(hours=3)).isoformat()
    spool.add_many([_row("expired", "A", old), _row("acked", "B", old), _row("current", "A", now.isoformat())])
    spool.mark_sent(["acked"])
    assert spool.expire_stale(max_age_hours=2) == 1
    assert spool.expire_stale(max_age_hours=2) == 0
    assert spool.count_by_state() == {"ACKED": 1, "DEAD": 1, "PENDING": 1}
    assert spool.pending_count() == 1
    assert [row["event_uid"] for row in spool.latest_pending(10)] == ["current"]


@pytest.mark.asyncio
async def test_flush_sends_latest_lane_first(spool: AcquisitionSpool) -> None:
    spool.add_many([_row("a1", "A"), _row("b1", "B"), _row("a2", "A"), _row("b2", "B"), _row("a3", "A")])
    broker = FakeBroker(lambda batch: ([o.event_uid for o in batch], []))
    pub = ObservationPublisher(broker, spool)
    acked, failed = await pub.flush_once(budget_s=5)
    assert not failed and acked == 5
    assert broker.batches[0] == ["b2", "a3"]
    assert broker.batches[1] == ["a1", "b1", "a2"]
    assert spool.pending_count() == 0
    assert pub.published_replay == 5


@pytest.mark.asyncio
async def test_corrupt_and_backpressure_rows_handled_cleanly(spool: AcquisitionSpool) -> None:
    spool.add_many([_row("good1", "A"), _row("bad", "B", raw=b"{not-json"), _row("bp", "C")])

    def handle(batch: list[CanonicalObservation]):
        ok = [o.event_uid for o in batch if o.event_uid != "bp"]
        fail = [(o, BrokerBackpressureError("queue full")) for o in batch if o.event_uid == "bp"]
        return ok, fail

    pub = ObservationPublisher(FakeBroker(handle), spool, max_attempts=2)
    acked, failed = await pub.flush_once(budget_s=5)
    assert acked == 1 and failed is True
    assert spool.count_by_state() == {"ACKED": 1, "QUARANTINED": 1, "PENDING": 1}

    # Backpressure makes the replay controller back off instead of hammering the full queue.
    assert await pub.flush_once(budget_s=0) == (0, False)
    assert pub.replay.controller.reason == "broker backpressure"
    # After the replay cooldown, no live publish is required to re-open the lane.
    pub.replay.controller.paused_until = 0.0
    pub.replay.controller.tokens = 1000.0
    acked2, failed2 = await pub.flush_once(budget_s=5)
    assert acked2 == 0 and failed2 is True
    # Queue-full backpressure is never an outage and never turns a pending row DEAD.
    assert spool.count_by_state() == {"ACKED": 1, "QUARANTINED": 1, "PENDING": 1}
    assert pub.broker_ok is True and pub.ingest_backpressure is True
    assert pub.publish_metrics()["backpressure_events"] == 2


@pytest.mark.asyncio
async def test_broker_down_does_not_count_attempts(spool: AcquisitionSpool) -> None:
    spool.add_many([_row("x", "A")])
    broker = FakeBroker(lambda batch: ([], [(o, BrokerUnavailableError("down")) for o in batch]))
    pub = ObservationPublisher(broker, spool, max_attempts=1)
    for _ in range(3):
        _, failed = await pub.flush_once(budget_s=1)
        assert failed
    assert spool.count_by_state() == {"PENDING": 1}
    metrics = pub.publish_metrics()
    assert metrics["publish_failed"] == 3
    assert metrics["last_publish_failure"] == "BrokerUnavailableError"
    assert metrics["published_replay"] == 0


def test_pending_count_and_latest_index_stay_exact(tmp_path: Path) -> None:
    box = AcquisitionSpool(tmp_path / "o.sqlite")
    box.add_many([_row("a1", "A"), _row("b1", "B"), _row("a2", "A"), _row("c1", "C")])
    assert box.pending_count() == 4
    box.mark_sent(["a2"])
    box.mark_sent(["a2"])
    assert box.pending_count() == 3
    assert [r["event_uid"] for r in box.latest_pending(500)] == ["b1", "c1"]
    box.note_attempt(["c1"], max_attempts=1)
    assert box.pending_count() == 2
    assert box.enforce_cap(1) == 0  # over budget is reported, pending rows are kept
    assert box.pending_count() == 2 == box.count_by_state()["PENDING"]
    box.add_many([_row("b2", "B")])
    box.close()
    reopened = AcquisitionSpool(tmp_path / "o.sqlite")
    assert reopened.pending_count() == reopened.count_by_state()["PENDING"] == 3
    assert [r["event_uid"] for r in reopened.latest_pending(500)] == ["a1", "b2"]
    reopened.close()


def test_prune_in_bounded_chunks(spool: AcquisitionSpool) -> None:
    spool.add_many([_row(f"r{i}", "A", "2026-11-06T00:00:00.000Z") for i in range(5)])
    spool.mark_sent([f"r{i}" for i in range(5)])
    assert spool.prune("2026-11-06T01:00:00.000Z", chunk=2, max_chunks=1) == 2
    assert spool.prune("2026-11-06T01:00:00.000Z", chunk=2) == 3


@pytest.mark.asyncio
async def test_history_slice_is_one_batch_after_the_latest_lane(spool: AcquisitionSpool) -> None:
    spool.add_many([_row(f"h{i}", "A") for i in range(600)] + [_row("a2", "A"), _row("b1", "B")])
    broker = FakeBroker(lambda batch: ([o.event_uid for o in batch], []))
    pub = ObservationPublisher(broker, spool)
    await pub.flush_once(budget_s=0)
    assert broker.batches[0] == ["a2", "b1"]
    assert len(broker.batches) == 2 and broker.batches[1][:2] == ["h0", "h1"] and len(broker.batches[1]) == 500
    assert spool.pending_count() == 100


@pytest.mark.asyncio
async def test_concurrent_spills_respect_remaining_budget_and_preserve_rejected_batch(spool: AcquisitionSpool) -> None:
    import asyncio

    spool.add_many([_row(f"base-{i}", "original") for i in range(90)])
    pub = ObservationPublisher(None, spool, max_pending=100)
    batches = [[_obs(f"{producer}-{i}", producer) for i in range(8)] for producer in ("A", "B")]
    results = await asyncio.gather(*(pub._spill(batch, requeue_on_failure=True) for batch in batches))
    assert sorted(results, key=lambda r: r is None) == [8, None]
    assert spool.pending_count() == 98 and spool.count_by_state() == {"PENDING": 98}
    held = [o.event_uid for o in pub._fast_queue]
    assert held == [o.event_uid for o in batches[results.index(None)]]
    persisted = {r["event_uid"] for r in spool.pending(100)}
    assert persisted.isdisjoint(held)
    assert {o.event_uid for batch in batches for o in batch} <= persisted.union(held)


def test_budget_rolls_back_without_mutating_latest_index_or_double_charging(spool: AcquisitionSpool) -> None:
    from factorix_acquisition.spool import SpoolCapacityExceeded

    rows = [_row(f"old-{i}", "original") for i in range(99)]
    assert spool.add_many(rows, max_pending=100) == 99
    before = spool.refresh_occupancy()
    with pytest.raises(SpoolCapacityExceeded):
        spool.add_many([_row(f"excess-{i}", "new") for i in range(10)], max_pending=100)
    assert spool.pending_count() == 99 and spool.count_by_state() == {"PENDING": 99}
    assert [r["event_uid"] for r in spool.latest_pending(2)] == ["old-98"]
    assert spool.refresh_occupancy() == before
    with pytest.raises(SpoolCapacityExceeded):
        spool.add_many([_row("wide", "original", raw=b"x" * 32_768)], max_bytes=before + 4096)
    assert spool.refresh_occupancy() == before and spool.pending_count() == 99
    assert [r["event_uid"] for r in spool.latest_pending(2)] == ["old-98"]
    new = _row("new", "new")
    assert spool.add_many([rows[0], new, new], max_pending=100, max_bytes=before + 64_000) == 1
    assert spool.pending_count() == 100
    assert spool.occupied_bytes() == spool.refresh_occupancy()
    assert [r["event_uid"] for r in spool.latest_pending(2)] == ["old-98", "new"]


def test_latest_pending_reads_only_requested_payloads_and_keeps_unseen_tail(spool: AcquisitionSpool) -> None:
    spool.add_many([_row(f"r{i}", f"s{i}", raw=b"x" * 1024) for i in range(2000)])
    spool.add_many([_row("r0-new", "s0"), _row("r1-new", "s1"), _row("r0-last", "s0")])
    queries: list[str] = []
    spool.connection.set_trace_callback(queries.append)
    try:
        assert spool.latest_pending(0) == []
        assert [r["event_uid"] for r in spool.latest_pending(50)] == [f"r{i}" for i in range(2, 52)]
        reads = [q for q in queries if "SELECT" in q and "payload" in q]
        assert len(reads) == 1 and "LIMIT 50" in reads[0]
    finally:
        spool.connection.set_trace_callback(None)

    spool.mark_sent([f"r{i}" for i in range(2, 505)])
    assert [r["event_uid"] for r in spool.latest_pending(1)] == ["r505"]
    assert [r["event_uid"] for r in spool.latest_pending(3)] == ["r505", "r506", "r507"]
    remaining = [r["event_uid"] for r in spool.latest_pending(3000)]
    assert remaining == [f"r{i}" for i in range(505, 2000)] + ["r1-new", "r0-last"]


def test_terminal_commits_retire_only_matching_latest_entries(spool: AcquisitionSpool) -> None:
    spool.add_many([_row("a", "A"), _row("b", "B"), _row("c", "C"), _row("a2", "A")])
    latest_a = spool._newest[str(_sig_uuid("A"))]
    spool.mark_sent(["a", "a", "b", "unknown"])
    assert spool._newest == {str(_sig_uuid("A")): latest_a, str(_sig_uuid("C")): 3}
    spool.mark_state(["a2"], "QUARANTINED")
    assert spool.note_attempt(["c"], max_attempts=1) == 1
    assert spool._newest == {} and spool.pending_count() == 0


def test_multi_chunk_ack_rollback_keeps_latest_index(spool: AcquisitionSpool) -> None:
    ids = [f"u-{i}" for i in range(501)]
    spool.add_many([_row(uid, uid, raw=b"x") for uid in ids])
    expected = spool._newest.copy()
    head = spool._oldest_pending_created
    # Deny the second UPDATE on this temporary SQLite connection.
    attempts = 0

    def authorize(action: int, *_args: Any) -> int:
        nonlocal attempts
        if action == sqlite3.SQLITE_UPDATE:
            attempts += 1
            if attempts == 2:
                return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    spool.connection.set_authorizer(authorize)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            spool.mark_sent(ids)
    finally:
        spool.connection.set_authorizer(None)
    assert spool._newest == expected
    assert head and spool._oldest_pending_created == head
    assert spool.pending_count() == 501 and spool.count_by_state() == {"PENDING": 501}


@pytest.mark.parametrize("skip", [0, 50, 1001])
def test_replay_fetches_only_selected_payloads_for_ten_thousand_sources(
    spool: AcquisitionSpool, skip: int,
) -> None:
    payload = b"p" * 1024
    spool.add_many([_row(f"r{i}", f"s{i}", raw=payload) for i in range(10_000)])
    fetched_bytes = 0

    def measure(cursor: sqlite3.Cursor, values: tuple) -> sqlite3.Row:
        nonlocal fetched_bytes
        row = sqlite3.Row(cursor, values)
        if "payload" in row.keys():
            fetched_bytes += len(row["payload"])
        return row

    spool.connection.row_factory = measure
    assert [r["event_uid"] for r in spool.latest_pending(50)] == [f"r{i}" for i in range(50)]
    assert fetched_bytes == 50 * len(payload)
    excluded = set(range(1, skip + 1))
    assert [r["event_uid"] for r in spool.pending(50, excluded)] == [f"r{i}" for i in range(skip, skip + 50)]
    assert fetched_bytes == 100 * len(payload)


def test_byte_budget_charges_pinned_wal_and_retries_without_waiting(spool: AcquisitionSpool) -> None:
    from factorix_acquisition.spool import SpoolCapacityExceeded

    spool.add_many([_row("baseline", "A")])
    assert spool._checkpoint()
    reader = sqlite3.connect(spool.path)
    timeout = spool.connection.execute("PRAGMA busy_timeout").fetchone()[0]
    try:
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM spool").fetchone()
        spool.add_many([_row("blob", "B", raw=b"x" * 131_072)])
        live = spool.refresh_occupancy()
        limit = live + 96_000
        assert spool._wal_bytes() > limit - live
        queries: list[str] = []
        spool.connection.set_trace_callback(queries.append)
        with pytest.raises(SpoolCapacityExceeded, match="WAL"):
            spool.add_durable([_row("retry", "C")], max_bytes=limit)
        spool.connection.set_trace_callback(None)
        assert "PRAGMA busy_timeout=0" in queries
        assert spool.connection.execute("PRAGMA busy_timeout").fetchone()[0] == timeout
        assert spool.connection.execute("PRAGMA synchronous").fetchone()[0] == 1
        assert spool.is_full(10, limit)
        assert spool.pending_count() == 2
        assert spool.add_durable([_row("baseline", "A")], max_bytes=limit) == 0
        assert spool.count_by_state() == {"PENDING": 2}
    finally:
        reader.close()
    assert spool.add_durable([_row("retry", "C")], max_bytes=limit) == 1
    assert not spool.is_full(10, limit)
    assert spool.refresh_occupancy() + spool._wal_bytes() <= limit
    assert [r["event_uid"] for r in spool.pending(3)] == ["baseline", "blob", "retry"]


def test_preserves_maintenance_space_and_can_still_ack_when_disk_tight(
    spool: AcquisitionSpool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from factorix_acquisition import spool as module

    spool.add_many([_row("existing", "A")])
    low = SimpleNamespace(free=module.MAINTENANCE_FREE_BYTES)
    monkeypatch.setattr(module.shutil, "disk_usage", lambda _: low)
    with pytest.raises(module.SpoolCapacityExceeded, match="maintenance"):
        spool.add_durable([_row("existing", "A"), _row("new", "A")], max_bytes=1_000_000)
    assert spool.add_durable([_row("existing", "A")]) == 0
    assert [r["event_uid"] for r in spool.latest_pending(2)] == ["existing"]
    spool.mark_sent(["existing"])
    assert spool.count_by_state() == {"ACKED": 1}


def test_writer_refreshes_after_another_connection_commits(spool: AcquisitionSpool) -> None:
    from factorix_acquisition.spool import SpoolCapacityExceeded

    other = AcquisitionSpool(spool.path)
    try:
        spool.add_many([_row("u1", "A"), _row("u2", "B")], max_pending=3)
        with pytest.raises(SpoolCapacityExceeded, match="pending"):
            other.add_many([_row("u3", "C"), _row("u4", "D")], max_pending=3)
        assert other.pending_count() == 2
        assert other.add_many([_row("u2", "B"), _row("u3", "C")], max_pending=3) == 1
        assert spool.add_many([_row("u1", "A")], max_pending=3) == 0
        assert spool.pending_count() == 3
        assert [r["event_uid"] for r in spool.latest_pending(3)] == ["u1", "u2", "u3"]
    finally:
        other.close()


@pytest.mark.asyncio
async def test_spill_full_acknowledges_known_uid_and_rejects_mixed_packet(spool: AcquisitionSpool) -> None:
    pub = ObservationPublisher(None, spool, max_pending=100)
    spool.add_many([_row(f"occupied-{i}", "A") for i in range(99)])
    earlier = _obs("known", "A")
    assert await pub._spill([earlier], durable=True) == 1
    assert pub._spool_is_full()
    wal = spool._wal_bytes()
    assert await pub._spill([earlier, earlier], durable=True) == 0
    assert spool._wal_bytes() == wal
    assert await pub._spill([earlier, _obs("new", "B")], durable=True) is None
    assert spool.pending_count() == 100
    assert [r["event_uid"] for r in spool.pending(100)][-1] == "known"


def test_pending_age_cached_for_heartbeat_and_uses_partial_index(spool: AcquisitionSpool) -> None:
    clock = datetime.now(timezone.utc)
    early = (clock - timedelta(seconds=90)).isoformat()
    late = (clock - timedelta(seconds=15)).isoformat()
    pub = ObservationPublisher(None, spool)
    key = "spool_oldest_pending_age_s"
    assert pub.publish_metrics()[key] is None
    queries: list[str] = []
    spool.connection.set_trace_callback(queries.append)
    spool.add_many([_row("newer", "b", late), _row("older", "a", early)])
    assert not any("spool_pending_created_idx" in q for q in queries)
    queries.clear()
    assert 90 <= pub.publish_metrics()[key] < 100
    assert pub.publish_metrics()["fast_head_age_s"] is None and not queries
    spool.mark_sent(["older"])
    assert 15 <= pub.publish_metrics()[key] < 25
    (head,) = [q for q in queries if "spool_pending_created_idx" in q]
    spool.connection.set_trace_callback(None)
    plan = " ".join(row[3] for row in spool.connection.execute("EXPLAIN QUERY PLAN " + head))
    assert "spool_pending_created_idx" in plan and "TEMP B-TREE" not in plan and "LIMIT 1" in head
    with pytest.raises(ValueError):
        spool.mark_state(["newer"], "invalid")
    assert 15 <= spool.oldest_pending_age_s() < 25
    spool.mark_sent(["newer"])
    assert pub.publish_metrics()[key] is None


def test_pending_age_restart_bad_time_and_diagnostic_read_failure(spool: AcquisitionSpool) -> None:
    now = datetime.now(timezone.utc)
    early = (now - timedelta(seconds=90)).isoformat()
    spool.add_many([_row("legacy", "a", ""), _row("valid", "b", early)])
    assert spool.oldest_pending_age_s() is None

    def deny_head(op: int, table: str, column: str, *_: Any) -> int:
        if op == sqlite3.SQLITE_READ and table == "spool" and column == "created_at":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    spool.connection.set_authorizer(deny_head)
    try:
        spool.mark_sent(["legacy"])
    finally:
        spool.connection.set_authorizer(None)
    assert spool.pending_count() == 1 and spool.oldest_pending_age_s() is None
    reopened = AcquisitionSpool(spool.path)
    try:
        assert 90 <= reopened.oldest_pending_age_s() < 100
        reopened.purge_tenant()
        assert reopened.oldest_pending_age_s() is None
    finally:
        reopened.close()


def test_pending_age_survives_sqlite_writer_contention_and_ignores_old_duplicate(spool: AcquisitionSpool) -> None:
    pub = ObservationPublisher(None, spool)
    key = "spool_oldest_pending_age_s"
    now = datetime.now(timezone.utc)
    spool.add_many([_row("kept", "a", (now - timedelta(seconds=30)).isoformat())])
    spool.add_many([_row("kept", "a", (now - timedelta(days=1)).isoformat())])
    busy = sqlite3.connect(spool.path)
    spool.connection.execute("PRAGMA busy_timeout = 0")
    try:
        busy.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            spool.mark_sent(["kept"])
        assert spool.pending_count() == 1
        assert 30 <= pub.publish_metrics()[key] < 40
    finally:
        busy.close()
    spool.mark_sent(["kept"])
    assert pub.publish_metrics()[key] is None
    spool.add_many([_row("future", "clock", (now + timedelta(hours=1)).isoformat())])
    assert pub.publish_metrics()[key] is None
