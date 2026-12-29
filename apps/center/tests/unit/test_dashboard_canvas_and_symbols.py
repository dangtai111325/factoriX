"""Tests for Schema v2 Coordinate Canvas, Connectors, Groups, Security & Industrial Symbol Manifests."""

from __future__ import annotations

import base64
import json

from httpx import ASGITransport, AsyncClient
from types import SimpleNamespace
import pytest

from _dashboard_fakes import ACTOR, SIG_SPEED_1, TENANT, CatalogDB, DashboardStore, install_catalog, install_store
from factorix.application.dashboards import registry as R
from factorix.application.dashboards import symbols as SY
from factorix.application.dashboards.documents import completeness_issues, validate_structure


def test_all_symbol_manifests_valid_safe_and_complete() -> None:
    assert len(SY.SYMBOL_TYPES) >= 96
    solids = [m for m in SY.SYMBOL_TYPES.values() if "bulk solids" in m.tags]
    assert solids and all(m.ports for m in solids)
    cats = {m.category for m in SY.SYMBOL_TYPES.values()}
    assert len(cats) == 11
    for sid, m in SY.SYMBOL_TYPES.items():
        d = m.to_dict()
        assert d["id"] == sid and d["version"] == 1
        assert len(d["view_box"]) == 4 and d["view_box"][2] > 0 and d["view_box"][3] > 0
        assert d["default_size"]["w"] > 0 and d["default_size"]["h"] > 0
        assert d["license"] == "FactoriX-MIT-Native"
        assert d["source"] == "FactoriX"
        assert d["port_space"] == "view_box_v1"
        x, y, w, h = d["view_box"]
        for port in d["ports"]:
            assert x <= port["x"] <= x + w and y <= port["y"] <= y + h, (sid, port)
        port_ids = [p["id"] for p in d["ports"]]
        assert len(port_ids) == len(set(port_ids))
        raw = str(d).lower()
        for bad in ("<script", "foreignobject", "http://", "https://", "javascript:"):
            assert bad not in raw


def test_measurement_and_actuator_marks_have_unambiguous_geometry() -> None:
    def marks(name: str, kind: str) -> list[dict]:
        return [p for p in SY.SYMBOL_TYPES[name].primitives if p["kind"] == kind]

    # A field instrument must not acquire the horizontal panel-location bar.
    assert not any(p["y1"] == p["y2"] for p in marks("sensor_generic", "line"))
    assert marks("valve_motorized", "circle")
    assert not marks("valve_butterfly", "circle")
    assert marks("valve_ball", "circle")
    box, = marks("valve_solenoid", "rect")
    assert box["w"] == box["h"]
    assert marks("valve_solenoid", "path")
    feedback, = marks("valve_reducing", "polyline")
    assert feedback["points"][-1][0] > 50
    assert not feedback.get("dash")
    assert feedback["stroke_width"] < marks("valve_reducing", "line")[0]["stroke_width"]
    plate = SY.SYMBOL_TYPES["orifice_plate"]
    for tap in (p for p in plate.ports if p["id"] in ("upstream", "downstream")):
        branch, = [p for p in marks(plate.id, "line") if (p["x1"], p["y1"]) == (tap["x"], tap["y"])]
        assert branch["x2"] == tap["x"] and branch["y2"] == 48
        assert not branch.get("dash")
        assert branch["stroke_width"] == 1
    for lead in marks("transmitter_dp", "line"):
        if lead["y1"] == 96:
            assert lead["stroke_width"] == 1 and not lead.get("dash")


def test_inline_fittings_have_distinct_marks_and_flow_direction() -> None:
    def primitives(name: str, kind: str) -> list[dict]:
        return [p for p in SY.SYMBOL_TYPES[name].primitives if p["kind"] == kind]

    # The horizontal steam trap, clear viewing window and hinged flap have
    # distinct bodies even when their equipment labels are hidden.
    trap, = primitives("steam_trap", "circle")
    segment, = primitives("steam_trap", "path")
    assert trap["cy"] == 32 and segment["role"] == "solid_accent"
    frame, = primitives("sight_glass", "rect")
    glass, = primitives("sight_glass", "circle")
    assert 2 * glass["r"] == frame["h"] and glass["role"] == "stroke"
    assert glass["cx"] == frame["x"] + frame["w"] / 2
    assert glass["cy"] == frame["y"] + frame["h"] / 2
    body, = primitives("valve_check", "rect")
    hinge, = primitives("valve_check", "circle")
    assert (hinge["cx"], hinge["cy"]) == (body["x"], body["y"])
    assert any(
        (p["x1"], p["y1"], p["x2"], p["y2"])
        == (hinge["cx"], hinge["cy"], body["x"] + body["w"], body["y"] + body["h"])
        for p in primitives("valve_check", "line")
    )
    arrow = SY.SYMBOL_TYPES["flow_arrow"]
    head, = primitives(arrow.id, "polygon")
    tip = next(port for port in arrow.ports if port["id"] == "head")
    assert max(head["points"]) == [tip["x"], tip["y"]]
    reducer, = primitives("pipe_reducer", "polygon")
    assert len(reducer["points"]) == 3 and max(reducer["points"])[1] == 30


def test_pump_discharge_reaches_top_port_without_retracing_horizontal_pipe() -> None:
    pump = SY.SYMBOL_TYPES["pump_centrifugal"]
    outlet = next(p for p in pump.ports if p["id"] == "outlet")
    leads = [p for p in pump.primitives if p["kind"] == "line" and outlet["y"] in (p["y1"], p["y2"])]
    assert len(leads) == 1
    assert leads[0]["x1"] == leads[0]["x2"] == outlet["x"]


def test_vertical_vessel_level_overlays_shell_without_changing_fill_bounds() -> None:
    layers = SY.SYMBOL_TYPES["vessel_vertical"].primitives
    level, = [p for p in layers if p["kind"] == "fill_clip"]
    assert (level["x"], level["y"], level["w"], level["h"]) == (14, 24, 72, 112)
    assert any(p["kind"] == "path" and p["role"] == "body" for p in layers[:layers.index(level)])


@pytest.mark.parametrize("symbol_id", [
    "valve_motorized", "valve_gate", "valve_ball", "valve_butterfly", "valve_control",
    "valve_check", "valve_solenoid", "pipe_reducer", "steam_trap", "orifice_plate",
    "vessel_vertical", "vessel_horizontal", "silo", "hopper", "reactor", "boiler",
    "pump_centrifugal", "pump_pd", "compressor", "fan", "blower", "turbine",
    "sensor_generic", "transmitter", "meter_pressure", "meter_flow", "rupture_disc",
    "heat_exchanger", "cooling_tower", "filter_unit", "separator_unit",
    "tank_rectangular", "mixing_tank", "furnace_oven", "conveyor_belt", "roller_conveyor",
    "motor", "generator", "level_switch", "loop_controller", "transmitter_dp", "sight_glass",
])
def test_process_connection_strokes_reach_native_ports(symbol_id: str) -> None:
    symbol = SY.SYMBOL_TYPES[symbol_id]
    endpoints = {
        (p[f"x{end}"], p[f"y{end}"])
        for p in symbol.primitives if p["kind"] == "line"
        for end in (1, 2)
    }
    for port in symbol.ports:
        if (symbol_id, port["id"]) == ("blower", "outlet"):
            # The blower discharges directly through the upper face of its nozzle.
            assert any(
                p["kind"] == "rect" and p["y"] == port["y"]
                and p["x"] <= port["x"] <= p["x"] + p["w"]
                for p in symbol.primitives
            )
        else:
            assert (port["x"], port["y"]) in endpoints, port["id"]


def test_v2_canvas_document_validation_and_cycles() -> None:
    valid_v2 = {
        "schema_version": 2,
        "settings": {"layout_mode": "canvas", "canvas": {"width": 1600, "height": 900, "scale_mode": "fit", "grid_size": 10, "snap": True}},
        "widgets": [],
        "objects": [
            {
                "id": "o_tank",
                "kind": "symbol",
                "symbol_ref": {"id": "vessel_vertical", "version": 1},
                "geometry": {"x": 100, "y": 100, "w": 120, "h": 180, "rotation": 0, "z_index": 2},
                "bindings": [{"id": "b_lvl", "role": "level", "source": {"kind": "signal", "signal_id": SIG_SPEED_1}}],
                "property_bindings": [{
                    "id": "pb_lvl", "target": "symbol.fill_fraction", "binding_id": "b_lvl", "mode": "linear_scale",
                    "linear_scale": {"input_min": 0, "input_max": 100, "output_min": 0, "output_max": 1, "clamp": True},
                }],
            },
            {
                "id": "o_pump",
                "kind": "symbol",
                "symbol_ref": {"id": "pump_centrifugal", "version": 1},
                "geometry": {"x": 360, "y": 200, "w": 110, "h": 100, "rotation": 0, "z_index": 2},
                "bindings": [],
            },
            {
                "id": "o_pipe",
                "kind": "connector",
                "from": {"object_id": "o_tank", "port_id": "right"},
                "to": {"object_id": "o_pump", "port_id": "inlet"},
                "route": "orthogonal",
            },
        ],
    }
    norm, issues = validate_structure(valid_v2)
    assert norm is not None and issues == []
    assert completeness_issues(norm) == []

    # Dangling connector warns on draft, blocks publish
    dangling = {**valid_v2, "objects": [valid_v2["objects"][0], valid_v2["objects"][2]]}
    norm_d, issues_d = validate_structure(dangling)
    assert norm_d is not None and any(i["code"] == "DANGLING_CONNECTOR" and i["severity"] == "warning" for i in issues_d)
    assert any(i["code"] == "DANGLING_CONNECTOR" and i["severity"] == "error" for i in completeness_issues(norm_d))

    # Cyclic parent group rejected structurally
    cyc = {
        "schema_version": 2,
        "settings": {"layout_mode": "canvas"},
        "widgets": [],
        "objects": [
            {"id": "o_g1", "kind": "group", "parent_id": "o_g2"},
            {"id": "o_g2", "kind": "group", "parent_id": "o_g1"},
        ],
    }
    norm_c, issues_c = validate_structure(cyc)
    assert norm_c is None and any(i["code"] == "TEMPLATE_CYCLE" for i in issues_c)


async def test_symbol_types_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    from factorix.transport import app as A

    async def no_db():
        yield SimpleNamespace()

    async def principal():
        return {"tenant_id": str(TENANT), "admin_id": str(ACTOR), "role": "admin"}

    monkeypatch.setitem(A.app.dependency_overrides, A.db_session, no_db)
    monkeypatch.setitem(A.app.dependency_overrides, A.admin, principal)
    install_store(monkeypatch, DashboardStore())
    install_catalog(monkeypatch, CatalogDB())
    async with AsyncClient(transport=ASGITransport(app=A.app), base_url="http://test") as client:
        resp = await client.get("/api/v1/dashboards/symbol-types")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["categories"]) == 11 and len(body["symbol_types"]) == len(SY.SYMBOL_TYPES)


# ---- custom symbols (imported PNG palette), display bindings and bbox anchors -------------------------------


def png_data_url(width: int, height: int) -> str:
    """A minimal PNG whose signature and IHDR chunk are real (enough for structural validation)."""
    ihdr = (13).to_bytes(4, "big") + b"IHDR" + width.to_bytes(4, "big") + height.to_bytes(4, "big") + b"\x08\x02\x00\x00\x00"
    return "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + ihdr + b"\x00\x00\x00\x00").decode()


def custom_symbol(cs_id: str = "cs_logo", width: int = 64, height: int = 48, name: str = "Imported pump",
                  image_data: str | None = None) -> dict:
    return {"id": cs_id, "name": name, "width": width, "height": height,
            "image_data": png_data_url(width, height) if image_data is None else image_data}


def signal_binding(binding_id: str) -> dict:
    return {"id": binding_id, "source": {"kind": "signal", "signal_id": SIG_SPEED_1}}


def canvas_doc(*objects: dict, custom_symbols: list | None = None) -> dict:
    out: dict = {"schema_version": 2, "settings": {"layout_mode": "canvas"}, "widgets": [], "objects": list(objects)}
    if custom_symbols is not None:
        out["custom_symbols"] = custom_symbols
    return out


def symbol_obj(object_id: str = "o_pump", bindings: list | None = None, **fields) -> dict:
    return {"id": object_id, "kind": "symbol", "symbol_ref": {"id": "pump_centrifugal", "version": 1},
            "bindings": bindings or [], **fields}


def rejected(raw: dict) -> list[str]:
    """Assert the document is rejected and return its error codes."""
    normalized, issues = validate_structure(raw)
    assert normalized is None, "expected the document to be rejected"
    return [i["code"] for i in issues if i["severity"] == "error"]


def test_custom_symbols_display_bindings_and_bbox_round_trip() -> None:
    pump = symbol_obj(bindings=[signal_binding("b_1"), signal_binding("b_2"), signal_binding("b_3")],
                      display_binding_ids=["b_1", "b_2", "b_3"])
    logo = {"id": "o_logo", "kind": "image", "custom_symbol_id": "cs_logo", "display_binding_ids": ["b_img"],
            "bindings": [signal_binding("b_img")]}
    link = {"id": "o_link", "kind": "connector", "anchor_geometry": "rotated",
            "from": {"object_id": "o_pump", "port_id": "bbox_03"}, "to": {"object_id": "o_logo", "port_id": "bbox_12"}}
    raw = canvas_doc(pump, logo, link, custom_symbols=[custom_symbol()])

    normalized, issues = validate_structure(raw)
    assert issues == []
    assert normalized["custom_symbols"] == [custom_symbol()]
    by_id = {o["id"]: o for o in normalized["objects"]}
    assert by_id["o_pump"]["display_binding_ids"] == ["b_1", "b_2", "b_3"]
    assert by_id["o_logo"]["custom_symbol_id"] == "cs_logo"
    assert by_id["o_logo"]["display_binding_ids"] == ["b_img"]
    assert by_id["o_link"]["anchor_geometry"] == "rotated"
    assert by_id["o_link"]["from"] == {"object_id": "o_pump", "port_id": "bbox_03"}
    assert by_id["o_link"]["to"] == {"object_id": "o_logo", "port_id": "bbox_12"}

    again, again_issues = validate_structure(json.loads(json.dumps(normalized)))
    assert again_issues == [] and again == normalized


def test_custom_symbol_image_and_metadata_rules() -> None:
    normalized, issues = validate_structure(canvas_doc(custom_symbols=[custom_symbol()]))
    assert issues == []
    assert normalized["custom_symbols"] == [{"id": "cs_logo", "name": "Imported pump", "width": 64, "height": 48,
                                             "image_data": png_data_url(64, 48)}]
    assert R.check_png_image(png_data_url(7, 9)) == (7, 9)

    svg = "data:image/svg+xml;base64," + base64.b64encode(b"<svg onload='alert(1)'/>").decode()
    gif = "data:image/gif;base64," + base64.b64encode(b"GIF89a" + b"\x00" * 8).decode()
    jpeg = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"\x00" * 8).decode()
    signature_only = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16).decode()
    for image_data, code in (
        (svg, "IMAGE_INVALID"),
        ("https://example.com/logo.png", "IMAGE_INVALID"),
        ("data:image/png;base64,!!!", "IMAGE_INVALID"),
        (gif, "IMAGE_INVALID"),
        (jpeg, "IMAGE_INVALID"),
        (signature_only, "IMAGE_INVALID"),  # PNG signature but no IHDR chunk
        (png_data_url(64, 64), "IMAGE_INVALID"),  # IHDR is 64x64, metadata says 64x48
        ("data:image/png;base64," + "A" * R.MAX_IMAGE_CHARS, "TOO_LONG"),
    ):
        codes = rejected(canvas_doc(custom_symbols=[custom_symbol(image_data=image_data)]))
        assert code in codes, (image_data[:40], codes)

    for patch, code in (
        ({"name": ""}, "REQUIRED"),
        ({"name": "x" * 121}, "TOO_LONG"),
        ({"width": 0}, "OUT_OF_RANGE"),
        ({"height": R.MAX_CUSTOM_SYMBOL_PX + 1}, "OUT_OF_RANGE"),
        ({"width": 64.0}, "INVALID_TYPE"),
        ({"image_data": 5}, "INVALID_TYPE"),
        ({"id": "logo"}, "INVALID_VALUE"),
        ({"id": "cs_" + "x" * 41}, "INVALID_VALUE"),
        ({"extra": 1}, "UNKNOWN_KEY"),
    ):
        codes = rejected(canvas_doc(custom_symbols=[{**custom_symbol(), **patch}]))
        assert code in codes, (patch, codes)

    assert "DUPLICATE_ID" in rejected(canvas_doc(custom_symbols=[custom_symbol(), custom_symbol()]))
    many = [custom_symbol(f"cs_{i}", name=f"Symbol {i}") for i in range(R.MAX_CUSTOM_SYMBOLS + 1)]
    assert "LIMIT" in rejected(canvas_doc(custom_symbols=many))
    assert "INVALID_TYPE" in rejected(canvas_doc(custom_symbols="cs_logo"))
    assert "INVALID_TYPE" in rejected(canvas_doc(custom_symbols=["cs_logo"]))


def test_custom_symbol_reference_rules() -> None:
    # custom_symbol_id is image-only
    assert "INVALID_REF" in rejected(canvas_doc(symbol_obj(custom_symbol_id="cs_logo"), custom_symbols=[custom_symbol()]))
    # it must resolve inside this document
    assert "INVALID_REF" in rejected(canvas_doc({"id": "o_img", "kind": "image", "custom_symbol_id": "cs_missing"},
                                                custom_symbols=[custom_symbol()]))
    assert "INVALID_REF" in rejected(canvas_doc({"id": "o_img", "kind": "image", "custom_symbol_id": "cs_logo"}))
    # it never replaces the embedded image
    conflict = {"id": "o_img", "kind": "image", "custom_symbol_id": "cs_logo",
                "style": {"image_data": png_data_url(8, 8)}}
    assert "INVALID_VALUE" in rejected(canvas_doc(conflict, custom_symbols=[custom_symbol()]))

    # a plain image without a custom symbol keeps working and gains no new key
    plain, plain_issues = validate_structure(canvas_doc({"id": "o_img", "kind": "image",
                                                         "style": {"image_data": png_data_url(8, 8)}}))
    assert plain_issues == []
    assert "custom_symbol_id" not in plain["objects"][0]
    assert "custom_symbols" not in plain


def test_display_binding_ids_rules() -> None:
    bindings = [signal_binding(f"b_{i}") for i in range(1, 5)]
    base = symbol_obj(bindings=bindings)
    assert rejected(canvas_doc({**base, "display_binding_ids": ["b_1", "b_2", "b_3", "b_4"]})) == ["LIMIT"]
    assert rejected(canvas_doc({**base, "display_binding_ids": ["b_1", "b_1"]})) == ["DUPLICATE_ID"]
    assert rejected(canvas_doc({**base, "display_binding_ids": ["b_9"]})) == ["INVALID_REF"]

    # a reference to another object's binding is invalid
    other = {"id": "o_pump2", "kind": "symbol", "symbol_ref": {"id": "pump_centrifugal", "version": 1},
             "bindings": [signal_binding("b_9")]}
    assert rejected(canvas_doc({**base, "display_binding_ids": ["b_9"]}, other)) == ["INVALID_REF"]

    # display bindings exist on symbols and custom image symbols only, even as an explicit empty list
    for obj in (
        {"id": "o_rect", "kind": "shape", "shape_kind": "rect", "bindings": [signal_binding("b_1")],
         "display_binding_ids": ["b_1"]},
        {"id": "o_lbl", "kind": "label", "text": "P-101", "bindings": [signal_binding("b_1")],
         "display_binding_ids": ["b_1"]},
        {"id": "o_con", "kind": "connector", "bindings": [signal_binding("b_1")], "display_binding_ids": ["b_1"],
         "from": {"x": 1, "y": 2}, "to": {"x": 5, "y": 6}},
        {"id": "o_rect2", "kind": "shape", "shape_kind": "rect", "display_binding_ids": []},
        {"id": "o_img", "kind": "image", "display_binding_ids": []},
    ):
        assert rejected(canvas_doc(obj)) == ["INVALID_REF"], obj["kind"]

    # an explicit empty list is intentional (no readout) and survives normalization and revalidation
    normalized, issues = validate_structure(canvas_doc({**base, "display_binding_ids": []}))
    assert issues == [] and normalized["objects"][0]["display_binding_ids"] == []
    again, again_issues = validate_structure(json.loads(json.dumps(normalized)))
    assert again_issues == [] and again == normalized
    # absence is still preserved for a legacy symbol
    legacy, legacy_issues = validate_structure(canvas_doc(base))
    assert legacy_issues == [] and "display_binding_ids" not in legacy["objects"][0]


def test_anchor_geometry_and_bbox_anchor_rules() -> None:
    pump = symbol_obj()
    # anchor_geometry is connector-only
    assert "INVALID_GEOMETRY" in rejected(canvas_doc({**pump, "anchor_geometry": "rotated"}))
    # reserved anchor ids are bbox_00..bbox_15
    bad_port = {"id": "o_c", "kind": "connector", "from": {"object_id": "o_pump", "port_id": "bbox_99"},
                "to": {"x": 0, "y": 0}}
    assert "INVALID_REF" in rejected(canvas_doc(pump, bad_port))
    # legacy port ids are not tightened
    legacy, legacy_issues = validate_structure(canvas_doc(pump, {"id": "o_c", "kind": "connector",
                                                                 "from": {"object_id": "o_pump", "port_id": "outlet"},
                                                                 "to": {"x": 1, "y": 2}}))
    assert legacy_issues == []
    assert legacy["objects"][1]["from"] == {"object_id": "o_pump", "port_id": "outlet"}

    # hidden/locked objects still accept bbox anchors (visibility is UI-only)
    hidden = {**pump, "hidden": True, "locked": True}
    anchored, anchored_issues = validate_structure(canvas_doc(hidden, {"id": "o_c8", "kind": "connector",
                                                                       "from": {"object_id": "o_pump", "port_id": "bbox_07"},
                                                                       "to": {"x": 0, "y": 0}}))
    assert anchored_issues == [] and anchored["objects"][1]["from"]["port_id"] == "bbox_07"

    # a bbox anchor may not target a connector, a widget proxy or a group
    con_target = {"id": "o_c2", "kind": "connector", "from": {"x": 0, "y": 0}, "to": {"x": 1, "y": 1}}
    bbox_to_connector = {"id": "o_c3", "kind": "connector", "from": {"object_id": "o_c2", "port_id": "bbox_00"},
                         "to": {"x": 3, "y": 4}}
    assert "INVALID_REF" in rejected(canvas_doc(con_target, bbox_to_connector))
    group = {"id": "o_group", "kind": "group"}
    bbox_to_group = {"id": "o_c4", "kind": "connector", "from": {"object_id": "o_group", "port_id": "bbox_01"},
                     "to": {"x": 3, "y": 4}}
    assert "INVALID_REF" in rejected(canvas_doc(group, bbox_to_group))
    widget_doc = {
        "schema_version": 2, "settings": {"layout_mode": "canvas"},
        "widgets": [{"id": "w_kpi", "type": "kpi", "layout": {"lg": {"x": 0, "y": 0, "w": 3, "h": 3}},
                     "bindings": [], "options": {}}],
        "objects": [
            {"id": "o_widget", "kind": "widget", "widget_id": "w_kpi"},
            {"id": "o_c5", "kind": "connector", "from": {"object_id": "o_widget", "port_id": "bbox_15"},
             "to": {"x": 3, "y": 4}},
        ],
    }
    assert "INVALID_REF" in rejected(widget_doc)

    # both anchors on the same object are rejected
    self_link = {"id": "o_c6", "kind": "connector", "from": {"object_id": "o_pump", "port_id": "bbox_00"},
                 "to": {"object_id": "o_pump", "port_id": "bbox_15"}}
    assert "INVALID_REF" in rejected(canvas_doc(pump, self_link))

    # a missing bbox target keeps the existing draft warning (publish completeness then fails)
    missing = {"id": "o_c7", "kind": "connector", "from": {"object_id": "o_ghost", "port_id": "bbox_00"},
               "to": {"x": 3, "y": 4}}
    normalized, issues = validate_structure(canvas_doc(pump, missing))
    assert normalized is not None, issues
    assert [(i["code"], i["severity"]) for i in issues] == [("DANGLING_CONNECTOR", "warning")]
    assert any(i["code"] == "DANGLING_CONNECTOR" and i["severity"] == "error" for i in completeness_issues(normalized))


def test_legacy_canvas_documents_gain_no_new_keys() -> None:
    raw = {
        "schema_version": 2,
        "settings": {"layout_mode": "canvas",
                     "canvas": {"width": 1600, "height": 900, "scale_mode": "fit", "grid_size": 10, "snap": True}},
        "widgets": [],
        "objects": [
            {"id": "o_tank", "kind": "symbol", "symbol_ref": {"id": "vessel_vertical", "version": 1},
             "bindings": [{"id": "b_lvl", "role": "level", "source": {"kind": "signal", "signal_id": SIG_SPEED_1}}]},
            {"id": "o_pump", "kind": "symbol", "symbol_ref": {"id": "pump_centrifugal", "version": 1}},
            {"id": "o_pipe", "kind": "connector", "from": {"object_id": "o_tank", "port_id": "right"},
             "to": {"object_id": "o_pump", "port_id": "inlet"}},
        ],
    }
    normalized, issues = validate_structure(raw)
    assert issues == []
    assert list(normalized) == ["schema_version", "settings", "variables", "widgets", "objects"]
    serialized = json.dumps(normalized, separators=(",", ":"))
    for key in ("custom_symbols", "custom_symbol_id", "display_binding_ids", "anchor_geometry"):
        assert key not in serialized
    legacy_keys = {"id", "kind", "label", "geometry", "locked", "hidden", "parent_id", "symbol_ref", "shape_kind",
                   "widget_id", "text", "style", "bindings", "property_bindings", "route", "points", "action"}
    for obj in normalized["objects"]:
        expected = legacy_keys | ({"from", "to"} if obj["kind"] == "connector" else set())
        assert set(obj) == expected, (obj["id"], sorted(set(obj) ^ expected))

    v1, v1_issues = validate_structure({"schema_version": 1, "widgets": []})
    assert v1_issues == [] and list(v1) == ["schema_version", "settings", "variables", "widgets"]


def test_live_data_action_is_only_valid_on_symbol_kinds() -> None:
    logo = {"id": "o_logo", "kind": "image", "custom_symbol_id": "cs_logo", "action": {"kind": "live_data"}}
    normalized, issues = validate_structure(canvas_doc(symbol_obj(action={"kind": "live_data"}), logo,
                                                       custom_symbols=[custom_symbol()]))
    assert issues == []
    assert [o["action"]["kind"] for o in normalized["objects"]] == ["live_data", "live_data"]

    for obj in (
        {"id": "o_rect", "kind": "shape", "shape_kind": "rect", "action": {"kind": "live_data"}},
        {"id": "o_img2", "kind": "image", "action": {"kind": "live_data"}},
        {"id": "o_con", "kind": "connector", "action": {"kind": "live_data"},
         "from": {"x": 0, "y": 0}, "to": {"x": 1, "y": 1}},
    ):
        assert rejected(canvas_doc(obj)) == ["INVALID_VALUE"], obj["kind"]

    # the older action kinds stay unrestricted for legacy compatibility
    shape, shape_issues = validate_structure(canvas_doc({"id": "o_rect3", "kind": "shape", "shape_kind": "rect",
                                                         "action": {"kind": "page", "page": "signals"}}))
    assert shape_issues == [] and shape["objects"][0]["action"]["kind"] == "page"


def test_process_symbols_and_differential_pressure_taps() -> None:
    devices = [
        "orifice_plate", "transmitter_dp", "loop_controller", "valve_globe", "valve_motorized",
        "valve_three_way", "valve_safety_relief", "valve_reducing", "steam_trap", "level_switch",
        "sample_point", "sight_glass", "rupture_disc", "strainer_y",
    ]
    objects = []
    for i, device in enumerate(devices):
        symbol = SY.SYMBOL_TYPES[device]
        assert symbol.source == "FactoriX" and symbol.ports
        w, h = symbol.default_size
        objects.append({
            "id": f"obj_{i}", "kind": "symbol", "symbol_ref": {"id": device, "version": 1},
            "geometry": {"x": 160 * (i % 7), "y": 150 * (i // 7), "w": w, "h": h, "rotation": 0, "z_index": i},
            "bindings": [],
        })
    for i, (start, end) in enumerate((("upstream", "high"), ("downstream", "low"))):
        objects.append({
            "id": f"tap_{i}", "kind": "connector", "route": "orthogonal",
            "from": {"object_id": "obj_0", "port_id": start}, "to": {"object_id": "obj_1", "port_id": end},
        })
    doc = {"schema_version": 2, "settings": {"layout_mode": "canvas", "canvas": {
        "width": 1600, "height": 900, "scale_mode": "fit", "grid_size": 10, "snap": True,
    }}, "widgets": [], "objects": objects}
    norm, issues = validate_structure(doc)
    assert issues == [] and norm is not None
    assert completeness_issues(norm) == []
    objects[-1]["to"]["port_id"] = "wrong_side"
    draft, warnings = validate_structure(doc)
    assert draft and [(i["severity"], i["code"]) for i in warnings] == [("warning", "DANGLING_CONNECTOR")]
    assert [(i["severity"], i["code"]) for i in completeness_issues(draft)] == [("error", "DANGLING_CONNECTOR")]
    del objects[-1]["to"]["port_id"]
    draft, warnings = validate_structure(doc)
    assert draft and not warnings and not completeness_issues(draft)
