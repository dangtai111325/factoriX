"""W08 follow-up: periodic same-body Data Model fields via the model recorder.

Covers coherent same-model/body validation with atomic row assembly (INTERVAL + ATOMIC_EVENT),
persisted interval/row-assembly configuration, the durable bucket frontier in storage_field_state,
one atomic PlannedRecord / outbox row per UTC bucket with all bound fields from the same body,
and the unchanged direct Signal periodic path.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest

from factorix.modules import storage_model_recorder as REC
from factorix.modules import storage_bindings as SB
from factorix.modules import storage_objects as SO
from factorix.modules import storage_revisions as SR
from factorix.platform.tdengine import to_td_timestamp_us

TENANT = UUID("9ed2d4e8-1f0c-46f9-a9e0-d25a18492265")
DB = f"fx_t_{TENANT.hex}"
STABLE = "st_model_periodic"
MODEL = uuid4()
MODEL2 = uuid4()
SIGNAL = uuid4()
T0 = datetime(2026, 11, 18, 1, 0, tzinfo=timezone.utc)
BUCKET0 = to_td_timestamp_us(T0) // 5_000_000

MODEL_SPEC = {
    "version": 2,
    "root": {"type": "object", "children": [
        {"type": "field", "key": "a", "mode": "mapping", "ref": {"signal_id": str(uuid4())}, "value_type": "float"},
        {"type": "field", "key": "b", "mode": "mapping", "ref": {"signal_id": str(uuid4())}, "value_type": "float"},
        {"type": "field", "key": "d", "mode": "mapping", "ref": {"signal_id": str(uuid4())}, "value_type": "float"},
    ]},
}


class FakeDb:
    def __init__(self) -> None:
        self.executed: list[tuple[str, dict[str, Any]]] = []
        self.objects: list[dict[str, Any]] = []
        self.ops: dict[str, dict[str, Any]] = {}

    async def fetch_one(self, _s: Any, sql: str, p: dict[str, Any]) -> dict[str, Any] | None:
        low = " ".join(sql.lower().split())
        if "from storage_object_drafts" in low:
            return None
        if "from storage_operations" in low:
            for op in self.ops.values():
                if op["idempotency_key"] == p["key"]:
                    return op
            return None
        if low.startswith("insert into storage_objects"):
            self.objects.append(dict(p))
            return {"id": p["id"]}
        if "from storage_objects" in low:
            return None
        if "from signal_definitions" in low:
            return {"id": SIGNAL, "key": "direct_signal", "data_type": "float64", "unit": None}
        return None

    async def fetch_all(self, _s: Any, sql: str, p: dict[str, Any]) -> list[dict[str, Any]]:
        low = " ".join(sql.lower().split())
        if "from output_groups" in low:
            return [
                {"id": mid, "display_name": f"Model {i}", "kind": "STATE", "version": 3,
                 "spec_json": MODEL_SPEC, "resource_id": None}
                for i, mid in enumerate((MODEL, MODEL2), start=1)
            ]
        return []

    async def execute(self, _s: Any, sql: str, p: dict[str, Any]) -> None:
        low = " ".join(sql.lower().split())
        self.executed.append((low, p))
        if low.startswith("insert into storage_operations"):
            self.ops[str(p["id"])] = {"id": p["id"], "status": "PREPARING", "idempotency_key": p["key"]}


class FakeSession:
    async def commit(self) -> None:
        pass

    async def rollback(self) -> None:
        pass


class FakeTd:
    def __init__(self) -> None:
        self.sql: list[str] = []
        self.tables: set[str] = set()

    async def query_rows(self, sql: str) -> list[dict[str, Any]]:
        if sql.startswith("DESCRIBE"):
            return [
                {"field": "ts", "type": "TIMESTAMP", "length": 8, "note": ""},
                {"field": "value_a", "type": "DOUBLE", "length": 8, "note": ""},
                {"field": "value_b", "type": "DOUBLE", "length": 8, "note": ""},
                {"field": "value_d", "type": "DOUBLE", "length": 8, "note": ""},
                {"field": "machine_ref", "type": "VARCHAR", "length": 36, "note": "TAG"},
            ]
        m = re.search(r"table_name = '([A-Za-z0-9_]+)'", sql)
        name = m.group(1) if m else ""
        if "ins_tags" in sql:
            return [{"tag_name": "machine_ref", "tag_value": "m-1"}]
        if "ins_tables" in sql and "stable_name" in sql and name in self.tables:
            return [{"table_name": name, "stable_name": STABLE}]
        return []

    async def execute_sql(self, sql: str) -> int:
        self.sql.append(sql)
        m = re.match(r"CREATE TABLE `[^`]+`\.`([^`]+)`", sql)
        if m:
            self.tables.add(m.group(1))
        return 0


@pytest.fixture
def fakedb(monkeypatch: pytest.MonkeyPatch) -> FakeDb:
    db = FakeDb()
    for mod in (SR, SB):
        monkeypatch.setattr(mod, "fetch_one", db.fetch_one, raising=False)
        monkeypatch.setattr(mod, "fetch_all", db.fetch_all, raising=False)
    monkeypatch.setattr(SR, "execute", db.execute)
    return db


def _model_binding(column: str, path: str, model_id: UUID = MODEL) -> dict[str, Any]:
    return {"source_kind": "model_field", "model_id": str(model_id), "field_path": path, "column_name": column}


def _model_spec(**over: Any) -> dict[str, Any]:
    spec = {
        "database": DB,
        "stable": STABLE,
        "name": "periodic_body_1",
        "tag_values": [{"name": "machine_ref", "value": "m-1"}],
        "bindings": [
            _model_binding("value_a", "a"),
            _model_binding("value_b", "b"),
            _model_binding("value_d", "d"),
        ],
        "recording": {"mode": "INTERVAL", "row_assembly": "ATOMIC_EVENT", "interval_ms": 5000,
                      "start_recording": False},
    }
    spec.update(over)
    return spec


async def _resolve_errors(service: SR.StorageRevisionService, spec: dict[str, Any]) -> list[dict[str, Any]]:
    sub = SR.subtable_spec_from(spec)
    cols, _tags = await service.describe(DB, STABLE)
    try:
        await service.resolve_bindings(FakeSession(), TENANT, sub, cols, spec)
    except SO.StorageObjectError as exc:
        return list(getattr(exc, "field_errors", []) or [])
    return []


@pytest.mark.asyncio
async def test_validate_accepts_coherent_atomic_model_interval_and_direct_signal(fakedb: FakeDb) -> None:
    service = SR.StorageRevisionService(FakeTd())
    spec = _model_spec()
    assert await _resolve_errors(service, spec) == []
    assert SR.recording_from(spec)["row_assembly"] == "ATOMIC_EVENT"

    # Omitted assembly still normalizes to atomic when all bindings are fields of one model.
    inferred = _model_spec(recording={"mode": "INTERVAL", "interval_ms": 5000, "start_recording": False})
    assert SR.recording_from(inferred)["row_assembly"] == "ATOMIC_EVENT"
    assert await _resolve_errors(service, inferred) == []

    # Direct Signal periodic recording remains INDEPENDENT_EVENTS and stays accepted.
    signal_spec = _model_spec(
        bindings=[{"source_kind": "signal", "signal_id": str(SIGNAL), "column_name": "value_a"}],
        recording={"mode": "INTERVAL", "row_assembly": "INDEPENDENT_EVENTS", "interval_ms": 5000},
    )
    assert await _resolve_errors(service, signal_spec) == []


@pytest.mark.asyncio
async def test_validate_rejects_incoherent_model_interval_configurations(fakedb: FakeDb) -> None:
    service = SR.StorageRevisionService(FakeTd())

    independent = _model_spec(recording={"mode": "INTERVAL", "row_assembly": "INDEPENDENT_EVENTS", "interval_ms": 5000})
    errors = await _resolve_errors(service, independent)
    assert any(e["code"] == "INTERVAL_ASSEMBLY" for e in errors), errors

    mixed_models = _model_spec(bindings=[
        _model_binding("value_a", "a", MODEL),
        _model_binding("value_b", "b", MODEL2),
    ])
    errors = await _resolve_errors(service, mixed_models)
    assert any(e["code"] == "ATOMIC_EVENT_SOURCE" for e in errors), errors

    mixed_kinds = _model_spec(bindings=[
        {"source_kind": "signal", "signal_id": str(SIGNAL), "column_name": "value_a"},
        _model_binding("value_b", "b"),
    ])
    errors = await _resolve_errors(service, mixed_kinds)
    assert any(e["code"] == "INTERVAL_SOURCE" for e in errors), errors


@pytest.mark.asyncio
async def test_publish_persists_atomic_model_interval_configuration(fakedb: FakeDb) -> None:
    td = FakeTd()
    service = SR.StorageRevisionService(td)
    spec = _model_spec()
    draft = await service.create_draft(FakeSession(), TENANT, None, {"kind": "subtable", "spec": spec})
    res = await service.publish_draft(FakeSession(), TENANT, UUID(draft["id"]), None)
    assert res["status"] == "APPLIED" and res["verification"]["read_back_ok"] is True
    stored = json.loads(fakedb.objects[0]["recording"])
    assert stored["mode"] == "INTERVAL" and stored["row_assembly"] == "ATOMIC_EVENT"
    assert stored["interval_ms"] == 5000
    bindings = [p for sql, p in fakedb.executed if sql.startswith("insert into storage_bindings")]
    assert len(bindings) == 3
    for b in bindings:
        cfg = json.loads(b["cfg"])
        assert b["kind"] == "model_field" and b["row_pol"] == "ATOMIC_EVENT"
        assert cfg["mode"] == "INTERVAL" and cfg["interval_ms"] == 5000


def _periodic_rows(assembly: str = "ATOMIC_EVENT", model_ids: tuple[UUID, UUID, UUID] = (MODEL, MODEL, MODEL)):
    rows = []
    for column, path, mid in zip(("value_a", "value_b", "value_d"), ("a", "b", "d"), model_ids):
        rows.append({
            "id": uuid4(), "physical_db": DB, "physical_subtable": "periodic_body_1",
            "target_column": column, "model_id": mid, "model_field_path": path,
            "row_assembly_policy": assembly,
            "policy_config_json": {"mode": "INTERVAL", "interval_ms": 5000},
            "recording_json": {"mode": "INTERVAL", "row_assembly": assembly, "interval_ms": 5000},
            "parent_name": STABLE, "source_data_type": "DOUBLE",
        })
    return REC.targets_from_rows(rows)


def _model_result(a: float, b: float, d: float, at: datetime, body_ts: datetime | None = None) -> REC.ModelResult:
    ts = body_ts or at
    body = {"source_timestamp": ts.isoformat(), "a": a, "b": b, "d": d}
    return REC.ModelResult(str(MODEL), 3, at, body, {p: ("GOOD", None) for p in ("a", "b", "d")})


def _run_plan(targets, results, epoch: int = 1, states: dict[str, REC.FieldState] | None = None):
    state_map = states if states is not None else {}
    out: list[REC.PlannedRecord] = []
    new_states: dict[str, REC.FieldState] = {}
    for result in results:
        recs, new = REC.plan_records(str(TENANT), epoch, [result], targets, state_map)
        state_map.update(new)
        new_states.update(new)
        out.extend(recs)
    return out, new_states


def test_targets_from_rows_parses_interval_and_coherence() -> None:
    targets = _periodic_rows()
    target = targets[str(MODEL)][0]
    assert target.mode == "INTERVAL" and target.row_assembly == "ATOMIC_EVENT"
    assert target.interval_ms == 5000 and target.atomic_model_id == str(MODEL)
    incoherent = _periodic_rows(model_ids=(MODEL, MODEL, MODEL2))
    assert incoherent[str(MODEL)][0].atomic_model_id is None


def test_plan_records_atomic_periodic_same_body_fields_per_utc_bucket() -> None:
    targets = _periodic_rows()
    results = [
        _model_result(1, 10, 100, T0 + timedelta(seconds=1)),   # bucket 0 -> row
        _model_result(2, 20, 200, T0 + timedelta(seconds=4)),   # same bucket -> skipped
        _model_result(3, 30, 300, T0 + timedelta(seconds=6)),   # bucket 1 -> row
        _model_result(4, 40, 400, T0 + timedelta(seconds=8)),   # same bucket -> skipped
        _model_result(5, 50, 500, T0 + timedelta(seconds=11)),  # bucket 2 -> row
    ]
    written, new_states = _run_plan(targets, results)
    assert [(r.columns["value_a"], r.columns["value_b"], r.columns["value_d"]) for r in written] == [
        (1, 10, 100), (3, 30, 300), (5, 50, 500),
    ]
    assert [r.ts for r in written] == [T0, T0 + timedelta(seconds=5), T0 + timedelta(seconds=10)]
    assert all({"value_a", "value_b", "value_d"} <= set(r.columns) for r in written)
    assert all("model_field_path" not in r.columns and r.columns["time_basis"] == "MODEL_BODY" for r in written)
    assert len({r.event_key for r in written}) == 3
    state = new_states[f"{DB}.periodic_body_1:interval"]
    assert state.last_identity == f"bucket:{BUCKET0 + 2}" and state.sequence == 3
    assert "value_a" in (state.last_value_json or "") and state.last_quality == "GOOD"

    # Durable state survives an engine restart: same bucket is suppressed, the next bucket writes.
    state_map = dict(new_states)
    recs, _ = REC.plan_records(
        str(TENANT), 1, [_model_result(9, 90, 900, T0 + timedelta(seconds=12))], targets, state_map,
    )
    assert recs == []
    recs, new = REC.plan_records(
        str(TENANT), 1, [_model_result(6, 60, 600, T0 + timedelta(seconds=16))], targets, state_map,
    )
    assert len(recs) == 1 and recs[0].ts == T0 + timedelta(seconds=15)
    assert (recs[0].columns["value_a"], recs[0].columns["value_b"], recs[0].columns["value_d"]) == (6, 60, 600)
    assert new[f"{DB}.periodic_body_1:interval"].sequence == 4

    # A new epoch resets the bucket frontier and writes a fresh baseline.
    epoch2, _ = REC.plan_records(
        str(TENANT), 2, [_model_result(7, 70, 700, T0 + timedelta(seconds=16))], targets, state_map,
    )
    assert len(epoch2) == 1 and epoch2[0].data_epoch == 2 and epoch2[0].columns["value_a"] == 7


def test_plan_records_skips_incoherent_periodic_model_targets() -> None:
    result = _model_result(1, 10, 100, T0 + timedelta(seconds=1))
    independent, _ = _run_plan(_periodic_rows(assembly="INDEPENDENT_EVENTS"), [result])
    assert independent == []
    mixed, _ = _run_plan(_periodic_rows(model_ids=(MODEL, MODEL, MODEL2)), [result])
    assert mixed == []


@pytest.mark.asyncio
async def test_capture_model_interval_writes_one_atomic_outbox_row_and_state_key(monkeypatch: pytest.MonkeyPatch) -> None:
    targets = _periodic_rows()
    executed: list[tuple[str, dict[str, Any]]] = []

    async def fake_targets(_session: Any, _tenant: UUID) -> dict[str, list[REC.RecordingTarget]]:
        return targets

    async def fake_fetch_all(_session: Any, _sql: str, _p: dict[str, Any]) -> list[dict[str, Any]]:
        return []

    async def fake_execute(_session: Any, sql: str, p: dict[str, Any]) -> None:
        executed.append((" ".join(sql.lower().split()), p))

    monkeypatch.setattr(REC, "load_targets", fake_targets)
    monkeypatch.setattr(REC, "fetch_all", fake_fetch_all)
    monkeypatch.setattr(REC, "execute", fake_execute)
    count = await REC.capture_model_results(
        FakeSession(), TENANT, [_model_result(1, 10, 100, T0 + timedelta(seconds=1))], epoch=1,
    )
    assert count == 1
    outbox_sql, outbox_p = next((s, p) for s, p in executed if "insert into storage_record_outbox" in s)
    assert outbox_sql and len(outbox_p["payloads"]) == 1
    payload = json.loads(outbox_p["payloads"][0])
    assert (payload["value_a"], payload["value_b"], payload["value_d"]) == (1, 10, 100)
    assert outbox_p["ekeys"] == [outbox_p["ekeys"][0]]
    state_sql, state_p = next((s, p) for s, p in executed if "insert into storage_field_state" in s)
    assert state_sql and state_p["keys"] == [f"{DB}.periodic_body_1:interval"]
    assert state_p["idents"] == [f"bucket:{BUCKET0}"]
