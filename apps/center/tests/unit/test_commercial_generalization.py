"""Commercial generalization (R3): recorded-row push, catalog notify, historian database tree, independent
Data Models listing, template detail/PATCH and forced delete, plus the domain-neutral small changes.

No database and no network: the SQL of the touched loaders is answered by small in-memory fakes (same style
as ``test_dashboard_api.py`` / ``_dashboard_fakes.py``).
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from _dashboard_fakes import M1, MODEL, TENANT, CatalogDB, DashboardStore, install_catalog, install_store
from factorix.application.dashboards import registry as R
from factorix.application.dashboards import sources as S
from factorix.application.dashboards import symbols as SY
from factorix.application.dashboards import templates as T
from factorix.domain import rules as RULES
from factorix.domain import units as U
from factorix.modules import historian_recorded as HR
from factorix.modules import storage_bindings as SB
from factorix.modules import storage_model_recorder as SMR
from factorix.transport.hub import Channel, Hub

SIG = "00000000-0000-0000-0000-000000000301"

TEMPLATE_KEYS = {"id", "label", "description", "category", "builtin", "roles", "widget_count", "variables",
                 "created_at", "layout_mode", "object_count"}
MODEL_KEYS = {"id", "display_name", "description", "state", "sample_ms", "fields"}
MODEL_FIELD_KEYS = {"id", "label", "field_path", "value_type", "field_mode", "unit", "last_value", "quality", "state"}
DATABASE_KEYS = {"database", "display_name", "stables"}
STABLE_KEYS = {"stable", "display_name", "is_system", "subtables"}
SUBTABLE_KEYS = {"subtable", "display_name", "recording_status", "columns"}
COLUMN_KEYS = {"column", "token", "value_type", "unit", "source_label", "binding_status"}

MODEL_SPEC = {"version": 2, "root": {"type": "object", "children": [
    {"key": "speed", "type": "field", "mode": "mapping", "ref": {"signal_id": SIG}, "value_type": "float"},
    {"key": "running", "type": "field", "mode": "calculated", "expr": "1", "value_type": "bool"},
]}}


# ---------------------------------------------------------------------------------------------
# Hub: recorded rows and catalog push
# ---------------------------------------------------------------------------------------------


def _channel(tenant: str = "t1") -> Channel:
    channel = Channel(lambda message: None, tenant)  # noqa: ARG005 - sender is never awaited here
    channel.subtables.update({"fx_t_a.press_1", "fx_t_a.press_2"})
    channel.catalog = True
    return channel


def test_subtable_row_goes_only_to_subscribed_sockets_and_coalesces() -> None:
    hub = Hub()
    mine, other, plain = _channel(), _channel("t2"), Channel(lambda message: None, "t1")  # noqa: ARG005
    for channel in (mine, other, plain):
        hub.register(channel)
    hub.dispatch([{"kind": "subtable_row", "tenant_id": "t1", "payload": {
        "type": "subtable_row", "subtable_key": "fx_t_a.press_1", "ts": "2026-12-08T00:00:00.000Z", "values": {"v": 1}}}])
    hub.dispatch([{"kind": "subtable_row", "tenant_id": "t1", "payload": {
        "type": "subtable_row", "subtable_key": "fx_t_a.press_1", "ts": "2026-12-08T00:00:01.000Z", "values": {"v": 2}}}])
    # the subtable key may also travel on the event itself (as other kinds carry ``group_id``)
    hub.dispatch([{"kind": "subtable_row", "tenant_id": "t1", "subtable_key": "fx_t_a.press_2",
                   "payload": {"type": "subtable_row", "ts": "2026-12-08T00:00:02.000Z", "values": {"v": 3}}}])
    pending = mine.drain()
    assert [m.get("subtable_key") for m in pending] == ["fx_t_a.press_1", "fx_t_a.press_2"]
    assert pending[0]["values"] == {"v": 2}  # newest row of the subtable wins
    assert not other.drain() and not plain.drain()


def test_catalog_changed_reaches_only_subscribed_sockets() -> None:
    hub = Hub()
    mine = _channel()
    quiet = Channel(lambda message: None, "t1")  # noqa: ARG005 - never sent ``subscribe_catalog``
    hub.register(mine)
    hub.register(quiet)
    hub.dispatch([{"kind": "catalog_changed", "tenant_id": "t1",
                   "payload": {"type": "catalog_changed", "domain": "resources"}}])
    assert mine.drain() == [{"type": "catalog_changed", "domain": "resources"}]
    assert not quiet.drain()


def test_config_changed_notify_becomes_a_catalog_push(monkeypatch: pytest.MonkeyPatch) -> None:
    from factorix.transport.background import notify_bridge as NB

    sent: list[tuple[str | None, str]] = []
    monkeypatch.setattr(NB, "_dispatch_catalog_changed", lambda tenant, domain: sent.append((tenant, domain)))
    assert NB._config_changed_request(json.dumps({"tenant_id": TENANT.hex and str(TENANT), "domain": "storage"})) == (str(TENANT), "storage")
    assert NB._config_changed_request(json.dumps({"tenant_id": str(TENANT)})) == (str(TENANT), "resources")
    assert NB._config_changed_request("not json") == (None, "resources")
    assert NB._catalog_event("t1", "models") == {
        "kind": "catalog_changed", "tenant_id": "t1", "payload": {"type": "catalog_changed", "domain": "models"}}


# ---------------------------------------------------------------------------------------------
# Recorder: one coalesced ``subtable_row`` event per recorded table
# ---------------------------------------------------------------------------------------------


def test_recorded_rows_are_coalesced_per_subtable_and_limited() -> None:
    rows = [
        {"tenant_id": TENANT, "physical_db": "fx_t_a", "physical_subtable": "press_1", "ts": "2026-12-08T00:00:00+00:00",
         "payload_json": json.dumps({"ts": {"$ts": "2026-12-08T00:00:00+00:00"}, "quality": "GOOD", "value_f64": 1.0})},
        {"tenant_id": TENANT, "physical_db": "fx_t_a", "physical_subtable": "press_1", "ts": "2026-12-08T00:00:02+00:00",
         "payload_json": json.dumps({"ts": {"$ts": "2026-12-08T00:00:02+00:00"}, "quality": "GOOD", "value_f64": 2.0})},
        {"tenant_id": TENANT, "physical_db": "fx_t_a", "physical_subtable": "press_2", "ts": "2026-12-08T00:00:01+00:00",
         "payload_json": json.dumps({"ts": {"$ts": "2026-12-08T00:00:01+00:00"}, "quality": "BAD", "value_f64": 3.0})},
        {"tenant_id": TENANT, "physical_db": "fx_t_a", "physical_subtable": "press_3", "ts": None, "payload_json": "{}"},
    ]
    events = SMR.subtable_row_events(rows)
    by_key = {payload["subtable_key"]: payload for _tenant, payload in events}
    assert set(by_key) == {"fx_t_a.press_1", "fx_t_a.press_2"}  # one event per table, the malformed row skipped
    first = by_key["fx_t_a.press_1"]
    assert first["type"] == "subtable_row" and first["ts"] == "2026-12-08T00:00:02.000Z"
    assert first["values"] == {"quality": "GOOD", "value_f64": 2.0}  # only the row's own columns, no ts
    assert all(tenant == str(TENANT) for tenant, _payload in events)


def test_recorded_row_events_are_capped_per_batch() -> None:
    rows = [{"tenant_id": TENANT, "physical_db": "fx_t_a", "physical_subtable": f"press_{i}",
             "ts": f"2026-12-08T00:00:{i % 60:02d}+00:00",
             "payload_json": json.dumps({"ts": {"$ts": "2026-12-08T00:00:00+00:00"}, "value_f64": float(i)})}
            for i in range(120)]
    assert len(SMR.subtable_row_events(rows)) == SMR.SUBROW_EVENTS_PER_BATCH == 50


# ---------------------------------------------------------------------------------------------
# Historian: database -> stable -> subtable -> column tree
# ---------------------------------------------------------------------------------------------


class HistorianDB:
    """Answers the two reads of ``historian_recorded.database_tree``."""

    def __init__(self) -> None:
        self.objects = [
            {"object_type": "database", "physical_db": "fx_t_a", "physical_name": "fx_t_a", "parent_name": None,
             "display_name": "Plant data", "status": "ACTIVE"},
            {"object_type": "stable", "physical_db": "fx_t_a", "physical_name": "st_press", "parent_name": "fx_t_a",
             "display_name": "Press", "status": "ACTIVE"},
            {"object_type": "subtable", "physical_db": "fx_t_a", "physical_name": "press_1", "parent_name": "st_press",
             "display_name": "Press 1", "status": "ACTIVE"},
            {"object_type": "stable", "physical_db": "fx_t_a", "physical_name": "op_float64", "parent_name": "fx_t_a",
             "display_name": "", "status": "ACTIVE"},
            {"object_type": "subtable", "physical_db": "fx_t_a", "physical_name": "sig_1", "parent_name": "op_float64",
             "display_name": "", "status": "ACTIVE"},
        ]
        self.bindings = [
            {"physical_db": "fx_t_a", "physical_name": "press_1", "parent_name": "st_press", "display_name": "Press 1",
             "object_status": "ACTIVE", "target_column": "value_f64", "source_data_type": "float64", "unit": "bar",
             "binding_status": "ACTIVE", "model_id": MODEL, "model_field_path": "speed", "model_name": "Press model",
             "signal_id": None, "signal_key": None},
            {"physical_db": "fx_t_a", "physical_name": "sig_1", "parent_name": "op_float64", "display_name": "",
             "object_status": "ACTIVE", "target_column": "value_f64", "source_data_type": "float64", "unit": None,
             "binding_status": "ACTIVE", "model_id": None, "model_field_path": None, "model_name": None,
             "signal_id": SIG, "signal_key": "speed_1"},
        ]

    async def fetch_all(self, _session: Any, sql: str, _params: dict[str, Any]) -> list[dict[str, Any]]:
        if "FROM storage_objects" in sql:
            return [dict(r) for r in self.objects]
        if "FROM storage_bindings" in sql:
            return [dict(r) for r in self.bindings]
        raise AssertionError(f"unexpected SQL: {sql[:120]}")


def _historian_db(monkeypatch: pytest.MonkeyPatch) -> HistorianDB:
    db = HistorianDB()
    monkeypatch.setattr(HR, "fetch_all", db.fetch_all)
    return db


async def test_database_tree_shape_and_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    _historian_db(monkeypatch)
    out = await HR.database_tree(object(), TENANT)
    assert set(out) == {"databases"}
    (database,) = out["databases"]
    assert set(database) == DATABASE_KEYS and database["database"] == "fx_t_a"
    assert database["display_name"] == "Plant data"
    (stable,) = database["stables"]  # the system table (op_float64) is hidden by default
    assert set(stable) == STABLE_KEYS and stable["stable"] == "st_press" and stable["is_system"] is False
    assert stable["display_name"] == "Press"
    (subtable,) = stable["subtables"]
    assert set(subtable) == SUBTABLE_KEYS and subtable["recording_status"] == "ACTIVE"
    (column,) = subtable["columns"]
    assert set(column) == COLUMN_KEYS
    assert column["column"] == "value_f64" and column["token"] == "subtable:fx_t_a.press_1:value_f64"
    assert column["value_type"] == "float64" and column["unit"] == "bar" and column["binding_status"] == "ACTIVE"
    assert column["source_label"] == "Press model · speed"
    # nothing from the resource hierarchy / Factory Model is attached
    text = json.dumps(out)
    assert "machine" not in text and "resource_id" not in text


async def test_database_tree_can_include_system_tables(monkeypatch: pytest.MonkeyPatch) -> None:
    _historian_db(monkeypatch)
    out = await HR.database_tree(object(), TENANT, include_system=True)
    stables = {s["stable"]: s for s in out["databases"][0]["stables"]}
    assert set(stables) == {"st_press", "op_float64"} and stables["op_float64"]["is_system"] is True
    assert stables["op_float64"]["display_name"] and stables["op_float64"]["subtables"][0]["columns"][0]["token"] == (
        "subtable:fx_t_a.sig_1:value_f64")


def test_historian_database_route_is_registered() -> None:
    from factorix.transport.app import app

    try:
        from fastapi.routing import iter_route_contexts

        routes = [ctx.route for ctx in iter_route_contexts(app.routes)]
    except ImportError:  # older FastAPI flattens included routers into ``app.routes``
        routes = list(app.routes)
    paths = [getattr(route, "path", "") for route in routes]
    assert "/api/v1/historian/sources/database" in paths
    assert paths.index("/api/v1/historian/sources") < paths.index("/api/v1/historian/sources/database")


# ---------------------------------------------------------------------------------------------
# Independent Data Models listing
# ---------------------------------------------------------------------------------------------


class ModelsDB:
    """Answers the reads of ``StorageBindingService.list_sources(view="models")``."""

    def __init__(self) -> None:
        self.models = [
            {"id": MODEL, "display_name": "Press model", "description": "press telemetry", "key": "press",
             "status": "ACTIVE", "state": "RUNNING", "kind": "STATE", "version": 3, "sample_ms": 1000,
             "spec_json": json.dumps(MODEL_SPEC), "resource_id": M1, "sampled_at": None, "error_count": 0,
             "body_text": json.dumps({"speed": 12.5})},
            {"id": str(uuid4()), "display_name": "Second model", "description": "", "key": "second",
             "status": "ACTIVE", "state": "PAUSED", "kind": "STATE", "version": 1, "sample_ms": 2000,
             "spec_json": json.dumps(MODEL_SPEC), "resource_id": M1, "sampled_at": None, "error_count": 0,
             "body_text": None},
        ]

    async def fetch_all(self, _session: Any, sql: str, _params: dict[str, Any]) -> list[dict[str, Any]]:
        low = " ".join(sql.lower().split())
        if "from output_groups m" in low:
            return [dict(r) for r in self.models]
        if "from resources r join resource_types" in low:
            return [{"id": M1, "parent_id": None, "name": "Machine A", "code": "MA", "type_key": "machine"}]
        if "from storage_bindings" in low:
            return []
        if "select id, resource_id from signal_definitions" in low:
            return [{"id": SIG, "resource_id": M1}]
        if "select id, data_type from signal_definitions" in low:
            return [{"id": SIG, "data_type": "float64"}]
        raise AssertionError(f"unexpected SQL: {sql[:120]}")


async def test_storage_sources_models_view_lists_every_model_once(monkeypatch: pytest.MonkeyPatch) -> None:
    db = ModelsDB()
    monkeypatch.setattr(SB, "fetch_all", db.fetch_all)
    out = await SB.StorageBindingService().list_sources(object(), TENANT, view="models")
    # the existing per-resource grouping is untouched
    assert {"items", "groups", "sources", "leaves", "total", "leaf_total"} <= set(out)
    models = out["models"]
    assert len(models) == 2 and {m["id"] for m in models} == {MODEL, db.models[1]["id"]}
    press = next(m for m in models if m["id"] == MODEL)
    assert set(press) == MODEL_KEYS
    assert press["display_name"] == "Press model" and press["description"] == "press telemetry"
    assert press["state"] == "RUNNING" and press["sample_ms"] == 1000
    assert {f["field_path"] for f in press["fields"]} == {"speed", "running"}
    for field in press["fields"]:
        assert set(field) == MODEL_FIELD_KEYS
        assert field["id"] == f"mod:{MODEL}:{field['field_path']}"
        assert field["label"].startswith("Press model · ")
    speed = next(f for f in press["fields"] if f["field_path"] == "speed")
    assert speed["value_type"] == "float" and speed["field_mode"] == "mapping" and speed["last_value"] == 12.5
    # independent of resources: no machine/resource grouping inside a model entry
    assert "resource" not in press and "ancestors" not in press


def _picker_payload() -> dict[str, Any]:
    """The historian picker payload: the same model under two machines (grouped twice, listed once)."""
    fields = [{"kind": "model_field", "token": f"mod:{MODEL}:speed", "key": "speed", "field_path": "speed",
               "label": f"Press model · speed", "value_type": "float", "unit": "bar", "last_value": 1.0,
               "quality": "GOOD"}]
    return {
        "items": [
            {"resource": {"id": M1, "name": "Machine A", "code": "MA", "type_key": "machine"}, "path": [], "ancestors": [],
             "signals": [], "subtables": [], "models": [{"model_id": MODEL, "name": "Press model", "state": "RUNNING",
                                                         "fields": list(fields)}]},
            {"resource": {"id": str(uuid4()), "name": "Machine B", "code": "MB", "type_key": "machine"}, "path": [],
             "ancestors": [], "signals": [], "subtables": [],
             "models": [{"model_id": MODEL, "name": "Press model", "state": "RUNNING", "fields": list(fields)}]},
        ],
        "total_groups": 2, "total_series": 2, "observed_at": "2026-12-08T00:00:00.000Z",
    }


async def test_dashboard_sources_include_the_independent_models(monkeypatch: pytest.MonkeyPatch) -> None:
    install_catalog(monkeypatch, CatalogDB())

    async def picker(_session: Any, _tenant_id: UUID, *, search: str | None = None, kinds: set[str] | None = None) -> dict[str, Any]:
        return _picker_payload()

    monkeypatch.setattr(S.historian_catalog, "sources_by_machine", picker)
    out = await S.catalog(object(), TENANT)
    # every key the catalog had before is still there
    assert {"items", "total_groups", "total_series", "observed_at", "resources"} <= set(out)
    models = out["models"]
    assert len(models) == 1  # two groups, one Data Model
    entry = models[0]
    assert set(entry) == MODEL_KEYS and entry["id"] == MODEL and entry["display_name"] == "Press model"
    (field,) = entry["fields"]
    assert set(field) == MODEL_FIELD_KEYS and field["id"] == f"mod:{MODEL}:speed"
    assert field["unit"] == "bar" and field["quality"] == "GOOD"


# ---------------------------------------------------------------------------------------------
# Dashboard templates & forced delete (HTTP layer)
# ---------------------------------------------------------------------------------------------


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> AsyncClient:
    from factorix.transport import app as A

    async def no_db() -> Any:
        yield SimpleNamespace()

    async def principal() -> dict[str, Any]:
        return {"tenant_id": str(TENANT), "admin_id": str(uuid4()), "role": "admin"}

    monkeypatch.setitem(A.app.dependency_overrides, A.db_session, no_db)
    monkeypatch.setitem(A.app.dependency_overrides, A.admin, principal)
    install_store(monkeypatch, DashboardStore())
    install_catalog(monkeypatch, CatalogDB())
    return AsyncClient(transport=ASGITransport(app=A.app), base_url="http://test")


async def test_templates_overview_and_include_builtin(client: AsyncClient) -> None:
    async with client:
        listed = (await client.get("/api/v1/dashboards/templates")).json()["items"]
        assert listed and all(set(item) == TEMPLATE_KEYS for item in listed)
        only_custom = (await client.get("/api/v1/dashboards/templates?include_builtin=false")).json()["items"]
        assert only_custom == []  # no tenant templates yet, and the built-ins are filtered out
        assert (await client.get("/api/v1/dashboards/templates?include_builtin=true")).json()["items"] == listed


async def test_get_template_builtin_and_custom(client: AsyncClient) -> None:
    async with client:
        grid = (await client.get("/api/v1/dashboards/templates/machine_overview")).json()
        assert set(grid) == TEMPLATE_KEYS and grid["builtin"] is True
        assert grid["layout_mode"] == "grid" and grid["object_count"] == 0 and grid["widget_count"] > 0
        canvas = (await client.get("/api/v1/dashboards/templates/process_mimic_canvas")).json()
        assert canvas["layout_mode"] == "canvas" and canvas["object_count"] == 7
        missing = await client.get("/api/v1/dashboards/templates/00000000-0000-0000-0000-0000000000ff")
        assert missing.status_code == 404 and missing.json()["error"]["code"] == "TEMPLATE_NOT_FOUND"


async def test_patch_template(client: AsyncClient) -> None:
    async with client:
        created = await client.post("/api/v1/dashboards", json={"name": "Press line"})
        dashboard_id = created.json()["id"]
        template = await client.post("/api/v1/dashboards/templates", json={
            "dashboard_id": dashboard_id, "name": "Snapshot", "description": "before", "category": "custom"})
        assert template.status_code == 201
        template_id = template.json()["id"]
        patched = await client.patch(f"/api/v1/dashboards/templates/{template_id}",
                                     json={"name": "Renamed", "description": "after", "category": "line"})
        assert patched.status_code == 200
        body = patched.json()
        assert set(body) == TEMPLATE_KEYS
        assert body["label"] == "Renamed" and body["description"] == "after" and body["category"] == "line"
        assert body["builtin"] is False
        # a built-in template is read-only
        refused = await client.patch("/api/v1/dashboards/templates/machine_overview", json={"name": "x"})
        assert refused.status_code == 409 and refused.json()["error"]["code"] == "TEMPLATE_BUILTIN"
        # dashboard_id refreshes the snapshot document from that dashboard
        refreshed = await client.patch(f"/api/v1/dashboards/templates/{template_id}", json={"dashboard_id": dashboard_id})
        assert refreshed.status_code == 200
        # unknown keys are rejected like every other dashboard body
        assert (await client.patch(f"/api/v1/dashboards/templates/{template_id}", json={"tenant_id": str(TENANT)})).status_code == 422


async def test_delete_dashboard_force(client: AsyncClient) -> None:
    async with client:
        dashboard_id = (await client.post("/api/v1/dashboards", json={"name": "Throwaway"})).json()["id"]
        refused = await client.delete(f"/api/v1/dashboards/{dashboard_id}")
        assert refused.status_code == 409 and refused.json()["error"]["code"] == "NOT_ARCHIVED"
        deleted = await client.delete(f"/api/v1/dashboards/{dashboard_id}?force=true")
        assert deleted.status_code == 204
        assert (await client.get(f"/api/v1/dashboards/{dashboard_id}")).status_code == 404
        # the default is unchanged: an archived dashboard still deletes without ``force``
        other = (await client.post("/api/v1/dashboards", json={"name": "Archived one"})).json()
        await client.post(f"/api/v1/dashboards/{other['id']}/archive", json={"version": other["version"]})
        assert (await client.delete(f"/api/v1/dashboards/{other['id']}")).status_code == 204


def test_template_item_reports_layout_mode_and_objects() -> None:
    grid = T.template_item(template_id="t", label="Grid", description="", category="c", builtin=False, roles=[],
                           document={"schema_version": 1, "widgets": [{"id": "w"}], "settings": {}})
    assert grid["layout_mode"] == "grid" and grid["object_count"] == 0 and grid["widget_count"] == 1
    canvas = T.template_item(template_id="t", label="Canvas", description="", category="c", builtin=False, roles=[],
                             document={"schema_version": 2, "widgets": [], "objects": [{"id": "o1"}, {"id": "o2"}],
                                       "settings": {"layout_mode": "canvas"}})
    assert canvas["layout_mode"] == "canvas" and canvas["object_count"] == 2


# ---------------------------------------------------------------------------------------------
# Small generalizations: units, rule examples, icon options, symbol label
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("unit", ["Pa", "kPa", "MPa", "bar", "psi", "L/min", "L/s", "m3/h", "m3", "kg/h", "ppm",
                                  "ppb", "pH", "NTU", "lux", "dB", "MW", "MWh", "kVA", "kVAR", "mm/s", "Cel"])
def test_cross_industry_units_are_known(unit: str) -> None:
    assert unit in U._BASE  # noqa: SLF001 - the table is the module's data


def test_unit_compatibility_of_the_new_units() -> None:
    assert U.same_dimension("Pa", "bar") and U.same_dimension("kPa", "psi") and U.same_dimension("MPa", "Pa")
    assert U.add_units("L/min", "m3/h").compatible and U.add_units("kg/h", "kg/h").compatible
    assert U.same_dimension("MW", "kW") and U.same_dimension("MWh", "kWh") and U.same_dimension("kVA", "MW")
    assert not U.same_dimension("m3", "L/min")  # a volume is not a flow
    assert not U.same_dimension("lux", "m3") and not U.same_dimension("Cel", "Pa")


def test_rule_examples_are_domain_neutral_and_parse() -> None:
    text = " ".join(example["expr"] for example in RULES.EXAMPLES)
    for tipa_word in ("ASSY", "employee", "lot_serial", ".so"):
        assert tipa_word not in text
    for example in RULES.EXAMPLES:
        assert example["label"] and RULES.scan(example["expr"]).text  # the grammar scanner accepts it


def test_kpi_icon_options_and_symbol_label() -> None:
    icons = next(option for option in R.WIDGET_TYPES["kpi"].options if option.key == "icon")
    assert {"building", "layers", "box", "globe", "flame", "sun", "shield", "truck", "factory"} <= set(icons.choices)
    workstation = SY.SYMBOL_TYPES["workstation"]
    assert workstation.display_name == "Workstation"
    assert workstation.tags == ("workstation / station", "station", "assembly", "bench", "trạm làm việc")


# ---------------------------------------------------------------------------------------------
# Overview storage growth in bytes, and catalog invalidation of the model engine
# ---------------------------------------------------------------------------------------------


def test_growth_bytes_per_day_uses_the_recorded_span() -> None:
    from factorix.transport.http.routers.overview import _growth_bytes_per_day  # noqa: PLC0415 - private helper

    # 2 GiB written over 4 days -> 512 MiB/day
    assert _growth_bytes_per_day(2 * 1024**3, "2026-12-01T00:00:00Z", "2026-12-05T00:00:00Z") == 512 * 1024**2
    assert _growth_bytes_per_day(0, "2026-12-01T00:00:00Z", "2026-12-05T00:00:00Z") == 0
    assert _growth_bytes_per_day(1024**3, None, "2026-12-05T00:00:00Z") == 0
    assert _growth_bytes_per_day(1024**3, "2026-12-05T00:00:00Z", "2026-12-01T00:00:00Z") == 0
    assert _growth_bytes_per_day(1024**3, "2026-12-05T00:00:00Z", "2026-12-05T00:00:00Z") == 0


def test_model_engine_reloads_on_a_catalog_change_push() -> None:
    from factorix.modules.models_engine import CHANGE_EVENT, ModelEngine  # noqa: PLC0415 - local import

    engine = ModelEngine()
    for kind in (CHANGE_EVENT, "catalog_changed"):
        engine._reload_at = 123.0  # noqa: SLF001 - the sentinel is what invalidate() resets
        asyncio.run(engine._on_events([{"kind": kind, "tenant_id": "t1"}]))  # noqa: SLF001
        assert engine._reload_at == 0.0  # noqa: SLF001
    engine._reload_at = 123.0  # noqa: SLF001 - an unrelated kind must not invalidate
    asyncio.run(engine._on_events([{"kind": "latest", "tenant_id": "t1"}]))  # noqa: SLF001
    assert engine._reload_at == 123.0  # noqa: SLF001


def test_config_changed_notify_invalidates_the_model_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    from factorix.modules import models_engine as ME
    from factorix.transport.background import notify_bridge as NB

    calls: list[bool] = []
    monkeypatch.setattr(ME.ENGINE, "invalidate", lambda: calls.append(True))
    NB._dispatch_catalog_changed(None, "signals")  # noqa: SLF001 - no socket open: must still invalidate
    assert calls == [True]


# ---------------------------------------------------------------------------------------------
# Point lookups: indexed narrow window first, unbounded only as a last resort
# ---------------------------------------------------------------------------------------------


def _point_row() -> dict[str, Any]:
    return {
        "ts": 1_766_000_000_000_000,
        "val": 42,
        "raw_quality": "GOOD",
        "source_time": 1_766_000_000_000_000,
        "acquired_at": 1_766_000_000_000_000,
    }


class _FakeTDClient:
    """Answers ``query_rows`` from a scripted list and records every SQL text."""

    def __init__(self, answers: list[list[dict[str, Any]]]) -> None:
        self.config = SimpleNamespace(db_prefix="fx_t_")
        self.sqls: list[str] = []
        self._answers = list(answers)

    async def query_rows(self, sql: str) -> list[dict[str, Any]]:
        self.sqls.append(sql)
        return self._answers.pop(0) if self._answers else []


def _point_repo(answers: list[list[dict[str, Any]]]):
    from factorix.modules.history_repository import TDengineHistoryRepository  # noqa: PLC0415

    client = _FakeTDClient(answers)
    repo = TDengineHistoryRepository(client)  # type: ignore[arg-type]

    async def _meta(_session, _tenant_id, signal_ids):
        return {UUID(str(s)): {"data_type": "int64"} for s in signal_ids}

    repo._signal_meta_map = _meta  # type: ignore[method-assign]  # noqa: SLF001
    return repo, client


def test_value_at_batch_uses_a_bounded_indexed_window_first() -> None:
    from datetime import datetime, timedelta, timezone  # noqa: PLC0415

    repo, client = _point_repo([[_point_row()]])
    at = datetime.now(timezone.utc) - timedelta(seconds=30)
    out = asyncio.run(
        repo.value_at_batch(TENANT, requests=[(M1, at, "source")], active_epoch=1)
    )
    assert out[(str(M1), at)][0] == 42
    assert len(client.sqls) == 1, client.sqls
    assert "`ts` >=" in client.sqls[0] and "`ts` <=" in client.sqls[0]


def test_value_at_batch_widens_then_falls_back_to_the_unbounded_scan() -> None:
    from datetime import datetime, timedelta, timezone  # noqa: PLC0415

    repo, client = _point_repo([[], [], [_point_row()]])
    at = datetime.now(timezone.utc) - timedelta(seconds=30)
    out = asyncio.run(
        repo.value_at_batch(TENANT, requests=[(M1, at, "source")], active_epoch=1)
    )
    assert out[(str(M1), at)][0] == 42
    assert len(client.sqls) == 3, client.sqls
    assert "`ts` >=" in client.sqls[0]
    assert "`ts` >=" in client.sqls[1]
    assert "`ts` >=" not in client.sqls[2]  # last resort: the old unbounded query


def test_value_at_batch_dedupes_identical_requests() -> None:
    from datetime import datetime, timedelta, timezone  # noqa: PLC0415

    repo, client = _point_repo([[_point_row()]])
    at = datetime.now(timezone.utc) - timedelta(seconds=30)
    out = asyncio.run(
        repo.value_at_batch(TENANT, requests=[(M1, at, "source"), (M1, at, "s")], active_epoch=1)
    )
    assert out[(str(M1), at)][0] == 42
    assert len(client.sqls) == 1


def test_value_at_ttl_tracks_live_values_and_backs_off_on_history() -> None:
    from datetime import datetime, timedelta, timezone  # noqa: PLC0415

    from factorix.modules.models_engine import _value_at_ttl  # noqa: PLC0415

    now = datetime.now(timezone.utc)
    assert _value_at_ttl(now - timedelta(seconds=2), now, True) == 2.0
    assert _value_at_ttl(now - timedelta(seconds=30), now, True) == 30.0
    assert _value_at_ttl(now - timedelta(seconds=30), now, False) == 5.0
    assert _value_at_ttl(now - timedelta(hours=2), now, True) is None
    assert _value_at_ttl(now - timedelta(hours=2), now, False) == 30.0


def test_value_at_batch_keeps_the_lookback_floor_on_every_attempt() -> None:
    from datetime import datetime, timedelta, timezone  # noqa: PLC0415

    repo, client = _point_repo([[], []])
    at = datetime.now(timezone.utc) - timedelta(seconds=30)
    floor_us = (at - timedelta(seconds=60)).timestamp() * 1_000_000
    out = asyncio.run(
        repo.value_at_batch(TENANT, requests=[(M1, at, "source")], lookback_ms=60_000, active_epoch=1)
    )
    assert out[(str(M1), at)] is None
    assert len(client.sqls) == 2, client.sqls
    for sql in client.sqls:
        assert "`source_time` >=" in sql
        assert str(int(floor_us)) in sql


def test_value_at_batch_answer_one_query_on_the_event_axis() -> None:
    from datetime import datetime, timedelta, timezone  # noqa: PLC0415

    repo, client = _point_repo([[]])
    at = datetime.now(timezone.utc) - timedelta(hours=3)
    out = asyncio.run(
        repo.value_at_batch(TENANT, requests=[(M1, at, "event")], active_epoch=1)
    )
    assert out[(str(M1), at)] is None
    assert len(client.sqls) == 1, client.sqls
    assert "`ts` <=" in client.sqls[0] and "`ts` >=" not in client.sqls[0]
