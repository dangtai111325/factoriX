"""W08: periodic INTERVAL propagation for direct Signal storage bindings.

Covers the wizard/storage-revision contract (``recording.interval_ms`` and the DSL
``recording.interval`` duration), validation bounds and direct-Signal-only gating,
persisted ``recording_json`` / ``policy_config_json``, and the
``build_managed_target_from_storage_binding`` builder used by the ingestion catalog.
No timer/scheduler behaviour is changed here.
"""

from __future__ import annotations

import json
import re
from typing import Any
from uuid import UUID, uuid4

import pytest

from factorix.modules import recording_policy as RP
from factorix.modules import storage_bindings as SB
from factorix.modules import storage_objects as SO
from factorix.modules import storage_revisions as SR

TENANT = UUID("9ed2d4e8-1f0c-46f9-a9e0-d25a18492265")
DB = f"fx_t_{TENANT.hex}"
STABLE = "st_direct_rate"
SIGNAL = uuid4()
MODEL = uuid4()

MODEL_SPEC = {
    "version": 2,
    "root": {"type": "object", "children": [
        {"type": "field", "key": "status", "mode": "mapping", "ref": {"signal_id": str(uuid4())}, "value_type": "float"},
    ]},
}


class FakeDb:
    def __init__(self) -> None:
        self.raw_inherit = True
        self.executed: list[tuple[str, dict[str, Any]]] = []
        self.bindings: list[dict[str, Any]] = []
        self.ops: dict[str, dict[str, Any]] = {}
        self.objects: list[dict[str, Any]] = []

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
            return {"id": SIGNAL, "key": "rate_direct", "data_type": "float64", "unit": "t/h", "raw_inherit": self.raw_inherit}
        return None

    async def fetch_all(self, _s: Any, sql: str, p: dict[str, Any]) -> list[dict[str, Any]]:
        low = " ".join(sql.lower().split())
        if "from output_groups" in low:
            return [{"id": MODEL, "display_name": "Direct Model", "kind": "STATE", "version": 3,
                     "spec_json": MODEL_SPEC, "resource_id": None}]
        if "from storage_bindings" in low:
            return self.bindings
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
                {"field": "value_f64", "type": "DOUBLE", "length": 8, "note": ""},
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


def _sub_spec(**over: Any) -> dict[str, Any]:
    spec = {
        "database": DB,
        "stable": STABLE,
        "name": "rate_direct",
        "tag_values": [{"name": "machine_ref", "value": "m-1"}],
        "bindings": [{"source_kind": "signal", "signal_id": str(SIGNAL), "column_name": "value_f64"}],
        "recording": {"mode": "INTERVAL", "interval_ms": 5000, "start_recording": False},
    }
    spec.update(over)
    return spec


def _columns() -> list[SO.ColumnSpec]:
    return [
        SO.ColumnSpec("ts", "TIMESTAMP", role="time_key"),
        SO.ColumnSpec("value_f64", "DOUBLE", role="value"),
        SO.ColumnSpec("value_other", "DOUBLE", role="value"),
    ]


def _model_binding() -> dict[str, Any]:
    return {"source_kind": "model_field", "model_id": str(MODEL), "field_path": "status",
            "column_name": "value_f64"}


async def _resolve_errors(service: SR.StorageRevisionService, spec: dict[str, Any]) -> list[dict[str, Any]]:
    sub = SR.subtable_spec_from(spec)
    try:
        await service.resolve_bindings(FakeSession(), TENANT, sub, _columns(), spec)
    except SO.StorageObjectError as exc:
        return list(getattr(exc, "field_errors", []) or [])
    return []


def test_recording_from_parses_interval_contract_and_preserves_legacy_shape() -> None:
    rec = SR.recording_from({"recording": {"mode": "INTERVAL", "interval_ms": 5000}})
    assert rec["mode"] == "INTERVAL"
    assert rec["interval_ms"] == 5000
    assert rec["row_assembly"] == "INDEPENDENT_EVENTS"
    # Legacy DSL contract: duration strings / seconds are accepted for compatibility.
    assert SR.recording_from({"recording": {"mode": "INTERVAL", "interval": "5s"}})["interval_ms"] == 5000
    assert SR.recording_from({"recording": {"mode": "INTERVAL"}, "interval_ms": 2500})["interval_ms"] == 2500
    # Existing modes keep their original recording dict shape.
    assert "interval_ms" not in SR.recording_from({"recording": {"mode": "ON_CHANGE"}})


@pytest.mark.asyncio
async def test_resolve_bindings_accepts_direct_signal_interval_and_bounds(fakedb: FakeDb) -> None:
    service = SR.StorageRevisionService()
    for spec in (
        _sub_spec(recording={"mode": "INTERVAL", "interval_ms": 5000}),
        _sub_spec(recording={"mode": "INTERVAL", "interval_ms": 100}),
        _sub_spec(recording={"mode": "INTERVAL", "interval_ms": 86_400_000}),
        _sub_spec(recording={"mode": "INTERVAL", "interval": "500ms"}),
    ):
        errors = await _resolve_errors(service, spec)
        assert errors == [], errors
    resolved = await service.resolve_bindings(
        FakeSession(), TENANT, SR.subtable_spec_from(_sub_spec()), _columns(), _sub_spec(),
    )
    assert resolved[0]["source_kind"] == "signal"
    assert resolved[0]["signal_id"] == str(SIGNAL)


@pytest.mark.asyncio
@pytest.mark.parametrize("recording,code,field", [
    ({"mode": "INTERVAL"}, "MISSING_INTERVAL", "recording.interval_ms"),
    ({"mode": "INTERVAL", "interval_ms": None}, "MISSING_INTERVAL", "recording.interval_ms"),
    ({"mode": "INTERVAL", "interval_ms": ""}, "MISSING_INTERVAL", "recording.interval_ms"),
    ({"mode": "INTERVAL", "interval_ms": 0}, "INVALID_INTERVAL", "recording.interval_ms"),
    ({"mode": "INTERVAL", "interval_ms": -1}, "INVALID_INTERVAL", "recording.interval_ms"),
    ({"mode": "INTERVAL", "interval_ms": 99}, "INVALID_INTERVAL", "recording.interval_ms"),
    ({"mode": "INTERVAL", "interval_ms": 86_400_001}, "INVALID_INTERVAL", "recording.interval_ms"),
    ({"mode": "INTERVAL", "interval_ms": True}, "INVALID_INTERVAL", "recording.interval_ms"),
    ({"mode": "INTERVAL", "interval_ms": False}, "INVALID_INTERVAL", "recording.interval_ms"),
    ({"mode": "INTERVAL", "interval_ms": 1.5}, "INVALID_INTERVAL", "recording.interval_ms"),
    ({"mode": "INTERVAL", "interval_ms": "fast"}, "INVALID_INTERVAL", "recording.interval_ms"),
    ({"mode": "INTERVAL", "interval_ms": "5s"}, "INVALID_INTERVAL", "recording.interval_ms"),
    ({"mode": "INTERVAL", "interval": "fast"}, "INVALID_INTERVAL", "recording.interval"),
])
async def test_resolve_bindings_rejects_missing_and_invalid_interval(
    fakedb: FakeDb, recording: dict[str, Any], code: str, field: str,
) -> None:
    service = SR.StorageRevisionService()
    errors = await _resolve_errors(service, _sub_spec(recording=recording))
    assert any(e["code"] == code and e["field"] == field for e in errors), errors


@pytest.mark.asyncio
async def test_resolve_bindings_allows_coherent_model_interval_and_rejects_incoherent(fakedb: FakeDb) -> None:
    service = SR.StorageRevisionService()
    model_spec = _sub_spec(bindings=[_model_binding()], recording={"mode": "INTERVAL", "interval_ms": 5000})
    errors = await _resolve_errors(service, model_spec)
    assert errors == [], errors
    assert SR.recording_from(model_spec)["row_assembly"] == "ATOMIC_EVENT"

    independent = _sub_spec(
        bindings=[_model_binding()],
        recording={"mode": "INTERVAL", "interval_ms": 5000, "row_assembly": "INDEPENDENT_EVENTS"},
    )
    errors = await _resolve_errors(service, independent)
    assert any(e["code"] == "INTERVAL_ASSEMBLY" for e in errors), errors

    mixed = _sub_spec(
        bindings=[
            {"source_kind": "signal", "signal_id": str(SIGNAL), "column_name": "value_f64"},
            {**_model_binding(), "column_name": "value_other"},
        ],
        recording={"mode": "INTERVAL", "interval_ms": 5000},
    )
    # The target column does not matter: a Data Model field next to a signal is rejected as well.
    errors = await _resolve_errors(service, mixed)
    assert any(e["code"] == "INTERVAL_SOURCE" for e in errors), errors

    on_change = _sub_spec(bindings=[_model_binding()], recording={"mode": "ON_CHANGE"})
    assert await _resolve_errors(service, on_change) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("installation,inherit,warn", [(True, True, True), (False, True, False), (True, False, False)])
async def test_direct_signal_review_respects_raw_policy(fakedb, monkeypatch, installation, inherit, warn):
    monkeypatch.setenv("FACTORIX_RECORD_OPERATIONAL", str(installation))
    fakedb.raw_inherit = inherit
    plan = await SR.StorageRevisionService(FakeTd()).plan_draft(
        FakeSession(), TENANT, None, custom_spec={"kind": "subtable", "spec": _sub_spec()},
    )
    assert any(w.get("code") == "RAW_AND_MANAGED" for w in plan["warnings"]) is warn
    assert plan["bindings"][0]["raw_inherit"] is inherit
    assert plan["recording"]["start_recording"] is False
    assert not fakedb.executed


@pytest.mark.asyncio
async def test_publish_persists_interval_for_direct_signal_and_plan_reports_it(fakedb: FakeDb) -> None:
    td = FakeTd()
    service = SR.StorageRevisionService(td)
    spec = _sub_spec()
    draft = await service.create_draft(FakeSession(), TENANT, None, {"kind": "subtable", "spec": spec})
    plan = await service.plan_draft(FakeSession(), TENANT, None, custom_spec={"kind": "subtable", "spec": spec})
    assert plan["recording"]["mode"] == "INTERVAL"
    assert plan["recording"]["interval_ms"] == 5000
    assert plan["bindings"] and plan["bindings"][0]["source_kind"] == "signal"

    res = await service.publish_draft(FakeSession(), TENANT, UUID(draft["id"]), None)
    assert res["status"] == "APPLIED" and res["verification"]["read_back_ok"] is True
    stored_obj = json.loads(fakedb.objects[0]["recording"])
    assert stored_obj["mode"] == "INTERVAL" and stored_obj["interval_ms"] == 5000
    binding = next(p for sql, p in fakedb.executed if sql.startswith("insert into storage_bindings"))
    cfg = json.loads(binding["cfg"])
    assert cfg["mode"] == "INTERVAL" and cfg["interval_ms"] == 5000
    assert binding["sig"] == SIGNAL


@pytest.mark.asyncio
async def test_publish_rejects_incoherent_model_interval_before_ddl(fakedb: FakeDb) -> None:
    td = FakeTd()
    service = SR.StorageRevisionService(td)
    spec = _sub_spec(
        bindings=[_model_binding()],
        recording={"mode": "INTERVAL", "interval_ms": 5000, "row_assembly": "INDEPENDENT_EVENTS"},
    )
    draft = await service.create_draft(FakeSession(), TENANT, None, {"kind": "subtable", "spec": spec})
    with pytest.raises(SO.StorageObjectError) as err:
        await service.publish_draft(FakeSession(), TENANT, UUID(draft["id"]), None)
    assert err.value.code == "VALIDATION_FAILED"
    assert any(e["code"] == "INTERVAL_ASSEMBLY" for e in err.value.field_errors)
    assert td.sql == []


def test_managed_target_from_storage_binding_reads_stored_interval() -> None:
    base = {
        "binding_id": str(uuid4()),
        "signal_id": str(SIGNAL),
        "physical_db": DB,
        "physical_subtable": "rate_direct",
        "td_stable": STABLE,
        "target_column": "value_f64",
        "data_type": "DOUBLE",
        "binding_status": "ACTIVE",
        "binding_revision": 1,
    }
    target = RP.build_managed_target_from_storage_binding({**base, "policy_config_json": {"mode": "INTERVAL", "interval_ms": 5000}})
    assert target.mode == RP.RecordingMode.INTERVAL
    assert target.interval_ms == 5000
    assert target.signal_id == SIGNAL

    as_string = RP.build_managed_target_from_storage_binding(
        {**base, "policy_config_json": '{"mode":"INTERVAL","interval_ms":2500}'},
    )
    assert as_string.mode == RP.RecordingMode.INTERVAL and as_string.interval_ms == 2500

    legacy = RP.build_managed_target_from_storage_binding(
        {**base, "policy_config_json": {"mode": "INTERVAL", "interval": "5s"}},
    )
    assert legacy.interval_ms == 5000

    unchanged = RP.build_managed_target_from_storage_binding({**base, "policy_config_json": {"mode": "ON_CHANGE"}})
    assert unchanged.mode == RP.RecordingMode.ON_CHANGE and unchanged.interval_ms is None
