"""Focused tests for per-signal raw_inherit gating with global operational-history inheritance."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest

from _ingestion_fakes import LatestReference

from factorix.application.ingestion.catalog import TenantCatalog, raw_recording_enabled
from factorix.application.ingestion.pg_store import PgIngestionStore
from factorix.application.replication import capture
from factorix.domain.canonical import CanonicalObservation, CanonicalProvenance, derive_event_uid
from factorix.domain.quality import Origin, Quality
from factorix.modules.ingestion_worker import IngestionWorker
from factorix.modules.providers import RecordingDecision, RecordingMode
from factorix.modules.recording_policy import (
    DefaultRecordingPolicyEvaluator,
    ManagedBindingTarget,
    global_operational_recording_enabled,
)
from factorix.platform.broker import ConsumeOutcome
from factorix.platform.tdengine import BatchWriteResult, TDEngineHealth
from factorix_core.contracts.notify import Channel

TENANT = UUID("00000000-0000-0000-0000-000000000001")


def _now() -> datetime:
    return datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)


def _make_obs(
    *,
    tenant_id: UUID,
    signal_id: UUID,
    resource_id: UUID,
    connection_id: UUID,
    source_field_id: UUID,
    site_id: UUID,
    value: Any = 42.5,
    acquired_at: datetime | None = None,
    seq: int = 1,
) -> CanonicalObservation:
    acq = acquired_at or _now()
    return CanonicalObservation(
        event_uid=derive_event_uid(
            tenant_id=tenant_id,
            connection_id=connection_id,
            source_field_id=source_field_id,
            signal_id=signal_id,
            acquired_at=acq,
            sequence_or_key=f"raw-inherit-{seq}",
            data_epoch=1,
        ),
        tenant_id=tenant_id,
        site_id=site_id,
        connection_id=connection_id,
        acquisition_job_id=uuid4(),
        source_field_id=source_field_id,
        signal_id=signal_id,
        resource_id=resource_id,
        source_time=acq - timedelta(milliseconds=10),
        acquired_at=acq,
        value_type="float64",
        value=value,
        unit="°C",
        quality=Quality.GOOD,
        origin=Origin.LIVE,
        data_epoch=1,
        config_revision=1,
        source_sequence=seq,
        provenance=CanonicalProvenance(
            protocol="modbus_tcp",
            connection_id=connection_id,
            source_field_id=source_field_id,
            config_revision=1,
        ),
    )


def _binding(signal_id: UUID, resource_id: UUID, connection_id: UUID, source_field_id: UUID, site_id: UUID) -> dict[str, Any]:
    return {
        "signal_id": signal_id,
        "valid_from": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "valid_to": None,
        "resource_id": resource_id,
        "expected_interval_ms": 1000,
        "site_id": site_id,
        "connection_id": connection_id,
        "source_field_id": source_field_id,
        "nullable": False,
    }


def _managed_target(signal_id: UUID, resource_id: UUID) -> ManagedBindingTarget:
    dataset_id = uuid4()
    return ManagedBindingTarget(
        design_id=uuid4(),
        design_version_id=None,
        dataset_id=dataset_id,
        tag_dataset_id=str(dataset_id),
        dataset_key="qa_raw_inherit",
        design_status="RUNNING",
        dataset_status="RUNNING",
        registry_status="ACTIVE",
        semantics="MEASUREMENT",
        time_axis="acquired_at",
        td_database="qa_db",
        td_stable="qa_stable",
        td_subtable="qa_subtable",
        series_key=f"{dataset_id}:sig:{signal_id}",
        field_key="reading",
        value_type="float64",
        max_length=None,
        nullable=False,
        required=False,
        signal_id=signal_id,
        model_id=None,
        model_field_path=None,
        resource_id=resource_id,
        source_revision=1,
        transform_expr=None,
        transform_ast=None,
        mode=RecordingMode.EVERY_ACQUISITION,
        interval_ms=1000,
    )


class _FakePgStore:
    def __init__(self, catalog: TenantCatalog, *, pool: Any = None) -> None:
        self.catalog = catalog
        self._pool = pool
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

    async def fetch_latest_values(self, _tenant_id: UUID, signal_ids: list[UUID]) -> dict[UUID, dict[str, Any]]:
        return {sid: self.latest_values[sid] for sid in signal_ids if sid in self.latest_values}

    async def fetch_latest_states_for_eval(self, _tenant_id: UUID, _signal_ids: list[UUID]) -> dict[UUID, Any]:
        return {}

    async def write_quarantine(self, **kwargs: Any) -> None:
        self.quarantined.append(kwargs)

    async def write_audit(self, **kwargs: Any) -> None:
        self.audits.append(kwargs)

    async def commit_batch_metadata(self, **kwargs: Any) -> tuple[dict[UUID, dict[str, Any]], list[dict[str, Any]]]:
        self.commits.append(kwargs)
        return self.latest.apply(kwargs["latest_rows"], kwargs["prior_rows"]), []


class _FakeTDEngine:
    def __init__(self) -> None:
        self.ensured: list[UUID] = []
        self.writes: list[list[dict[str, Any]]] = []
        self.managed_batches: list[tuple[str, list[Any]]] = []

    async def ensure_operational_schema(self, tenant_id: UUID, **_kw: Any) -> str:
        self.ensured.append(tenant_id)
        return f"fx_t_{tenant_id.hex}"

    async def write_operational_observations(
        self, _tenant_id: UUID, records: list[dict[str, Any]], **_kw: Any
    ) -> BatchWriteResult:
        self.writes.append(list(records))
        return BatchWriteResult(succeeded_ids=tuple(str(r["event_uid"]) for r in records), failures=())

    async def write_batch(self, db_name: str, items: list[Any]) -> BatchWriteResult:
        self.managed_batches.append((db_name, list(items)))
        return BatchWriteResult(succeeded_ids=tuple(str(item.item_id) for item in items), failures=())

    async def health_probe(self) -> TDEngineHealth:
        return TDEngineHealth(reachable=True, server_version="3.4.3.9", edition="community")


class _CustomEvaluator:
    def __init__(self, allowed: bool) -> None:
        self.allowed = allowed
        self.write_operational = allowed

    def evaluate(self, _obs: CanonicalObservation, *, previous_live: Any = None) -> RecordingDecision:
        _ = previous_live
        return RecordingDecision(write_operational=self.allowed, update_live_activity=True)


def _install_capture_intent_stubs(monkeypatch: pytest.MonkeyPatch) -> list[list[Any]]:
    staged: list[list[Any]] = []

    async def fake_stage(_pool: Any, **kwargs: Any) -> list[tuple[str, str]]:
        staged.append(list(kwargs.get("intents") or []))
        return []

    async def fake_abort(_pool: Any, **_kwargs: Any) -> None:
        return None

    async def fake_renew(_pool: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(capture, "stage_capture_intents_in_pool", fake_stage)
    monkeypatch.setattr(capture, "abort_capture_intents_in_pool", fake_abort)
    monkeypatch.setattr(capture, "renew_capture_intent_leases_in_pool", fake_renew)
    return staged


def _capture_streams(outbox: dict[str, Any] | None) -> list[tuple[str, str]]:
    assert outbox is not None
    payload = {k: v for k, v in outbox.items() if k != "intent_context"}
    records = capture._build_ingestion_capture_records(**payload)
    return [(str(r["stream_kind"]), str(r["source_id"])) for r in records]


def _staged_stream_kinds(staged: list[list[Any]]) -> list[str]:
    return [str(record["stream_kind"]) for batch in staged for record, _probe in batch]


async def _ingest(worker: IngestionWorker, obs: CanonicalObservation) -> list[ConsumeOutcome]:
    return await worker.ingest_direct_bytes([(obs.to_json_bytes(), {}, obs.event_uid, False)])


@pytest.mark.asyncio
async def test_raw_inherit_false_skips_raw_write_and_signal_operational_capture_but_keeps_live_and_managed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tid, sid, rid, cid, fid, stid = (uuid4() for _ in range(6))
    target = _managed_target(sid, rid)
    cat = TenantCatalog(
        tenant_id=tid,
        bindings={sid: [_binding(sid, rid, cid, fid, stid)]},
        raw_inherit={sid: False},
        managed_targets_by_signal={sid: [target]},
        all_managed_targets=(target,),
    )
    pg = _FakePgStore(cat, pool=object())
    td = _FakeTDEngine()
    staged = _install_capture_intent_stubs(monkeypatch)
    worker = IngestionWorker(pg_store=pg, tdengine=td)  # type: ignore[arg-type]

    obs = _make_obs(tenant_id=tid, signal_id=sid, resource_id=rid, connection_id=cid, source_field_id=fid, site_id=stid, value=42.5)
    assert await _ingest(worker, obs) == [ConsumeOutcome.ACK]

    assert td.writes == []
    assert _staged_stream_kinds(staged) == ["signal_recorded"]
    assert len(td.managed_batches) == 1 and len(td.managed_batches[0][1]) == 1
    latest = pg.commits[-1]["latest_rows"]
    assert [(r["signal_id"], r["value"]) for r in latest] == [(sid, 42.5)]
    outbox = pg.commits[-1]["outbox_capture"]
    assert outbox is not None
    assert outbox["td_records"] == [] and outbox["calc_records"] == []
    assert len(outbox["managed_writes"]) == 1
    streams = _capture_streams(outbox)
    assert ("signal_operational", str(sid)) not in streams
    assert ("latest_signal", str(sid)) in streams
    assert ("signal_recorded", str(sid)) in streams


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_inherit", ["missing", "empty", "explicit_true"])
async def test_raw_inherit_defaults_true_when_absent_or_explicit(
    monkeypatch: pytest.MonkeyPatch, raw_inherit: str
) -> None:
    tid, sid, rid, cid, fid, stid = (uuid4() for _ in range(6))
    mapping = {sid: True} if raw_inherit == "explicit_true" else {}
    cat = TenantCatalog(
        tenant_id=tid,
        bindings={sid: [_binding(sid, rid, cid, fid, stid)]},
        raw_inherit=mapping,
    )
    pg = _FakePgStore(cat, pool=object())
    td = _FakeTDEngine()
    _install_capture_intent_stubs(monkeypatch)
    worker = IngestionWorker(pg_store=pg, tdengine=td)  # type: ignore[arg-type]

    obs = _make_obs(tenant_id=tid, signal_id=sid, resource_id=rid, connection_id=cid, source_field_id=fid, site_id=stid, value=7.0)
    assert await _ingest(worker, obs) == [ConsumeOutcome.ACK]
    assert [r["event_uid"] for r in td.writes[0]] == [obs.event_uid]
    outbox = pg.commits[-1]["outbox_capture"]
    assert [r["event_uid"] for r in outbox["td_records"]] == [obs.event_uid]
    assert ("signal_operational", str(sid)) in _capture_streams(outbox)


def test_raw_recording_enabled_helper_respects_false_and_defaults_true() -> None:
    sid, other = uuid4(), uuid4()
    cat = TenantCatalog(tenant_id=TENANT, raw_inherit={sid: False, other: True})
    assert raw_recording_enabled(cat, sid) is False
    assert raw_recording_enabled(cat, other) is True
    assert raw_recording_enabled(cat, uuid4()) is True
    assert raw_recording_enabled(TenantCatalog(tenant_id=TENANT), sid) is True


@pytest.mark.asyncio
async def test_global_raw_off_overrides_per_signal_inherit_and_keeps_formula_live_and_managed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tid, rid, cid, fid, stid = (uuid4() for _ in range(5))
    s0, s1, formula = uuid4(), uuid4(), uuid4()
    target = _managed_target(s1, rid)
    cat = TenantCatalog(
        tenant_id=tid,
        bindings={s0: [_binding(s0, rid, cid, fid, stid)]},
        raw_inherit={s0: True, s1: True},
        formula_inputs={s0},
        formulas_by_dep={
            s0: [{
                "dependency_signal_id": s0, "formula_id": formula, "output_id": s1,
                "expression_source": "x * 2", "revision": 1, "resource_id": rid,
                "data_type": "float64", "unit": "°C", "expected_interval_ms": 1000, "site_id": stid,
            }]
        },
        formula_aliases={formula: [{"formula_id": formula, "variable_alias": "x", "dependency_signal_id": s0}]},
        managed_targets_by_signal={s1: [target]},
        all_managed_targets=(target,),
    )
    pg = _FakePgStore(cat, pool=object())
    td = _FakeTDEngine()
    staged = _install_capture_intent_stubs(monkeypatch)
    evaluator = DefaultRecordingPolicyEvaluator(write_operational=False)
    worker = IngestionWorker(pg_store=pg, tdengine=td, recording_evaluator=evaluator)  # type: ignore[arg-type]

    obs = _make_obs(tenant_id=tid, signal_id=s0, resource_id=rid, connection_id=cid, source_field_id=fid, site_id=stid, value=5.0)
    assert await _ingest(worker, obs) == [ConsumeOutcome.ACK]

    assert td.writes == []
    assert _staged_stream_kinds(staged) == ["signal_recorded"]
    latest = {r["signal_id"]: r["value"] for r in pg.commits[-1]["latest_rows"]}
    assert latest == {s0: 5.0, s1: 10.0}
    assert len(td.managed_batches) == 1 and len(td.managed_batches[0][1]) == 1
    outbox = pg.commits[-1]["outbox_capture"]
    assert outbox["td_records"] == [] and outbox["calc_records"] == []
    streams = _capture_streams(outbox)
    assert ("signal_operational", str(s0)) not in streams and ("signal_operational", str(s1)) not in streams
    assert ("latest_signal", str(s0)) in streams and ("latest_signal", str(s1)) in streams
    assert ("signal_recorded", str(s1)) in streams


@pytest.mark.asyncio
async def test_formula_raw_inherit_false_keeps_computed_latest_cascade_and_managed_without_raw_capture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tid, rid, cid, fid, stid = (uuid4() for _ in range(5))
    s0, s1, s2 = uuid4(), uuid4(), uuid4()
    f0, f1 = uuid4(), uuid4()
    target = _managed_target(s1, rid)
    cat = TenantCatalog(
        tenant_id=tid,
        bindings={s0: [_binding(s0, rid, cid, fid, stid)]},
        raw_inherit={s0: True, s1: False, s2: True},
        formula_inputs={s0, s1},
        formulas_by_dep={
            s0: [{
                "dependency_signal_id": s0, "formula_id": f0, "output_id": s1,
                "expression_source": "x * 2", "revision": 1, "resource_id": rid,
                "data_type": "float64", "unit": "°C", "expected_interval_ms": 1000, "site_id": stid,
            }],
            s1: [{
                "dependency_signal_id": s1, "formula_id": f1, "output_id": s2,
                "expression_source": "x + 1", "revision": 1, "resource_id": rid,
                "data_type": "float64", "unit": "°C", "expected_interval_ms": 1000, "site_id": stid,
            }],
        },
        formula_aliases={
            f0: [{"formula_id": f0, "variable_alias": "x", "dependency_signal_id": s0}],
            f1: [{"formula_id": f1, "variable_alias": "x", "dependency_signal_id": s1}],
        },
        managed_targets_by_signal={s1: [target]},
        all_managed_targets=(target,),
    )
    pg = _FakePgStore(cat, pool=object())
    td = _FakeTDEngine()
    _install_capture_intent_stubs(monkeypatch)
    worker = IngestionWorker(pg_store=pg, tdengine=td)  # type: ignore[arg-type]

    obs = _make_obs(tenant_id=tid, signal_id=s0, resource_id=rid, connection_id=cid, source_field_id=fid, site_id=stid, value=3.0)
    assert await _ingest(worker, obs) == [ConsumeOutcome.ACK]

    # Source raw s0 is written; computed s1 is raw-off; cascade s2 raw is written.
    assert [[r["signal_id"] for r in batch] for batch in td.writes] == [[s0], [s2]]
    assert td.writes[1][0]["value"] == 7.0
    latest = {r["signal_id"]: r["value"] for r in pg.commits[-1]["latest_rows"]}
    assert latest == {s0: 3.0, s1: 6.0, s2: 7.0}
    assert len(td.managed_batches) == 1 and len(td.managed_batches[0][1]) == 1
    outbox = pg.commits[-1]["outbox_capture"]
    assert [r["signal_id"] for r in outbox["td_records"]] == [s0]
    assert [r["signal_id"] for r in outbox["calc_records"]] == [s2]
    streams = _capture_streams(outbox)
    assert ("signal_operational", str(s0)) in streams
    assert ("signal_operational", str(s1)) not in streams
    assert ("signal_operational", str(s2)) in streams
    assert ("signal_recorded", str(s1)) in streams
    assert all(("latest_signal", str(sid)) in streams for sid in (s0, s1, s2))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("evaluator_allowed", "raw_inherit", "expect_raw"),
    [(True, False, False), (False, True, False), (True, True, True)],
)
async def test_custom_evaluator_decision_still_intersects_raw_inherit(
    monkeypatch: pytest.MonkeyPatch, evaluator_allowed: bool, raw_inherit: bool, expect_raw: bool
) -> None:
    tid, sid, rid, cid, fid, stid = (uuid4() for _ in range(6))
    cat = TenantCatalog(
        tenant_id=tid,
        bindings={sid: [_binding(sid, rid, cid, fid, stid)]},
        raw_inherit={sid: raw_inherit},
    )
    pg = _FakePgStore(cat)
    td = _FakeTDEngine()
    worker = IngestionWorker(
        pg_store=pg, tdengine=td, recording_evaluator=_CustomEvaluator(evaluator_allowed)  # type: ignore[arg-type]
    )
    obs = _make_obs(tenant_id=tid, signal_id=sid, resource_id=rid, connection_id=cid, source_field_id=fid, site_id=stid, value=1.0)
    assert await _ingest(worker, obs) == [ConsumeOutcome.ACK]
    assert (len(td.writes) == 1) is expect_raw
    latest = pg.commits[-1]["latest_rows"]
    assert [r["signal_id"] for r in latest] == [sid]


@pytest.mark.parametrize("value", ["false", "FALSE", "0", "no", " no "])
def test_global_operational_recording_enabled_respects_explicit_off_in_test_env(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("FACTORIX_ENVIRONMENT", "test")
    monkeypatch.setenv("FACTORIX_RECORD_OPERATIONAL", value)
    assert global_operational_recording_enabled() is False
    assert DefaultRecordingPolicyEvaluator().write_operational is False

    monkeypatch.setenv("FACTORIX_RECORD_OPERATIONAL", "true")
    assert global_operational_recording_enabled() is True
    assert DefaultRecordingPolicyEvaluator().write_operational is True


@pytest.mark.asyncio
async def test_custom_evaluator_cannot_override_global_raw_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTORIX_ENVIRONMENT", "test")
    monkeypatch.setenv("FACTORIX_RECORD_OPERATIONAL", "false")
    tid, sid, rid, cid, fid, stid = (uuid4() for _ in range(6))
    cat = TenantCatalog(
        tenant_id=tid,
        bindings={sid: [_binding(sid, rid, cid, fid, stid)]},
        raw_inherit={sid: True},
    )
    pg = _FakePgStore(cat, pool=object())
    td = _FakeTDEngine()
    worker = IngestionWorker(
        pg_store=pg, tdengine=td, recording_evaluator=_CustomEvaluator(True)  # type: ignore[arg-type]
    )
    obs = _make_obs(tenant_id=tid, signal_id=sid, resource_id=rid, connection_id=cid, source_field_id=fid, site_id=stid, value=1.0)
    assert await _ingest(worker, obs) == [ConsumeOutcome.ACK]
    assert td.writes == []
    assert [(r["signal_id"], r["value"]) for r in pg.commits[-1]["latest_rows"]] == [(sid, 1.0)]
    outbox = pg.commits[-1]["outbox_capture"]
    assert outbox["td_records"] == [] and outbox["calc_records"] == []
    assert ("signal_operational", str(sid)) not in _capture_streams(outbox)


@pytest.mark.asyncio
async def test_formula_custom_evaluator_cannot_override_global_raw_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTORIX_ENVIRONMENT", "test")
    monkeypatch.setenv("FACTORIX_RECORD_OPERATIONAL", "false")
    tid, rid, cid, fid, stid = (uuid4() for _ in range(5))
    s0, s1, formula = uuid4(), uuid4(), uuid4()
    cat = TenantCatalog(
        tenant_id=tid,
        bindings={s0: [_binding(s0, rid, cid, fid, stid)]},
        raw_inherit={s0: True, s1: True},
        formula_inputs={s0},
        formulas_by_dep={
            s0: [{
                "dependency_signal_id": s0, "formula_id": formula, "output_id": s1,
                "expression_source": "x * 2", "revision": 1, "resource_id": rid,
                "data_type": "float64", "unit": "°C", "expected_interval_ms": 1000, "site_id": stid,
            }]
        },
        formula_aliases={formula: [{"formula_id": formula, "variable_alias": "x", "dependency_signal_id": s0}]},
    )
    pg = _FakePgStore(cat, pool=object())
    td = _FakeTDEngine()
    worker = IngestionWorker(
        pg_store=pg, tdengine=td, recording_evaluator=_CustomEvaluator(True)  # type: ignore[arg-type]
    )
    obs = _make_obs(tenant_id=tid, signal_id=s0, resource_id=rid, connection_id=cid, source_field_id=fid, site_id=stid, value=5.0)
    assert await _ingest(worker, obs) == [ConsumeOutcome.ACK]
    assert td.writes == []
    latest = {r["signal_id"]: r["value"] for r in pg.commits[-1]["latest_rows"]}
    assert latest == {s0: 5.0, s1: 10.0}
    outbox = pg.commits[-1]["outbox_capture"]
    assert outbox["td_records"] == [] and outbox["calc_records"] == []
    streams = _capture_streams(outbox)
    assert ("signal_operational", str(s0)) not in streams and ("signal_operational", str(s1)) not in streams
    assert ("latest_signal", str(s0)) in streams and ("latest_signal", str(s1)) in streams


@pytest.mark.asyncio
async def test_default_evaluator_global_env_off_blocks_raw_but_keeps_formula_live_and_managed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FACTORIX_ENVIRONMENT", "test")
    monkeypatch.setenv("FACTORIX_RECORD_OPERATIONAL", "false")
    tid, rid, cid, fid, stid = (uuid4() for _ in range(5))
    s0, s1, formula = uuid4(), uuid4(), uuid4()
    target = _managed_target(s1, rid)
    cat = TenantCatalog(
        tenant_id=tid,
        bindings={s0: [_binding(s0, rid, cid, fid, stid)]},
        raw_inherit={s0: True, s1: True},
        formula_inputs={s0},
        formulas_by_dep={
            s0: [{
                "dependency_signal_id": s0, "formula_id": formula, "output_id": s1,
                "expression_source": "x * 2", "revision": 1, "resource_id": rid,
                "data_type": "float64", "unit": "°C", "expected_interval_ms": 1000, "site_id": stid,
            }]
        },
        formula_aliases={formula: [{"formula_id": formula, "variable_alias": "x", "dependency_signal_id": s0}]},
        managed_targets_by_signal={s1: [target]},
        all_managed_targets=(target,),
    )
    pg = _FakePgStore(cat, pool=object())
    td = _FakeTDEngine()
    staged = _install_capture_intent_stubs(monkeypatch)
    worker = IngestionWorker(pg_store=pg, tdengine=td)  # type: ignore[arg-type]
    assert worker.recording_evaluator.write_operational is False

    obs = _make_obs(tenant_id=tid, signal_id=s0, resource_id=rid, connection_id=cid, source_field_id=fid, site_id=stid, value=5.0)
    assert await _ingest(worker, obs) == [ConsumeOutcome.ACK]
    assert td.writes == []
    assert _staged_stream_kinds(staged) == ["signal_recorded"]
    latest = {r["signal_id"]: r["value"] for r in pg.commits[-1]["latest_rows"]}
    assert latest == {s0: 5.0, s1: 10.0}
    assert len(td.managed_batches) == 1 and len(td.managed_batches[0][1]) == 1
    outbox = pg.commits[-1]["outbox_capture"]
    assert outbox["td_records"] == [] and outbox["calc_records"] == []
    streams = _capture_streams(outbox)
    assert ("signal_operational", str(s0)) not in streams and ("signal_operational", str(s1)) not in streams
    assert ("latest_signal", str(s0)) in streams and ("latest_signal", str(s1)) in streams
    assert ("signal_recorded", str(s1)) in streams


@pytest.mark.asyncio
async def test_catalog_load_reads_raw_inherit_and_defaults_missing_to_true() -> None:
    sid_false, sid_default, dep_false, dep_true, out_false, out_true = (uuid4() for _ in range(6))

    class _FakeConn:
        def __init__(self) -> None:
            self.queries: list[str] = []

        def transaction(self, **_kw: Any) -> "_FakeConn":
            return self

        async def __aenter__(self) -> "_FakeConn":
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def fetchrow(self, _sql: str, *_args: Any) -> dict[str, Any]:
            return {"active_epoch": 1, "lifecycle_state": "ACTIVE"}

        async def fetch(self, sql: str, *_args: Any) -> list[dict[str, Any]]:
            if "FROM signal_bindings b" in sql:
                self.queries.append(sql)
                return [
                    {"signal_id": sid_false, "raw_inherit": False},
                    {"signal_id": sid_default},
                ]
            if "JOIN formula_definitions f" in sql:
                self.queries.append(sql)
                return [
                    {
                        "dependency_signal_id": dep_false, "formula_id": uuid4(), "output_id": out_false,
                        "expression_source": "x", "revision": 1, "resource_id": uuid4(),
                        "data_type": "float64", "unit": None, "expected_interval_ms": 1000,
                        "site_id": None, "raw_inherit": False,
                    },
                    {
                        "dependency_signal_id": dep_true, "formula_id": uuid4(), "output_id": out_true,
                        "expression_source": "x", "revision": 1, "resource_id": uuid4(),
                        "data_type": "float64", "unit": None, "expected_interval_ms": 1000,
                        "site_id": None,
                    },
                ]
            return []

    class _FakePool:
        def __init__(self, conn: _FakeConn) -> None:
            self.conn = conn

        def acquire(self) -> _FakeConn:
            return self.conn

    conn = _FakeConn()
    store = PgIngestionStore("postgresql://unused@localhost/unused")
    store._pool = _FakePool(conn)  # type: ignore[assignment]
    cat = await store.load_tenant_catalog(TENANT)

    assert cat.raw_inherit[sid_false] is False
    assert cat.raw_inherit[sid_default] is True
    assert cat.raw_inherit[out_false] is False
    assert cat.raw_inherit[out_true] is True
    assert raw_recording_enabled(cat, sid_false) is False
    assert raw_recording_enabled(cat, sid_default) is True
    assert any("raw_inherit" in q for q in conn.queries)


@pytest.mark.asyncio
async def test_config_notify_reloads_raw_policy_and_does_not_backfill_raw_off_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tid, sid, rid, cid, fid, stid = (uuid4() for _ in range(6))
    cat = TenantCatalog(
        tenant_id=tid,
        bindings={sid: [_binding(sid, rid, cid, fid, stid)]},
        raw_inherit={sid: True},
    )
    pg = _FakePgStore(cat, pool=object())
    td = _FakeTDEngine()
    _install_capture_intent_stubs(monkeypatch)
    worker = IngestionWorker(pg_store=pg, tdengine=td)  # type: ignore[arg-type]

    t0 = _now()
    first = _make_obs(tenant_id=tid, signal_id=sid, resource_id=rid, connection_id=cid, source_field_id=fid, site_id=stid, value=1.0, acquired_at=t0, seq=1)
    assert await _ingest(worker, first) == [ConsumeOutcome.ACK]
    assert [r["value"] for r in td.writes[0]] == [1.0]

    cat.raw_inherit[sid] = False
    worker._on_pg_notify(None, 0, Channel.CONFIG_CHANGED.value, json.dumps({"tenant_id": str(tid)}))
    second = _make_obs(tenant_id=tid, signal_id=sid, resource_id=rid, connection_id=cid, source_field_id=fid, site_id=stid, value=2.0, acquired_at=t0 + timedelta(seconds=1), seq=2)
    assert await _ingest(worker, second) == [ConsumeOutcome.ACK]
    assert len(td.writes) == 1
    assert [(r["signal_id"], r["value"]) for r in pg.commits[-1]["latest_rows"]] == [(sid, 2.0)]

    cat.raw_inherit[sid] = True
    worker._on_pg_notify(None, 0, Channel.CONFIG_CHANGED.value, json.dumps({"tenant_id": str(tid)}))
    third = _make_obs(tenant_id=tid, signal_id=sid, resource_id=rid, connection_id=cid, source_field_id=fid, site_id=stid, value=3.0, acquired_at=t0 + timedelta(seconds=2), seq=3)
    assert await _ingest(worker, third) == [ConsumeOutcome.ACK]
    assert [[r["value"] for r in batch] for batch in td.writes] == [[1.0], [3.0]]
    assert [(r["signal_id"], r["value"]) for r in pg.commits[-1]["latest_rows"]] == [(sid, 3.0)]
