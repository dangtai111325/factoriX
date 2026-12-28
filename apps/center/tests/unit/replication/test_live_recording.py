"""Focused tests for Center Managed recording from committed WSS Live samples.

Covers:
- direct Signal ON_CHANGE/INTERVAL through DefaultRecordingPolicyEvaluator with durable
  storage_field_state hydration and storage_record_outbox rows in the caller transaction;
- full Data Model body through storage_model_recorder (atomic periodic bucket + durable state);
- persist_live_latest invoking recording only for actually changed rows, skipping retransmits,
  and propagating failures so the caller's PostgreSQL transaction rolls back atomically.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from factorix.application.replication import live_apply, live_recording
from factorix.application.replication.live_apply import live_source_evidence, persist_live_latest
from factorix.modules import storage_model_recorder as SMR
from factorix_core.contracts.replication_live import LiveSample

NOW = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
T0 = datetime(2026, 11, 18, 1, 0, tzinfo=timezone.utc)
TENANT = UUID("9ed2d4e8-1f0c-46f9-a9e0-d25a18492265")
ORIGIN = UUID("11111111-1111-4111-8111-111111111111")
ORIGIN_TENANT = UUID("22222222-2222-4222-8222-222222222222")
SIGNAL = UUID("33333333-3333-4333-8333-333333333333")
MODEL = UUID("44444444-4444-4444-8444-444444444444")
RESOURCE = UUID("55555555-5555-4555-8555-555555555555")
DB = f"fx_t_{TENANT.hex}"
SUB = "sub_direct_rate"
STABLE = "st_direct_rate"

STABLE_COLUMNS = [
    {"name": "ts", "td_type": "TIMESTAMP", "role": "time_key"},
    {"name": "event_key", "td_type": "VARCHAR", "length": 64, "primary_key": True},
    {"name": "source_timestamp", "td_type": "TIMESTAMP"},
    {"name": "quality", "td_type": "VARCHAR", "length": 16},
    {"name": "quality_reason", "td_type": "VARCHAR", "length": 128},
    {"name": "is_null", "td_type": "BOOL"},
    {"name": "data_epoch", "td_type": "BIGINT"},
    {"name": "source_event_uid", "td_type": "VARCHAR", "length": 256},
    {"name": "time_basis", "td_type": "VARCHAR", "length": 16},
    {"name": "value_f64", "td_type": "DOUBLE"},
]
STABLE_TAGS = [{"name": "machine_ref", "td_type": "VARCHAR", "length": 36}]


class FakeStore:
    """In-memory storage_bindings/state/outbox fake shared by live_recording + model recorder."""

    def __init__(self) -> None:
        self.signal_bindings: list[dict] = []
        self.model_bindings: list[dict] = []
        self.state_rows: dict[str, dict] = {}
        self.outbox_rows: list[dict] = []
        self.executed: list[tuple[str, dict]] = []
        self.fetched: list[tuple[str, dict]] = []
        self.replica_models: list[dict] = []

    async def fetch_all(self, _session, sql: str, params: dict) -> list[dict]:
        low = " ".join(sql.lower().split())
        self.fetched.append((low, params))
        if "from storage_bindings sb" in low and "sb.source_kind = 'signal'" in low:
            ids = {str(value) for value in params.get("ids", [])}
            canonical = set(params.get("canonical_ids", []))
            out = []
            for row in self.signal_bindings:
                sid = str(row.get("signal_id")) if row.get("signal_id") else None
                can = row.get("canonical_source_id")
                if sid in ids or (can in canonical):
                    out.append(dict(row))
            return out
        if "from storage_bindings sb" in low and ("sb.source_kind = 'model_field'" in low or "sb.source_kind='model_field'" in low):
            return [dict(row) for row in self.model_bindings]
        if "from storage_field_state" in low and "binding_key = any(" in low:
            keys = set(params.get("keys") or [])
            return [dict(row) for key, row in self.state_rows.items() if key in keys]
        if "from replica_models" in low:
            ids = {str(value) for value in params.get("ids", [])}
            return [dict(row) for row in self.replica_models if str(row.get("center_id")) in ids]
        return []

    async def execute(self, _session, sql: str, params: dict) -> None:
        low = " ".join(sql.lower().split())
        self.executed.append((low, params))
        if "insert into storage_record_outbox" in low:
            for i, payload in enumerate(params.get("payloads", [])):
                key = (str(params["tenant_id"]), params["dbs"][i], params["subs"][i], params["ekeys"][i])
                if any(
                    (row["tenant_id"], row["physical_db"], row["physical_subtable"], row["event_key"]) == key
                    for row in self.outbox_rows
                ):
                    continue
                self.outbox_rows.append({
                    "tenant_id": key[0],
                    "physical_db": key[1],
                    "physical_subtable": key[2],
                    "event_key": key[3],
                    "ts": params["tss"][i],
                    "data_epoch": int(params["epochs"][i]),
                    "payload_json": json.loads(payload),
                })
            return
        if "insert into storage_field_state" in low:
            keys = list(params.get("keys") or [])
            for i, key in enumerate(keys):
                if "dbs" in params:
                    db, sub = params["dbs"][i], params["subs"][i]
                    ts = params["tss"][i]
                else:
                    db, _, rest = key.partition(".")
                    sub = rest.split(":", 1)[0]
                    ts = self.state_rows.get(key, {}).get("last_ts")
                self.state_rows[key] = {
                    "binding_key": key,
                    "tenant_id": str(params["tenant_id"]),
                    "physical_db": db,
                    "physical_subtable": sub,
                    "data_epoch": int(params["epochs"][i]),
                    "last_value_canon": params["vals"][i],
                    "last_quality": params["qs"][i],
                    "last_is_null": bool(params["nulls"][i]),
                    "last_identity": params["idents"][i],
                    "last_ts": ts,
                    "sequence": int(params["seqs"][i]),
                    "updated_at": params["tss"][i] if "tss" in params else NOW,
                }


@pytest.fixture(autouse=True)
def _clear_recorder_cache():
    SMR.invalidate_bindings()
    yield
    SMR.invalidate_bindings()


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> FakeStore:
    fake = FakeStore()
    monkeypatch.setattr(live_recording, "fetch_all", fake.fetch_all)
    monkeypatch.setattr(live_recording, "execute", fake.execute)
    monkeypatch.setattr(SMR, "fetch_all", fake.fetch_all)
    monkeypatch.setattr(SMR, "execute", fake.execute)
    return fake


def _signal_binding(*, mode: str = "ON_CHANGE", **over) -> dict:
    row = {
        "binding_id": str(uuid4()),
        "tenant_id": str(TENANT),
        "physical_db": DB,
        "physical_subtable": SUB,
        "target_column": "value_f64",
        "signal_id": str(SIGNAL),
        "model_id": None,
        "model_field_path": None,
        "row_assembly_policy": "INDEPENDENT_EVENTS",
        "policy_config_json": {"mode": mode, **({"interval_ms": 5000} if mode == "INTERVAL" else {})},
        "binding_revision": 1,
        "binding_status": "ACTIVE",
        "canonical_source_id": f"sig:{SIGNAL}",
        "subtable_status": "ACTIVE",
        "stable_status": "ACTIVE",
        "td_stable": STABLE,
        "data_type": "float64",
        "resource_id": str(RESOURCE),
        "subtable_tags_json": {"machine_ref": "m-1"},
        "stable_tags_json": STABLE_TAGS,
        "stable_columns_json": STABLE_COLUMNS,
    }
    row.update(over)
    return row


def _signal_sample(value, uid: str, at: datetime, *, seq: int = 1, quality: str = "GOOD") -> tuple:
    sample = LiveSample(
        source_kind="signal",
        source_id=str(SIGNAL),
        source_epoch=1,
        sample_seq=seq,
        event_uid=uid,
        source_time=at - timedelta(milliseconds=5),
        received_time=at,
        acquired_at=at,
        value=value,
        quality=quality,
    )
    return (SIGNAL, sample, "float64", "t/h")


def _model_binding(column: str, path: str) -> dict:
    return {
        "id": str(uuid4()),
        "physical_db": DB,
        "physical_subtable": "periodic_body_1",
        "target_column": column,
        "model_id": str(MODEL),
        "model_field_path": path,
        "row_assembly_policy": "ATOMIC_EVENT",
        "policy_config_json": {"mode": "INTERVAL", "interval_ms": 5000},
        "recording_json": {"mode": "INTERVAL", "row_assembly": "ATOMIC_EVENT", "interval_ms": 5000},
        "parent_name": "st_model_periodic",
        "source_data_type": "DOUBLE",
    }


def _model_sample(body: dict, uid: str, at: datetime, *, quality: str = "GOOD") -> tuple:
    sample = LiveSample(
        source_kind="model",
        source_id=str(MODEL),
        source_epoch=1,
        sample_seq=None,
        event_uid=uid,
        source_time=at,
        received_time=at,
        acquired_at=at,
        value=body,
        quality=quality,
    )
    return (MODEL, sample, "json", None)


@pytest.mark.asyncio
async def test_direct_signal_on_change_uses_evaluator_outbox_and_durable_state(store: FakeStore) -> None:
    store.signal_bindings = [_signal_binding(mode="ON_CHANGE")]
    first = _signal_sample(12.5, "live-1", T0)
    result = await live_recording.record_live_managed_samples(None, tenant_id=TENANT, samples=[first])
    assert result == {"signal": 1, "model": 0}
    assert len(store.outbox_rows) == 1
    row = store.outbox_rows[0]
    assert row["physical_db"] == DB and row["physical_subtable"] == SUB
    assert row["ts"] == T0 and row["data_epoch"] == 1
    assert row["payload_json"]["value_f64"] == 12.5
    assert row["payload_json"]["quality"] == "GOOD"
    assert "event_key" in row["payload_json"]
    state_key = f"{DB}.{SUB}:value_f64"
    state = store.state_rows[state_key]
    assert json.loads(state["last_value_canon"]) == {"v": 12.5}
    assert state["last_quality"] == "GOOD" and state["sequence"] == 1
    assert state["last_identity"].startswith(live_recording._STATE_ENVELOPE_PREFIX)
    assert state["last_ts"] == T0

    # A fresh evaluator (new request/worker) hydrates durable state and suppresses a repeated value.
    second = _signal_sample(12.5, "live-2", T0 + timedelta(seconds=1), seq=2)
    assert await live_recording.record_live_managed_samples(None, tenant_id=TENANT, samples=[second]) == {
        "signal": 0, "model": 0,
    }
    assert len(store.outbox_rows) == 1

    third = _signal_sample(13.5, "live-3", T0 + timedelta(seconds=2), seq=3)
    assert await live_recording.record_live_managed_samples(None, tenant_id=TENANT, samples=[third]) == {
        "signal": 1, "model": 0,
    }
    assert len(store.outbox_rows) == 2
    assert store.outbox_rows[1]["payload_json"]["value_f64"] == 13.5
    assert json.loads(store.state_rows[state_key]["last_value_canon"]) == {"v": 13.5}
    assert store.state_rows[state_key]["sequence"] == 2

    # Quality transition on the same value writes; no reason field exists on the Live wire.
    bad = _signal_sample(13.5, "live-4", T0 + timedelta(seconds=3), seq=4, quality="BAD")
    assert await live_recording.record_live_managed_samples(None, tenant_id=TENANT, samples=[bad]) == {
        "signal": 1, "model": 0,
    }
    assert len(store.outbox_rows) == 3
    assert store.outbox_rows[2]["payload_json"]["quality"] == "BAD"
    assert store.state_rows[state_key]["last_quality"] == "BAD"


@pytest.mark.asyncio
async def test_direct_signal_interval_keeps_bucket_frontier_and_writes_one_row_per_bucket(store: FakeStore) -> None:
    store.signal_bindings = [_signal_binding(mode="INTERVAL")]
    key = f"{DB}.{SUB}:value_f64"
    first = _signal_sample(10.0, "interval-1", T0 + timedelta(seconds=1))
    assert await live_recording.record_live_managed_samples(None, tenant_id=TENANT, samples=[first]) == {
        "signal": 1, "model": 0,
    }
    assert len(store.outbox_rows) == 1
    assert store.outbox_rows[0]["ts"] == T0
    assert store.outbox_rows[0]["payload_json"]["value_f64"] == 10.0
    assert "bucket_idx" in store.state_rows[key]["last_identity"]

    # Same UTC bucket (new sample, fresh evaluator) must not create a duplicate row.
    same_bucket = _signal_sample(11.0, "interval-2", T0 + timedelta(seconds=3), seq=2)
    assert await live_recording.record_live_managed_samples(None, tenant_id=TENANT, samples=[same_bucket]) == {
        "signal": 0, "model": 0,
    }
    assert len(store.outbox_rows) == 1

    # Next bucket writes one actual sample row at the bucket timestamp.
    next_bucket = _signal_sample(12.0, "interval-3", T0 + timedelta(seconds=6), seq=3)
    assert await live_recording.record_live_managed_samples(None, tenant_id=TENANT, samples=[next_bucket]) == {
        "signal": 1, "model": 0,
    }
    assert len(store.outbox_rows) == 2
    assert store.outbox_rows[1]["ts"] == T0 + timedelta(seconds=5)
    assert store.outbox_rows[1]["payload_json"]["value_f64"] == 12.0
    assert store.state_rows[key]["sequence"] == 2


@pytest.mark.asyncio
async def test_paused_or_retired_direct_binding_never_records(store: FakeStore) -> None:
    store.signal_bindings = [_signal_binding(mode="ON_CHANGE", subtable_status="PAUSED")]
    sample = _signal_sample(1.0, "paused-1", T0)
    assert await live_recording.record_live_managed_samples(None, tenant_id=TENANT, samples=[sample]) == {
        "signal": 0, "model": 0,
    }
    assert store.outbox_rows == [] and store.state_rows == {}


@pytest.mark.asyncio
async def test_model_full_body_uses_model_recorder_with_revision_and_durable_bucket(store: FakeStore) -> None:
    store.model_bindings = [
        _model_binding("value_a", "a"),
        _model_binding("value_b", "b"),
        _model_binding("value_d", "d"),
    ]
    store.replica_models = [{"center_id": str(MODEL), "revision": 7}]
    body = {"source_timestamp": T0.isoformat(), "a": 1.0, "b": 2.0, "d": 3.0}
    sample = _model_sample(body, "model-1", T0 + timedelta(seconds=1))
    assert await live_recording.record_live_managed_samples(None, tenant_id=TENANT, samples=[sample]) == {
        "signal": 0, "model": 1,
    }
    assert len(store.outbox_rows) == 1
    row = store.outbox_rows[0]
    assert row["physical_db"] == DB and row["physical_subtable"] == "periodic_body_1"
    assert row["ts"] == T0
    payload = row["payload_json"]
    assert (payload["value_a"], payload["value_b"], payload["value_d"]) == (1.0, 2.0, 3.0)
    assert payload["model_ref"] == str(MODEL) and payload["model_revision"] == 7
    assert payload["time_basis"] == "MODEL_BODY" and "model_field_path" not in payload
    state_key = f"{DB}.periodic_body_1:interval"
    state = store.state_rows[state_key]
    assert state["last_identity"].startswith("bucket:")
    assert state["sequence"] == 1

    # Same UTC bucket: durable frontier suppresses a second row even with a fresh call.
    same_bucket = _model_sample(
        {"source_timestamp": T0.isoformat(), "a": 4.0, "b": 5.0, "d": 6.0},
        "model-2", T0 + timedelta(seconds=2),
    )
    assert await live_recording.record_live_managed_samples(None, tenant_id=TENANT, samples=[same_bucket]) == {
        "signal": 0, "model": 0,
    }
    assert len(store.outbox_rows) == 1

    # Next bucket: one atomic row with all bound fields from that same full body.
    next_bucket = _model_sample(
        {"source_timestamp": (T0 + timedelta(seconds=6)).isoformat(), "a": 7.0, "b": 8.0, "d": 9.0},
        "model-3", T0 + timedelta(seconds=6),
    )
    assert await live_recording.record_live_managed_samples(None, tenant_id=TENANT, samples=[next_bucket]) == {
        "signal": 0, "model": 1,
    }
    assert len(store.outbox_rows) == 2
    payload2 = store.outbox_rows[1]["payload_json"]
    assert store.outbox_rows[1]["ts"] == T0 + timedelta(seconds=5)
    assert (payload2["value_a"], payload2["value_b"], payload2["value_d"]) == (7.0, 8.0, 9.0)
    assert store.state_rows[state_key]["sequence"] == 2


def _live_sample() -> LiveSample:
    return LiveSample(
        source_kind="signal",
        source_id=str(UUID("66666666-6666-4666-8666-666666666666")),
        source_epoch=4,
        sample_seq=5,
        event_uid="sample-5",
        source_time=NOW,
        received_time=NOW,
        acquired_at=NOW - timedelta(milliseconds=20),
        value=12.5,
        quality="GOOD",
    )


def _current_replica_row(mapped_id: UUID, sample: LiveSample) -> dict:
    return {
        "mapped_source_id": mapped_id,
        "representation": "signal",
        "origin_installation_id": ORIGIN,
        "origin_tenant_id": ORIGIN_TENANT,
        "origin_epoch": sample.source_epoch,
        "edge_received_time": sample.received_time,
        "source_evidence_json": live_source_evidence(sample),
    }


@pytest.mark.asyncio
async def test_persist_live_latest_records_only_changed_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    mapped = uuid4()
    sample = _live_sample()
    recorded = AsyncMock(return_value={"signal": 1, "model": 0})
    monkeypatch.setattr(live_recording, "record_live_managed_samples", recorded)
    # Existing exact source version -> no write, no managed recording call.
    fetch_all = AsyncMock(side_effect=[[_current_replica_row(mapped, sample)]])
    execute = AsyncMock()
    monkeypatch.setattr(live_apply, "fetch_all", fetch_all)
    monkeypatch.setattr(live_apply, "execute", execute)
    assert await persist_live_latest(
        None, tenant_id=TENANT, origin_id=ORIGIN, origin_tenant_id=ORIGIN_TENANT,
        authorized=[(mapped, sample, "float64", "t/h")], received_at=NOW,
    ) == ()
    recorded.assert_not_awaited()

    # New sample -> recording hook runs exactly for the committed mapped row before NOTIFY.
    fetch_all = AsyncMock(side_effect=[[], [{"mapped_source_id": mapped, "representation": "signal"}]])
    execute = AsyncMock()
    monkeypatch.setattr(live_apply, "fetch_all", fetch_all)
    monkeypatch.setattr(live_apply, "execute", execute)
    assert await persist_live_latest(
        None, tenant_id=TENANT, origin_id=ORIGIN, origin_tenant_id=ORIGIN_TENANT,
        authorized=[(mapped, sample, "float64", "t/h")], received_at=NOW,
    ) == (mapped,)
    recorded.assert_awaited_once_with(
        None, tenant_id=TENANT, samples=[(mapped, sample, "float64", "t/h")],
    )
    assert execute.await_count == 1  # pg_notify queued after recording succeeded

    # A recording failure must propagate instead of committing a half-applied transaction.
    recorded.reset_mock()
    recorded.side_effect = RuntimeError("recording outbox failed")
    fetch_all = AsyncMock(side_effect=[[], [{"mapped_source_id": mapped, "representation": "signal"}]])
    execute = AsyncMock()
    monkeypatch.setattr(live_apply, "fetch_all", fetch_all)
    monkeypatch.setattr(live_apply, "execute", execute)
    with pytest.raises(RuntimeError, match="recording outbox failed"):
        await persist_live_latest(
            None, tenant_id=TENANT, origin_id=ORIGIN, origin_tenant_id=ORIGIN_TENANT,
            authorized=[(mapped, sample, "float64", "t/h")], received_at=NOW,
        )
    execute.assert_not_awaited()
