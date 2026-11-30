"""Tests for all 32 new EX widgets, extended scatter/timeseries/bar options, and 8 built-in templates."""

from __future__ import annotations

from typing import Any

import pytest

from factorix.application.dashboards import registry as R
from factorix.application.dashboards import templates as T
from factorix.application.dashboards.documents import completeness_issues, validate_structure

NEW_TYPES = (
    "asset_comparison", "summary_table", "sparkline_matrix", "bullet", "range_indicator", "value_grid",
    "status_history", "heatmap_matrix", "pareto", "dashboard_list", "collection",
    "pivot_table", "heatmap_distribution", "calendar_heatmap", "boxplot", "waterfall", "ohlc", "radar",
    "parallel", "treemap", "node_graph", "spatial_heatmap", "event_log",
    "sankey", "wind_rose", "geomap", "gantt", "deviation_chart", "operating_envelope", "spc",
    "frequency_spectrum", "capability_distribution",
)

SIG = "00000000-0000-0000-0000-000000000301"


def test_all_49_widget_types_registered_and_domain_neutral() -> None:
    assert len(R.WIDGET_TYPES) == 49
    for k in NEW_TYPES:
        assert k in R.WIDGET_TYPES
    payload_str = str(R.widget_types_payload()).lower()
    for forbidden in ("pc03", "aa10", "fanuc", "haas", "simulator"):
        assert forbidden not in payload_str


def test_cross_checks_for_new_widgets() -> None:
    def errs(type_: str, **options: Any) -> list[str]:
        wt = R.WIDGET_TYPES[type_]
        w = {
            "id": "w_test",
            "type": type_,
            "layout": {"lg": {"x": 0, "y": 0, "w": wt.default_size[0], "h": wt.default_size[1]}},
            "bindings": [],
            "options": options,
        }
        _, issues = validate_structure({"schema_version": 1, "widgets": [w]})
        return [i["code"] for i in issues if i["severity"] == "error"]

    assert "OUT_OF_RANGE" in errs("bullet", min=100, max=50)
    assert "RANGE_INVALID" in errs("bullet", ranges=[{"from": 0, "to": 60, "color": "#0DBA67"}, {"from": 50, "to": 100, "color": "#FFAA23"}])
    assert errs("bullet", ranges=[{"from": 0, "to": 50, "color": "#0DBA67", "label": "Normal"}, {"from": 50, "to": 100, "color": "#FFAA23", "label": "High"}]) == []
    assert "OUT_OF_RANGE" in errs("range_indicator", low=80, high=20)
    assert "OUT_OF_RANGE" in errs("sparkline_matrix", fixed_min=10, fixed_max=10)
    assert "OUT_OF_RANGE" in errs("heatmap_matrix", color_min=50, color_max=10)
    assert "OUT_OF_RANGE" in errs("heatmap_distribution", bin_edges=[10, 5, 20])
    assert "OUT_OF_RANGE" in errs("wind_rose", magnitude_edges=[5, 2])
    assert "OUT_OF_RANGE" in errs("spc", lcl=10, center_line=5)
    assert "OUT_OF_RANGE" in errs("spc", center_line=10, ucl=8)
    assert "OUT_OF_RANGE" in errs("capability_distribution", lsl=20, usl=10)
    assert "OUT_OF_RANGE" in errs("frequency_spectrum", frequency_min=100, frequency_max=50)
    assert "REGION_INVALID" in errs("operating_envelope", regions=[{"id": "r1", "vertices": [[0, 0], [10, 10], [0, 10], [10, 0]]}])  # bowtie
    assert errs("operating_envelope", regions=[{"id": "r1", "vertices": [[0, 0], [10, 0], [10, 5], [0, 5]]}]) == []
    assert "COLUMN_INVALID" in errs("asset_comparison", columns=[{"id": "c1", "width": 50}])  # min width 80


def test_extended_v1_widgets_preserve_defaults() -> None:
    sc = R.default_options(R.WIDGET_TYPES["scatter"])
    assert sc["variant"] == "scatter" and sc["order"] == "time" and sc["x_scale"] == "linear"
    ts = R.default_options(R.WIDGET_TYPES["timeseries"])
    assert ts["pane_mode"] == "combined" and ts["envelope"] == "off" and ts["playback"] is False
    br = R.default_options(R.WIDGET_TYPES["bar"])
    assert br["group_mode"] == "single"


def test_dashboard_list_is_publishable_with_zero_bindings() -> None:
    doc, issues = validate_structure({
        "schema_version": 1,
        "widgets": [{"id": "w_nav", "type": "dashboard_list", "layout": {"lg": {"x": 0, "y": 0, "w": 4, "h": 5}}, "bindings": [], "options": {}}],
    })
    assert doc is not None and issues == []
    assert completeness_issues(doc) == []


def test_all_eight_builtin_templates_instantiate_cleanly() -> None:
    assert len(T.BUILTIN) == 8
    assert T.check_builtin_templates() == []
    for tpl in T.BUILTIN:
        role_map = {r["id"]: {"kind": "signal", "signal_id": SIG} for r in tpl["roles"]}
        inst = T.instantiate(tpl["document"], tpl["roles"], role_map)
        norm, issues = validate_structure(inst)
        assert norm is not None, (tpl["id"], issues)
        assert completeness_issues(norm) == [], (tpl["id"], completeness_issues(norm))
