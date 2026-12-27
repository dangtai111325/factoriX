"""Unit tests for IngestionWorker, chunked PG NOTIFY bridge, and local-acquisition app helpers (S06)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from _ingestion_fakes import LatestReference

from factorix.domain.canonical import CanonicalObservation, CanonicalProvenance, derive_event_uid
from factorix.domain.quality import Origin, Quality
from factorix.modules.ingestion_worker import (
    MAX_MESSAGE_BYTES,
    IngestionWorker,
    TenantCatalog,
    _emit_chunked_notify,
)
from factorix.platform.broker import BrokerConfig, ConsumeOutcome
from factorix.platform.tdengine import BatchWriteFailure, BatchWriteResult, TDEngineError, TDEngineHealth
from factorix.transport.app import _parse_pg_notify_events


def _now() -> datetime:
    return datetime(2026, 11, 10, 12, 0, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(("prefetch", "concurrency"), [(2, 4), (4, 2), (0, 2)])
async def test_ingestion_flushes_a_full_delivery_window_without_waiting_for_timer(prefetch, concurrency):
    worker = IngestionWorker(
        pg_store=MagicMock(), tdengine=MagicMock(), batch_size=8, flush_ms=5_000,
        broker_cfg=BrokerConfig(amqp_url="amqp://localhost/", prefetch_count=prefetch, consumer_concurrency=concurrency),
    )

    async def commit_batch(batch):
        assert len(batch) == 2
        for envelope in batch:
            envelope.future.set_result(ConsumeOutcome.ACK)

    worker._process_batch = commit_batch
    batcher = asyncio.create_task(worker._batcher_loop())
    messages = [MagicMock(body=b"{}", message_id=str(index), headers={}, redelivered=False) for index in range(2)]
    try:
        outcomes = await asyncio.wait_for(asyncio.gather(*(worker.handle_message(message) for message in messages)), 1)
        assert outcomes == [ConsumeOutcome.ACK, ConsumeOutcome.ACK]
    finally:
        worker._stop_event.set()
        worker._wake_batcher.set()
        await batcher


@pytest.mark.asyncio
async def test_each_lane_wakes_on_its_own_delivery_window():
    worker = IngestionWorker(
        pg_store=MagicMock(), tdengine=MagicMock(), batch_size=8, flush_ms=5_000,
        broker_cfg=BrokerConfig(
            amqp_url="amqp://localhost/", prefetch_count=2, consumer_concurrency=2,
            live_prefetch_count=4, live_consumer_concurrency=3,
        ),
    )
    message = MagicMock(body=b"{}", message_id="message", headers={}, redelivered=False)
    handlers = [worker.handle_live_message, worker.handle_legacy_message,
                worker.handle_live_message, worker.handle_live_message, worker.handle_legacy_message]
    expected = [(False, False), (False, False), (False, False), (True, False), (True, True)]
    tasks = []
    try:
        for index, handle in enumerate(handlers):
            tasks.append(asyncio.create_task(handle(message)))
            await asyncio.sleep(0)
            assert (worker._wake_live.is_set(), worker._wake_legacy.is_set()) == expected[index]
        assert len(worker._take_lane_batch("live")) == 3
        assert len(worker._take_lane_batch("legacy")) == 2
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _make_obs(
    *,
    tenant_id: UUID,
    signal_id: UUID,
    resource_id: UUID,
    connection_id: UUID,
    source_field_id: UUID,
    site_id: UUID | None = None,
    value: Any = 42.5,
    value_type: str = "float64",
    quality: Quality = Quality.GOOD,
    origin: Origin = Origin.LIVE,
    data_epoch: int = 1,
    event_uid: str | None = None,
    acquired_at: datetime | None = None,
    seq: int = 1,
) -> CanonicalObservation:
    acq = acquired_at or _now()
    uid = event_uid or derive_event_uid(
        tenant_id=tenant_id,
        connection_id=connection_id,
        source_field_id=source_field_id,
        signal_id=signal_id,
        acquired_at=acq,
        sequence_or_key=f"seq-{seq}-{uuid4().hex[:6]}",
        data_epoch=data_epoch,
    )
    return CanonicalObservation(
        event_uid=uid,
        tenant_id=tenant_id,
        site_id=site_id,
        connection_id=connection_id,
        acquisition_job_id=uuid4(),
        source_field_id=source_field_id,
        signal_id=signal_id,
        resource_id=resource_id,
        source_time=acq - timedelta(milliseconds=10),
        acquired_at=acq,
        value_type=value_type,
        value=value,
        unit="°C" if value_type == "float64" else None,
        quality=quality,
        origin=origin,
        data_epoch=data_epoch,
        config_revision=1,
        source_sequence=seq,
        provenance=CanonicalProvenance(
            protocol="modbus_tcp",
            connection_id=connection_id,
            source_field_id=source_field_id,
            config_revision=1,
        ),
    )


class _FakePgStore:
    def __init__(self, catalog: TenantCatalog) -> None:
        self.catalog = catalog
        self.quarantined: list[dict[str, Any]] = []
        self.audits: list[dict[str, Any]] = []
        self.commits: list[dict[str, Any]] = []
        self.latest = LatestReference()
        self.latest_values: dict[UUID, dict[str, Any]] = {}
        self.load_calls = 0

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    @staticmethod
    def is_retryable_pg_error(exc: BaseException) -> bool:
        return isinstance(exc, TimeoutError)

    async def fetch_tenant_epoch(self, _tenant_id: UUID) -> tuple[int, str]:
        return self.catalog.active_epoch, self.catalog.lifecycle_state

    async def load_tenant_catalog(self, _tenant_id: UUID) -> TenantCatalog:
        self.load_calls += 1
        return self.catalog

    async def write_quarantine(self, **kwargs: Any) -> None:
        self.quarantined.append(kwargs)

    async def write_audit(self, **kwargs: Any) -> None:
        self.audits.append(kwargs)

    async def fetch_latest_values(self, _tenant_id: UUID, signal_ids: list[UUID]) -> dict[UUID, dict[str, Any]]:
        return {sid: self.latest_values[sid] for sid in signal_ids if sid in self.latest_values}

    async def commit_batch_metadata(self, **kwargs: Any) -> tuple[dict[UUID, dict[str, Any]], list[dict[str, Any]]]:
        self.commits.append(kwargs)
        return self.latest.apply(kwargs["latest_rows"], kwargs["prior_rows"]), []


class _FakeTDEngine:
    def __init__(self) -> None:
        self.ensured: list[UUID] = []
        self.writes: list[list[dict[str, Any]]] = []
        self.scripted: list[Any] = []

    async def ensure_operational_schema(self, tenant_id: UUID, **_kw: Any) -> str:
        self.ensured.append(tenant_id)
        return f"fx_t_{tenant_id.hex}"

    async def write_operational_observations(
        self, _tenant_id: UUID, records: list[dict[str, Any]], **_kw: Any
    ) -> BatchWriteResult:
        if self.scripted:
            action = self.scripted.pop(0)
            if callable(action):
                return action(records)
            if isinstance(action, Exception):
                raise action
            return action
        self.writes.append(list(records))
        return BatchWriteResult(succeeded_ids=tuple(str(r["event_uid"]) for r in records), failures=())

    async def health_probe(self) -> TDEngineHealth:
        return TDEngineHealth(reachable=True, server_version="3.3.6.13", edition="community")


def _catalog_with_signal(
    *,
    tenant_id: UUID | None = None,
    sig_id: UUID | None = None,
    res_id: UUID | None = None,
    conn_id: UUID | None = None,
    field_id: UUID | None = None,
    site_id: UUID | None = None,
    active_epoch: int = 1,
    lifecycle_state: str = "ACTIVE",
) -> tuple[TenantCatalog, dict[str, UUID]]:
    tid = tenant_id or uuid4()
    sid = sig_id or uuid4()
    rid = res_id or uuid4()
    cid = conn_id or uuid4()
    fid = field_id or uuid4()
    stid = site_id or uuid4()
    cat = TenantCatalog(
        tenant_id=tid,
        active_epoch=active_epoch,
        lifecycle_state=lifecycle_state,
        bindings={
            sid: [
                {
                    "signal_id": sid,
                    "valid_from": datetime(2026, 1, 1, tzinfo=timezone.utc),
                    "valid_to": None,
                    "resource_id": rid,
                    "expected_interval_ms": 1000,
                    "site_id": stid,
                    "connection_id": cid,
                    "source_field_id": fid,
                    "nullable": False,
                }
            ]
        },
    )
    return cat, {"tenant_id": tid, "signal_id": sid, "resource_id": rid, "connection_id": cid, "field_id": fid, "site_id": stid}


def test_parse_pg_notify_events_supports_batch_and_single_formats() -> None:
    tid = str(uuid4())
    sid = str(uuid4())
    batch_payload = json.dumps(
        {"events": [{"kind": "latest", "tenant_id": tid, "signal_id": sid, "payload": {"type": "latest", "value": 1}}]}
    )
    parsed = _parse_pg_notify_events("factorix_stream_events", batch_payload)
    assert len(parsed) == 1 and parsed[0]["kind"] == "latest" and parsed[0]["signal_id"] == sid

    single_payload = json.dumps({"tenant_id": tid, "event": {"type": "health", "entity": "connection", "id": sid}})
    parsed_single = _parse_pg_notify_events("factorix_health_changed", single_payload)
    assert len(parsed_single) == 1 and parsed_single[0]["kind"] == "health" and parsed_single[0]["tenant_id"] == tid

    assert _parse_pg_notify_events("factorix_stream_events", "{bad json") == []
    assert _parse_pg_notify_events("factorix_stream_events", "") == []


@pytest.mark.asyncio
async def test_oversize_malformed_test_and_calculated_handling() -> None:
    cat, ids = _catalog_with_signal()
    pg = _FakePgStore(cat)
    td = _FakeTDEngine()
    w = IngestionWorker(pg_store=pg, tdengine=td)  # type: ignore[arg-type]

    test_obs = _make_obs(
        tenant_id=ids["tenant_id"],
        signal_id=ids["signal_id"],
        resource_id=ids["resource_id"],
        connection_id=ids["connection_id"],
        source_field_id=ids["field_id"],
        site_id=ids["site_id"],
        origin=Origin.TEST,
    )
    calc_obs = _make_obs(
        tenant_id=ids["tenant_id"],
        signal_id=ids["signal_id"],
        resource_id=ids["resource_id"],
        connection_id=ids["connection_id"],
        source_field_id=ids["field_id"],
        site_id=ids["site_id"],
        origin=Origin.CALCULATED,
    )

    outcomes = await w.ingest_direct_bytes(
        [
            (b"x" * (MAX_MESSAGE_BYTES + 1), {"x-tenant-id": str(ids["tenant_id"])}, "big-1", False),
            (b"{not valid json", {"x-tenant-id": str(ids["tenant_id"])}, "bad-json", False),
            (test_obs.to_json_bytes(), {}, test_obs.event_uid, False),
            (calc_obs.to_json_bytes(), {}, calc_obs.event_uid, False),
        ]
    )

    assert outcomes == [
        ConsumeOutcome.DEAD_LETTER,
        ConsumeOutcome.DEAD_LETTER,
        ConsumeOutcome.ACK,
        ConsumeOutcome.DEAD_LETTER,
    ]
    assert len(pg.quarantined) == 3
    assert pg.quarantined[0]["reason"].startswith("OVERSIZE_PAYLOAD:")
    assert pg.quarantined[1]["reason"].startswith("INVALID_JSON:")
    assert pg.quarantined[2]["reason"] == "CALCULATED observations are produced by Center."
    assert td.writes == []
    assert w.metrics.test_dropped == 1
    assert w.metrics.dlq_total == 3


@pytest.mark.asyncio
async def test_epoch_fencing_and_resetting_lifecycle_hold() -> None:
    cat, ids = _catalog_with_signal(active_epoch=5, lifecycle_state="RESETTING")
    pg = _FakePgStore(cat)
    td = _FakeTDEngine()
    w = IngestionWorker(pg_store=pg, tdengine=td)  # type: ignore[arg-type]

    # 1. Old epoch drops immediately even while RESETTING
    stale_obs = _make_obs(
        tenant_id=ids["tenant_id"],
        signal_id=ids["signal_id"],
        resource_id=ids["resource_id"],
        connection_id=ids["connection_id"],
        source_field_id=ids["field_id"],
        site_id=ids["site_id"],
        data_epoch=4,
    )
    ahead_obs = _make_obs(
        tenant_id=ids["tenant_id"],
        signal_id=ids["signal_id"],
        resource_id=ids["resource_id"],
        connection_id=ids["connection_id"],
        source_field_id=ids["field_id"],
        site_id=ids["site_id"],
        data_epoch=6,
    )
    out = await w.ingest_direct_bytes(
        [
            (stale_obs.to_json_bytes(), {}, stale_obs.event_uid, False),
            (ahead_obs.to_json_bytes(), {}, ahead_obs.event_uid, False),
        ]
    )
    assert out == [ConsumeOutcome.ACK, ConsumeOutcome.DEAD_LETTER]
    assert w.metrics.epoch_fenced_dropped == 1
    assert td.writes == []
    fenced_audits = [entry for entry in pg.audits if entry["event_type"] == "EPOCH_FENCED_DROP"]
    assert len(fenced_audits) == 1
    assert fenced_audits[0]["after"]["data_epoch"] == 4
    assert fenced_audits[0]["after"]["active_epoch"] == 5
    ahead_quarantine = [entry for entry in pg.quarantined if entry["event_uid"] == ahead_obs.event_uid]
    assert len(ahead_quarantine) == 1
    assert ahead_quarantine[0]["reason"] == "EPOCH_AHEAD: observation epoch 6 > active_epoch 5"
    assert ahead_quarantine[0]["payload"] == {
        "signal_id": str(ids["signal_id"]),
        "data_epoch": 6,
        "active_epoch": 5,
    }

    # 2. Active epoch holds cleanly while RESETTING, then commits as soon as lifecycle returns to ACTIVE
    cur_obs = _make_obs(
        tenant_id=ids["tenant_id"],
        signal_id=ids["signal_id"],
        resource_id=ids["resource_id"],
        connection_id=ids["connection_id"],
        source_field_id=ids["field_id"],
        site_id=ids["site_id"],
        data_epoch=5,
    )

    async def _release_reset() -> None:
        await asyncio.sleep(0.15)
        cat.lifecycle_state = "ACTIVE"

    rel_task = asyncio.create_task(_release_reset())
    out2 = await w.ingest_direct_bytes([(cur_obs.to_json_bytes(), {}, cur_obs.event_uid, False)])
    await rel_task
    assert out2 == [ConsumeOutcome.ACK]
    assert len(td.writes) == 1 and len(td.writes[0]) == 1

    # 3. Worker stopping while RESETTING returns RETRY cleanly (requeue, not DLQ)
    cat.lifecycle_state = "RESETTING"
    w._stopping = True
    w._stop_event.set()
    out3 = await w.ingest_direct_bytes([(cur_obs.to_json_bytes(), {}, cur_obs.event_uid, False)])
    assert out3 == [ConsumeOutcome.RETRY]


@pytest.mark.asyncio
async def test_unbound_and_scope_mismatch_quarantined_and_dead_lettered() -> None:
    cat, ids = _catalog_with_signal()
    pg = _FakePgStore(cat)
    td = _FakeTDEngine()
    w = IngestionWorker(pg_store=pg, tdengine=td)  # type: ignore[arg-type]

    wrong_signal = _make_obs(
        tenant_id=ids["tenant_id"],
        signal_id=uuid4(),
        resource_id=ids["resource_id"],
        connection_id=ids["connection_id"],
        source_field_id=ids["field_id"],
        site_id=ids["site_id"],
    )
    wrong_resource = _make_obs(
        tenant_id=ids["tenant_id"],
        signal_id=ids["signal_id"],
        resource_id=uuid4(),
        connection_id=ids["connection_id"],
        source_field_id=ids["field_id"],
        site_id=ids["site_id"],
    )
    wrong_conn = _make_obs(
        tenant_id=ids["tenant_id"],
        signal_id=ids["signal_id"],
        resource_id=ids["resource_id"],
        connection_id=uuid4(),
        source_field_id=ids["field_id"],
        site_id=ids["site_id"],
    )
    wrong_field = _make_obs(
        tenant_id=ids["tenant_id"],
        signal_id=ids["signal_id"],
        resource_id=ids["resource_id"],
        connection_id=ids["connection_id"],
        source_field_id=uuid4(),
        site_id=ids["site_id"],
    )
    wrong_site = _make_obs(
        tenant_id=ids["tenant_id"],
        signal_id=ids["signal_id"],
        resource_id=ids["resource_id"],
        connection_id=ids["connection_id"],
        source_field_id=ids["field_id"],
        site_id=uuid4(),
    )
    wrong_provenance = replace(
        _make_obs(
            tenant_id=ids["tenant_id"],
            signal_id=ids["signal_id"],
            resource_id=ids["resource_id"],
            connection_id=ids["connection_id"],
            source_field_id=ids["field_id"],
            site_id=ids["site_id"],
        ),
        provenance=CanonicalProvenance(
            protocol="modbus_tcp",
            connection_id=ids["connection_id"],
            source_field_id=uuid4(),
            config_revision=1,
        ),
    )

    outcomes = await w.ingest_direct_bytes(
        [
            (wrong_signal.to_json_bytes(), {}, wrong_signal.event_uid, False),
            (wrong_resource.to_json_bytes(), {}, wrong_resource.event_uid, False),
            (wrong_conn.to_json_bytes(), {}, wrong_conn.event_uid, False),
            (wrong_field.to_json_bytes(), {}, wrong_field.event_uid, False),
            (wrong_site.to_json_bytes(), {}, wrong_site.event_uid, False),
            (wrong_provenance.to_json_bytes(), {}, wrong_provenance.event_uid, False),
        ]
    )
    assert outcomes == [ConsumeOutcome.DEAD_LETTER] * 6
    assert [q["reason"].split(":", 1)[0] for q in pg.quarantined] == [
        "OWNERSHIP_NOT_BOUND",
        "OWNERSHIP_RESOURCE_MISMATCH",
        "OWNERSHIP_CONNECTION_MISMATCH",
        "OWNERSHIP_SOURCE_FIELD_MISMATCH",
        "OWNERSHIP_SITE_MISMATCH",
        "OWNERSHIP_SOURCE_FIELD_MISMATCH",
    ]
    assert str(wrong_resource.resource_id) in pg.quarantined[1]["reason"]
    assert str(ids["resource_id"]) in pg.quarantined[1]["reason"]
    assert pg.quarantined[-1]["reason"].startswith("OWNERSHIP_SOURCE_FIELD_MISMATCH: provenance ")
    assert pg.quarantined[0]["payload"]["reason_code"] == "OWNERSHIP_NOT_BOUND"
    assert pg.quarantined[1]["payload"]["resource_id"] == str(wrong_resource.resource_id)
    assert any(
        entry["event_type"] == "INGEST_REJECTED"
        and str(entry["after"].get("reason", "")).startswith("OWNERSHIP_RESOURCE_MISMATCH")
        for entry in pg.audits
    )

    # A binding that exists but is not valid at received_time is distinguishable from 'never bound'.
    cat.bindings[ids["signal_id"]][0]["valid_from"] = _now() + timedelta(hours=1)
    expired_window = _make_obs(
        tenant_id=ids["tenant_id"],
        signal_id=ids["signal_id"],
        resource_id=ids["resource_id"],
        connection_id=ids["connection_id"],
        source_field_id=ids["field_id"],
        site_id=ids["site_id"],
    )
    out = await w.ingest_direct_bytes([(expired_window.to_json_bytes(), {}, expired_window.event_uid, False)])
    assert out == [ConsumeOutcome.DEAD_LETTER]
    assert pg.quarantined[-1]["reason"].startswith("OWNERSHIP_BINDING_WINDOW_MISMATCH:")
    assert pg.quarantined[-1]["payload"]["reason_code"] == "OWNERSHIP_BINDING_WINDOW_MISMATCH"
    assert td.writes == []


@pytest.mark.asyncio
async def test_tdengine_schema_missing_retryable_hold_and_partial_isolation() -> None:
    cat, ids = _catalog_with_signal()
    pg = _FakePgStore(cat)
    td = _FakeTDEngine()
    w = IngestionWorker(pg_store=pg, tdengine=td)  # type: ignore[arg-type]

    # Case A: Schema missing (retryable=False in driver) triggers ensure_operational_schema retry & succeeds
    o1 = _make_obs(
        tenant_id=ids["tenant_id"],
        signal_id=ids["signal_id"],
        resource_id=ids["resource_id"],
        connection_id=ids["connection_id"],
        source_field_id=ids["field_id"],
        site_id=ids["site_id"],
        value=11.5,
    )
    td.scripted.append(TDEngineError("QUERY_FAILED", "Table does not exist", retryable=False))
    res = await w.ingest_direct_bytes([(o1.to_json_bytes(), {}, o1.event_uid, False)])
    assert res == [ConsumeOutcome.ACK]
    assert len(td.ensured) == 2

    # Case B: Retryable outage (6 failures) is absorbed in-worker without returning RETRY to RMQ
    o2 = _make_obs(
        tenant_id=ids["tenant_id"],
        signal_id=ids["signal_id"],
        resource_id=ids["resource_id"],
        connection_id=ids["connection_id"],
        source_field_id=ids["field_id"],
        site_id=ids["site_id"],
        value=12.5,
    )
    for _ in range(3):
        td.scripted.append(TDEngineError("CONN", "ws down", retryable=True))
    res2 = await w.ingest_direct_bytes([(o2.to_json_bytes(), {}, o2.event_uid, False)])
    assert res2 == [ConsumeOutcome.ACK]
    assert w.metrics.tdengine_retryable_errors == 3

    # Case C: Partial batch failure isolates ONLY permanent bad item while good sibling commits
    good = _make_obs(
        tenant_id=ids["tenant_id"],
        signal_id=ids["signal_id"],
        resource_id=ids["resource_id"],
        connection_id=ids["connection_id"],
        source_field_id=ids["field_id"],
        site_id=ids["site_id"],
        value=13.5,
        seq=10,
    )
    bad = _make_obs(
        tenant_id=ids["tenant_id"],
        signal_id=ids["signal_id"],
        resource_id=ids["resource_id"],
        connection_id=ids["connection_id"],
        source_field_id=ids["field_id"],
        site_id=ids["site_id"],
        value=14.5,
        seq=11,
    )

    def _partial(recs: list[dict[str, Any]]) -> BatchWriteResult:
        td.writes.append(list(recs))
        return BatchWriteResult(
            succeeded_ids=(good.event_uid,),
            failures=(BatchWriteFailure(bad.event_uid, "sub_1", "BAD_TYPE", "Permanent type error", retryable=False),),
        )

    td.scripted.append(_partial)
    res3 = await w.ingest_direct_bytes(
        [
            (good.to_json_bytes(), {}, good.event_uid, False),
            (bad.to_json_bytes(), {}, bad.event_uid, False),
        ]
    )
    assert res3 == [ConsumeOutcome.ACK, ConsumeOutcome.DEAD_LETTER]
    assert len(pg.quarantined) == 1 and pg.quarantined[0]["event_uid"] == bad.event_uid
    assert pg.commits[-1]["latest_rows"][0]["event_uid"] == good.event_uid


@pytest.mark.asyncio
@pytest.mark.parametrize("update_connection_liveness", [True, False])
async def test_connection_freshness_respects_source_health_ownership(update_connection_liveness: bool) -> None:
    catalog, ids = _catalog_with_signal()
    pg = _FakePgStore(catalog)
    worker = IngestionWorker(
        pg_store=pg, tdengine=_FakeTDEngine(), update_connection_liveness=update_connection_liveness,
    )
    newest = datetime.now(timezone.utc) - timedelta(minutes=10)
    observations = [
        _make_obs(
            tenant_id=ids["tenant_id"], signal_id=ids["signal_id"], resource_id=ids["resource_id"],
            connection_id=ids["connection_id"], source_field_id=ids["field_id"], site_id=ids["site_id"],
            acquired_at=sample_time, quality=quality,
        )
        for sample_time, quality in (
            (newest, Quality.GOOD),
            (newest - timedelta(minutes=2), Quality.UNCERTAIN),
            (newest + timedelta(minutes=1), Quality.BAD),
        )
    ]

    outcomes = await worker.ingest_direct_bytes([
        (obs.to_json_bytes(), {}, obs.event_uid, False) for obs in observations
    ])

    assert outcomes == [ConsumeOutcome.ACK] * len(observations)
    expected = {ids["connection_id"]: newest} if update_connection_liveness else {}
    assert pg.commits[0]["connection_sample_times"] == expected


@pytest.mark.asyncio
async def test_in_batch_and_lru_dedup_and_redelivery_replay() -> None:
    cat, ids = _catalog_with_signal()
    pg = _FakePgStore(cat)
    td = _FakeTDEngine()
    w = IngestionWorker(pg_store=pg, tdengine=td)  # type: ignore[arg-type]

    obs = _make_obs(
        tenant_id=ids["tenant_id"],
        signal_id=ids["signal_id"],
        resource_id=ids["resource_id"],
        connection_id=ids["connection_id"],
        source_field_id=ids["field_id"],
        site_id=ids["site_id"],
    )
    # Same batch duplicate -> processed once, dedup_hits += 1
    res = await w.ingest_direct_bytes(
        [
            (obs.to_json_bytes(), {}, obs.event_uid, False),
            (obs.to_json_bytes(), {}, obs.event_uid, False),
        ]
    )
    assert res == [ConsumeOutcome.ACK, ConsumeOutcome.ACK]
    assert len(td.writes[-1]) == 1
    assert w.metrics.dedup_hits == 1

    # Fresh non-redelivered message with same UID hits LRU
    res2 = await w.ingest_direct_bytes([(obs.to_json_bytes(), {}, obs.event_uid, False)])
    assert res2 == [ConsumeOutcome.ACK]
    assert w.metrics.dedup_hits == 2

    # Broker redelivered=True bypasses LRU so unACKed crash recovery still commits cleanly
    writes_before = len(td.writes)
    res3 = await w.ingest_direct_bytes([(obs.to_json_bytes(), {}, obs.event_uid, True)])
    assert res3 == [ConsumeOutcome.ACK]
    assert len(td.writes) == writes_before + 1


@pytest.mark.asyncio
async def test_synchronous_formula_cascade_bounded_to_depth_4() -> None:
    tid = uuid4()
    rid = uuid4()
    cid = uuid4()
    fid = uuid4()
    stid = uuid4()
    s = [uuid4() for _ in range(6)]  # s0 -> s1 (d0) -> s2 (d1) -> s3 (d2) -> s4 (d3) -> s5 (d4 skipped!)
    formulas = [uuid4() for _ in range(5)]

    formulas_by_dep: dict[UUID, list[dict[str, Any]]] = {}
    formula_aliases: dict[UUID, list[dict[str, Any]]] = {}
    for idx in range(5):
        f_id = formulas[idx]
        dep = s[idx]
        out = s[idx + 1]
        formulas_by_dep[dep] = [
            {
                "dependency_signal_id": dep,
                "formula_id": f_id,
                "output_id": out,
                "expression_source": "x + 1",
                "revision": 1,
                "resource_id": rid,
                "data_type": "float64",
                "unit": "°C",
                "expected_interval_ms": 1000,
                "site_id": stid,
            }
        ]
        formula_aliases[f_id] = [{"formula_id": f_id, "variable_alias": "x", "dependency_signal_id": dep}]

    cat = TenantCatalog(
        tenant_id=tid,
        active_epoch=1,
        lifecycle_state="ACTIVE",
        bindings={
            s[0]: [
                {
                    "signal_id": s[0],
                    "valid_from": datetime(2026, 1, 1, tzinfo=timezone.utc),
                    "valid_to": None,
                    "resource_id": rid,
                    "expected_interval_ms": 1000,
                    "site_id": stid,
                    "connection_id": cid,
                    "source_field_id": fid,
                    "nullable": False,
                }
            ]
        },
        formula_inputs={s[0], s[1], s[2], s[3], s[4]},
        formulas_by_dep=formulas_by_dep,
        formula_aliases=formula_aliases,
    )
    pg = _FakePgStore(cat)
    td = _FakeTDEngine()
    w = IngestionWorker(pg_store=pg, tdengine=td)  # type: ignore[arg-type]

    obs = _make_obs(
        tenant_id=tid,
        signal_id=s[0],
        resource_id=rid,
        connection_id=cid,
        source_field_id=fid,
        site_id=stid,
        value=10.0,
    )
    out = await w.ingest_direct_bytes([(obs.to_json_bytes(), {}, obs.event_uid, False)])
    assert out == [ConsumeOutcome.ACK]

    # td.writes[0] = raw s[0], td.writes[1] = 4 calculated hops (s[1]..s[4]), depth 4 (s[5]) skipped!
    assert len(td.writes) == 2
    calc_records = td.writes[1]
    assert [r["signal_id"] for r in calc_records] == [s[1], s[2], s[3], s[4]]
    assert [r["val"] if "val" in r else r["value"] for r in calc_records] == [11.0, 12.0, 13.0, 14.0]
    assert all(r["event_uid"].startswith("calc:") for r in calc_records)
    latest_by_sig = {r["signal_id"]: r["value"] for r in pg.commits[-1]["latest_rows"]}
    assert s[5] not in latest_by_sig
    assert latest_by_sig == {s[0]: 10.0, s[1]: 11.0, s[2]: 12.0, s[3]: 13.0, s[4]: 14.0}


@pytest.mark.asyncio
async def test_emit_chunked_notify_respects_count_and_8kb_limit() -> None:
    conn = MagicMock(execute=AsyncMock())
    events = [
        {"kind": "latest", "tenant_id": "t1", "signal_id": f"s{i}", "payload": {"value": i}}
        for i in range(45)
    ]
    await _emit_chunked_notify(conn, "factorix_stream_events", events)
    conn.execute.assert_awaited_once()
    _, channel, payloads = conn.execute.await_args.args
    assert channel == "factorix_stream_events"
    batches = [json.loads(payload)["events"] for payload in payloads]
    assert [len(batch) for batch in batches] == [45]  # one NOTIFY while the payload fits
    assert [event for batch in batches for event in batch] == events
    assert all(len(payload.encode("utf-8")) < 8000 for payload in payloads)

    # Wide single event shrinks payload value field automatically if > 7900 bytes
    conn.execute.reset_mock()
    huge_event = {
        "kind": "latest",
        "tenant_id": "t1",
        "signal_id": "s-big",
        "payload": {"type": "latest", "signal_id": "s-big", "value": "A" * 9000},
    }
    await _emit_chunked_notify(conn, "factorix_stream_events", [huge_event, *events])
    conn.execute.assert_awaited_once()
    _, _, payloads = conn.execute.await_args.args
    assert all(len(payload.encode("utf-8")) < 8000 for payload in payloads)
    assert "value" not in json.loads(payloads[0])["events"][0]["payload"]


@pytest.mark.asyncio
async def test_overview_and_ready_report_degraded_or_503_when_ingestion_missing_under_tdengine(monkeypatch: pytest.MonkeyPatch) -> None:
    from factorix.platform.errors import AppError
    from factorix.transport import app as transport_app

    now = datetime.now(timezone.utc)
    fake_settings = MagicMock()
    fake_settings.appliance = True
    fake_settings.collector_mode = "acquisition"
    fake_settings.tdengine_dsn = "ws://root:taosdata@127.0.0.1:6041"
    monkeypatch.setattr(transport_app, "settings", fake_settings)

    class _FakeNested:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *_args: Any) -> bool:
            return False

    class _FakeSession:
        def begin_nested(self) -> _FakeNested:
            return _FakeNested()

    # Case 1: /health/ready fails with INGESTION_DOWN when acquisition is fresh but ingestion row is missing
    acq_only_rows = [{"role": "acquisition", "health": "HEALTHY", "broker_ok": True, "last_heartbeat": now}]
    monkeypatch.setattr(transport_app, "fetch_one", AsyncMock(return_value={"ok": 1}))
    monkeypatch.setattr(transport_app, "fetch_all", AsyncMock(return_value=acq_only_rows))
    with pytest.raises(AppError) as exc:
        await transport_app.ready(session=_FakeSession())  # type: ignore[arg-type]
    assert exc.value.code == "INGESTION_DOWN"

    # Case 2: /health/ready succeeds when both acquisition & ingestion heartbeats are fresh
    both_rows = [
        {"role": "acquisition", "health": "HEALTHY", "broker_ok": True, "last_heartbeat": now},
        {"role": "ingestion", "health": "HEALTHY", "broker_ok": True, "last_heartbeat": now},
    ]
    monkeypatch.setattr(transport_app, "fetch_all", AsyncMock(return_value=both_rows))
    assert await transport_app.ready(session=_FakeSession()) == {"status": "ready"}  # type: ignore[arg-type]

    # Case 3: /api/v1/overview marks collector_status='DEGRADED' when tdengine_dsn is set and ingestion row is missing
    async def _fake_fetch_one(_s: Any, sql: str, _p: dict[str, Any]) -> dict[str, Any]:
        if "FROM resources r" in sql or "FROM resources WHERE" in sql:
            return {"count": 1}
        if "latest_signal_state" in sql:
            return {"last_at": now}
        return {}

    async def _fake_fetch_all(_s: Any, sql: str, _p: dict[str, Any]) -> list[dict[str, Any]]:
        if "collector_runtime_status" in sql:
            return [{"instance_id": "acq-1", "role": "acquisition", "health": "HEALTHY", "broker_ok": True, "last_heartbeat": now}]
        return []

    monkeypatch.setattr(transport_app, "fetch_one", _fake_fetch_one)
    monkeypatch.setattr(transport_app, "fetch_all", _fake_fetch_all)
    monkeypatch.setattr(transport_app.collect, "list_connections", AsyncMock(return_value=[]))
    monkeypatch.setattr(transport_app.telemetry, "storage_overview", AsyncMock(return_value={"ingest_per_minute": 12, "backlog": 0}))
    from factorix.application.health import broker_depth
    monkeypatch.setattr(broker_depth, "queue_totals", lambda: (1650, 32))

    ov = await transport_app.overview(principal={"tenant_id": str(uuid4()), "admin_id": str(uuid4())}, session=_FakeSession())  # type: ignore[arg-type]
    assert ov["collector_status"] == "DEGRADED"
    assert ov["infrastructure_health"]["backlog_messages"] == 1650
    assert ov["infrastructure_health"]["unacked_messages"] == 32


@pytest.mark.asyncio
async def test_multi_sample_formula_batch_evaluates_chronologically() -> None:
    tid, rid, cid, fid, stid = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    s0, s1, f0 = uuid4(), uuid4(), uuid4()
    cat = TenantCatalog(
        tenant_id=tid,
        active_epoch=1,
        lifecycle_state="ACTIVE",
        bindings={
            s0: [
                {
                    "signal_id": s0,
                    "valid_from": datetime(2026, 1, 1, tzinfo=timezone.utc),
                    "valid_to": None,
                    "resource_id": rid,
                    "expected_interval_ms": 1000,
                    "site_id": stid,
                    "connection_id": cid,
                    "source_field_id": fid,
                    "nullable": False,
                }
            ]
        },
        formula_inputs={s0},
        formulas_by_dep={
            s0: [
                {
                    "dependency_signal_id": s0,
                    "formula_id": f0,
                    "output_id": s1,
                    "expression_source": "x * 2",
                    "revision": 1,
                    "resource_id": rid,
                    "data_type": "float64",
                    "unit": "°C",
                    "expected_interval_ms": 1000,
                    "site_id": stid,
                }
            ]
        },
        formula_aliases={f0: [{"formula_id": f0, "variable_alias": "x", "dependency_signal_id": s0}]},
    )
    pg = _FakePgStore(cat)
    td = _FakeTDEngine()
    w = IngestionWorker(pg_store=pg, tdengine=td)  # type: ignore[arg-type]

    t0 = _now()
    b0 = _make_obs(tenant_id=tid, signal_id=s0, resource_id=rid, connection_id=cid, source_field_id=fid, site_id=stid, value=10.0, acquired_at=t0, seq=1)
    b1 = _make_obs(tenant_id=tid, signal_id=s0, resource_id=rid, connection_id=cid, source_field_id=fid, site_id=stid, value=10.5, acquired_at=t0 + timedelta(seconds=1), seq=2)
    b2 = _make_obs(tenant_id=tid, signal_id=s0, resource_id=rid, connection_id=cid, source_field_id=fid, site_id=stid, value=12.0, quality=Quality.BAD, acquired_at=t0 + timedelta(seconds=2), seq=3)

    # Deliberately pass b2 before b0/b1 inside the same batch to verify causal chronological ordering!
    out = await w.ingest_direct_bytes(
        [
            (b2.to_json_bytes(), {}, b2.event_uid, False),
            (b0.to_json_bytes(), {}, b0.event_uid, False),
            (b1.to_json_bytes(), {}, b1.event_uid, False),
        ]
    )
    assert out == [ConsumeOutcome.ACK, ConsumeOutcome.ACK, ConsumeOutcome.ACK]
    assert len(td.writes) == 2
    calc_recs = td.writes[1]
    assert [r["value"] for r in calc_recs] == [20.0, 21.0, 24.0]
    assert [r["raw_quality"] for r in calc_recs] == ["GOOD", "GOOD", "BAD"]
    latest_s1 = next(r for r in pg.commits[-1]["latest_rows"] if r["signal_id"] == s1)
    assert latest_s1["value"] == 24.0 and latest_s1["quality"] == "BAD"

    late = _make_obs(tenant_id=tid, signal_id=s0, resource_id=rid, connection_id=cid, source_field_id=fid, site_id=stid, value=9.0, acquired_at=t0 - timedelta(seconds=1))
    assert await w.ingest_direct_bytes([(late.to_json_bytes(), {}, late.event_uid, False)]) == [ConsumeOutcome.ACK]
    assert len(td.writes) == 3
    assert td.writes[-1][0]["event_uid"] == late.event_uid
    assert pg.commits[-1]["latest_rows"] == []
    assert pg.commits[-1]["stream_events"] == []
    assert w._live_cache[tid][s0].last_acquired_at == b2.acquired_at


@pytest.mark.asyncio
@pytest.mark.parametrize(("alias_epoch", "alias_offset", "should_calculate"), [(2, 1, False), (1, -1, False), (2, -1, True)])
async def test_formula_seed_requires_causal_active_epoch_sample(alias_epoch: int, alias_offset: int, should_calculate: bool) -> None:
    tid, rid, cid, fid, stid = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    trigger, other_input, output, formula = uuid4(), uuid4(), uuid4(), uuid4()
    now = _now()
    cat = TenantCatalog(
        tenant_id=tid,
        active_epoch=2,
        lifecycle_state="ACTIVE",
        bindings={
            trigger: [{
                "signal_id": trigger, "valid_from": now - timedelta(days=1), "valid_to": None,
                "resource_id": rid, "site_id": stid, "connection_id": cid, "source_field_id": fid,
            }]
        },
        formula_inputs={trigger, other_input},
        formulas_by_dep={
            trigger: [{
                "formula_id": formula, "output_id": output, "expression_source": "x + y",
                "revision": 1, "resource_id": rid, "data_type": "float64", "site_id": stid,
            }]
        },
        formula_aliases={
            formula: [
                {"variable_alias": "x", "dependency_signal_id": trigger},
                {"variable_alias": "y", "dependency_signal_id": other_input},
            ]
        },
    )
    pg = _FakePgStore(cat)
    pg.latest_values[other_input] = {
        "value": 5.0, "quality": "GOOD", "received_time": now + timedelta(seconds=alias_offset),
        "data_epoch": alias_epoch,
    }
    td = _FakeTDEngine()
    w = IngestionWorker(pg_store=pg, tdengine=td)
    obs = _make_obs(tenant_id=tid, signal_id=trigger, resource_id=rid, connection_id=cid, source_field_id=fid, site_id=stid, value=2.0, acquired_at=now, data_epoch=2)

    assert await w.ingest_direct_bytes([(obs.to_json_bytes(), {}, obs.event_uid, False)]) == [ConsumeOutcome.ACK]
    assert td.writes[0][0]["event_uid"] == obs.event_uid
    if should_calculate:
        assert td.writes[1][0]["signal_id"] == output
        assert td.writes[1][0]["value"] == 7.0
    else:
        assert len(td.writes) == 1


@pytest.mark.asyncio
async def test_replay_lane_never_blocks_live_lane_and_batches_stay_single_lane() -> None:
    worker = IngestionWorker(
        pg_store=MagicMock(), tdengine=MagicMock(), batch_size=8, flush_ms=5_000,
    )
    loop = asyncio.get_running_loop()
    from factorix.modules.ingestion_worker import _PendingEnvelope

    for i in range(10):
        worker._pending_legacy.append(_PendingEnvelope(
            raw_body=b"{}", message_id=f"legacy-{i}", headers={}, redelivered=False,
            ingested_at=_now(), future=loop.create_future(),
        ))
    release_replay = asyncio.Event()
    batches: list[list[str]] = []

    async def capture_batch(batch):
        ids = [str(e.message_id) for e in batch]
        batches.append(ids)
        if ids[0].startswith("legacy-"):
            await release_replay.wait()  # e.g. TDengine retry loop on the replay lane
        for env in batch:
            env.future.set_result(ConsumeOutcome.ACK)

    worker._process_batch = capture_batch
    batcher = asyncio.create_task(worker._batcher_loop())
    worker._wake_legacy.set()
    try:
        await asyncio.sleep(0.05)
        assert batches == [[f"legacy-{i}" for i in range(8)]]  # replay batch stuck in flight
        for i in range(3):
            worker._pending_live.append(_PendingEnvelope(
                raw_body=b"{}", message_id=f"live-{i}", headers={}, redelivered=False,
                ingested_at=_now(), future=loop.create_future(),
            ))
        worker._wake_live.set()
        await asyncio.sleep(0.05)
        # The live lane committed while the replay batch is still blocked.
        assert batches[1] == ["live-0", "live-1", "live-2"]
        release_replay.set()
        await asyncio.sleep(0.4)
        assert batches[2] == ["legacy-8", "legacy-9"]
        assert all(len({name.split("-")[0] for name in batch}) == 1 for batch in batches)
        assert worker.lane_metrics()["live"]["batches"] == 1
    finally:
        release_replay.set()
        worker._stop_event.set()
        worker._wake_batcher.set()
        await batcher


@pytest.mark.asyncio
async def test_dual_consumers_start_and_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_start = AsyncMock()
    mock_stop = AsyncMock()
    mock_consumer_cls = MagicMock()
    mock_consumer_cls.return_value.start = mock_start
    mock_consumer_cls.return_value.stop = mock_stop
    monkeypatch.setattr("factorix.modules.ingestion_worker.RabbitMQConsumer", mock_consumer_cls)

    cfg = BrokerConfig(amqp_url="amqp://localhost/")
    pg = MagicMock(start=AsyncMock(), close=AsyncMock())
    td = MagicMock()
    worker = IngestionWorker(pg_store=pg, tdengine=td, broker_cfg=cfg)
    await worker.start()

    assert worker._legacy_consumer is not None
    assert worker._live_consumer is not None
    assert mock_start.await_count == 2

    await worker.stop()
    assert mock_stop.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(("batch_size", "queued", "expected"), [(8, 10, [8, 2]), (1, 3, [1, 1, 1]), (4096, 4500, [4096, 404])])
async def test_lane_batch_capacity(batch_size, queued, expected) -> None:
    from factorix.modules.ingestion_worker import _PendingEnvelope

    worker = IngestionWorker(pg_store=MagicMock(), tdengine=MagicMock(), batch_size=batch_size)
    loop = asyncio.get_running_loop()
    for i in range(queued):
        worker._pending_live.append(_PendingEnvelope(b"{}", f"live-{i}", {}, False, _now(), loop.create_future()))
    worker._pending_legacy.append(_PendingEnvelope(b"{}", "legacy", {}, False, _now(), loop.create_future()))
    sizes = []
    while worker._pending_live:
        sizes.append(len(worker._take_lane_batch("live")))
    assert sizes == expected
    assert [e.message_id for e in worker._take_lane_batch("legacy")] == ["legacy"]


def _batch_message(observations, *, message_id="fxb-test", delivery_count=0, body=None):
    from factorix.domain.canonical import OBS_BATCH_HEADER, OBS_BATCH_HEADER_VALUE, encode_observation_batch

    headers = {OBS_BATCH_HEADER: OBS_BATCH_HEADER_VALUE}
    if delivery_count:
        headers["x-delivery-count"] = delivery_count
    raw = body if body is not None else encode_observation_batch(observations, batch_id=message_id)
    return MagicMock(body=raw, message_id=message_id, headers=headers, redelivered=bool(delivery_count))


async def _run_lanes(worker, coro):
    batcher = asyncio.create_task(worker._batcher_loop())
    try:
        return await asyncio.wait_for(coro, 5)
    finally:
        worker._stop_event.set()
        worker._wake_batcher.set()
        await batcher


@pytest.mark.asyncio
async def test_batch_envelope_is_ingested_with_one_td_write_one_pg_commit_and_ingested_at() -> None:
    cat, ids = _catalog_with_signal()
    pg = _FakePgStore(cat)
    td = _FakeTDEngine()
    worker = IngestionWorker(pg_store=pg, tdengine=td, batch_size=500, flush_ms=10)  # type: ignore[arg-type]
    base = datetime.now(timezone.utc) - timedelta(seconds=1)
    observations = [
        _make_obs(
            tenant_id=ids["tenant_id"], signal_id=ids["signal_id"], resource_id=ids["resource_id"],
            connection_id=ids["connection_id"], source_field_id=ids["field_id"], site_id=ids["site_id"],
            value=float(i), seq=i + 1, acquired_at=base + timedelta(milliseconds=i),
        )
        for i in range(50)
    ]
    outcome = await _run_lanes(worker, worker.handle_live_message(_batch_message(observations)))
    assert outcome == ConsumeOutcome.ACK
    assert len(td.writes) == 1 and len(td.writes[0]) == 50  # one multi-row TDengine write
    assert len(pg.commits) == 1  # one batched latest-state upsert (+ its NOTIFY) for the envelope
    latest = pg.commits[0]["latest_rows"]
    assert len(latest) == 1 and latest[0]["value"] == 49.0
    assert latest[0]["ingested_at"] is not None
    assert worker.metrics.received_total == 50 and worker.envelopes_received == 1
    assert worker.metrics.acked_total == 50


@pytest.mark.asyncio
async def test_batch_envelope_isolates_bad_items_and_keeps_old_single_format_working() -> None:
    cat, ids = _catalog_with_signal()
    pg = _FakePgStore(cat)
    td = _FakeTDEngine()
    worker = IngestionWorker(pg_store=pg, tdengine=td, batch_size=500, flush_ms=10)  # type: ignore[arg-type]
    good = _make_obs(
        tenant_id=ids["tenant_id"], signal_id=ids["signal_id"], resource_id=ids["resource_id"],
        connection_id=ids["connection_id"], source_field_id=ids["field_id"], site_id=ids["site_id"],
        acquired_at=datetime.now(timezone.utc),
    )
    unbound = _make_obs(
        tenant_id=ids["tenant_id"], signal_id=uuid4(), resource_id=ids["resource_id"],
        connection_id=ids["connection_id"], source_field_id=ids["field_id"], acquired_at=datetime.now(timezone.utc),
    )
    # One unbound item: quarantined with durable evidence, the good neighbour still commits, message ACKed.
    outcome = await _run_lanes(worker, worker.handle_live_message(_batch_message([good, unbound])))
    assert outcome == ConsumeOutcome.ACK
    assert [q["event_uid"] for q in pg.quarantined] == [unbound.event_uid]
    assert pg.quarantined[0]["reason"].startswith("OWNERSHIP_NOT_BOUND")
    assert len(td.writes) == 1 and td.writes[0][0]["event_uid"] == good.event_uid

    # Quarantine evidence could not be written -> the envelope is retried (never silently dropped).
    async def failing_quarantine(**_kw):
        raise TimeoutError("pg down")

    worker2 = IngestionWorker(pg_store=pg, tdengine=td, batch_size=500, flush_ms=10)  # type: ignore[arg-type]
    pg.write_quarantine = failing_quarantine  # type: ignore[method-assign]
    unbound2 = _make_obs(
        tenant_id=ids["tenant_id"], signal_id=uuid4(), resource_id=ids["resource_id"],
        connection_id=ids["connection_id"], source_field_id=ids["field_id"], acquired_at=datetime.now(timezone.utc),
    )
    outcome2 = await _run_lanes(worker2, worker2.handle_live_message(_batch_message([good, unbound2])))
    assert outcome2 == ConsumeOutcome.RETRY

    # Malformed envelope: DEAD_LETTER (whole message to the DLQ as evidence).
    worker3 = IngestionWorker(pg_store=_FakePgStore(cat), tdengine=td, batch_size=500, flush_ms=10)  # type: ignore[arg-type]
    bad = _batch_message([], body=b'{"schema":"factorix.obs-batch","envelope_version":2,"observations":[]}')
    assert await _run_lanes(worker3, worker3.handle_live_message(bad)) == ConsumeOutcome.DEAD_LETTER

    # Transition: legacy single-observation messages (backlog in queues/spool) still ingest.
    worker4 = IngestionWorker(pg_store=_FakePgStore(cat), tdengine=_FakeTDEngine(), batch_size=500, flush_ms=10)  # type: ignore[arg-type]
    single = MagicMock(body=good.to_json_bytes(), message_id=good.event_uid, headers={}, redelivered=False)
    assert await _run_lanes(worker4, worker4.handle_legacy_message(single)) == ConsumeOutcome.ACK


@pytest.mark.asyncio
async def test_validation_quarantine_keeps_observation_error_code() -> None:
    cat, ids = _catalog_with_signal()
    pg = _FakePgStore(cat)
    td = _FakeTDEngine()
    worker = IngestionWorker(pg_store=pg, tdengine=td, batch_size=500, flush_ms=10)  # type: ignore[arg-type]
    good = _make_obs(
        tenant_id=ids["tenant_id"], signal_id=ids["signal_id"], resource_id=ids["resource_id"],
        connection_id=ids["connection_id"], source_field_id=ids["field_id"], site_id=ids["site_id"],
        acquired_at=datetime.now(timezone.utc),
    )
    raw = json.loads(_batch_message([good], message_id="fxb-tenant-mismatch").body)
    raw["observations"][0]["tenant_id"] = str(uuid4())
    outcome = await _run_lanes(
        worker,
        worker.handle_live_message(
            _batch_message([good], message_id="fxb-tenant-mismatch", body=json.dumps(raw).encode())
        ),
    )
    assert outcome == ConsumeOutcome.ACK
    assert [q["reason"] for q in pg.quarantined] == [
        "TENANT_MISMATCH: Batch item tenant differs from its envelope tenant."
    ]
    assert td.writes == []


@pytest.mark.asyncio
async def test_unexpected_exception_is_isolated_to_the_poison_item() -> None:
    from factorix.modules.ingestion_worker import _PendingEnvelope

    pg = _FakePgStore(_catalog_with_signal()[0])
    worker = IngestionWorker(pg_store=pg, tdengine=MagicMock(), batch_size=8, broker_cfg=BrokerConfig(amqp_url="amqp://x/", delivery_limit=3))  # type: ignore[arg-type]
    loop = asyncio.get_running_loop()
    envs = [
        _PendingEnvelope(b"{}", f"m{i}", {}, False, _now(), loop.create_future(), delivery_count=dc)
        for i, dc in enumerate([0, 0, 2])
    ]

    async def process(batch):
        # m0 and m2 are poison; any batch containing them raises.
        if len(batch) > 1 or batch[0].message_id in {"m0", "m2"}:
            raise RuntimeError("poison")
        batch[0].future.set_result(ConsumeOutcome.ACK)

    worker._process_batch = process
    await worker._process_batch_isolated(envs)
    # m0 fails on its first delivery -> RETRY; m1 succeeds alone; m2 fails on its last delivery -> quarantined.
    assert [e.future.result() for e in envs] == [ConsumeOutcome.RETRY, ConsumeOutcome.ACK, ConsumeOutcome.DEAD_LETTER]
    assert [q["event_uid"] for q in pg.quarantined] == ["m2"]
    assert "INGEST_EXCEPTION" in pg.quarantined[0]["reason"]


@pytest.mark.asyncio
async def test_mixed_batch_anti_rewind_ensures_live_sample_wins_in_newest_map() -> None:
    tid = uuid4()
    rid = uuid4()
    cid = uuid4()
    fid = uuid4()
    sig_id = uuid4()
    stid = uuid4()
    now = _now()

    cat = TenantCatalog(
        tenant_id=tid,
        loaded_at=time.monotonic(),
        active_epoch=1,
        epoch_loaded_at=time.monotonic(),
        lifecycle_state="ACTIVE",
        bindings={
            sig_id: [
                {
                    "signal_id": sig_id,
                    "valid_from": datetime(2026, 1, 1, tzinfo=timezone.utc),
                    "valid_to": None,
                    "resource_id": rid,
                    "expected_interval_ms": 1000,
                    "site_id": stid,
                    "connection_id": cid,
                    "source_field_id": fid,
                    "nullable": False,
                }
            ]
        },
    )
    pg = _FakePgStore(cat)
    td = _FakeTDEngine()
    w = IngestionWorker(pg_store=pg, tdengine=td)

    # Legacy replay: older timestamp, seq=1
    legacy_obs = _make_obs(
        tenant_id=tid, signal_id=sig_id, resource_id=rid, connection_id=cid, source_field_id=fid, site_id=stid,
        value=10.0, acquired_at=now - timedelta(hours=1), data_epoch=1, seq=1,
    )
    # Live sample: fresh timestamp, seq=2
    live_obs = _make_obs(
        tenant_id=tid, signal_id=sig_id, resource_id=rid, connection_id=cid, source_field_id=fid, site_id=stid,
        value=99.0, acquired_at=now, data_epoch=1, seq=2,
    )

    # Ingest in out-of-order sequence: live first, then legacy
    outcomes = await w.ingest_direct_bytes([
        (live_obs.to_json_bytes(), {}, live_obs.event_uid, False),
        (legacy_obs.to_json_bytes(), {}, legacy_obs.event_uid, False),
    ])
    assert outcomes == [ConsumeOutcome.ACK, ConsumeOutcome.ACK]

    # In PostgreSQL latest_rows passed to commit_batch_metadata, the state should be the live sample (value 99.0)
    assert len(pg.commits) == 1
    latest_rows = pg.commits[0]["latest_rows"]
    assert len(latest_rows) == 1
    assert latest_rows[0]["signal_id"] == sig_id
    assert latest_rows[0]["value"] == 99.0
    assert latest_rows[0]["event_uid"] == live_obs.event_uid

    # In worker live cache, the state should also be the live sample
    assert w._live_cache[tid][sig_id].value == 99.0
    assert w._live_cache[tid][sig_id].event_uid == live_obs.event_uid



@pytest.mark.asyncio
async def test_v2_latest_ids_notify_is_bounded_and_parsed_by_the_api_bridge() -> None:
    from factorix.modules.ingestion_worker import NOTIFY_CHUNK_MAX_BYTES, _latest_ids_payloads
    from factorix.transport.app import _parse_latest_ids

    tid = uuid4()
    ids = [str(uuid4()) for _ in range(500)]
    payloads = _latest_ids_payloads(tid, ids, [str(uuid4())], datetime.now(timezone.utc))
    assert 1 < len(payloads) <= 4
    assert all(len(p.encode()) <= NOTIFY_CHUNK_MAX_BYTES for p in payloads)
    parsed = [_parse_latest_ids(p) for p in payloads]
    assert all(t == str(tid) for t, _ in parsed)
    assert [sid for _, chunk in parsed for sid in chunk] == ids


@pytest.mark.asyncio
async def test_replay_lane_has_its_own_sli_and_smaller_batches() -> None:
    cat, ids = _catalog_with_signal()
    pg = _FakePgStore(cat)
    worker = IngestionWorker(pg_store=pg, tdengine=_FakeTDEngine(), batch_size=500, flush_ms=10, replay_batch_size=2)  # type: ignore[arg-type]
    now = datetime.now(timezone.utc)

    def obs(age_s: float, seq: int) -> CanonicalObservation:
        return _make_obs(
            tenant_id=ids["tenant_id"], signal_id=ids["signal_id"], resource_id=ids["resource_id"],
            connection_id=ids["connection_id"], source_field_id=ids["field_id"], site_id=ids["site_id"],
            acquired_at=now - timedelta(seconds=age_s), seq=seq,
        )

    live = _batch_message([obs(0.5, 1)], message_id="fxb-live")
    replay = _batch_message([obs(21 * 3600, 10 + i) for i in range(5)], message_id="fxb-replay")
    outcomes = await _run_lanes(
        worker, asyncio.gather(worker.handle_live_message(live), worker.handle_legacy_message(replay))
    )
    assert outcomes == [ConsumeOutcome.ACK, ConsumeOutcome.ACK]
    snap = worker.hist.snapshot()
    # 21-hour-old replay rows no longer pollute the live SLI.
    assert snap["sli_acq_to_commit_p50_ms"] < 60_000
    assert snap["sli_replay_acq_to_commit_p50_ms"] > 20 * 3600 * 1000
    assert worker.lane_metrics()["legacy"]["batches"] == 3  # 5 items in replay batches of 2


@pytest.mark.asyncio
@pytest.mark.parametrize(("lane", "handler_name"), [("live", "handle_live_message"), ("legacy", "handle_legacy_message")])
async def test_late_delivery_waiting_for_pending_lock_is_requeued_during_stop(lane: str, handler_name: str) -> None:
    pg = MagicMock(start=AsyncMock(), close=AsyncMock())
    worker = IngestionWorker(
        pg_store=pg, tdengine=MagicMock(), batch_size=8, flush_ms=10,
        broker_cfg=BrokerConfig(amqp_url="amqp://localhost/"),
    )
    message = MagicMock(body=b"{}", message_id="late-waiting-lock", headers={}, redelivered=False)
    received_before = worker.metrics.received_total
    expected = getattr(ConsumeOutcome, "REQUEUE_ON_STOP", None)
    task: asyncio.Task[ConsumeOutcome] | None = None
    try:
        async with worker._pending_lock:
            task = asyncio.create_task(getattr(worker, handler_name)(message))
            await asyncio.sleep(0)
            await worker.stop(drain_timeout_s=0.01)
        outcome = await asyncio.wait_for(task, timeout=0.3)
        assert expected is not None and outcome == expected
        assert len(worker._pending_live) == 0 and len(worker._pending_legacy) == 0
        assert worker._lane_waiting_msgs[lane] == 0
        assert worker.metrics.received_total == received_before + 1
        assert worker.metrics.acked_total == 0 and worker.metrics.dlq_total == 0
        assert worker.metrics.batches_committed == 0
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_late_oversize_delivery_during_stop_is_requeued_without_quarantine() -> None:
    pg = MagicMock(start=AsyncMock(), close=AsyncMock())
    worker = IngestionWorker(
        pg_store=pg, tdengine=MagicMock(), batch_size=8, flush_ms=10,
        broker_cfg=BrokerConfig(amqp_url="amqp://localhost/"),
    )
    worker._safe_quarantine = AsyncMock()
    await worker.stop(drain_timeout_s=0)
    message = MagicMock(
        body=b"x" * (MAX_MESSAGE_BYTES + 1),
        message_id="late-oversize",
        headers={},
        redelivered=False,
    )
    expected = getattr(ConsumeOutcome, "REQUEUE_ON_STOP", None)
    outcome = await asyncio.wait_for(worker.handle_message(message), timeout=0.3)
    assert expected is not None and outcome == expected
    worker._safe_quarantine.assert_not_awaited()
    assert worker.metrics.dlq_total == 0
    assert len(worker._pending_live) == 0 and len(worker._pending_legacy) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("fallback", [11.0, 0.0])
async def test_latest_state_is_independent_of_all_batch_cuts(fallback: float) -> None:
    """Compare every partition of a stream, including an unchanged tail and a reason change."""
    cat, ids = _catalog_with_signal()
    sid, tid = ids["signal_id"], ids["tenant_id"]
    params = dict(ids)
    params["source_field_id"] = params.pop("field_id")
    samples = [
        replace(
            _make_obs(**params, acquired_at=_now() + timedelta(seconds=i), seq=i + 1, value=value,
                      quality=Quality.BAD if value is None else Quality.GOOD),
            quality_reason=reason,
        )
        for i, (value, reason) in enumerate(
            [(10.0, None), (fallback, None), (None, "LOSS"), (None, "TIMEOUT"), (None, "TIMEOUT")]
        )
    ]
    for cuts in range(1 << (len(samples) - 1)):
        pg = _FakePgStore(cat)
        worker = IngestionWorker(pg_store=pg, tdengine=_FakeTDEngine())
        start = 0
        for index in range(len(samples)):
            if index != len(samples) - 1 and not cuts & (1 << index):
                continue
            batch = samples[start:index + 1]
            # Order inside a delivery window must not influence latest-state.
            result = await worker.ingest_direct_bytes([
                (o.to_json_bytes(), {}, o.event_uid, False) for o in reversed(batch)
            ])
            assert result == [ConsumeOutcome.ACK] * len(batch)
            assert len(pg.commits[-1]["latest_rows"]) == len(pg.commits[-1]["stream_events"]) == 1
            start = index + 1

        state = worker._live_cache[tid][sid]
        assert state.last_acquired_at == samples[-1].acquired_at
        assert state.last_good_value == fallback and state.last_good_at == samples[1].acquired_at
        assert state.last_value_changed_at == samples[3].acquired_at
        assert (state.raw_quality, state.reason_code, state.value) == ("BAD", "TIMEOUT", None)
        live = worker.live_provider.get_entry(tid, sid)
        assert live is not None and live.record == state
        assert live.last_good_source_time == samples[1].source_time


@pytest.mark.asyncio
async def test_latest_replay_duplicate_and_same_timestamp_use_full_order_key() -> None:
    cat, ids = _catalog_with_signal()
    tid, sid = ids["tenant_id"], ids["signal_id"]
    ids["source_field_id"] = ids.pop("field_id")
    pg = _FakePgStore(cat)
    worker = IngestionWorker(pg_store=pg, tdengine=_FakeTDEngine())
    first = _make_obs(**ids, value=0.0, seq=2, event_uid="sample-b")
    stale = _make_obs(**ids, value=99.0, seq=1, event_uid="sample-z")
    bad = _make_obs(**ids, value=None, quality=Quality.BAD, seq=2, event_uid="sample-c")
    for batch in [[first], [bad, stale, replace(first, value=42.0)], [stale]]:
        result = await worker.ingest_direct_bytes([(o.to_json_bytes(), {}, o.event_uid, True) for o in batch])
        assert result == [ConsumeOutcome.ACK] * len(batch)
    state = worker._live_cache[tid][sid]
    assert state.event_uid == bad.event_uid and state.last_good_value == 0.0
    assert state.raw_quality == "BAD" and state.value is None
    assert worker.live_provider.get_entry(tid, sid).record == state


def _latest_row(sid: UUID, index: int, value: Any, *, epoch: int = 1) -> dict[str, Any]:
    at = _now() + timedelta(seconds=index)
    return dict(signal_id=sid, resource_id=uuid4(), observation_id=uuid4(), value_type="json", value=value,
                quality="GOOD" if value is not None else "BAD", event_time=at, received_time=at,
                last_acquired_at=at, source_time=at, config_revision=1, origin="LIVE", data_epoch=epoch,
                reason_code=None, unit=None, source_sequence=index, event_uid=f"u{index}")


@pytest.mark.asyncio
async def test_latest_writes_once_in_lock_order_and_preserves_each_stream() -> None:
    from factorix.application.ingestion.latest_state import _commit_latest

    a, b, c = (UUID(int=i) for i in range(1, 4))
    singles = [_latest_row(c, 2, None), _latest_row(b, 1, 5), _latest_row(a, 3, 10)]
    prior = {a: [_latest_row(a, 1, 9), _latest_row(a, 2, 10)], c: [_latest_row(c, 1, 0)]}
    conn = MagicMock()
    conn.fetch = AsyncMock(side_effect=[[], [{"signal_id": sid} for sid in (a, b, c)]])
    result = await _commit_latest(conn, uuid4(), _now(), singles, prior, True)
    select, upsert = conn.fetch.await_args_list
    assert select.args[2] == [a, c] and "ORDER BY signal_id" in select.args[0]
    sql, *args = upsert.args
    assert "ON CONFLICT" in sql and args[2] == [a, b, c]
    assert args[18] == ["u3", "u1", "u2"]
    assert [json.loads(v)["v"] for v in args[19]] == [10, 5, 0]
    assert args[-1] == [prior[a][-1]["event_time"], singles[1]["event_time"], singles[0]["event_time"]]
    assert result[c]["last_good_source_time"] == prior[c][0]["source_time"]


def test_transition_fold_tracks_epoch_null_reason_and_json_types() -> None:
    from factorix.application.ingestion.latest_state import _fold_transitions

    sid = uuid4()
    previous = _latest_row(sid, 1, {"x": [0]})
    previous.update(value_json=json.dumps({"v": previous["value"]}), last_value_changed_at=previous["event_time"])
    same = _latest_row(sid, 2, {"x": [0.0]})
    changed = _latest_row(sid, 3, {"x": [False]})
    repeated = _latest_row(sid, 4, {"x": [False]})
    assert _fold_transitions(previous, [], same).changed_at == previous["event_time"]
    assert _fold_transitions(previous, [same, changed], repeated).changed_at == changed["event_time"]
    repeated["reason_code"] = "FLAG"
    assert _fold_transitions(previous, [same, changed], repeated).changed_at == repeated["event_time"]
    reset = _latest_row(sid, 1, None, epoch=2)
    folded = _fold_transitions(previous, [changed, repeated], reset)
    assert folded.good is None and folded.changed_at == reset["event_time"]
    assert _fold_transitions(previous, [], {**previous, "value": 99}) is None


def test_latest_args_reuse_encoded_good_and_preserve_null_and_types(monkeypatch: pytest.MonkeyPatch) -> None:
    from factorix.application.ingestion import latest_state

    values = [0, False, "", 1.25, {"x": [1, False]}, None, 9]
    rows = [
        dict(signal_id=uuid4(), resource_id=uuid4(), observation_id=uuid4(), value_type="json", value=value,
             quality="BAD" if i == 6 else "GOOD", event_time=_now(), received_time=_now(), last_acquired_at=_now(),
             source_time=None, config_revision=1, origin="LIVE", data_epoch=1, source_sequence=i, reason_code=None,
             unit=None, event_uid=f"v{i}")
        for i, value in enumerate(values)
    ]
    encode = MagicMock(wraps=json.dumps)
    monkeypatch.setattr(latest_state.json, "dumps", encode)
    args = latest_state._latest_args(uuid4(), _now(), rows, True)
    assert len(args) == 22 and encode.call_count == len(rows)
    assert [json.loads(encoded)["v"] for encoded in args[6]] == values
    assert [type(json.loads(encoded)["v"]) for encoded in args[6]] == list(map(type, values))
    assert all(args[19][i] is args[6][i] for i in range(5))
    assert args[19][-2:] == args[20][-2:] == [None, None]
    rows[0]["value"] = float("nan")
    with pytest.raises(ValueError):
        latest_state._latest_args(uuid4(), _now(), rows, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("initially_present", [False, True])
async def test_compact_latest_rechecks_racing_insert_or_update_and_notifies_once(initially_present: bool) -> None:
    from factorix.application.ingestion.pg_store import PgIngestionStore

    store = PgIngestionStore("postgresql://localhost/test")
    conn = MagicMock()
    pool = MagicMock()
    store._pool = pool
    store.notify_format = "v2"
    store.async_latest_commit = False
    pool.acquire.return_value.__aenter__.return_value = conn
    conn.execute = AsyncMock()
    tid, sid = uuid4(), uuid4()
    first = _latest_row(sid, 0, 10)
    first.update(value_json='{"v":10}', last_value_changed_at=first["event_time"])
    stale = _latest_row(sid, 1, 99)
    winner = _latest_row(sid, 2, 0)
    winner.update(value_json='{"v":0}', last_value_changed_at=winner["event_time"])
    bad = _latest_row(sid, 3, None)
    accepted = dict(signal_id=sid, data_epoch=1, last_acquired_at=bad["event_time"],
                    last_value_changed_at=bad["event_time"], last_good_event_time=winner["event_time"],
                    retained_good='{"v":0}')
    # First write is rejected by the version guard and leaves the conflicting row locked.
    conn.fetch = AsyncMock(side_effect=[[first] if initially_present else [], [], [winner], [accepted], []])
    states, _ = await store.commit_batch_metadata(
        tenant_id=tid, latest_rows=[bad], prior_rows={sid: [stale]}, connection_sample_times={},
        stream_events=[{"kind": "latest", "signal_id": str(sid)}], shadow_pg_rows=[], now=_now(),
    )
    _, first_try, _, retry, alarm_sources = conn.fetch.await_args_list
    assert "alarm_rules" in alarm_sources.args[0]
    assert "latest_signal_state.observation_id::text" in first_try.args[0]
    assert json.loads(first_try.args[-2])[str(sid)] == (str(first["observation_id"]) if initially_present else None)
    assert json.loads(retry.args[-2])[str(sid)] == str(winner["observation_id"])
    assert first_try.args[20] == ['{"v": 99}'] and retry.args[20] == [None]
    conn.execute.assert_awaited_once()
    assert len(conn.execute.await_args.args[2]) == 1
    assert "last_good_source_time" not in states[sid]
    assert states[sid]["retained_good"] == '{"v":0}'


@pytest.mark.asyncio
async def test_shutdown_wakes_both_lanes_before_waiting_for_consumers():
    pg = MagicMock(close=AsyncMock())
    worker = IngestionWorker(pg_store=pg, tdengine=MagicMock(), batch_size=8, flush_ms=50)
    entered = set()
    together = asyncio.Event()

    async def stop_lane(name, *, drain_timeout_s):
        assert 0 < drain_timeout_s <= 0.4
        assert worker._wake_live.is_set() and worker._wake_legacy.is_set()
        entered.add(name)
        if len(entered) == 2:
            together.set()
        await together.wait()
        return True

    from functools import partial
    worker._live_consumer = MagicMock(stop=partial(stop_lane, "live"))
    worker._legacy_consumer = MagicMock(stop=partial(stop_lane, "replay"))
    assert await worker.stop(drain_timeout_s=0.4)
    assert entered == {"live", "replay"}
    pg.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_stalled_consumers_and_batcher_do_not_consume_separate_stop_budgets(caplog):
    pg = MagicMock(close=AsyncMock())
    worker = IngestionWorker(pg_store=pg, tdengine=MagicMock(), batch_size=8, flush_ms=50)
    stalled = asyncio.Event()
    started = []

    async def stop_lane(*, drain_timeout_s):
        started.append(drain_timeout_s)
        await stalled.wait()

    worker._live_consumer = MagicMock(stop=stop_lane)
    worker._legacy_consumer = MagicMock(stop=stop_lane)
    worker._batcher_task = batch = asyncio.create_task(stalled.wait())
    assert not await asyncio.wait_for(worker.stop(drain_timeout_s=0.05), timeout=0.6)
    assert batch.cancelled() and len(started) == 2
    assert "queued_live=0 queued_replay=0" in caplog.text
    pg.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_shutdown_failure_never_reports_success():
    pg = MagicMock(close=AsyncMock(side_effect=OSError("unavailable")))
    worker = IngestionWorker(pg_store=pg, tdengine=MagicMock(), batch_size=8, flush_ms=50)
    assert not await worker.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("lane", ["live", "legacy"])
async def test_retry_of_admitted_work_during_drain_is_incomplete_even_before_deadline(lane, caplog):
    from factorix.application.ingestion.common import _WorkerStoppingRetry

    worker = IngestionWorker(
        pg_store=MagicMock(close=AsyncMock()), tdengine=MagicMock(), batch_size=1, flush_ms=10,
    )
    worker._get_catalog = AsyncMock(side_effect=_WorkerStoppingRetry("PostgreSQL timed out"))
    admitted = asyncio.Event()

    async def process(batch):
        admitted.set()
        await worker._stop_event.wait()
        await worker._persist_tenant_batch(uuid4(), [(env, MagicMock()) for env in batch])

    worker._process_batch = process
    worker._batcher_task = asyncio.create_task(worker._batcher_loop())
    message = MagicMock(body=b"{}", message_id="admitted", headers={}, redelivered=False)
    submit = worker.handle_live_message if lane == "live" else worker.handle_legacy_message
    task = asyncio.create_task(submit(message))
    await asyncio.wait_for(admitted.wait(), timeout=1)
    assert not await worker.stop(drain_timeout_s=1)
    assert await task == ConsumeOutcome.RETRY
    assert "deferred admitted observations for retry: count=1" in caplog.text
    assert "Ingestion deadline reached" not in caplog.text


@pytest.mark.asyncio
async def test_earlier_retries_and_requeue_of_unadmitted_deliveries_are_clean():
    worker = IngestionWorker(pg_store=MagicMock(close=AsyncMock()), tdengine=MagicMock())
    worker.metrics.retried_total = 17

    async def drain(*, drain_timeout_s):
        assert await worker.handle_live_message(MagicMock()) == ConsumeOutcome.REQUEUE_ON_STOP
        assert await worker.handle_legacy_message(MagicMock()) == ConsumeOutcome.REQUEUE_ON_STOP
        return True

    worker._live_consumer = MagicMock(stop=drain)
    assert await worker.stop(drain_timeout_s=1)
    assert worker.metrics.retried_total == 17
