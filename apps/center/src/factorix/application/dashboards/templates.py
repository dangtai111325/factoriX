"""Dashboard templates: built-in, role-based layouts and tenant templates saved from a dashboard (contract §3, §5).

A template is a schema-v1 document whose binding sources are ``{"kind": "role", "role": "<role id>"}`` plus the
list of its *data roles*. Built-in templates contain no identifiers, no signal keys and no customer data:
the user maps every role to a real source when creating a dashboard (``role_map``). Nothing is matched by
name. Unmapped optional roles drop their binding (and a data widget left without bindings is removed);
unmapped required roles stay as role placeholders, are reported, and block publishing.
"""

from __future__ import annotations

import copy
from typing import Any

from factorix.application.dashboards import registry as R
from factorix.application.dashboards.documents import (
    default_document,
    issue,
    normalize_source,
    source_key,
    validate_structure,
)

NUMBER = ["number"]
ANY = ["any"]


def _role(role_id: str, label: str, kinds: list[str], required: bool, description: str = "") -> dict[str, Any]:
    return {"id": role_id, "label": label, "value_kinds": list(kinds), "required": required, "description": description}


def _b(binding_id: str, role: str, *, widget_role: str | None = None, label: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"id": binding_id, "source": {"kind": "role", "role": role}}
    if widget_role is not None:
        out["role"] = widget_role
    if label is not None:
        out["label"] = label
    return out


def _w(widget_id: str, type_: str, title: str, x: int, y: int, w: int, h: int, bindings: list[dict[str, Any]] | None = None,
       **options: Any) -> dict[str, Any]:
    return {"id": widget_id, "type": type_, "version": 1, "title": title, "layout": {"lg": {"x": x, "y": y, "w": w, "h": h}},
            "bindings": bindings or [], "options": options}


def _doc(widgets: list[dict[str, Any]], variables: list[dict[str, Any]] | None = None, **settings: Any) -> dict[str, Any]:
    doc = default_document()
    doc["variables"] = variables or []
    doc["widgets"] = widgets
    doc["settings"].update(settings)
    return doc


def _doc_v2(widgets: list[dict[str, Any]], objects: list[dict[str, Any]], variables: list[dict[str, Any]] | None = None, **settings: Any) -> dict[str, Any]:
    doc = default_document()
    doc["schema_version"] = 2
    doc["variables"] = variables or []
    doc["widgets"] = widgets
    doc["objects"] = objects
    doc["settings"].update({"layout_mode": "canvas", "canvas": {"width": 1600, "height": 900, "scale_mode": "fit", "grid_size": 10, "snap": True}})
    doc["settings"].update(settings)
    return doc


_MACHINE_VAR = {"id": "machine", "label": "Machine", "type": "resource", "resource_type": "machine", "default": None}

BUILTIN: tuple[dict[str, Any], ...] = (
    {
        "id": "machine_overview", "label": "Machine overview", "category": "machine",
        "description": "State, key values and trends of one machine; a Machine variable selects the machine when roles "
                       "are mapped to signal keys.",
        "roles": [
            _role("machine_state", "Machine state", ANY, False, "Run/idle/alarm state or any status value."),
            _role("main_value", "Main process value", NUMBER, True, "The value operators watch first (speed, flow, load…)."),
            _role("second_value", "Second process value", NUMBER, False),
            _role("third_value", "Third process value", NUMBER, False),
            _role("power", "Power", NUMBER, False, "Electrical power or another bounded value for the gauge."),
        ],
        "document": _doc([
            _w("w_machine", "equipment", "Machine", 0, 0, 3, 4, [
                _b("b_state", "machine_state", widget_role="status"),
                _b("b_main", "main_value", widget_role="value"),
                _b("b_second", "second_value", widget_role="value"),
            ], resource_source="variable", variable="machine"),
            _w("w_main", "kpi", "Main value", 3, 0, 3, 3, [_b("b_main", "main_value")], sparkline=True),
            _w("w_second", "kpi", "Second value", 6, 0, 3, 3, [_b("b_second", "second_value")]),
            _w("w_power", "gauge", "Power", 9, 0, 3, 4, [_b("b_power", "power")]),
            _w("w_trend", "timeseries", "Process trend", 0, 4, 8, 6, [
                _b("b_main", "main_value"), _b("b_second", "second_value"), _b("b_third", "third_value"),
            ]),
            _w("w_states", "state_timeline", "Machine state", 8, 4, 4, 6, [_b("b_state", "machine_state")]),
            _w("w_values", "latest_table", "Latest values", 0, 10, 12, 5, [
                _b("b_state", "machine_state"), _b("b_main", "main_value"), _b("b_second", "second_value"),
                _b("b_third", "third_value"), _b("b_power", "power"),
            ]),
        ], [dict(_MACHINE_VAR)]),
    },
    {
        "id": "process_trends", "label": "Process trends", "category": "trend",
        "description": "Up to four process values over time with averages, distribution and the raw rows.",
        "roles": [
            _role("trend_1", "Trend 1", NUMBER, True),
            _role("trend_2", "Trend 2", NUMBER, False),
            _role("trend_3", "Trend 3", NUMBER, False),
            _role("trend_4", "Trend 4", NUMBER, False),
        ],
        "document": _doc([
            _w("w_trend", "timeseries", "Trends", 0, 0, 12, 7, [
                _b("b_1", "trend_1"), _b("b_2", "trend_2"), _b("b_3", "trend_3"), _b("b_4", "trend_4"),
            ], legend_values="minmaxavg"),
            _w("w_avg_1", "kpi", "Trend 1 average", 0, 7, 3, 3, [_b("b_1", "trend_1")], value_mode="avg"),
            _w("w_avg_2", "kpi", "Trend 2 average", 3, 7, 3, 3, [_b("b_2", "trend_2")], value_mode="avg"),
            _w("w_dist", "histogram", "Trend 1 distribution", 6, 7, 6, 5, [_b("b_1", "trend_1")]),
            _w("w_rows", "history_table", "History", 0, 12, 12, 6, [
                _b("b_1", "trend_1"), _b("b_2", "trend_2"), _b("b_3", "trend_3"), _b("b_4", "trend_4"),
            ]),
        ], time_range={"kind": "relative", "last": "6h"}, refresh="30s"),
    },
    {
        "id": "line_status_board", "label": "Line status board", "category": "status",
        "description": "State tiles of up to four machines of a line, their state timeline and the line output.",
        "roles": [
            _role("machine_1_state", "Machine 1 state", ANY, True),
            _role("machine_2_state", "Machine 2 state", ANY, False),
            _role("machine_3_state", "Machine 3 state", ANY, False),
            _role("machine_4_state", "Machine 4 state", ANY, False),
            _role("line_output", "Line output counter", NUMBER, False, "A counter; the board shows its increase over the time range."),
        ],
        "document": _doc([
            _w("w_title", "text", "", 0, 0, 12, 1, content="## Line status", show_title=False, border=False, background="transparent"),
            _w("w_m1", "status", "Machine 1", 0, 1, 3, 2, [_b("b_1", "machine_1_state")], variant="tile"),
            _w("w_m2", "status", "Machine 2", 3, 1, 3, 2, [_b("b_2", "machine_2_state")], variant="tile"),
            _w("w_m3", "status", "Machine 3", 6, 1, 3, 2, [_b("b_3", "machine_3_state")], variant="tile"),
            _w("w_m4", "status", "Machine 4", 9, 1, 3, 2, [_b("b_4", "machine_4_state")], variant="tile"),
            _w("w_timeline", "state_timeline", "States", 0, 3, 8, 6, [
                _b("b_1", "machine_1_state"), _b("b_2", "machine_2_state"), _b("b_3", "machine_3_state"), _b("b_4", "machine_4_state"),
            ]),
            _w("w_output", "kpi", "Output in range", 8, 3, 4, 3, [_b("b_out", "line_output")], value_mode="delta", sparkline=True),
        ], time_range={"kind": "relative", "last": "12h"}),
    },
    {
        "id": "energy_monitoring", "label": "Energy monitoring", "category": "energy",
        "description": "Active power, consumed energy, power factor, voltage and current.",
        "roles": [
            _role("active_power", "Active power", NUMBER, True),
            _role("energy_counter", "Energy counter", NUMBER, False, "Cumulative energy; consumption = increase over the time range."),
            _role("power_factor", "Power factor", NUMBER, False),
            _role("voltage", "Voltage", NUMBER, False),
            _role("current", "Current", NUMBER, False),
        ],
        "document": _doc([
            _w("w_power", "kpi", "Active power", 0, 0, 3, 3, [_b("b_power", "active_power")], sparkline=True),
            _w("w_energy", "kpi", "Energy in range", 3, 0, 3, 3, [_b("b_energy", "energy_counter")], value_mode="delta"),
            _w("w_pf", "gauge", "Power factor", 6, 0, 3, 4, [_b("b_pf", "power_factor")], min=0, max=1, decimals=2),
            _w("w_vi", "bar", "Voltage and current", 9, 0, 3, 4, [_b("b_v", "voltage"), _b("b_i", "current")]),
            _w("w_trend", "timeseries", "Power trend", 0, 4, 12, 6, [_b("b_power", "active_power")], variant="area"),
            _w("w_values", "latest_table", "Latest values", 0, 10, 6, 5, [
                _b("b_power", "active_power"), _b("b_energy", "energy_counter"), _b("b_pf", "power_factor"),
                _b("b_v", "voltage"), _b("b_i", "current"),
            ]),
        ], time_range={"kind": "relative", "last": "24h"}, refresh="1m"),
    },
    {
        "id": "multi_asset_comparison", "label": "Multi-asset comparison", "category": "compare",
        "description": "Cross-context comparison table, sparkline matrix and compact scalar grid.",
        "roles": [
            _role("primary_metric", "Primary metric", NUMBER, True),
            _role("secondary_metric", "Secondary metric", NUMBER, False),
            _role("unit_state", "State", ANY, False),
        ],
        "document": _doc([
            _w("w_grid", "value_grid", "Live values", 0, 0, 12, 3, [
                _b("b_1", "primary_metric"), _b("b_2", "secondary_metric"), _b("b_3", "unit_state"),
            ]),
            _w("w_comp", "asset_comparison", "Comparison matrix", 0, 3, 12, 5, [
                _b("b_1", "primary_metric"), _b("b_2", "secondary_metric"), _b("b_3", "unit_state"),
            ]),
            _w("w_spark", "sparkline_matrix", "Trends by source", 0, 8, 12, 5, [
                _b("b_1", "primary_metric"), _b("b_2", "secondary_metric"),
            ]),
        ]),
    },
    {
        "id": "historical_analysis", "label": "Historical analysis", "category": "trend",
        "description": "Multi-pane historical trend with summary statistics, heatmap matrix and status history.",
        "roles": [
            _role("series_a", "Primary series", NUMBER, True),
            _role("series_b", "Secondary series", NUMBER, False),
            _role("discrete_state", "Discrete state", ANY, False),
        ],
        "document": _doc([
            _w("w_trend", "timeseries", "Multi-pane trend", 0, 0, 12, 6, [
                _b("b_a", "series_a"), _b("b_b", "series_b"),
            ], pane_mode="by_unit", legend_values="minmaxavg"),
            _w("w_summary", "summary_table", "Statistics summary", 0, 6, 6, 5, [
                _b("b_a", "series_a"), _b("b_b", "series_b"),
            ]),
            _w("w_heat", "heatmap_matrix", "Matrix heatmap", 6, 6, 6, 5, [
                _b("b_a", "series_a"), _b("b_b", "series_b"),
            ]),
            _w("w_sh", "status_history", "Status buckets", 0, 11, 12, 4, [
                _b("b_s", "discrete_state"),
            ]),
        ], time_range={"kind": "relative", "last": "6h"}),
    },
    {
        "id": "distribution_quality", "label": "Distribution & ranking", "category": "distribution",
        "description": "Histogram, box plot, Pareto ranking and target deviation tracking.",
        "roles": [
            _role("metric_1", "Metric 1", NUMBER, True),
            _role("metric_2", "Metric 2", NUMBER, False),
            _role("metric_3", "Metric 3", NUMBER, False),
        ],
        "document": _doc([
            _w("w_hist", "histogram", "Sample distribution", 0, 0, 6, 5, [_b("b_1", "metric_1")]),
            _w("w_box", "boxplot", "Quartile box plot", 6, 0, 6, 5, [
                _b("b_1", "metric_1"), _b("b_2", "metric_2"), _b("b_3", "metric_3"),
            ]),
            _w("w_pareto", "pareto", "Pareto ranking", 0, 5, 6, 5, [
                _b("b_1", "metric_1"), _b("b_2", "metric_2"), _b("b_3", "metric_3"),
            ]),
            _w("w_dev", "deviation_chart", "Deviation from reference", 6, 5, 6, 5, [
                _b("b_a", "metric_1", widget_role="actual"),
            ]),
        ]),
    },
    {
        "id": "process_mimic_canvas", "label": "Process mimic canvas", "category": "industrial",
        "description": "Free-form coordinate mimic board with vessel, pump, valve, instruments and embedded charts.",
        "roles": [
            _role("process_level", "Vessel level / primary", NUMBER, True),
            _role("pump_speed", "Pump / drive metric", NUMBER, False),
            _role("valve_state", "Valve / line state", ANY, False),
        ],
        "document": _doc_v2(
            [
                _w("w_trend", "timeseries", "Process trend", 0, 0, 6, 4, [
                    _b("b_lvl", "process_level"), _b("b_spd", "pump_speed"),
                ]),
                _w("w_bullet", "bullet", "Level vs target", 6, 0, 4, 2, [
                    _b("b_lvl", "process_level", widget_role="actual"),
                ], target_value=75),
            ],
            [
                {"id": "o_vessel", "kind": "symbol", "label": "Vessel", "symbol_ref": {"id": "vessel_vertical", "version": 1},
                 "geometry": {"x": 120, "y": 140, "w": 120, "h": 200, "rotation": 0, "z_index": 2},
                 "bindings": [_b("b_lvl", "process_level", widget_role="level")]},
                {"id": "o_pump", "kind": "symbol", "label": "Pump", "symbol_ref": {"id": "pump_centrifugal", "version": 1},
                 "geometry": {"x": 380, "y": 240, "w": 110, "h": 100, "rotation": 0, "z_index": 2},
                 "bindings": [_b("b_spd", "pump_speed", widget_role="value")]},
                {"id": "o_valve", "kind": "symbol", "label": "Control valve", "symbol_ref": {"id": "valve_control", "version": 1},
                 "geometry": {"x": 620, "y": 245, "w": 100, "h": 96, "rotation": 0, "z_index": 2},
                 "bindings": [_b("b_val", "valve_state", widget_role="state")]},
                {"id": "o_pipe_1", "kind": "connector", "label": "Suction", "route": "orthogonal",
                 "from": {"object_id": "o_vessel", "port_id": "right"}, "to": {"object_id": "o_pump", "port_id": "inlet"},
                 "geometry": {"x": 0, "y": 0, "w": 10, "h": 10, "rotation": 0, "z_index": 1}},
                {"id": "o_pipe_2", "kind": "connector", "label": "Discharge", "route": "orthogonal",
                 "from": {"object_id": "o_pump", "port_id": "outlet"}, "to": {"object_id": "o_valve", "port_id": "in"},
                 "geometry": {"x": 0, "y": 0, "w": 10, "h": 10, "rotation": 0, "z_index": 1}},
                {"id": "o_w_bullet", "kind": "widget", "label": "Level bullet", "widget_id": "w_bullet",
                 "geometry": {"x": 860, "y": 80, "w": 620, "h": 180, "rotation": 0, "z_index": 3}},
                {"id": "o_w_trend", "kind": "widget", "label": "Process trend", "widget_id": "w_trend",
                 "geometry": {"x": 860, "y": 290, "w": 620, "h": 460, "rotation": 0, "z_index": 3}},
            ],
        ),
    },
)

BUILTIN_BY_ID = {t["id"]: t for t in BUILTIN}


def layout_mode_of(document: dict[str, Any]) -> str:
    """``"grid"`` or ``"canvas"``: how the template lays its content out (contract §3)."""
    settings = document.get("settings") or {}
    mode = str(settings.get("layout_mode") or "").strip().lower()
    if mode in ("grid", "canvas"):
        return mode
    return "canvas" if (document.get("objects") or int(document.get("schema_version") or 1) >= 2) else "grid"


def template_item(*, template_id: str, label: str, description: str, category: str, builtin: bool,
                  roles: list[dict[str, Any]], document: dict[str, Any], created_at: Any = None) -> dict[str, Any]:
    return {
        "id": template_id, "label": label, "description": description, "category": category, "builtin": builtin,
        "roles": [{k: r.get(k) for k in ("id", "label", "value_kinds", "required", "description")} for r in roles],
        "widget_count": len(document.get("widgets") or []), "variables": copy.deepcopy(document.get("variables") or []),
        "layout_mode": layout_mode_of(document), "object_count": len(document.get("objects") or []),
        "created_at": created_at,
    }


def builtin_items() -> list[dict[str, Any]]:
    return [template_item(template_id=t["id"], label=t["label"], description=t["description"], category=t["category"],
                          builtin=True, roles=t["roles"], document=t["document"]) for t in BUILTIN]


class RoleMapError(ValueError):
    def __init__(self, issues: list[dict[str, Any]]) -> None:
        super().__init__("invalid role map")
        self.issues = issues


def instantiate(template_document: dict[str, Any], roles: list[dict[str, Any]], role_map: dict[str, Any] | None) -> dict[str, Any]:
    """The dashboard document of a template with ``role_map`` applied (see module docstring).

    Raises :class:`RoleMapError` for an unknown role or an invalid mapped source.
    """
    role_map = dict(role_map or {})
    by_id = {r["id"]: r for r in roles}
    doc = copy.deepcopy(template_document)
    variable_ids = {v.get("id") for v in doc.get("variables") or []}
    problems: list[dict[str, Any]] = []
    mapped: dict[str, dict[str, Any]] = {}
    for role_id, raw in role_map.items():
        if role_id not in by_id:
            problems.append(issue("error", "ROLE_UNKNOWN", f"'{role_id}' is not a role of this template.", path=f"role_map.{role_id}"))
            continue
        src, code, message = normalize_source(raw)
        if src is None:
            problems.append(issue("error", code or "INVALID_REF", message, path=f"role_map.{role_id}"))
        elif src["kind"] == "role":
            problems.append(issue("error", "INVALID_REF", "A role must be mapped to a signal, model field or signal key.",
                                  path=f"role_map.{role_id}"))
        elif src["kind"] == "signal_key" and src["variable"] not in variable_ids:
            problems.append(issue("error", "VARIABLE_UNKNOWN", f"Variable '{src['variable']}' is not defined by this template.",
                                  path=f"role_map.{role_id}"))
        else:
            mapped[role_id] = src
    if problems:
        raise RoleMapError(problems)
    widgets = []
    for w in doc.get("widgets") or []:
        kept = []
        dropped = 0
        for b in w.get("bindings") or []:
            src = b.get("source") or {}
            if src.get("kind") == "role":
                role_id = src.get("role")
                if role_id in mapped:
                    b = {**b, "source": dict(mapped[role_id])}
                elif not (by_id.get(role_id) or {}).get("required", True):
                    dropped += 1
                    continue
            kept.append(b)
        wt = R.widget_type(w.get("type"))
        if dropped and not kept and wt is not None and wt.min_bindings > 0:
            continue
        widgets.append({**w, "bindings": kept})
    doc["widgets"] = widgets
    if "objects" in doc:
        objs = []
        for o in doc.get("objects") or []:
            kept_o = []
            for b in o.get("bindings") or []:
                src = b.get("source") or {}
                if src.get("kind") == "role":
                    role_id = src.get("role")
                    if role_id in mapped:
                        b = {**b, "source": dict(mapped[role_id])}
                    elif not (by_id.get(role_id) or {}).get("required", True):
                        continue
                kept_o.append(b)
            objs.append({**o, "bindings": kept_o})
        doc["objects"] = objs
    return doc


def template_from_document(document: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Turn a (normalized) dashboard document into ``(template document, roles)``: every distinct source becomes a role."""
    doc = copy.deepcopy(document)
    roles: dict[str, dict[str, Any]] = {}
    by_source: dict[str, str] = {}
    owners = [(w, list(R.WIDGET_TYPES[w["type"]].value_kinds) if w["type"] in R.WIDGET_TYPES else ANY, w.get("title"))
              for w in doc.get("widgets") or []]
    owners.extend((o, ANY, o.get("label")) for o in doc.get("objects") or [])
    for owner, kinds, owner_label in owners:
        for b in owner.get("bindings") or []:
            src = b["source"]
            if src["kind"] == "role":
                role_id = src["role"]
                roles.setdefault(role_id, _role(role_id, role_id.replace("_", " ").capitalize(), ANY, True))
            else:
                key = source_key(src)
                role_id = by_source.get(key)
                if role_id is None:
                    role_id = f"r_{len(by_source) + 1}"
                    while role_id in roles:
                        role_id += "_"
                    by_source[key] = role_id
                    label = (b.get("label") or owner_label or f"Source {len(by_source)}")[:120]
                    roles[role_id] = _role(role_id, label, ANY, True)
                b["source"] = {"kind": "role", "role": role_id}
            role = roles[role_id]
            if "any" not in kinds:
                current = role["value_kinds"]
                role["value_kinds"] = kinds if current == ANY else [k for k in current if k in kinds] or kinds
    for v in doc.get("variables") or []:
        v["default"] = None
    return doc, list(roles.values())


def check_builtin_templates() -> list[dict[str, Any]]:
    """Structural issues of the built-in templates (used by tests and at import in debug runs)."""
    out = []
    for t in BUILTIN:
        _doc_ok, issues = validate_structure(t["document"])
        out.extend({**i, "template": t["id"]} for i in issues)
    return out
