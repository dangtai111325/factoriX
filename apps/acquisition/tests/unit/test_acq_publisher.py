"""ObservationPublisher unit tests: fast-path bypasses SQLite, monotonic sequence, partial spill ordering, epoch fence."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any
from uuid import uuid4

import pytest

from factorix.domain.canonical import CanonicalObservation
from factorix.platform.broker import BrokerError, BrokerUnavailableError
from factorix_acquisition import publisher as publisher_module
from factorix_acquisition.jobs import build_specs
from factorix_acquisition.mapping import Sample
from factorix_acquisition.publisher import ObservationPublisher
from factorix_acquisition.spool import AcquisitionSpool


def _spec(*, data_epoch: int = 1) -> tuple[Any, str, str]:
    tenant_id = str(uuid4())
    conn_id = str(uuid4())
    job_id = str(uuid4())
    field_id = str(uuid4())
    sig_id = str(uuid4())
    res_id = str(uuid4())
    snap = {
        "revision": 3,
        "tenant_epochs": {tenant_id: data_epoch},
        "connections": [
            {
                "id": conn_id,
                "tenant_id": tenant_id,
                "protocol": "mqtt",
                "status": "ACTIVE",
                "endpoint_redacted": "mqtt://user:secret_pass@broker.local:1883",
                "config_json": {"host": "broker.local", "port": 1883},
            }
        ],
        "jobs": [{"id": job_id, "connection_id": conn_id, "mode": "SUBSCRIBE", "interval_ms": 200, "enabled": True, "config_revision": 3}],
        "source_fields": [{"id": field_id, "acquisition_job_id": job_id, "address_json": {"topic": "m/1/temp", "jsonpath": "$.t"}}],
        "signal_bindings": [{"source_field_id": field_id, "signal_id": sig_id, "resource_id": res_id, "tenant_id": tenant_id, "key": "temp", "data_type": "float64", "unit": "C"}],
    }
    return build_specs(snap)[job_id], tenant_id, sig_id


class RecordingBroker:
    def __init__(self) -> None:
        self.published: list[CanonicalObservation] = []
        self.fail_after: int | None = None
        self.down = False

    async def publish_observations_partial(
        self, observations: list[CanonicalObservation]
    ) -> tuple[list[str], list[tuple[CanonicalObservation, BrokerError]]]:
        if self.down:
            return [], [(o, BrokerUnavailableError("down")) for o in observations]
        if self.fail_after is not None:
            ok = observations[: self.fail_after]
            bad = observations[self.fail_after :]
            self.published.extend(ok)
            return [o.event_uid for o in ok], [(o, BrokerUnavailableError("mid-batch outage")) for o in bad]
        self.published.extend(observations)
        return [o.event_uid for o in observations], []


@pytest.mark.asyncio
async def test_fast_path_publishes_directly_without_writing_sqlite_and_redacts_provenance(tmp_path: Path) -> None:
    spec, tenant_id, sig_id = _spec(data_epoch=2)
    spool = AcquisitionSpool(tmp_path / "spool.sqlite")
    broker = RecordingBroker()
    pub = ObservationPublisher(broker, spool)
    await pub.set_tenant_epochs({tenant_id: 2})

    field_id = spec.fields[0]["id"]
    await pub.emit(spec, [Sample(field_id, 21.5, "GOOD"), Sample(field_id, 22.0, "GOOD")])
    sent, failed = await pub.flush_once()

    assert sent == 2 and failed is False
    assert pub.published_fast == 2 and pub.spilled == 0
    assert spool.count_by_state() == {}  # SQLite untouched on fast path!
    assert len(broker.published) == 2
    assert [o.source_sequence for o in broker.published] == [1, 2]
    assert all(o.data_epoch == 2 for o in broker.published)
    assert all(str(o.signal_id) == sig_id for o in broker.published)
    assert "secret_pass" not in broker.published[0].to_json_bytes().decode("utf-8")
    spool.close()


@pytest.mark.asyncio
async def test_partial_failure_spills_unconfirmed_items_and_keeps_unattempted_ram(tmp_path: Path) -> None:
    spec, _, _ = _spec()
    spool = AcquisitionSpool(tmp_path / "spool.sqlite")
    broker = RecordingBroker()
    broker.fail_after = 2
    pub = ObservationPublisher(broker, spool)
    field_id = spec.fields[0]["id"]

    # Emit 2600 samples: one pipelined broker call takes BATCH_ROWS * PIPELINE_BATCHES = 2000,
    # the remaining 600 stay in RAM when that call partially fails.
    for i in range(2600):
        await pub.emit(spec, [Sample(field_id, float(i), "GOOD")])
    sent, failed = await pub.flush_once()

    assert sent == 2 and failed is True
    assert pub.broker_ok is True
    assert pub.fast_buffered == 600
    assert spool.pending_count() == 1998

    broker.down = False
    broker.fail_after = None
    # The live failure paused replay (cooldown); the live RAM goes out first regardless.
    assert pub.replay.controller.paused_until > time.monotonic()
    sent2, failed2 = await pub.flush_once(budget_s=0.2)
    assert (sent2, failed2) == (600, False)
    pub.replay.controller.paused_until = 0.0
    for _ in range(20):
        pub.replay.controller.tokens = 1000.0
        await pub.flush_once(budget_s=0.2)
        if spool.pending_count() == 0:
            break
    assert spool.pending_count() == 0
    seqs = [o.source_sequence for o in broker.published]
    # Live RAM data leaves before any spooled replay.
    assert seqs[:602] == [1, 2, *range(2001, 2601)]
    assert sorted(seqs) == list(range(1, 2601))
    spool.close()


@pytest.mark.asyncio
async def test_set_tenant_epochs_purges_old_epoch_in_ram_and_spool(tmp_path: Path) -> None:
    spec, tenant_id, _ = _spec()
    spool = AcquisitionSpool(tmp_path / "spool.sqlite")
    broker = RecordingBroker()
    pub = ObservationPublisher(broker, spool)
    field_id = spec.fields[0]["id"]

    await pub.emit(spec, [Sample(field_id, 10.0, "GOOD")])  # stays in _fast_queue epoch=1
    broker.down = True
    pub._broker_down = True
    await pub.emit(spec, [Sample(field_id, 11.0, "GOOD")])  # spills to SQLite epoch=1
    assert pub.fast_buffered == 1 and spool.pending_count() == 1

    purged = await pub.set_tenant_epochs({tenant_id: 2})
    assert purged == 1
    assert pub.fast_buffered == 0
    assert spool.pending_count() == 0

    broker.down = False
    pub._broker_down = False
    assert await pub.emit(spec, [Sample(field_id, 11.5, "GOOD")]) == 0  # stale job
    next_spec = replace(spec, data_epoch=2)
    assert await pub.emit(next_spec, [Sample(field_id, 12.0, "GOOD")]) == 1
    sent, failed = await pub.flush_once()
    assert sent == 1 and failed is False
    assert [o.value for o in broker.published] == [12.0]
    assert broker.published[0].data_epoch == 2
    spool.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_has_pending_stays_true_while_flush_awaiting_broker_confirm(tmp_path: Path, cancel: bool) -> None:
    spec, _, _ = _spec()
    spool = AcquisitionSpool(tmp_path / "spool.sqlite")
    entered = asyncio.Event()
    release = asyncio.Event()

    class SlowBroker:
        async def publish_observations_partial(
            self, observations: list[CanonicalObservation]
        ) -> tuple[list[str], list[tuple[CanonicalObservation, BrokerError]]]:
            entered.set()
            await release.wait()
            return [o.event_uid for o in observations], []

    pub = ObservationPublisher(SlowBroker(), spool)
    field_id = spec.fields[0]["id"]
    await pub.emit(spec, [Sample(field_id, 1.0, "GOOD")])
    task = asyncio.create_task(pub.flush_once())
    await entered.wait()
    # _fast_queue is already empty, yet publish is still in-flight awaiting confirm!
    assert pub.fast_buffered == 0
    assert pub.has_pending() is True
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert spool.pending_count() == 1
    else:
        release.set()
        sent, failed = await task
        assert sent == 1 and failed is False
        assert pub.has_pending() is False
    spool.close()


@pytest.mark.asyncio
async def test_cancelled_emit_waits_for_spool_write_without_blocking_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec, _, _ = _spec()
    spool = AcquisitionSpool(tmp_path / "spool.sqlite")
    publisher = ObservationPublisher(None, spool)
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    add_many = spool.add_many

    def wait_then_write(rows, **limits):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(timeout=5)
        return add_many(rows, **limits)

    monkeypatch.setattr(spool, "add_many", wait_then_write)
    emission = asyncio.create_task(publisher.emit(spec, [Sample(spec.fields[0]["id"], 20.0, "GOOD")]))
    try:
        await asyncio.wait_for(entered.wait(), timeout=3)
        emission.cancel()
        await asyncio.sleep(0)
        assert not emission.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await emission
        assert spool.pending_count() == 1
        assert publisher.spilled == 1
    finally:
        release.set()
        await asyncio.gather(emission, return_exceptions=True)
        spool.close()


def test_set_broker_triggers_wake_and_recovery_callbacks(tmp_path: Path) -> None:
    wakes = 0
    restores = 0

    def _wake() -> None:
        nonlocal wakes
        wakes += 1

    def _restored() -> None:
        nonlocal restores
        restores += 1

    spool = AcquisitionSpool(tmp_path / "spool.sqlite")
    pub = ObservationPublisher(None, spool, on_wake=_wake)
    pub.set_broker(RecordingBroker())
    assert wakes == 1
    assert pub.broker_ok is True

    pub2 = ObservationPublisher(None, spool, on_wake=_wake, on_broker_restored=_restored)
    pub2.set_broker(RecordingBroker())
    assert restores == 1
    assert wakes == 1  # on_broker_restored handled wake cleanly
    spool.close()


@pytest.mark.asyncio
async def test_set_broker_generation_prevents_inflight_flush_from_clobbering_outage_or_restore(tmp_path: Path) -> None:
    import asyncio

    spec, _, _ = _spec()
    field_id = spec.fields[0]["id"]
    spool = AcquisitionSpool(tmp_path / "gen.sqlite")
    entered = asyncio.Event()
    release = asyncio.Event()

    class HangingOkBroker:
        async def publish_observations_partial(self, observations: list[CanonicalObservation]):
            entered.set()
            await release.wait()
            return [o.event_uid for o in observations], []

    pub = ObservationPublisher(HangingOkBroker(), spool)
    await pub.emit(spec, [Sample(field_id, 1.0, "GOOD")])
    task = asyncio.create_task(pub.flush_once())
    await entered.wait()

    # Outage triggered mid-await -> stale in-flight success MUST NOT clear _broker_down or set broker_ok=True
    pub.set_broker(None)
    release.set()
    sent, failed = await task
    assert sent == 1 and failed is True
    assert pub._broker_down is True
    assert pub.broker_ok is False

    # Reverse race: failing publish mid-await when broker is restored via set_broker(healthy) -> keep broker_ok=True
    entered2 = asyncio.Event()
    release2 = asyncio.Event()

    class FailingLateBroker:
        async def publish_observations_partial(self, observations: list[CanonicalObservation]):
            entered2.set()
            await release2.wait()
            return [], [(o, BrokerUnavailableError("late fail")) for o in observations]

    pub2 = ObservationPublisher(FailingLateBroker(), spool)
    await pub2.emit(spec, [Sample(field_id, 2.0, "GOOD")])
    task2 = asyncio.create_task(pub2.flush_once())
    await entered2.wait()
    pub2.set_broker(RecordingBroker())
    release2.set()
    sent2, failed2 = await task2
    assert sent2 == 0 and failed2 is True
    assert pub2.broker_ok is True
    assert pub2._broker_down is False
    assert spool.pending_count() == 1
    spool.close()


@pytest.mark.asyncio
async def test_fresh_sample_routes_to_live_lane(tmp_path: Path) -> None:
    spec, tenant_id, sig_id = _spec()
    spool = AcquisitionSpool(tmp_path / "spool.sqlite")
    pub = ObservationPublisher(RecordingBroker(), spool)
    field_id = spec.fields[0]["id"]
    obs_list = pub.build_observations(spec, [Sample(field_id, 25.0, "GOOD")])
    obs = obs_list[0]
    rkey = pub.route_for_observation(obs)
    assert "telemetry.live.v1." in rkey
    assert tenant_id.replace("-", "") in rkey
    spool.close()


@pytest.mark.asyncio
async def test_stale_sample_routes_to_legacy_lane(tmp_path: Path) -> None:
    spec, tenant_id, sig_id = _spec()
    spool = AcquisitionSpool(tmp_path / "spool.sqlite")
    pub = ObservationPublisher(RecordingBroker(), spool)
    field_id = spec.fields[0]["id"]
    stale_time = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
    obs_list = pub.build_observations(spec, [Sample(field_id, 25.0, "GOOD", received_time=stale_time)])
    obs = obs_list[0]
    rkey = pub.route_for_observation(obs)
    assert rkey.startswith("telemetry.v1.")
    assert "live" not in rkey
    assert tenant_id.replace("-", "") in rkey
    spool.close()


@pytest.mark.asyncio
async def test_ram_backlog_gives_fresh_samples_slots_and_preserves_older_observations(tmp_path: Path) -> None:
    spec, _, _ = _spec()
    field = spec.fields[0]["id"]
    old = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    spool = AcquisitionSpool(tmp_path / "spool.sqlite")
    publisher = ObservationPublisher(RecordingBroker(), spool)
    try:
        await publisher.emit(spec, [Sample(field, float(i), "GOOD", received_time=old) for i in range(6)])
        await publisher.emit(spec, [Sample(field, 10.0, "GOOD"), Sample(field, 11.0, "GOOD")])
        await publisher.emit(spec, [Sample(field, 6.0, "GOOD", received_time=old)])
        assert [obs.value for obs in publisher._pop_fast_batch(4)] == [10.0, 11.0, 0.0, 1.0]
        assert [obs.value for obs in publisher._pop_fast_batch(4)] == [2.0, 3.0, 4.0, 5.0]
        assert [obs.value for obs in publisher._pop_fast_batch(4)] == [6.0]
    finally:
        spool.close()


@pytest.mark.asyncio
async def test_fair_flushing_interleaves_ram_and_spool(tmp_path: Path) -> None:
    spec, tenant_id, _ = _spec()
    spool = AcquisitionSpool(tmp_path / "spool.sqlite")
    broker = RecordingBroker()
    pub = ObservationPublisher(broker, spool)
    field_id = spec.fields[0]["id"]

    # Fill spool with 50 items
    broker.down = True
    pub._broker_down = True
    for i in range(50):
        await pub.emit(spec, [Sample(field_id, float(i), "GOOD")])
    assert spool.pending_count() == 50
    assert pub.fast_buffered == 0

    # Broker restores and RAM gets 20 items
    broker.down = False
    pub.set_broker(broker)
    for i in range(20):
        await pub.emit(spec, [Sample(field_id, 1000.0 + i, "GOOD")])
    assert pub.fast_buffered == 20
    assert spool.pending_count() == 50

    # Flush once: should process RAM (20) and Spool (50)
    sent, failed = await pub.flush_once(budget_s=5.0)
    assert failed is False
    assert sent == 70
    assert pub.fast_buffered == 0
    assert spool.pending_count() == 0
    metrics = pub.publish_metrics()
    assert metrics["emitted_by_protocol"] == {"mqtt": 70}
    assert {"fast_publish", "replay_publish", "spool_read", "spool_mark_sent"} <= metrics["stage_calls"].keys()
    assert all(elapsed >= 0 for elapsed in metrics["stage_seconds"].values())
    spool.close()


@pytest.mark.asyncio
async def test_live_ram_drains_before_replay_and_replay_is_rate_limited(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("factorix_acquisition.publisher.BATCH_ROWS", 4)
    monkeypatch.setattr("factorix_acquisition.publisher.CONTENDED_REPLAY_ROWS", 1)
    spool = AcquisitionSpool(tmp_path / "spool.sqlite")
    broker = RecordingBroker()
    publisher = ObservationPublisher(None, spool)
    try:
        for i in range(3):
            spec, _, _ = _spec()
            await publisher.emit(spec, [Sample(spec.fields[0]["id"], float(i), "GOOD")])
        publisher.set_broker(broker)
        spec, _, _ = _spec()
        await publisher.emit(spec, [Sample(spec.fields[0]["id"], float(i + 10), "GOOD") for i in range(9)])

        controller = publisher.replay.controller
        # B-15: a frozen clock — the token bucket must not refill with real time between two calls
        # (a slow host used to see 3 replay rows where the test grants 2).
        frozen = [1000.0]
        controller.clock = lambda: frozen[0]
        controller.last_tick = frozen[0]
        # Replay paused by the controller: live RAM still flows completely, replay waits without failing.
        controller.paused_until = frozen[0] + 3600.0
        assert await publisher.flush_once(budget_s=0) == (9, False)
        assert publisher.fast_buffered == 0 and spool.pending_count() == 3
        assert [o.value for o in broker.published] == [float(i + 10) for i in range(9)]

        # Pause over, two tokens: replay resumes, newest-per-signal first.
        controller.paused_until = 0.0
        controller.tokens = 2.0
        controller.last_tick = frozen[0]
        assert await publisher.flush_once(budget_s=0) == (2, False)
        assert spool.pending_count() == 1
        assert controller.tokens == 0.0  # no refill without elapsed (fake) time
        controller.tokens = 1000.0
        assert await publisher.flush_once(budget_s=0) == (1, False)
        assert spool.pending_count() == 0
    finally:
        spool.close()


@pytest.mark.asyncio
async def test_emit_applies_bounded_backpressure_instead_of_spilling(tmp_path: Path) -> None:
    spec, _, _ = _spec()
    field_id = spec.fields[0]["id"]
    spool = AcquisitionSpool(tmp_path / "spool.sqlite")
    pub = ObservationPublisher(RecordingBroker(), spool, max_memory_queue=100, admission_wait_s=0.5)
    try:
        await pub.emit(spec, [Sample(field_id, float(i), "GOOD") for i in range(100)])
        assert pub.fast_buffered == 100

        # A flusher frees space while the job is waiting: the job resumes, nothing is spooled.
        waiting = asyncio.create_task(pub.emit(spec, [Sample(field_id, 1000.0, "GOOD")]))
        await asyncio.sleep(0.05)
        assert not waiting.done()
        await pub.flush_once()
        assert await asyncio.wait_for(waiting, 1) == 1
        assert spool.pending_count() == 0 and pub.spilled == 0
        assert pub.admission_waits == 1

        # Nobody drains: after the bounded wait the samples are rejected as an explicit gap.
        await pub.emit(spec, [Sample(field_id, float(i), "GOOD") for i in range(99)])
        assert pub.fast_buffered == 100
        pub.admission_wait_s = 0.05
        assert await pub.emit(spec, [Sample(field_id, 5.0, "GOOD"), Sample(field_id, 6.0, "GOOD")]) == 0
        assert pub.gap_rejected == 2 and spool.pending_count() == 0
        assert "acquisition gap" in (pub.storage_error or "")
    finally:
        spool.close()


async def _queue_two_observations(pub: ObservationPublisher, spec: Any) -> list[str]:
    field_id = spec.fields[0]["id"]
    await pub.emit(spec, [Sample(field_id, 1.25, "GOOD"), Sample(field_id, 2.5, "GOOD")])
    uids = [obs.event_uid for obs in pub._fast_queue]
    assert len(uids) == 2 and len(set(uids)) == 2
    return uids


@pytest.mark.asyncio
@pytest.mark.parametrize("write_fails", [True, False])
async def test_cancelled_flush_spill_preserves_exact_events_for_retry_or_persists_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write_fails: bool,
) -> None:
    spec, tenant_id, _ = _spec()
    db_path = tmp_path / f"cancel-spill-{write_fails}.sqlite"
    spool = AcquisitionSpool(db_path)
    broker = RecordingBroker()
    pub = ObservationPublisher(broker, spool, background_replay=False)
    await pub.set_tenant_epochs({tenant_id: 1})
    uids = await _queue_two_observations(pub, spec)
    broker.down = True
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    original_add_many = spool.add_many
    calls: list[list[str]] = []

    def controlled_write(rows: Any, **limits: int) -> int:
        calls.append([row[0] for row in rows])
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(timeout=5)
        if write_fails:
            raise sqlite3.OperationalError("synthetic write failure")
        return original_add_many(rows, **limits)

    monkeypatch.setattr(spool, "add_many", controlled_write)
    flush = asyncio.create_task(pub.flush_once())
    reopened: AcquisitionSpool | None = None
    try:
        await asyncio.wait_for(entered.wait(), timeout=3)
        flush.cancel()
        await asyncio.sleep(0)
        flush.cancel()
        await asyncio.sleep(0)
        assert not flush.done()
        assert pub.fast_buffered == 0 and spool.pending_count() == 0
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await flush
        assert calls == [uids]
        if write_fails:
            assert pub.spilled == 0 and spool.pending_count() == 0
            assert [obs.event_uid for obs in pub._fast_queue] == uids
            monkeypatch.setattr(spool, "add_many", original_add_many)
            await pub._spill_buffered()
            assert pub.fast_buffered == 0 and spool.pending_count() == 2
        else:
            assert pub.spilled == 2 and spool.pending_count() == 2
            assert pub.fast_buffered == 0
        spool.close()
        reopened = AcquisitionSpool(db_path)
        assert {row["event_uid"] for row in reopened.pending(10)} == set(uids)
    finally:
        release.set()
        await asyncio.gather(flush, return_exceptions=True)
        if reopened is not None:
            reopened.close()
        try:
            spool.close()
        except sqlite3.ProgrammingError:
            pass


@pytest.mark.asyncio
async def test_drain_reports_incomplete_when_spool_failure_leaves_ram_events_undurable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec, tenant_id, _ = _spec()
    spool = AcquisitionSpool(tmp_path / "drain-incomplete.sqlite")
    pub = ObservationPublisher(RecordingBroker(), spool, background_replay=False)
    await pub.set_tenant_epochs({tenant_id: 1})
    uids = await _queue_two_observations(pub, spec)
    pub.set_broker(None)

    def fail_write(_rows: Any, **_limits: int) -> int:
        raise sqlite3.OperationalError("synthetic write failure")

    monkeypatch.setattr(spool, "add_many", fail_write)
    drain_error = getattr(publisher_module, "AcquisitionDrainIncomplete", RuntimeError)
    with pytest.raises(drain_error, match="drain incomplete") as caught:
        await pub.drain_and_close(timeout_s=0)
    assert getattr(caught.value, "ram_buffered", None) == 2
    assert getattr(caught.value, "inflight_flushes", None) == 0
    assert [obs.event_uid for obs in pub._fast_queue] == uids
    assert pub.spilled == 0 and spool.pending_count() == 0
    with pytest.raises(sqlite3.ProgrammingError):
        spool.count_by_state()


@pytest.mark.asyncio
async def test_drain_accepts_writable_spool_outage_and_reopen_preserves_exact_events(
    tmp_path: Path,
) -> None:
    spec, tenant_id, _ = _spec()
    db_path = tmp_path / "drain-durable.sqlite"
    spool = AcquisitionSpool(db_path)
    pub = ObservationPublisher(RecordingBroker(), spool, background_replay=False)
    await pub.set_tenant_epochs({tenant_id: 1})
    uids = await _queue_two_observations(pub, spec)
    pub.set_broker(None)
    await pub.drain_and_close(timeout_s=0)
    assert pub.fast_buffered == 0 and pub.spilled == 2 and spool.pending_count() == 2
    spool.close()
    reopened = AcquisitionSpool(db_path)
    try:
        assert {row["event_uid"] for row in reopened.pending(10)} == set(uids)
        assert reopened.pending_count() == 2
    finally:
        reopened.close()


@pytest.mark.asyncio
async def test_spill_or_restore_requeues_original_batch_when_spool_is_full(
    tmp_path: Path,
) -> None:
    spec, tenant_id, _ = _spec()
    spool = AcquisitionSpool(tmp_path / "spool-full-requeue.sqlite")
    try:
        pub = ObservationPublisher(RecordingBroker(), spool, background_replay=False)
        await pub.set_tenant_epochs({tenant_id: 1})
        uids = await _queue_two_observations(pub, spec)
        pub.max_pending = 1
        spool.add("occupied", str(tenant_id), 1, "2026", b"x", 1, "2026")
        assert spool.is_full(1, 0)
        await pub._spill_buffered()
        assert [obs.event_uid for obs in pub._fast_queue] == uids
        assert pub.fast_buffered == 2 and pub.spilled == 0 and spool.pending_count() == 1
        assert [row["event_uid"] for row in spool.pending(10)] == ["occupied"]
        assert "spool full" in (pub.storage_error or "").lower()
    finally:
        spool.close()


@pytest.mark.asyncio
async def test_partial_admission_waits_for_suffix_and_counts_only_expired_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec, _, _ = _spec()
    sample = Sample(spec.fields[0]["id"], 1.0, "GOOD")
    spool = AcquisitionSpool(tmp_path / "partial.sqlite")
    broker = RecordingBroker()
    pub = ObservationPublisher(broker, spool, max_memory_queue=100, admission_wait_s=2)
    monkeypatch.setattr(publisher_module, "BATCH_ROWS", 5)
    try:
        assert await pub.emit(spec, [sample] * 99) == 99
        task = asyncio.create_task(pub.emit(spec, [sample] * 10))
        await asyncio.sleep(0.1)
        assert not task.done() and pub.fast_buffered == 100 and pub.gap_rejected == 0
        assert await pub.flush_once(budget_s=0) == (20, False)
        assert await asyncio.wait_for(task, 1) == 10
        assert pub.fast_buffered == 89 and pub.admission_waits == 1
        pub.admission_wait_s = 0.02
        assert await pub.emit(spec, [sample] * 20) == 11
        assert pub.fast_buffered == 100 and pub.gap_rejected == 9
        assert pub.publish_metrics()["gap_rejected_by_protocol"] == {"mqtt": 9}
        assert spool.pending_count() == 0
        assert [o.source_sequence for o in [*broker.published, *pub._fast_queue]] == list(range(1, 121))
    finally:
        spool.close()


@pytest.mark.asyncio
async def test_concurrent_oversized_batches_share_capacity_and_preserve_uids(tmp_path: Path) -> None:
    spec, _, _ = _spec()
    sample = Sample(spec.fields[0]["id"], 1.0, "GOOD")
    spool = AcquisitionSpool(tmp_path / "oversize.sqlite")
    broker = RecordingBroker()
    pub = ObservationPublisher(broker, spool, max_memory_queue=100, admission_wait_s=2)
    jobs = [asyncio.create_task(pub.emit(spec, [sample] * n)) for n in (201, 125)]
    try:
        async with asyncio.timeout(3):
            while pub.fast_buffered or not all(task.done() for task in jobs):
                await asyncio.sleep(0)
                assert pub.fast_buffered + pub.publish_metrics()["ram_reserved"] <= 100
                await pub.flush_once(budget_s=0)
        assert await asyncio.gather(*jobs) == [201, 125]
        assert len({o.event_uid for o in broker.published}) == 326
        assert pub.gap_rejected == 0 and pub.admission_waits == 2
    finally:
        for task in jobs:
            task.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        spool.close()


@pytest.mark.asyncio
async def test_inflight_nack_keeps_reserved_capacity_for_original_uids(tmp_path: Path) -> None:
    from factorix.platform.broker import BrokerBackpressureError

    spec, _, _ = _spec()
    sample = Sample(spec.fields[0]["id"], 1.0, "GOOD")
    spool = AcquisitionSpool(tmp_path / "reservation.sqlite")
    entered, release = asyncio.Event(), asyncio.Event()

    class SlowNack:
        async def publish_observations_partial(self, observations):
            entered.set()
            await release.wait()
            raise BrokerBackpressureError("queue full")

    pub = ObservationPublisher(SlowNack(), spool, max_memory_queue=100, admission_wait_s=2)
    await pub.emit(spec, [sample] * 100)
    original = [o.event_uid for o in pub._fast_queue]
    flushing = asyncio.create_task(pub.flush_once())
    await asyncio.wait_for(entered.wait(), 1)
    emitting = asyncio.create_task(pub.emit(spec, [sample] * 20))
    try:
        await asyncio.sleep(0)
        assert not emitting.done() and pub.publish_metrics()["ram_reserved"] == 100
        release.set()
        assert await flushing == (0, True)
        assert pub.fast_buffered == 100 and not emitting.done()
        assert [o.event_uid for o in pub._fast_queue] == original
        broker = RecordingBroker()
        pub.set_broker(broker)
        assert await pub.flush_once() == (100, False)
        assert await asyncio.wait_for(emitting, 1) == 20
        assert [o.event_uid for o in broker.published] == original
        assert pub.fast_buffered == 20 and pub.gap_rejected == 0
        assert pub.publish_metrics()["ram_reserved"] == 0 and spool.pending_count() == 0
    finally:
        release.set()
        emitting.cancel()
        await asyncio.gather(flushing, emitting, return_exceptions=True)
        spool.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["exception", "missing", "wrong_id", "duplicate"])
async def test_unknown_confirmation_retries_original_uids_after_reopen(tmp_path: Path, failure: str) -> None:
    spec, _, _ = _spec()

    class UncertainBroker:
        async def publish_observations_partial(self, observations):
            first = observations[0].event_uid
            if failure == "missing":
                return [first], []
            if failure == "wrong_id":
                return [first, "foreign"], []
            if failure == "duplicate":
                return [first, first], []
            raise RuntimeError("unexpected after partial delivery")

    db = tmp_path / "unknown.sqlite"
    spool = AcquisitionSpool(db)
    try:
        pub = ObservationPublisher(UncertainBroker(), spool)
        original = await _queue_two_observations(pub, spec)
        assert await pub.flush_once() == (0, True)
        assert pub.fast_buffered == 0 and pub.publish_failed == 2
        assert pub.published_fast == 0 and pub.spilled == 2
        assert pub.publish_metrics()["last_publish_failure"] == ("RuntimeError" if failure == "exception" else "ValueError")
    finally:
        spool.close()
    reopened = AcquisitionSpool(db)
    try:
        broker = RecordingBroker()
        pub = ObservationPublisher(broker, reopened)
        assert await pub.flush_once() == (2, False)
        assert {o.event_uid for o in broker.published} == set(original)
        assert reopened.pending_count() == 0
    finally:
        reopened.close()


@pytest.mark.asyncio
async def test_encoding_failure_preserves_admitted_batch_in_ram(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec, _, _ = _spec()
    spool = AcquisitionSpool(tmp_path / "encoding.sqlite")
    broker = RecordingBroker()
    broker.down = True
    pub = ObservationPublisher(broker, spool)

    def fail_encoding(*_args: Any) -> None:
        raise ValueError("bad input content must not be logged")

    try:
        original = await _queue_two_observations(pub, spec)
        monkeypatch.setattr(pub, "_to_spool_row", fail_encoding)
        assert await pub.flush_once() == (0, True)
        assert [o.event_uid for o in pub._fast_queue] == original
        assert pub.storage_error == "Spool encoding failed: ValueError"
        assert pub.publish_metrics()["ram_reserved"] == 0
    finally:
        spool.close()


@pytest.mark.asyncio
async def test_epoch_fence_survives_ram_wait_and_old_snapshot(tmp_path: Path) -> None:
    spec, tenant, _ = _spec()
    sample = Sample(spec.fields[0]["id"], 18.0)
    spool = AcquisitionSpool(tmp_path / "spool.sqlite")
    broker = RecordingBroker()
    pub = ObservationPublisher(broker, spool, max_memory_queue=100, admission_wait_s=2.0)
    try:
        assert await pub.emit(spec, [sample] * 100) == 100
        pending = asyncio.create_task(pub.emit(spec, [sample]))
        await asyncio.sleep(0)
        assert pub.admission_waits == 1
        await pub.set_tenant_epochs({tenant: 2})
        assert await pending == 0
        await pub.set_tenant_epochs({})
        await pub.set_tenant_epochs({tenant: 1})
        assert pub.active_epoch(tenant) == 2
        assert await pub.emit(spec, [sample]) == 0
        assert pub.fast_buffered == 0
        assert pub.gap_rejected == 0  # a deliberate reset, not an admission timeout
        assert await pub.emit(replace(spec, data_epoch=2), [sample]) == 1
        await pub.flush_once()
        assert [o.data_epoch for o in broker.published] == [2]
    finally:
        spool.close()


@pytest.mark.asyncio
async def test_epoch_fence_survives_inflight_negative_confirm(tmp_path: Path) -> None:
    from factorix.platform.broker import BrokerBackpressureError

    entered, release = asyncio.Event(), asyncio.Event()

    class PausedBroker:
        async def publish_observations_partial(self, batch):
            assert len(batch) == 1 and batch[0].data_epoch == 1
            entered.set()
            await release.wait()
            raise BrokerBackpressureError("queue full")

    spec, tenant, _ = _spec()
    spool = AcquisitionSpool(tmp_path / "spool.sqlite")
    pub = ObservationPublisher(PausedBroker(), spool)
    try:
        assert await pub.emit(spec, [Sample(spec.fields[0]["id"], 18.0)]) == 1
        task = asyncio.create_task(pub.flush_once())
        await asyncio.wait_for(entered.wait(), 2)
        await pub.set_tenant_epochs({tenant: 2})
        release.set()
        await task
        assert pub.fast_buffered == 0 and spool.pending_count() == 0
        assert pub._ram_reserved == 0
    finally:
        release.set()
        spool.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True])
async def test_reset_fences_a_delayed_writer_even_when_spool_was_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail: bool,
) -> None:
    spec, tenant, _ = _spec()
    spool = AcquisitionSpool(tmp_path / "spool.sqlite")
    pub = ObservationPublisher(None, spool)
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    add = spool.add_many

    def delayed(rows, **kwargs):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(3.0)
        if fail:
            raise OSError("unavailable")
        return add(rows, **kwargs)

    monkeypatch.setattr(spool, "add_many", delayed)
    task = asyncio.create_task(pub.emit(spec, [Sample(spec.fields[0]["id"], 83.0)]))
    try:
        await asyncio.wait_for(entered.wait(), 2.0)
        assert await pub.set_tenant_epochs({tenant: 2}) == 0
        release.set()
        assert await task == 0
        assert pub.fast_buffered == 0
        assert spool.pending_count() == 0
        assert not spool.latest_pending(1)
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        spool.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("wake_after, admitted", [(0.099, 10), (0.101, 1)])
async def test_admission_checks_absolute_deadline_even_if_space_event_wins_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wake_after: float, admitted: int,
) -> None:
    from types import SimpleNamespace

    spec, _, _ = _spec()
    sample = Sample(spec.fields[0]["id"], 1.0)
    spool = AcquisitionSpool(tmp_path / "admission-deadline.sqlite")
    broker = RecordingBroker()
    pub = ObservationPublisher(broker, spool, max_memory_queue=100, admission_wait_s=0.1)
    now = 100.0
    monkeypatch.setattr(publisher_module, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(publisher_module, "BATCH_ROWS", 5)
    try:
        assert await pub.emit(spec, [sample] * 99) == 99
        writer = asyncio.create_task(pub.emit(spec, [sample] * 10))
        await asyncio.sleep(0)
        assert pub.fast_buffered == 100 and not writer.done()
        now += wake_after
        assert await pub.flush_once(budget_s=0) == (20, False)
        assert await writer == admitted
        assert pub.gap_rejected == 10 - admitted
        assert len({row.event_uid for row in [*broker.published, *pub._fast_queue]}) == 99 + admitted
    finally:
        spool.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["ack", "down", "nack", "slow"])
async def test_shutdown_paces_nack_and_preserves_exact_unconfirmed_uids(
    tmp_path: Path, outcome: str,
) -> None:
    from factorix.platform.broker import BrokerBackpressureError

    calls: list[tuple[float, list[str]]] = []
    cancelled = asyncio.Event()

    class Broker:
        async def publish_observations_partial(self, rows):
            calls.append((time.monotonic(), [row.event_uid for row in rows]))
            if len(calls) == 1 or outcome == "nack":
                return [], [(row, BrokerBackpressureError("full")) for row in rows]
            if outcome == "down":
                raise BrokerUnavailableError("disconnected")
            if outcome == "slow":
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            return calls[-1][1], []

    spec, _, _ = _spec()
    path = tmp_path / "shutdown.sqlite"
    pub = ObservationPublisher(Broker(), AcquisitionSpool(path))
    expected = await _queue_two_observations(pub, spec)
    # One shared budget. The initial 50 ms cooldown fits, a hot retry loop does not.
    await asyncio.wait_for(pub.drain_and_close(timeout_s=0.35), 2)
    assert 2 <= len(calls) <= 4
    assert all(end[0] - start[0] >= 0.045 for start, end in zip(calls, calls[1:]))
    assert all(uids == expected for _, uids in calls)
    assert cancelled.is_set() == (outcome == "slow")
    assert pub.fast_buffered == 0 and pub._ram_reserved == 0 and pub.gap_rejected == 0
    assert pub.published_fast == (2 if outcome == "ack" else 0)
    reopened = AcquisitionSpool(path)
    try:
        assert [r["event_uid"] for r in reopened.pending(10)] == ([] if outcome == "ack" else expected)
    finally:
        reopened.close()


@pytest.mark.asyncio
async def test_shutdown_rejects_unadmitted_suffix_instead_of_refilling_closed_queue(tmp_path: Path) -> None:
    spec, _, _ = _spec()
    sample = Sample(spec.fields[0]["id"], 1.0)
    path = tmp_path / "shutdown-waiting.sqlite"
    broker = RecordingBroker()
    pub = ObservationPublisher(broker, AcquisitionSpool(path), max_memory_queue=100)
    assert await pub.emit(spec, [sample] * 99) == 99
    producer = asyncio.create_task(pub.emit(spec, [sample] * 10))
    await asyncio.sleep(0)
    assert pub.fast_buffered == 100 and not producer.done()
    expected = [row.event_uid for row in pub._fast_queue]
    await pub.drain_and_close(timeout_s=0.1)
    assert await producer == 1
    assert pub.gap_rejected == 9
    assert [row.event_uid for row in broker.published] == expected
    assert pub.fast_buffered == 0
    with pytest.raises(RuntimeError, match="shutdown"):
        await pub.persist_mqtt_events([(spec, [sample])])


@pytest.mark.asyncio
async def test_cancel_during_shutdown_cooldown_keeps_original_uids(tmp_path: Path) -> None:
    path = tmp_path / "cancel-cooldown.sqlite"
    spec, _, _ = _spec()
    pub = ObservationPublisher(RecordingBroker(), AcquisitionSpool(path))
    expected = await _queue_two_observations(pub, spec)
    pub._backpressure_until = time.monotonic() + 2.0
    task = asyncio.create_task(pub.drain_and_close(timeout_s=4))
    await asyncio.sleep(0)
    assert pub._closing and not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    reopened = AcquisitionSpool(path)
    try:
        assert [row["event_uid"] for row in reopened.pending(10)] == expected
    finally:
        reopened.close()
