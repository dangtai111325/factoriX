"""Product catalog regressions at the saved-document and manifest boundaries."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from factorix.application.dashboards import registry, symbols
from factorix.application.dashboards.documents import validate_structure


@pytest.fixture(scope="module")
def manifests() -> dict[str, dict[str, Any]]:
    payload = json.loads(json.dumps(symbols.symbol_types_payload(), allow_nan=False))
    entries = payload["symbol_types"]
    by_id = {entry["id"]: entry for entry in entries}
    assert len(entries) == len(by_id) == 82
    assert by_id.keys() == symbols.SYMBOL_TYPES.keys()
    return by_id


def test_product_catalog_counts() -> None:
    assert len(registry.WIDGET_TYPES) == 49
    assert len(symbols.SYMBOL_TYPES) == 82


@pytest.mark.parametrize("kind", sorted(registry.WIDGET_TYPES))
def test_widget_draft_defaults_and_canvas_placement(kind: str) -> None:
    spec = registry.WIDGET_TYPES[kind]
    w, h = spec.default_size
    widget = {
        "id": f"w_{kind}",
        "type": kind,
        "version": spec.version,
        "layout": {"lg": {"x": 0, "y": 0, "w": w, "h": h}},
    }
    grid, issues = validate_structure({"schema_version": 1, "widgets": [widget]})
    assert issues == [] and grid is not None
    [saved] = grid["widgets"]
    assert {key: saved[key] for key in ("id", "type", "version")} == {
        key: widget[key] for key in ("id", "type", "version")
    }
    assert saved["layout"]["lg"] == widget["layout"]["lg"]
    assert saved["options"] == {option.key: option.default for option in spec.all_options}
    assert validate_structure(json.loads(json.dumps(grid, allow_nan=False))) == (grid, [])

    placement = {
        "id": "o_widget",
        "kind": "widget",
        "widget_id": widget["id"],
        "geometry": {"x": 24, "y": 36, "w": w * 80, "h": h * 40, "rotation": 0, "z_index": 1},
    }
    canvas = {
        **grid,
        "schema_version": 2,
        "settings": {**grid["settings"], "layout_mode": "canvas"},
        "objects": [placement],
    }
    normalized, issues = validate_structure(canvas)
    assert issues == [] and normalized is not None
    assert normalized["widgets"] == grid["widgets"]
    [saved_placement] = normalized["objects"]
    assert {key: saved_placement[key] for key in placement} == placement
    assert validate_structure(json.loads(json.dumps(normalized, allow_nan=False))) == (normalized, [])

    broken, issues = validate_structure({**canvas, "objects": [{**placement, "widget_id": "w_missing"}]})
    assert broken is None
    assert [(i["code"], i["path"]) for i in issues] == [("INVALID_REF", "objects[0].widget_id")]


# Match the declarative SVG vocabulary, not arbitrary element or attribute names.
PRIMITIVE_FIELDS = {
    "rect": {"x", "y", "w", "h", "rx", "role", "stroke_width", "dash"},
    "circle": {"cx", "cy", "r", "role", "stroke_width"},
    "ellipse": {"cx", "cy", "rx", "ry", "role", "stroke_width"},
    "line": {"x1", "y1", "x2", "y2", "role", "stroke_width", "dash"},
    "polygon": {"points", "role", "stroke_width"},
    "polyline": {"points", "role", "stroke_width", "dash"},
    "path": {"d", "role", "stroke_width"},
    "fill_clip": {"x", "y", "w", "h", "rx", "direction"},
}


@pytest.mark.parametrize("symbol_id", sorted(symbols.SYMBOL_TYPES))
def test_symbol_manifest_and_canvas_reference(symbol_id: str, manifests: dict[str, dict[str, Any]]) -> None:
    spec = symbols.SYMBOL_TYPES[symbol_id]
    manifest = manifests[symbol_id]
    assert manifest["version"] == spec.version
    assert manifest["view_box"] == list(spec.view_box)
    w, h = spec.default_size
    assert manifest["default_size"] == {"w": w, "h": h}
    primitives = manifest["primitives"]
    assert primitives and primitives == list(spec.primitives)
    for primitive in primitives:
        kind = primitive["kind"]
        fields = PRIMITIVE_FIELDS[kind]
        assert fields - {"dash"} <= primitive.keys() - {"kind"} <= fields
        for key, value in primitive.items():
            if key == "kind":
                continue
            if key == "d":
                assert re.fullmatch(r"[MmZzLlHhVvCcSsQqTtAa0-9eE+.,\s-]+", value)
            elif key == "dash":
                assert re.fullmatch(r"[0-9.,\s]+", value)
            elif key == "role":
                assert value in {
                    "body", "stroke", "accent", "rotor", "solid_accent", "detail", "gas", "meal", "frame", "muted",
                }
            elif key == "direction":
                assert value in {"bottom_up", "left_right"}
            elif key == "points":
                assert value and all(len(point) == 2 and all(type(n) in (int, float) for n in point) for point in value)
            else:
                assert type(value) in (int, float)

    ref = {"id": symbol_id, "version": manifest["version"]}
    placement = {"id": "o_symbol", "kind": "symbol", "symbol_ref": ref, "geometry": {"w": w, "h": h}}
    canvas = {"schema_version": 2, "settings": {"layout_mode": "canvas"}, "objects": [placement]}
    normalized, issues = validate_structure(canvas)
    assert issues == [] and normalized is not None
    [saved] = normalized["objects"]
    assert saved["symbol_ref"] == ref
    assert (saved["geometry"]["w"], saved["geometry"]["h"]) == (w, h)
    assert validate_structure(json.loads(json.dumps(normalized, allow_nan=False))) == (normalized, [])

    for modified_ref, code, path in (
        ({**ref, "version": spec.version + 1}, "UNSUPPORTED_VERSION", "version"),
        ({**ref, "primitives": primitives}, "UNKNOWN_KEY", "primitives"),
    ):
        broken, issues = validate_structure({**canvas, "objects": [{**placement, "symbol_ref": modified_ref}]})
        assert broken is None
        assert [(i["code"], i["path"]) for i in issues] == [(code, f"objects[0].symbol_ref.{path}")]
