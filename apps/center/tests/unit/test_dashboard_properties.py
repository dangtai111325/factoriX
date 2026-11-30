"""Tests for Dynamic Property Engine (§17): targets, modes, operators, security, and limits."""

from __future__ import annotations

from factorix.application.dashboards import properties as P
from factorix.application.dashboards.documents import validate_structure

SIG = "00000000-0000-0000-0000-000000000301"


def _doc_with_props(props: list[dict]) -> tuple[dict | None, list[str]]:
    raw = {
        "schema_version": 1,
        "widgets": [
            {
                "id": "w_kpi",
                "type": "kpi",
                "layout": {"lg": {"x": 0, "y": 0, "w": 3, "h": 3}},
                "bindings": [{"id": "b_1", "source": {"kind": "signal", "signal_id": SIG}}],
                "property_bindings": props,
                "options": {},
            }
        ],
    }
    norm, issues = validate_structure(raw)
    return norm, [i["code"] for i in issues if i["severity"] == "error"]


def test_valid_property_bindings_rules_and_format() -> None:
    norm, errs = _doc_with_props([
        {
            "id": "pb_bg",
            "target": "frame.background_color",
            "binding_id": "b_1",
            "mode": "rules",
            "rules": [
                {"when": {"op": "between", "from": 0, "to": 50}, "then": "#FFFFFF"},
                {"when": {"op": "gt", "value": 50}, "then": "#FFAA23"},
            ],
            "default": "#F6F8FC",
            "bad_quality": "unknown",
        },
        {
            "id": "pb_title",
            "target": "frame.title_text",
            "binding_id": "b_1",
            "mode": "format",
            "format": "{label}: {value} {unit}",
        },
    ])
    assert errs == [] and norm is not None
    assert len(norm["widgets"][0]["property_bindings"]) == 2


def test_forbidden_targets_and_xss_rejected() -> None:
    for bad_target in ("source.url", "url", "id", "layout.lg", "type", "html", "sql", "symbol.fill"):
        _n, errs = _doc_with_props([{"id": "pb_bad", "target": bad_target, "binding_id": "b_1", "mode": "direct"}])
        assert errs == ["INVALID_PROPERTY_TARGET"], (bad_target, errs)

    # Unsafe CSS / script strings rejected
    for unsafe in ("<script>alert(1)</script>", "javascript:alert(1)", "url(https://evil.example)", "onclick=alert(1)"):
        _n, errs = _doc_with_props([{"id": "pb_xss", "target": "frame.title_text", "binding_id": "b_1", "mode": "format", "format": unsafe}])
        assert "INVALID_VALUE" in errs

    # Unknown placeholder rejected
    _n, errs = _doc_with_props([{"id": "pb_ph", "target": "frame.title_text", "binding_id": "b_1", "mode": "format", "format": "{secret_env}"}])
    assert "INVALID_VALUE" in errs


def test_numeric_and_limit_guards() -> None:
    props, issues = P.validate_property_bindings(
        [{"id": "pb_rot", "target": "symbol.rotation", "binding_id": "b_1", "mode": "linear_scale",
          "linear_scale": {"input_min": 100, "input_max": 100, "output_min": 0, "output_max": 180, "clamp": True}}],
        binding_ids={"b_1"},
        allowed_targets=P.SYMBOL_PROPERTY_TARGETS,
        prefix="objects[0]",
        owner_id="o_1",
    )
    assert props == [] and issues[0]["code"] == "OUT_OF_RANGE"

    # Max 16 property bindings enforced
    too_many = [{"id": f"pb_{i}", "target": "frame.title_text", "binding_id": "b_1", "mode": "direct"} for i in range(17)]
    _, errs = _doc_with_props(too_many)
    assert errs == ["LIMIT"]
