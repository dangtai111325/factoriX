"""Widget registry, option specs, theme presets and limits of the Dashboard Studio (contract ``dashboard.md`` §4).

The registry is the single source of truth for widget types: the API validates ``options`` with it
(:func:`normalize_options`) and the Studio renders its inspector from :func:`widget_types_payload`.
Every option has a spec (type, default, bounds, choices); unknown keys are rejected and missing keys are
filled from the defaults. Nothing here touches the database.
"""

from __future__ import annotations

import base64
import binascii
import math
import re
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from factorix.application.dashboards import properties as P
from factorix.modules.historian_service import DEFAULT_MAX_POINTS, MAX_SERIES

SCHEMA_VERSION = 1
SUPPORTED_SCHEMA_VERSIONS = (1, 2)

#: Grid columns per breakpoint (lg = 12, md = 6, sm = 1).
COLUMNS = {"lg": 12, "md": 6, "sm": 1}
MAX_WIDGET_HEIGHT = 40
MAX_Y = 2000
MAX_WIDGETS = 40
MAX_CANVAS_OBJECTS = 200
MAX_VARIABLES = 10
MAX_BINDINGS_PER_DOCUMENT = 400
MAX_RESOLVE_REFS = 400
MAX_DOCUMENT_BYTES = 1_500_000
MAX_V2_DOCUMENT_BYTES = 2_000_000
MAX_POINTS = 5000
MAX_WINDOW_DAYS = 366
MAX_THRESHOLDS = 10
MAX_MAPPINGS = 30
MAX_RANGES = 8
MAX_COLUMNS = 20
MAX_REGIONS = 5
MAX_REGION_VERTICES = 100
MAX_LIST_ITEMS = 101
MAX_IMAGE_CHARS = 400_000
MAX_CUSTOM_SYMBOLS = 24
MAX_CUSTOM_SYMBOL_PX = 512

LIMITS: dict[str, Any] = {
    "max_widgets": MAX_WIDGETS,
    "max_canvas_objects": MAX_CANVAS_OBJECTS,
    "max_variables": MAX_VARIABLES,
    "max_bindings_per_document": MAX_BINDINGS_PER_DOCUMENT,
    "max_series_per_query": MAX_SERIES,
    "default_max_points": DEFAULT_MAX_POINTS,
    "max_points": MAX_POINTS,
    "max_window_days": MAX_WINDOW_DAYS,
    "max_resolve_refs": MAX_RESOLVE_REFS,
    "max_document_bytes": MAX_DOCUMENT_BYTES,
    "max_v2_document_bytes": MAX_V2_DOCUMENT_BYTES,
    "max_widget_height": MAX_WIDGET_HEIGHT,
    "max_y": MAX_Y,
    "columns": dict(COLUMNS),
    "row_height": {"min": 24, "max": 96, "default": 40},
    "max_thresholds": MAX_THRESHOLDS,
    "max_mappings": MAX_MAPPINGS,
    "max_image_chars": MAX_IMAGE_CHARS,
    "max_custom_symbols": MAX_CUSTOM_SYMBOLS,
    "max_custom_symbol_px": MAX_CUSTOM_SYMBOL_PX,
}

RELATIVE_RANGES = ("5m", "15m", "30m", "1h", "3h", "6h", "12h", "24h", "2d", "7d", "30d")
REFRESH_CHOICES = ("live", "10s", "30s", "1m", "5m", "off")
THEME_PRESETS = ("factorix_light", "control_room_dark", "industrial_neutral")
PAGES = ("overview", "factory_structure", "factory_graph", "connections", "signals", "models", "storage", "historian")
VALUE_KINDS = ("number", "boolean", "string", "any")
OPTION_GROUPS = ("general", "data", "display", "thresholds", "style")
OPTION_TYPES = (
    "boolean", "integer", "number", "string", "text", "color", "enum", "enum_list",
    "thresholds", "mappings", "ranges", "string_list", "number_list", "columns", "regions", "image",
    "dashboard_ref", "page_ref", "resource_ref", "variable_ref",
)

COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_IMAGE_RE = re.compile(r"^data:image/(png|jpeg|webp|gif);base64,([A-Za-z0-9+/]+={0,2})$")
_VARIABLE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_MD_LINK_RE = re.compile(r"\]\(\s*<?([^)\s>]*)")
_MD_AUTOLINK_RE = re.compile(r"<([a-zA-Z][a-zA-Z0-9+.-]*:[^>\s]*)>")
_SAFE_LINK_RE = re.compile(r"^(https?://|/(?!/)|#)", re.IGNORECASE)


# ---------------------------------------------------------------------------------------------------------
# Specs
# ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class OptionSpec:
    key: str
    label: str
    group: str
    type: str
    default: Any
    min: float | None = None
    max: float | None = None
    choices: tuple[Any, ...] | None = None
    max_length: int | None = None
    help: str | None = None
    show_if: dict[str, Any] | None = None
    nullable: bool = False

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "key": self.key, "label": self.label, "group": self.group, "type": self.type,
            "default": _copy(self.default), "nullable": self.nullable,
        }
        for name in ("min", "max", "max_length", "help"):
            value = getattr(self, name)
            if value is not None:
                out[name] = value
        if self.choices is not None:
            out["choices"] = list(self.choices)
        if self.show_if is not None:
            out["show_if"] = {"key": self.show_if["key"], "in": list(self.show_if["in"])}
        return out


@dataclass(frozen=True)
class RoleSpec:
    id: str
    label: str
    required: bool
    max: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "label": self.label, "required": self.required, "max": self.max}


@dataclass(frozen=True)
class WidgetType:
    type: str
    label: str
    category: str
    description: str
    icon: str
    default_size: tuple[int, int]
    min_size: tuple[int, int]
    min_bindings: int
    max_bindings: int
    value_kinds: tuple[str, ...]
    history: str
    options: tuple[OptionSpec, ...] = ()
    roles: tuple[RoleSpec, ...] | None = None
    version: int = 1
    capability_gate: str | None = None
    release_tier: str = "core"
    property_targets: tuple[str, ...] = P.FRAME_PROPERTY_TARGETS
    all_options: tuple[OptionSpec, ...] = field(default=(), compare=False)

    @property
    def is_data(self) -> bool:
        return self.max_bindings > 0

    def option(self, key: str) -> OptionSpec | None:
        for spec in self.all_options:
            if spec.key == key:
                return spec
        return None

    def role(self, role_id: str | None) -> RoleSpec | None:
        for role in self.roles or ():
            if role.id == role_id:
                return role
        return None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "type": self.type, "version": self.version, "label": self.label, "category": self.category,
            "description": self.description, "icon": self.icon,
            "default_size": {"w": self.default_size[0], "h": self.default_size[1]},
            "min_size": {"w": self.min_size[0], "h": self.min_size[1]},
            "data": {
                "min_bindings": self.min_bindings, "max_bindings": self.max_bindings,
                "value_kinds": list(self.value_kinds), "history": self.history,
                "roles": [r.to_dict() for r in self.roles] if self.roles is not None else None,
            },
            "options": [o.to_dict() for o in self.all_options],
            "property_targets": list(self.property_targets),
            "release_tier": self.release_tier,
        }
        if self.capability_gate is not None:
            out["capability_gate"] = self.capability_gate
        return out


def _copy(value: Any) -> Any:
    if isinstance(value, list):
        return [_copy(v) for v in value]
    if isinstance(value, dict):
        return {k: _copy(v) for k, v in value.items()}
    return value


# Small constructors keep the table below readable.
def _bool(key: str, label: str, default: bool, group: str = "display", **kw: Any) -> OptionSpec:
    return OptionSpec(key, label, group, "boolean", default, **kw)


def _enum(key: str, label: str, choices: tuple[str, ...], default: str, group: str = "display", **kw: Any) -> OptionSpec:
    assert default in choices
    return OptionSpec(key, label, group, "enum", default, choices=choices, **kw)


def _int(key: str, label: str, default: int | None, lo: int, hi: int, group: str = "display", **kw: Any) -> OptionSpec:
    return OptionSpec(key, label, group, "integer", default, min=lo, max=hi, nullable=default is None, **kw)


def _num(key: str, label: str, default: float | None, group: str = "display", lo: float | None = None,
         hi: float | None = None, **kw: Any) -> OptionSpec:
    return OptionSpec(key, label, group, "number", default, min=lo, max=hi, nullable=default is None, **kw)


def _str(key: str, label: str, default: str, max_length: int, group: str = "display", **kw: Any) -> OptionSpec:
    return OptionSpec(key, label, group, "string", default, max_length=max_length, **kw)


def _color(key: str, label: str, default: str | None, group: str = "style", **kw: Any) -> OptionSpec:
    return OptionSpec(key, label, group, "color", default, nullable=default is None, **kw)


def _thresholds(help_text: str = "A value ≥ threshold takes its color; the highest matching threshold wins.") -> OptionSpec:
    return OptionSpec("thresholds", "Thresholds", "thresholds", "thresholds", [], help=help_text)


def _mappings() -> OptionSpec:
    return OptionSpec("mappings", "Value mappings", "thresholds", "mappings", [],
                      help="Map a value or a numeric range to a label and a color.")


def _ref(key: str, label: str, kind: str, group: str = "data", **kw: Any) -> OptionSpec:
    return OptionSpec(key, label, group, kind, None, nullable=True, **kw)


_VALUE_MODES = ("latest", "min", "max", "avg", "sum", "count", "delta", "first")
_HISTORY_MODE = _enum("history_mode", "History mode", ("operational", "recorded"), "operational", "data",
                      help="Operational shows available samples. Recorded uses the history saved by your recording policy.")
_MAX_POINTS = _int("max_points", "Max points", DEFAULT_MAX_POINTS, 100, MAX_POINTS, "data")
_FONT_SIZES = ("sm", "md", "lg", "xl")

COMMON_OPTIONS: tuple[OptionSpec, ...] = (
    _bool("show_title", "Show title", True, "general"),
    _str("description", "Description", "", 300, "general", help="Shown as a tooltip on the title."),
    _enum("background", "Background", ("inherit", "transparent", "custom"), "inherit", "style"),
    _color("background_color", "Background color", None, show_if={"key": "background", "in": ["custom"]}),
    _color("accent_color", "Accent color", None),
    _bool("border", "Border", True, "style"),
    _enum("padding", "Padding", ("compact", "normal", "roomy"), "normal", "style"),
    _enum("title_align", "Title alignment", ("left", "center"), "left", "style"),
)

DATA_OPTIONS: tuple[OptionSpec, ...] = (
    _int("decimals", "Decimals", None, 0, 8, help="Empty = automatic."),
    _bool("show_quality", "Show quality", True),
)


def _wt(type_: str, label: str, category: str, description: str, icon: str, size: tuple[int, int], min_size: tuple[int, int],
        bindings: tuple[int, int], kinds: tuple[str, ...], history: str, options: tuple[OptionSpec, ...],
        roles: tuple[RoleSpec, ...] | None = None, *, capability_gate: str | None = None, release_tier: str = "core") -> WidgetType:
    base = WidgetType(type_, label, category, description, icon, size, min_size, bindings[0], bindings[1], kinds, history,
                      options, roles, capability_gate=capability_gate, release_tier=release_tier)
    shared = COMMON_OPTIONS + (DATA_OPTIONS if base.is_data else ())
    keys = [o.key for o in shared + options]
    assert len(keys) == len(set(keys)), f"duplicate option key in {type_}"
    object.__setattr__(base, "all_options", shared + options)
    return base


def _enum_list(key: str, label: str, choices: tuple[str, ...], default: list[str], group: str = "display", **kw: Any) -> OptionSpec:
    assert all(c in choices for c in default)
    return OptionSpec(key, label, group, "enum_list", default, choices=choices, **kw)


_TYPES: tuple[WidgetType, ...] = (
    _wt("alarm_summary", "Alarm summary", "status",
        "Current visible alarm incidents and incidents needing action. Requires alarm access.",
        "bell", (3, 3), (2, 2), (0, 0), (), "none", ()),
    _wt("kpi", "Value", "value", "One value with optional reduction over the time range, sparkline and thresholds.", "gauge",
        (3, 3), (2, 2), (1, 1), ("number", "any"), "optional", (
            _enum("value_mode", "Value", _VALUE_MODES, "latest", "data",
                  help="Anything but latest reduces the Historian points of the widget time range."),
            _str("prefix", "Prefix", "", 24),
            _str("suffix", "Suffix", "", 24),
            _bool("show_unit", "Show unit", True),
            _bool("compact", "Compact numbers", False),
            _bool("sparkline", "Sparkline", False),
            _enum("color_mode", "Color mode", ("value", "background", "none"), "value"),
            _enum("font_size", "Font size", _FONT_SIZES, "lg"),
            _enum("icon", "Icon", ("none", "activity", "gauge", "thermometer", "zap", "droplet", "fan", "cpu", "factory",
                                   "building", "layers", "box", "globe", "flame", "sun", "shield", "truck"), "none"),
            _str("null_text", "Text when no value", "—", 24),
            _thresholds(),
        )),
    _wt("gauge", "Gauge", "value", "Radial, semicircle or bar gauge of a numeric value.", "circle-gauge",
        (3, 4), (2, 3), (1, 1), ("number",), "none", (
            _enum("variant", "Variant", ("radial", "semicircle", "horizontal", "vertical"), "radial"),
            _num("min", "Minimum", 0, "data"),
            _num("max", "Maximum", 100, "data"),
            _num("target", "Target", None, "data"),
            _bool("show_value", "Show value", True),
            _bool("show_ticks", "Show ticks", True),
            _thresholds(),
        )),
    _wt("progress", "Progress", "value", "Actual against a target (binding or fixed value).", "percent",
        (3, 2), (2, 2), (1, 2), ("number",), "none", (
            _num("target_value", "Target value", 100, "data", help="Used when there is no target binding."),
            _num("min", "Minimum", 0, "data"),
            _enum("direction", "Direction", ("horizontal", "vertical"), "horizontal"),
            _bool("show_percent", "Show percent", True),
            _bool("show_values", "Show values", True),
            _thresholds("Applied to the percent of the target."),
        ), roles=(RoleSpec("actual", "Actual", True), RoleSpec("target", "Target", False))),
    _wt("status", "Status", "status", "State indicator with value mappings.", "circle-dot",
        (3, 2), (2, 2), (1, 1), ("any",), "none", (
            _enum("variant", "Variant", ("led", "pill", "tile", "text"), "pill"),
            _mappings(),
            _bool("show_raw", "Show raw value", False),
            _bool("show_time", "Show time", True),
            _str("unknown_label", "Unknown label", "Unknown", 40),
            _color("unknown_color", "Unknown color", "#94A3B8"),
            _enum("blink", "Blink", ("off", "slow"), "off"),
        )),
    _wt("timeseries", "Time series", "trend", "Line, area, step or bar chart of up to 20 series from the Historian.", "chart-line",
        (6, 6), (3, 4), (1, MAX_SERIES), ("number",), "required", (
            _enum("variant", "Variant", ("line", "area", "step", "bar"), "line"),
            _bool("smooth", "Smooth", False),
            _bool("show_points", "Show points", False),
            _bool("stack", "Stack", False),
            _enum("legend", "Legend", ("top", "bottom", "right", "hidden"), "bottom"),
            _enum("legend_values", "Legend values", ("none", "last", "minmaxavg"), "none",
                  show_if={"key": "legend", "in": ["top", "bottom", "right"]}),
            _num("y_min", "Y min", None),
            _num("y_max", "Y max", None),
            _bool("split_axes_by_unit", "One axis per unit", True),
            _thresholds(),
            _bool("live_append", "Append live values", True, "data"),
            _HISTORY_MODE,
            _enum("resolution", "Resolution", ("auto", "raw"), "auto", "data"),
            _MAX_POINTS,
            _bool("quality_marks", "Quality marks", True),
            _bool("zoom", "Zoom", True),
            _enum("pane_mode", "Pane mode", ("combined", "by_unit", "by_series"), "combined", "display"),
            _int("line_width", "Line width", 2, 1, 5, "style"),
            _num("area_opacity", "Area opacity", 0.2, "style", lo=0.0, hi=1.0),
            _enum("envelope", "Min/Max envelope", ("off", "bucket_minmax"), "off", "data"),
            _enum("compare_range", "Compare period", ("none", "previous_equal"), "none", "data"),
            _bool("playback", "History playback", False, "display"),
            _enum("playback_speed", "Playback speed", ("0.5x", "1x", "2x", "5x", "10x"), "1x", "display",
                  show_if={"key": "playback", "in": [True]}),
            _str("cursor_group", "Cursor sync group", "", 40, "display"),
        )),
    _wt("state_timeline", "State timeline", "trend", "States over time, one lane per series.", "chart-gantt",
        (6, 4), (3, 3), (1, 10), ("any",), "required", (
            _mappings(),
            _bool("show_values", "Show values", True),
            _HISTORY_MODE,
            _MAX_POINTS,
        )),
    _wt("bar", "Bar chart", "compare", "Compare up to 20 values (latest or reduced over the time range).", "chart-column",
        (4, 5), (3, 3), (1, MAX_SERIES), ("number",), "optional", (
            _enum("value_mode", "Value", _VALUE_MODES, "latest", "data"),
            _enum("orientation", "Orientation", ("vertical", "horizontal"), "vertical"),
            _enum("group_mode", "Grouping", ("single", "grouped", "stacked"), "single"),
            _enum("sort", "Sort", ("none", "asc", "desc"), "none"),
            _bool("show_labels", "Show labels", True),
            _num("y_min", "Axis min", None),
            _num("y_max", "Axis max", None),
            _thresholds(),
        )),
    _wt("pie", "Pie chart", "compare", "Share of up to 12 values.", "chart-pie",
        (4, 5), (3, 4), (1, 12), ("number",), "optional", (
            _enum("value_mode", "Value", _VALUE_MODES, "latest", "data"),
            _bool("doughnut", "Doughnut", True),
            _int("inner_radius", "Inner radius (%)", 55, 0, 90, show_if={"key": "doughnut", "in": [True]}),
            _enum("label", "Slice label", ("percent", "value", "name", "none"), "percent"),
            _enum("legend", "Legend", ("right", "bottom", "hidden"), "right"),
            _bool("show_total", "Show total", True),
        )),
    _wt("histogram", "Histogram", "distribution", "Distribution of one series over the time range.", "chart-column-big",
        (4, 5), (3, 3), (1, 1), ("number",), "required", (
            _int("bin_count", "Bins", 0, 0, 100, "data", help="0 = automatic."),
            _bool("show_mean", "Show mean", True),
            _bool("show_median", "Show median", False),
            _HISTORY_MODE,
            _MAX_POINTS,
        )),
    _wt("scatter", "XY scatter", "distribution", "One series against another, paired by timestamp, line, or trajectory.", "chart-scatter",
        (4, 5), (3, 4), (2, 2), ("number",), "required", (
            _enum("variant", "Variant", ("scatter", "line", "line_points", "trajectory"), "scatter"),
            _enum("order", "Point order", ("time", "x_ascending"), "time"),
            _bool("connect_gaps", "Connect gaps", False),
            _enum("x_scale", "X scale", ("linear", "log"), "linear"),
            _enum("y_scale", "Y scale", ("linear", "log"), "linear"),
            _bool("show_direction", "Direction arrows", False),
            _int("pair_tolerance_ms", "Pairing tolerance (ms)", 1000, 0, 600_000, "data"),
            _int("point_size", "Point size", 6, 2, 20),
            _num("x_min", "X min", None),
            _num("x_max", "X max", None),
            _num("y_min", "Y min", None),
            _num("y_max", "Y max", None),
            _HISTORY_MODE,
            _MAX_POINTS,
        ), roles=(RoleSpec("x", "X axis", True), RoleSpec("y", "Y axis", True))),
    _wt("latest_table", "Latest values", "table", "Latest value, quality and freshness of up to 50 sources.", "table",
        (4, 6), (3, 3), (1, 50), ("any",), "none", (
            _bool("show_edge_health", "Edge status and freshness for bound signals", False),
            _bool("show_resource", "Show resource", True),
            _bool("show_unit", "Show unit", True),
            _bool("show_freshness", "Show freshness", True),
            _bool("show_time", "Show time", True),
            _enum("sort", "Sort", ("none", "label", "value"), "none"),
            _enum("density", "Density", ("compact", "normal"), "normal"),
            _thresholds(),
            _mappings(),
        )),
    _wt("history_table", "History table", "table", "Historian rows of up to 10 series.", "table-2",
        (6, 6), (3, 4), (1, 10), ("any",), "required", (
            _int("page_size", "Rows per page", 25, 10, 200),
            _enum("order", "Order", ("newest", "oldest"), "newest"),
            _HISTORY_MODE,
            _MAX_POINTS,
        )),
    _wt("equipment", "Equipment", "industrial", "Resource tile: status and up to 6 values.", "factory",
        (3, 4), (2, 3), (0, 7), ("any",), "none", (
            _enum("resource_source", "Resource", ("fixed", "variable"), "fixed", "data"),
            _ref("resource_id", "Resource", "resource_ref", show_if={"key": "resource_source", "in": ["fixed"]}),
            _ref("variable", "Variable", "variable_ref", show_if={"key": "resource_source", "in": ["variable"]}),
            _mappings(),
            _bool("show_time", "Show time", True),
            _enum("layout", "Layout", ("compact", "standard"), "standard"),
            _ref("link_dashboard_id", "Open dashboard", "dashboard_ref", "general"),
        ), roles=(RoleSpec("status", "Status", False), RoleSpec("value", "Value", False, max=6))),
    _wt("text", "Text", "content", "Markdown subset: headings, bold, italic, lists, code, links.", "type",
        (4, 2), (1, 1), (0, 0), (), "none", (
            OptionSpec("content", "Content", "general", "text", "", max_length=10_000,
                       help="Links may point to http(s) URLs or internal paths only."),
            _enum("font_size", "Font size", _FONT_SIZES, "md"),
            _enum("align", "Alignment", ("left", "center", "right"), "left"),
            _color("text_color", "Text color", None),
        )),
    _wt("image", "Image", "content", "Embedded PNG/JPEG/WebP/GIF image (no SVG, no remote URL).", "image",
        (3, 3), (1, 1), (0, 0), (), "none", (
            OptionSpec("image_data", "Image", "general", "image", None, nullable=True,
                       help="data:image/(png|jpeg|webp|gif);base64,… at most 400 000 characters."),
            _enum("fit", "Fit", ("contain", "cover", "fill"), "contain"),
            _str("alt", "Alternative text", "", 300, "general"),
        )),
    _wt("divider", "Divider", "content", "Horizontal or vertical separator with an optional label.", "minus",
        (12, 1), (1, 1), (0, 0), (), "none", (
            _str("label", "Label", "", 80, "general"),
            _enum("orientation", "Orientation", ("horizontal", "vertical"), "horizontal"),
            _int("thickness", "Thickness", 1, 1, 8),
            _enum("line_style", "Line style", ("solid", "dashed"), "solid"),
            _color("color", "Color", None),
        )),
    _wt("link", "Link", "content", "Navigate to another dashboard or a FactoriX page.", "link",
        (2, 1), (1, 1), (0, 0), (), "none", (
            _enum("target_type", "Target", ("dashboard", "page"), "dashboard", "general"),
            _ref("dashboard_id", "Dashboard", "dashboard_ref", "general", show_if={"key": "target_type", "in": ["dashboard"]}),
            OptionSpec("page", "Page", "general", "page_ref", "overview", show_if={"key": "target_type", "in": ["page"]}),
            _str("label", "Label", "Open", 40, "general"),
            _bool("carry_variables", "Carry variables", True, "general"),
            _enum("style", "Style", ("button", "card", "text"), "button"),
        )),
    # ---- R1 Universal Core Widgets (EX-01, EX-02, EX-04..EX-07, EX-10, EX-11, EX-14, EX-26, §18)
    _wt("asset_comparison", "Asset comparison", "table", "Matrix comparing multiple assets/contexts across arbitrary bound columns.", "columns-3",
        (12, 6), (4, 4), (1, MAX_SERIES), ("any",), "optional", (
            OptionSpec("columns", "Columns", "data", "columns", []),
            _enum("row_label", "Row label", ("name", "path"), "name"),
            _enum("value_mode", "Value mode", _VALUE_MODES, "latest", "data"),
            _enum("sort_dir", "Sort direction", ("asc", "desc"), "desc"),
            _int("page_size", "Rows per page", 25, 10, 100),
            _enum("conditional_style", "Highlight scope", ("cell", "row", "column"), "cell"),
            _bool("show_totals", "Show totals", False),
            _bool("show_unit", "Show unit", False),
            _HISTORY_MODE,
        )),
    _wt("summary_table", "Summary statistics", "table", "Multi-source summary statistics (min, max, avg, stddev, count, delta).", "table-properties",
        (8, 6), (4, 4), (1, MAX_SERIES), ("number", "any"), "required", (
            _enum_list("metrics", "Metrics", ("last", "first", "min", "max", "avg", "sum", "count", "delta", "stddev", "coverage"),
                       ["last", "min", "max", "avg"], "data"),
            _enum("orientation", "Orientation", ("source_rows", "metric_rows"), "source_rows"),
            _bool("show_units", "Show units", False),
            _bool("show_coverage", "Show coverage", True),
            _int("page_size", "Rows per page", 25, 10, 100),
            _enum("highlight", "Highlight", ("none", "row_minmax", "thresholds"), "none"),
            _thresholds(),
            _HISTORY_MODE,
            _MAX_POINTS,
        )),
    _wt("sparkline_matrix", "Sparkline matrix", "trend", "Compact table with inline sparklines and latest values per source.", "activity",
        (6, 6), (4, 3), (1, MAX_SERIES), ("number",), "required", (
            _int("sparkline_height", "Sparkline height (px)", 36, 24, 100),
            _enum_list("columns", "Columns", ("latest", "trend", "min", "max", "avg", "delta", "quality", "unit"),
                       ["latest", "trend"], "display"),
            _enum("scale_mode", "Y scale", ("independent", "shared_by_unit", "fixed"), "independent"),
            _num("fixed_min", "Fixed min", None),
            _num("fixed_max", "Fixed max", None),
            _enum("trend_style", "Trend style", ("line", "area", "step"), "line"),
            _bool("show_points", "Show points", False),
            _int("page_size", "Rows per page", 20, 5, 50),
            _bool("show_gap", "Show gap warnings", True),
            _HISTORY_MODE,
            _MAX_POINTS,
        )),
    _wt("bullet", "Bullet indicator", "value", "Actual value vs target marker and qualitative ranges.", "sliders-horizontal",
        (4, 2), (2, 2), (1, 2), ("number",), "none", (
            _enum("orientation", "Orientation", ("horizontal", "vertical"), "horizontal"),
            _num("min", "Minimum", 0, "data"),
            _num("max", "Maximum", 100, "data"),
            _num("target_value", "Target value", None, "data"),
            OptionSpec("ranges", "Qualitative ranges", "thresholds", "ranges", []),
            _bool("show_target", "Show target", True),
            _bool("show_range_labels", "Show range labels", True),
            _bool("show_axis", "Show axis", True),
            _bool("clamp_visual", "Clamp marker visually", True),
            _color("actual_color", "Actual bar color", None),
        ), roles=(RoleSpec("actual", "Actual", True), RoleSpec("target", "Target", False))),
    _wt("range_indicator", "Range & deviation", "value", "Current value relative to declared operating limits and target.", "move-horizontal",
        (4, 2), (2, 2), (1, 4), ("number",), "none", (
            _enum("range_source", "Range source", ("constant", "bindings"), "constant", "data"),
            _num("low", "Low bound", 0, "data"),
            _num("high", "High bound", 100, "data"),
            _num("target", "Target", None, "data"),
            _num("axis_min", "Axis min", None),
            _num("axis_max", "Axis max", None),
            _enum("variant", "Variant", ("band", "centered_marker", "compact"), "band"),
            _enum("show_deviation", "Show deviation", ("none", "absolute", "percent"), "absolute"),
            _thresholds(),
        ), roles=(RoleSpec("value", "Value", True), RoleSpec("low", "Low bound", False),
                  RoleSpec("high", "High bound", False), RoleSpec("target", "Target", False))),
    _wt("value_grid", "Value grid", "value", "Compact grid of scalar or digital readouts from heterogeneous sources.", "layout-grid",
        (6, 4), (3, 2), (1, 50), ("any",), "optional", (
            _enum("layout", "Layout", ("auto", "rows", "columns", "grid"), "auto"),
            _int("columns", "Columns", 3, 1, 8, show_if={"key": "layout", "in": ["grid"]}),
            _enum("variant", "Variant", ("plain", "digital", "compact"), "plain"),
            _bool("show_labels", "Show labels", True),
            _bool("show_units", "Show units", False),
            _enum("value_mode", "Value", _VALUE_MODES, "latest", "data"),
            _int("zero_pad", "Integer zero pad", 0, 0, 12),
            _mappings(),
            _thresholds(),
            _HISTORY_MODE,
        )),
    _wt("status_history", "Status history", "trend", "Discrete state matrix by fixed time bucket or observations.", "grid-2x2",
        (6, 4), (3, 3), (1, MAX_SERIES), ("any",), "required", (
            _enum("representation", "Mode", ("bucket", "observed"), "bucket", "data"),
            _int("bucket_ms", "Bucket (ms)", 60_000, 1000, 86_400_000, "data"),
            _enum("bucket_policy", "Bucket policy", ("last", "first", "dominant"), "last", "data"),
            _mappings(),
            _bool("show_labels", "Show cell labels", False),
            _int("row_height", "Row height (px)", 24, 16, 64),
            _int("cell_gap", "Cell gap (px)", 1, 0, 4),
            _color("missing_color", "Missing color", None),
            _enum("sort", "Sort", ("source_order", "label"), "source_order"),
            _HISTORY_MODE,
            _MAX_POINTS,
        )),
    _wt("heatmap_matrix", "Matrix heatmap", "compare", "2D numeric heatmap across resources/sources and time or category.", "flame",
        (6, 5), (4, 3), (1, MAX_SERIES), ("number",), "required", (
            _enum("x_dimension", "X axis", ("time", "category"), "time", "data"),
            _int("bucket_ms", "Bucket (ms)", 60_000, 1000, 86_400_000, "data"),
            _enum("aggregation", "Aggregation", ("avg", "min", "max", "sum", "count", "last"), "avg", "data"),
            _enum("color_scale", "Color scale", ("sequential", "diverging", "discrete"), "sequential"),
            _enum("palette", "Palette", ("theme", "viridis", "blue_red"), "theme"),
            _num("color_min", "Color min", None),
            _num("color_max", "Color max", None),
            _num("center", "Diverging center", None),
            _bool("show_values", "Show cell values", False),
            _enum("missing_style", "Missing style", ("hatch", "blank", "neutral"), "hatch"),
            _enum("normalize", "Row normalize", ("none", "row_zscore", "row_minmax"), "none"),
            _HISTORY_MODE,
            _MAX_POINTS,
        )),
    _wt("pareto", "Pareto chart", "compare", "Rank positive values in one unit. The cumulative curve includes all eligible sources in its denominator.", "bar-chart-3",
        (6, 5), (3, 3), (1, 50), ("number",), "optional", (
            _enum("value_mode", "Value", ("latest", "count", "sum", "avg"), "latest", "data"),
            _num("reference_percent", "Reference line (%)", 80, "display", lo=0, hi=100),
            _int("max_categories", "Max categories", 15, 2, 50),
            _enum("others", "Tail categories", ("group", "show_omitted"), "group"),
            _bool("show_cumulative", "Show cumulative curve", True),
            _bool("show_labels", "Show values", True),
            _bool("show_percent", "Show percentage in tooltip", True),
            _HISTORY_MODE,
        )),
    _wt("dashboard_list", "Dashboard list", "content", "Searchable list of tenant dashboards for navigation.", "list",
        (4, 5), (2, 2), (0, 0), (), "none", (
            _str("search", "Search filter", "", 120, "general"),
            _bool("show_archived", "Include archived", False, "general"),
            _bool("show_status", "Show status badges", True),
            _int("max_items", "Max items", 25, 1, 100),
            _bool("carry_variables", "Carry variables", True, "general"),
            _enum("open_mode", "Open in", ("current", "new_tab"), "current", "general"),
        )),
    _wt("collection", "Dynamic collection", "industrial", "Repeat a widget/template role layout across selected contexts.", "layers",
        (12, 6), (4, 3), (0, 100), ("any",), "optional", (
            _str("template_id", "Composite template", "", 80, "data"),
            _enum("context_kind", "Context kind", ("resource", "model"), "resource", "data"),
            _enum("layout", "Layout", ("wrap", "grid", "list"), "grid"),
            _int("columns", "Columns", 3, 1, 8, show_if={"key": "layout", "in": ["grid"]}),
            _int("min_item_width", "Min item width (px)", 220, 120, 800),
            _int("gap", "Gap (px)", 12, 0, 32),
            _int("page_size", "Page size", 12, 1, 30),
            _bool("show_context_name", "Show context name", True),
            _enum("empty_policy", "Missing roles", ("show", "hide"), "show"),
            _enum("value_mode", "Value mode", _VALUE_MODES, "latest", "data"),
        )),
    # ---- R2 Advanced Generic Widgets
    _wt("pivot_table", "Pivot table", "table", "Cross-tab summary table grouped by time bucket and source/category.", "table-cells-merge",
        (6, 5), (4, 3), (1, 50), ("any",), "optional", (
            _enum("reducer", "Reducer", ("count", "sum", "min", "max", "avg", "first", "last"), "avg", "data"),
            _enum("bucket", "Time bucket", ("none", "hour", "day", "week", "month"), "hour", "data"),
            _enum("empty_cell", "Empty cell", ("blank", "zero"), "blank"),
            _bool("show_row_totals", "Show row totals", True),
            _bool("show_column_totals", "Show column totals", True),
            _int("max_categories", "Max categories", 20, 2, 50),
            _enum("sort", "Sort", ("label_asc", "label_desc", "value_asc", "value_desc"), "label_asc"),
            _enum("cell_style", "Cell style", ("plain", "heat", "threshold"), "plain"),
            _thresholds(),
            _HISTORY_MODE,
            _MAX_POINTS,
        )),
    _wt("heatmap_distribution", "Time distribution", "distribution", "2D histogram showing how a numeric distribution evolves over time.", "bar-chart-horizontal",
        (6, 5), (4, 3), (1, 1), ("number",), "required", (
            _int("time_bucket_ms", "Time bucket (ms)", 60_000, 1000, 86_400_000, "data"),
            _enum("bin_mode", "Bin mode", ("count", "width", "explicit_edges"), "count", "data"),
            _int("bin_count", "Bin count", 20, 2, 100, "data", show_if={"key": "bin_mode", "in": ["count"]}),
            _num("bin_width", "Bin width", None, "data", lo=0.0001, show_if={"key": "bin_mode", "in": ["width"]}),
            OptionSpec("bin_edges", "Bin edges", "data", "number_list", [], show_if={"key": "bin_mode", "in": ["explicit_edges"]}),
            _enum("normalization", "Normalization", ("count", "column_fraction", "density"), "count", "data"),
            _enum("color_scale", "Color scale", ("linear", "log"), "linear"),
            _bool("show_legend", "Show legend", True),
            _HISTORY_MODE,
            _MAX_POINTS,
        )),
    _wt("calendar_heatmap", "Calendar heatmap", "distribution", "Daily or hourly calendar cells aggregated from history.", "calendar-days",
        (6, 4), (4, 3), (1, 1), ("number",), "required", (
            _enum("grain", "Grain", ("day", "hour"), "day", "data"),
            _enum("week_start", "Week starts on", ("monday", "sunday"), "monday"),
            _enum("aggregation", "Aggregation", ("avg", "min", "max", "sum", "count", "last"), "avg", "data"),
            _enum("layout", "Layout", ("weeks", "months"), "weeks"),
            _enum("palette", "Palette", ("sequential", "diverging"), "sequential"),
            _num("color_min", "Color min", None),
            _num("color_max", "Color max", None),
            _bool("show_months", "Show month labels", True),
            _bool("show_weekdays", "Show weekday labels", True),
            _int("range_days", "Range (days)", 90, 1, 366, "data"),
            _HISTORY_MODE,
            _MAX_POINTS,
        )),
    _wt("boxplot", "Box plot", "distribution", "Median, quartiles, whiskers and outliers across groups.", "candlestick-chart",
        (6, 5), (3, 3), (1, MAX_SERIES), ("number",), "required", (
            _enum("group_by", "Group by", ("source", "time_bucket"), "source", "data"),
            _enum("whisker", "Whisker method", ("tukey", "minmax", "percentile"), "tukey", "data"),
            _num("whisker_factor", "IQR factor", 1.5, "data", lo=0.1, hi=5.0, show_if={"key": "whisker", "in": ["tukey"]}),
            _bool("show_outliers", "Show outliers", True),
            _bool("show_mean", "Show mean marker", False),
            _enum("orientation", "Orientation", ("vertical", "horizontal"), "vertical"),
            _int("min_samples", "Minimum samples", 4, 1, 100, "data"),
            _HISTORY_MODE,
            _MAX_POINTS,
        )),
    _wt("waterfall", "Waterfall bridge", "compare", "Cumulative positive/negative contribution bridge across ordered bindings.", "git-commit-horizontal",
        (6, 5), (3, 3), (1, MAX_SERIES), ("number",), "optional", (
            _num("start", "Starting baseline", 0, "data"),
            _enum("order", "Order", ("configured", "value_desc"), "configured"),
            _bool("show_total", "Show ending total", True),
            _color("positive_color", "Positive color", None),
            _color("negative_color", "Negative color", None),
            _color("subtotal_color", "Total bar color", None),
            _bool("show_connectors", "Show connectors", True),
            _bool("show_labels", "Show value labels", True),
            _enum("value_mode", "Value", _VALUE_MODES, "latest", "data"),
            _HISTORY_MODE,
        )),
    _wt("ohlc", "OHLC range", "distribution", "Open/High/Low/Close range candle per time bucket.", "chart-candlestick",
        (6, 5), (4, 3), (1, 1), ("number",), "required", (
            _int("bucket_ms", "Bucket (ms)", 60_000, 1000, 86_400_000, "data"),
            _enum("body_style", "Body style", ("candle", "ohlc_bar"), "candle"),
            _color("up_color", "Rising color", None),
            _color("down_color", "Falling color", None),
            _bool("show_wicks", "Show high/low wicks", True),
            _HISTORY_MODE,
            _MAX_POINTS,
        ), release_tier="conditional"),
    _wt("radar", "Radar profile", "compare", "Radial comparison across 3 to 20 numeric metrics.", "hexagon",
        (5, 5), (3, 3), (3, MAX_SERIES), ("number",), "optional", (
            _enum("normalization", "Normalize axes", ("range", "none"), "range", "data"),
            _enum("shape", "Grid shape", ("polygon", "circle"), "polygon"),
            _num("fill_opacity", "Fill opacity", 0.15, "style", lo=0.0, hi=0.8),
            _bool("show_points", "Show points", True),
            _bool("show_axis_labels", "Show axis labels", True),
            _enum("value_mode", "Value", _VALUE_MODES, "latest", "data"),
            _HISTORY_MODE,
        )),
    _wt("parallel", "Parallel coordinates", "compare", "Timestamp-aligned multidimensional profile across 3..12 axes.", "sliders",
        (6, 5), (4, 3), (3, 12), ("number",), "required", (
            _num("line_opacity", "Line opacity", 0.35, "style", lo=0.05, hi=1.0),
            _bool("brush", "Enable axis brush", True),
            _enum("normalize", "Axis scale", ("per_axis", "raw"), "per_axis"),
            _int("max_rows", "Max aligned rows", 500, 10, 1000, "data"),
            _int("pair_tolerance_ms", "Alignment tolerance (ms)", 1000, 0, 600_000, "data"),
            _HISTORY_MODE,
            _MAX_POINTS,
        ), release_tier="conditional"),
    _wt("treemap", "Treemap hierarchy", "compare", "Share of positive weights by resource and signal. Bind comparable sources in one unit.", "layout-dashboard",
        (6, 5), (3, 3), (1, 50), ("number",), "optional", (
            _enum("layout", "Layout", ("treemap", "sunburst"), "treemap"),
            _enum("weight_mode", "Weight", ("latest", "sum", "avg", "count"), "latest", "data"),
            _int("levels", "Depth levels", 3, 1, 6),
            _enum("sort", "Sort", ("asc", "desc", "configured"), "desc"),
            _bool("show_labels", "Show labels", True),
            _bool("show_breadcrumb", "Show breadcrumb", True),
            _enum("zero_policy", "Zero values", ("hide", "list"), "hide"),
            _HISTORY_MODE,
        )),
    _wt("node_graph", "Node topology", "industrial", "See resource membership or choose Manual to place sensors using local X and Y percentages.", "share-2",
        (6, 6), (4, 4), (0, 50), ("any",), "none", (
            _enum("layout", "Layout", ("layered", "force", "manual"), "layered"),
            _enum("node_label", "Node labels", ("name", "value", "both"), "both"),
            _bool("show_arrows", "Show arrows", True),
            _enum("color_mode", "Color by", ("mapping", "group", "thresholds"), "mapping"),
            _bool("zoom", "Pan and zoom", True),
            _thresholds(),
            _mappings(),
        )),
    _wt("spatial_heatmap", "Spatial overlay", "industrial", "Use X and Y under Data sources to place sensors by percentage or pixels. Unplaced readings remain in a list.", "crosshair",
        (6, 5), (4, 3), (1, 50), ("number",), "none", (
            _enum("coordinate_mode", "Coordinates", ("normalized", "pixels"), "normalized"),
            _enum("render_mode", "Render mode", ("points", "cells"), "points"),
            _int("point_size", "Marker size (px)", 14, 2, 40),
            _enum("color_scale", "Color scale", ("sequential", "diverging"), "sequential"),
            _num("color_min", "Color min", None),
            _num("color_max", "Color max", None),
            _bool("show_labels", "Show labels", True),
            _enum("interpolation", "Interpolation", ("none", "idw"), "none"),
        ), release_tier="conditional"),
    _wt("event_log", "Event & quality log", "table", "Historical event, quality transition and gap audit stream.", "scroll-text",
        (6, 5), (3, 3), (1, MAX_SERIES), ("any",), "required", (
            _int("page_size", "Rows per page", 25, 10, 200),
            _enum("order", "Order", ("newest", "oldest"), "newest"),
            _mappings(),
            _HISTORY_MODE,
            _MAX_POINTS,
        ), release_tier="conditional"),
    # ---- R3 Specialized / Capability-Gated Widgets
    _wt("sankey", "Sankey flow", "compare", "Positive contributions by resource. Use comparable signals in one unit. Physical flow paths are unspecified.", "workflow",
        (6, 5), (4, 3), (2, 50), ("number",), "optional", (
            _enum("node_label", "Node labels", ("name", "total", "both"), "both"),
            _enum("weight_mode", "Weight mode", ("latest", "sum", "avg"), "latest", "data"),
            _enum("orientation", "Orientation", ("horizontal", "vertical"), "horizontal"),
            _int("node_width", "Node width (px)", 16, 8, 40),
            _int("node_gap", "Node gap (px)", 12, 4, 40),
            _num("edge_opacity", "Edge opacity", 0.45, "style", lo=0.1, hi=1.0),
            _bool("show_balance", "Show included total", True),
            _HISTORY_MODE,
        ), capability_gate="directed_flow", release_tier="specialized"),
    _wt("wind_rose", "Polar distribution", "distribution", "Angular-magnitude polar histogram across direction sectors.", "compass",
        (5, 5), (3, 3), (2, 2), ("number",), "required", (
            _enum("angle_unit", "Angle unit", ("degree", "radian"), "degree", "data"),
            _enum("angle_origin", "Zero origin", ("north", "east"), "north"),
            _enum("angle_direction", "Sweep", ("clockwise", "counterclockwise"), "clockwise"),
            _int("sectors", "Sectors", 16, 4, 36, "data"),
            OptionSpec("magnitude_edges", "Magnitude edges", "data", "number_list", []),
            _enum("normalization", "Normalization", ("count", "percent"), "count"),
            _int("pair_tolerance_ms", "Pairing tolerance (ms)", 1000, 0, 600_000, "data"),
            _HISTORY_MODE,
            _MAX_POINTS,
        ), roles=(RoleSpec("angle", "Angle", True), RoleSpec("magnitude", "Magnitude", True)),
        capability_gate="angular_magnitude", release_tier="specialized"),
    _wt("geomap", "Offline geomap", "industrial", "Local X and Y percentages from the top left, available offline. Open each source to position it.", "map-pin",
        (6, 5), (4, 3), (1, 50), ("any",), "none", (
            _enum("base_map", "Base layer", ("offline", "blank"), "offline"),
            _enum("marker_style", "Marker style", ("dot", "cluster"), "dot"),
            _int("marker_size", "Marker size", 12, 4, 40),
            _enum("color_by", "Color by", ("threshold", "mapping", "group"), "threshold"),
            _bool("show_labels", "Show labels", False),
            _bool("fit_bounds", "Fit bounds", True),
            _thresholds(),
            _mappings(),
        ), capability_gate="geospatial", release_tier="specialized"),
    _wt("gantt", "Interval Gantt", "trend", "Derived state/activity intervals with explicit gap & coverage bounds.", "calendar-range",
        (8, 5), (4, 3), (1, MAX_SERIES), ("any",), "required", (
            _enum("group_by", "Group by", ("source", "category"), "source"),
            _bool("show_duration", "Show duration", True),
            _mappings(),
            _HISTORY_MODE,
            _MAX_POINTS,
        ), capability_gate="event_intervals", release_tier="specialized"),
    _wt("deviation_chart", "Deviation chart", "trend", "Signed difference, percentage, or ratio against a reference.", "git-compare",
        (6, 5), (3, 3), (1, 2), ("number",), "required", (
            _enum("mode", "Deviation mode", ("absolute", "percent", "ratio"), "absolute", "data"),
            _num("reference_value", "Constant reference", 0, "data"),
            _int("pair_tolerance_ms", "Pairing tolerance (ms)", 1000, 0, 600_000, "data"),
            _num("y_min", "Y min", None),
            _num("y_max", "Y max", None),
            _bool("show_raw", "Show raw in tooltip", True),
            _thresholds(),
            _HISTORY_MODE,
            _MAX_POINTS,
        ), roles=(RoleSpec("actual", "Actual", True), RoleSpec("reference", "Reference", False)),
        release_tier="specialized"),
    _wt("operating_envelope", "Operating envelope", "distribution", "Compare GOOD raw XY pairs against your own rectangles or polygons. Without regions the points are unclassified.", "square-dashed",
        (6, 5), (3, 3), (2, 2), ("number",), "required", (
            _enum("region_kind", "Region kind", ("rectangle", "polygon"), "rectangle", "data"),
            OptionSpec("regions", "Envelope regions", "thresholds", "regions", []),
            _enum("boundary_policy", "Boundary", ("inclusive", "exclusive"), "inclusive"),
            _bool("show_points", "Show points", True),
            _bool("show_trajectory", "Connect in time order", False),
            _enum("x_scale", "X scale", ("linear", "log"), "linear"),
            _enum("y_scale", "Y scale", ("linear", "log"), "linear"),
            _int("pair_tolerance_ms", "Pairing tolerance (ms)", 1000, 0, 600_000, "data"),
            _num("reference_opacity", "Region opacity", 0.15, "style", lo=0.0, hi=0.5),
            _HISTORY_MODE,
            _MAX_POINTS,
        ), roles=(RoleSpec("x", "X axis", True), RoleSpec("y", "Y axis", True)),
        release_tier="specialized"),
    _wt("spc", "SPC control chart", "distribution", "Individuals and moving ranges for consecutive GOOD raw samples. Computed limits follow the visible window.", "line-chart",
        (8, 5), (4, 4), (1, 1), ("number",), "required", (
            _enum("chart_type", "Chart type", ("individuals_mr", "xbar_r", "xbar_s", "p", "np", "c", "u"), "individuals_mr", "data"),
            _enum("limit_mode", "Control limits", ("supplied", "baseline_compute"), "supplied", "data"),
            _int("subgroup_size", "Subgroup size (unused for Individuals)", 5, 2, 25, "data"),
            _num("center_line", "Center line (CL)", None, "thresholds"),
            _num("ucl", "Upper control limit (UCL)", None, "thresholds"),
            _num("lcl", "Lower control limit (LCL)", None, "thresholds"),
            _num("usl", "Upper spec limit (USL)", None, "thresholds"),
            _num("lsl", "Lower spec limit (LSL)", None, "thresholds"),
            _bool("show_mr", "Show moving range / R", True),
            _HISTORY_MODE,
            _MAX_POINTS,
        ), capability_gate="spc_exact", release_tier="specialized"),
    _wt("frequency_spectrum", "Frequency spectrum", "distribution", "FFT of contiguous, uniformly sampled raw waveform data. Frequency bins require explicit frequency metadata.", "audio-waveform",
        (6, 5), (4, 3), (1, 4), ("number",), "required", (
            _enum("input_kind", "Input kind", ("spectrum", "waveform"), "spectrum", "data"),
            _enum("view", "View", ("spectrum", "spectrogram"), "spectrum"),
            _enum("frequency_unit", "Frequency unit", ("hz", "khz"), "hz"),
            _enum("window", "Window", ("hann", "rectangular"), "hann", "data"),
            _int("fft_size", "FFT size", 1024, 128, 16_384, "data"),
            _num("sample_rate_hz", "Sample rate (Hz)", None, "data", lo=0.1),
            _num("frequency_min", "Min frequency", 0, "display", lo=0),
            _num("frequency_max", "Max frequency", None, "display", lo=0.1),
            _enum("axis_scale", "Amplitude scale", ("linear", "log"), "linear"),
            _bool("show_peaks", "Mark peaks", True),
            _HISTORY_MODE,
            _MAX_POINTS,
        ), capability_gate="waveform_spectrum", release_tier="specialized"),
    _wt("capability_distribution", "Capability distribution", "distribution", "Exact sample histogram with spec limits and gated Cp/Cpk indices.", "bar-chart-2",
        (6, 5), (4, 3), (1, 1), ("number",), "required", (
            _bool("show_histogram", "Show histogram", True),
            _num("lsl", "Lower spec limit (LSL)", None, "thresholds"),
            _num("usl", "Upper spec limit (USL)", None, "thresholds"),
            _enum("sigma_kind", "Sigma definition", ("within", "overall"), "within", "data"),
            _bool("show_indices", "Show Cp / Cpk when valid", False),
            _int("min_samples", "Min samples", 30, 2, 1000, "data"),
            _int("bin_count", "Bins", 20, 2, 100, "data"),
            _bool("show_assumptions", "Show statistical assumptions", True),
            _HISTORY_MODE,
            _MAX_POINTS,
        ), release_tier="specialized"),
)

WIDGET_TYPES: dict[str, WidgetType] = {t.type: t for t in _TYPES}


def widget_type(type_key: Any) -> WidgetType | None:
    return WIDGET_TYPES.get(type_key) if isinstance(type_key, str) else None


def widget_types_payload() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "supported_schema_versions": list(SUPPORTED_SCHEMA_VERSIONS),
        "widget_types": [t.to_dict() for t in _TYPES],
        "limits": _copy(LIMITS),
        "property_specs": P.property_specs_payload(),
        "enums": {
            "relative_ranges": list(RELATIVE_RANGES), "refresh": list(REFRESH_CHOICES),
            "theme_presets": list(THEME_PRESETS), "pages": list(PAGES), "value_kinds": list(VALUE_KINDS),
            "option_groups": list(OPTION_GROUPS), "option_types": list(OPTION_TYPES),
        },
    }


# ---------------------------------------------------------------------------------------------------------
# Theme presets (design tokens; no CSS)
# ---------------------------------------------------------------------------------------------------------

THEMES: tuple[dict[str, Any], ...] = (
    {
        "id": "factorix_light", "label": "FactoriX Light",
        "description": "The FactoriX application palette on a light canvas.",
        "tokens": {
            "canvas": "#F6F8FC", "surface": "#FFFFFF", "surface_alt": "#F9FAFD", "text": "#111B37",
            "text_muted": "#657794", "border": "#E3EAF3", "accent": "#2A82E7", "good": "#0DBA67",
            "warning": "#FFAA23", "bad": "#F2343B", "stale": "#94A3B8",
            "palette": ["#2A82E7", "#21B5AE", "#8858EA", "#FFAA23", "#0DBA67", "#D9468F", "#334568", "#94A3B8"],
            "chart_grid": "#E3EAF3", "chart_axis": "#657794", "radius": 12, "gap": 12, "font_scale": 1.0, "dark": False,
        },
    },
    {
        "id": "control_room_dark", "label": "Control Room Dark",
        "description": "Low-glare dark theme for wall displays and control rooms.",
        "tokens": {
            "canvas": "#0B1220", "surface": "#111A2E", "surface_alt": "#18233B", "text": "#E6ECF5",
            "text_muted": "#8FA0BC", "border": "#24314D", "accent": "#3B9EFF", "good": "#22C55E",
            "warning": "#F5B638", "bad": "#F25560", "stale": "#64748B",
            "palette": ["#3B9EFF", "#2DD4BF", "#A78BFA", "#F5B638", "#22C55E", "#F472B6", "#F97316", "#94A3B8"],
            "chart_grid": "#1F2A44", "chart_axis": "#8FA0BC", "radius": 10, "gap": 10, "font_scale": 1.0, "dark": True,
        },
    },
    {
        "id": "industrial_neutral", "label": "Industrial Neutral",
        "description": "Neutral greys with restrained accents for dense engineering screens.",
        "tokens": {
            "canvas": "#EEF0F2", "surface": "#FFFFFF", "surface_alt": "#F5F6F7", "text": "#1F2933",
            "text_muted": "#616E7C", "border": "#D9DEE3", "accent": "#1F6FB2", "good": "#2F9E44",
            "warning": "#E8A317", "bad": "#D64545", "stale": "#9AA5B1",
            "palette": ["#1F6FB2", "#2F9E44", "#E8A317", "#7B5EA7", "#0F9D9A", "#D64545", "#52606D", "#B07A3F"],
            "chart_grid": "#E4E7EB", "chart_axis": "#616E7C", "radius": 6, "gap": 8, "font_scale": 1.0, "dark": False,
        },
    },
)

assert tuple(t["id"] for t in THEMES) == THEME_PRESETS
# ``accent`` is the default data fill (bars, gauges, progress, series 1): never an alarm color.
assert all(t["tokens"]["accent"] == t["tokens"]["palette"][0] != t["tokens"]["bad"] for t in THEMES)


def themes_payload() -> dict[str, Any]:
    return {"items": _copy(list(THEMES))}


# ---------------------------------------------------------------------------------------------------------
# Option validation
# ---------------------------------------------------------------------------------------------------------


class OptionError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def is_color(value: Any) -> bool:
    return isinstance(value, str) and bool(COLOR_RE.match(value))


def canonical_uuid(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return str(UUID(value))
    except ValueError:
        return None


_IMAGE_MAGIC = {
    "png": (b"\x89PNG\r\n\x1a\n",),
    "jpeg": (b"\xff\xd8\xff",),
    "gif": (b"GIF87a", b"GIF89a"),
}


def check_image(value: str) -> None:
    """Raise :class:`OptionError` unless ``value`` is a bounded base64 data URL of a raster image."""
    if len(value) > MAX_IMAGE_CHARS:
        raise OptionError("IMAGE_TOO_LARGE", f"The image is larger than {MAX_IMAGE_CHARS} characters.")
    match = _IMAGE_RE.match(value)
    if not match:
        raise OptionError("IMAGE_INVALID", "Only data:image/(png|jpeg|webp|gif);base64 images are accepted (no SVG, no URL).")
    kind, payload = match.group(1), match.group(2)
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        raise OptionError("IMAGE_INVALID", "The image is not valid base64.") from None
    if kind == "webp":
        ok = len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
    else:
        ok = any(raw.startswith(m) for m in _IMAGE_MAGIC[kind])
    if not ok:
        raise OptionError("IMAGE_INVALID", f"The image content is not {kind.upper()}.")


def check_png_image(value: str) -> tuple[int, int]:
    """Validate a PNG data URL and return its ``(width, height)`` read from the IHDR chunk.

    Custom canvas symbols must stay lossless and self-contained, so only ``data:image/png;base64``
    is accepted (no SVG, no remote URL, no other raster format).
    """
    if not isinstance(value, str):
        raise OptionError("IMAGE_INVALID", "The image must be a data URL string.")
    if not value.startswith("data:image/png;base64,"):
        raise OptionError("IMAGE_INVALID", "Custom symbols accept only data:image/png;base64 images (no SVG, no URL, no other format).")
    check_image(value)
    raw = base64.b64decode(value[len("data:image/png;base64,"):], validate=True)
    if len(raw) < 24 or raw[12:16] != b"IHDR":
        raise OptionError("IMAGE_INVALID", "The PNG does not start with an IHDR chunk.")
    if int.from_bytes(raw[8:12], "big") != 13:
        raise OptionError("IMAGE_INVALID", "The PNG IHDR chunk must be 13 bytes long.")
    width = int.from_bytes(raw[16:20], "big")
    height = int.from_bytes(raw[20:24], "big")
    if width < 1 or height < 1:
        raise OptionError("IMAGE_INVALID", "The PNG declares an empty pixel size.")
    return width, height


def unsafe_links(content: str) -> list[str]:
    """Markdown link targets that are neither http(s) URLs nor internal paths (``/…``, ``#…``)."""
    targets = [m.group(1) for m in _MD_LINK_RE.finditer(content)] + [m.group(1) for m in _MD_AUTOLINK_RE.finditer(content)]
    return [t for t in targets if t and not _SAFE_LINK_RE.match(t)]


def _check_range(spec: OptionSpec, value: float) -> None:
    if spec.min is not None and value < spec.min:
        raise OptionError("OUT_OF_RANGE", f"Must be ≥ {spec.min}.")
    if spec.max is not None and value > spec.max:
        raise OptionError("OUT_OF_RANGE", f"Must be ≤ {spec.max}.")


def _thresholds_value(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise OptionError("THRESHOLD_INVALID", "Thresholds must be a list.")
    if len(value) > MAX_THRESHOLDS:
        raise OptionError("THRESHOLD_INVALID", f"At most {MAX_THRESHOLDS} thresholds.")
    out = []
    for i, item in enumerate(value):
        if not isinstance(item, dict):
            raise OptionError("THRESHOLD_INVALID", f"Threshold {i + 1} must be an object.")
        extra = set(item) - {"value", "color", "label"}
        if extra:
            raise OptionError("THRESHOLD_INVALID", f"Threshold {i + 1}: unknown key(s) {', '.join(sorted(extra))}.")
        if not is_number(item.get("value")):
            raise OptionError("THRESHOLD_INVALID", f"Threshold {i + 1}: value must be a finite number.")
        if not is_color(item.get("color")):
            raise OptionError("THRESHOLD_INVALID", f"Threshold {i + 1}: color must be #RRGGBB.")
        label = item.get("label", "")
        if not isinstance(label, str) or len(label) > 40:
            raise OptionError("THRESHOLD_INVALID", f"Threshold {i + 1}: label must be a string of at most 40 characters.")
        out.append({"value": item["value"], "color": item["color"], "label": label})
    values = [t["value"] for t in out]
    if len(values) != len(set(values)):
        raise OptionError("THRESHOLD_INVALID", "Two thresholds have the same value.")
    return out


def _mappings_value(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise OptionError("MAPPING_INVALID", "Mappings must be a list.")
    if len(value) > MAX_MAPPINGS:
        raise OptionError("MAPPING_INVALID", f"At most {MAX_MAPPINGS} mappings.")
    out = []
    for i, item in enumerate(value):
        n = i + 1
        if not isinstance(item, dict):
            raise OptionError("MAPPING_INVALID", f"Mapping {n} must be an object.")
        kind = item.get("kind")
        label = item.get("label", "")
        color = item.get("color")
        if not isinstance(label, str) or len(label) > 40:
            raise OptionError("MAPPING_INVALID", f"Mapping {n}: label must be a string of at most 40 characters.")
        if color is not None and not is_color(color):
            raise OptionError("MAPPING_INVALID", f"Mapping {n}: color must be #RRGGBB or null.")
        if kind == "value":
            extra = set(item) - {"kind", "value", "label", "color"}
            if extra:
                raise OptionError("MAPPING_INVALID", f"Mapping {n}: unknown key(s) {', '.join(sorted(extra))}.")
            raw = item.get("value")
            if not isinstance(raw, str) or len(raw) > 80:
                raise OptionError("MAPPING_INVALID", f"Mapping {n}: value must be a string of at most 80 characters.")
            out.append({"kind": "value", "value": raw, "label": label, "color": color})
        elif kind == "range":
            extra = set(item) - {"kind", "from", "to", "label", "color"}
            if extra:
                raise OptionError("MAPPING_INVALID", f"Mapping {n}: unknown key(s) {', '.join(sorted(extra))}.")
            lo, hi = item.get("from"), item.get("to")
            for name, bound in (("from", lo), ("to", hi)):
                if bound is not None and not is_number(bound):
                    raise OptionError("MAPPING_INVALID", f"Mapping {n}: {name} must be a finite number or null.")
            if lo is not None and hi is not None and not lo < hi:
                raise OptionError("MAPPING_INVALID", f"Mapping {n}: from must be lower than to.")
            out.append({"kind": "range", "from": lo, "to": hi, "label": label, "color": color})
        else:
            raise OptionError("MAPPING_INVALID", f"Mapping {n}: kind must be 'value' or 'range'.")
    return out


def _ranges_value(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise OptionError("RANGE_INVALID", "Ranges must be a list.")
    if len(value) > MAX_RANGES:
        raise OptionError("RANGE_INVALID", f"At most {MAX_RANGES} ranges.")
    out: list[dict[str, Any]] = []
    for i, item in enumerate(value):
        n = i + 1
        if not isinstance(item, dict):
            raise OptionError("RANGE_INVALID", f"Range {n} must be an object.")
        extra = set(item) - {"from", "to", "color", "label"}
        if extra:
            raise OptionError("RANGE_INVALID", f"Range {n}: unknown key(s) {', '.join(sorted(extra))}.")
        lo, hi = item.get("from"), item.get("to")
        if not (is_number(lo) and is_number(hi)) or not float(lo) < float(hi):
            raise OptionError("RANGE_INVALID", f"Range {n}: 'from' must be strictly less than 'to' (finite numbers).")
        color = item.get("color")
        if not is_color(color):
            raise OptionError("RANGE_INVALID", f"Range {n}: color must be #RRGGBB.")
        label = item.get("label", "")
        if not isinstance(label, str) or len(label) > 40:
            raise OptionError("RANGE_INVALID", f"Range {n}: label must be a string of at most 40 chars.")
        out.append({"from": float(lo), "to": float(hi), "color": color, "label": label})
    ordered = sorted(out, key=lambda r: (r["from"], r["to"]))
    for a, b in zip(ordered, ordered[1:]):
        if a["to"] > b["from"]:
            raise OptionError("RANGE_INVALID", "Qualitative ranges may not overlap.")
    return out


def _columns_value(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise OptionError("COLUMN_INVALID", "Columns must be a list.")
    if len(value) > MAX_COLUMNS:
        raise OptionError("COLUMN_INVALID", f"At most {MAX_COLUMNS} columns.")
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for i, item in enumerate(value):
        n = i + 1
        if not isinstance(item, dict):
            raise OptionError("COLUMN_INVALID", f"Column {n} must be an object.")
        extra = set(item) - {"id", "label", "binding_id", "mode", "decimals", "width", "align"}
        if extra:
            raise OptionError("COLUMN_INVALID", f"Column {n}: unknown key(s) {', '.join(sorted(extra))}.")
        cid = item.get("id")
        if not isinstance(cid, str) or not re.match(r"^[A-Za-z0-9_-]{1,40}$", cid):
            raise OptionError("COLUMN_INVALID", f"Column {n}: id must match ^[A-Za-z0-9_-]{{1,40}}$.")
        if cid in seen_ids:
            raise OptionError("COLUMN_INVALID", f"Duplicate column id '{cid}'.")
        seen_ids.add(cid)
        label = item.get("label", cid)
        if not isinstance(label, str) or len(label) > 80:
            raise OptionError("COLUMN_INVALID", f"Column {n}: label max 80 chars.")
        mode = item.get("mode", "latest")
        if mode not in _VALUE_MODES:
            raise OptionError("COLUMN_INVALID", f"Column {n}: invalid value mode.")
        width = item.get("width", 140)
        if not isinstance(width, int) or isinstance(width, bool) or not (80 <= width <= 480):
            raise OptionError("COLUMN_INVALID", f"Column {n}: width must be 80..480 px.")
        align = item.get("align", "left")
        if align not in ("left", "center", "right"):
            raise OptionError("COLUMN_INVALID", f"Column {n}: align must be left, center or right.")
        decimals = item.get("decimals")
        if decimals is not None and (not isinstance(decimals, int) or isinstance(decimals, bool) or not (0 <= decimals <= 8)):
            raise OptionError("COLUMN_INVALID", f"Column {n}: decimals must be null or 0..8.")
        binding_id = item.get("binding_id")
        if binding_id is not None and not isinstance(binding_id, str):
            raise OptionError("COLUMN_INVALID", f"Column {n}: binding_id must be a string.")
        out.append({"id": cid, "label": label, "binding_id": binding_id, "mode": mode, "decimals": decimals, "width": width, "align": align})
    return out


def _segments_intersect(p1: list[float], p2: list[float], p3: list[float], p4: list[float]) -> bool:
    def ccw(a: list[float], b: list[float], c: list[float]) -> float:
        return (c[1] - a[1]) * (b[0] - a[0]) - (b[1] - a[1]) * (c[0] - a[0])

    d1 = ccw(p3, p4, p1)
    d2 = ccw(p3, p4, p2)
    d3 = ccw(p1, p2, p3)
    d4 = ccw(p1, p2, p4)
    return ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and ((d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0))


def _regions_value(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise OptionError("REGION_INVALID", "Regions must be a list.")
    if len(value) > MAX_REGIONS:
        raise OptionError("REGION_INVALID", f"At most {MAX_REGIONS} regions.")
    out: list[dict[str, Any]] = []
    for i, item in enumerate(value):
        n = i + 1
        if not isinstance(item, dict):
            raise OptionError("REGION_INVALID", f"Region {n} must be an object.")
        extra = set(item) - {"id", "label", "color", "vertices"}
        if extra:
            raise OptionError("REGION_INVALID", f"Region {n}: unknown key(s) {', '.join(sorted(extra))}.")
        rid = item.get("id", f"reg_{n}")
        if not isinstance(rid, str) or not re.match(r"^[A-Za-z0-9_-]{1,40}$", rid):
            raise OptionError("REGION_INVALID", f"Region {n}: invalid id.")
        label = item.get("label", "")
        if not isinstance(label, str) or len(label) > 60:
            raise OptionError("REGION_INVALID", f"Region {n}: label max 60 chars.")
        color = item.get("color", "#2A82E7")
        if color is not None and not is_color(color):
            raise OptionError("REGION_INVALID", f"Region {n}: color must be #RRGGBB.")
        verts = item.get("vertices")
        if not isinstance(verts, list) or not (3 <= len(verts) <= MAX_REGION_VERTICES):
            raise OptionError("REGION_INVALID", f"Region {n}: requires 3..{MAX_REGION_VERTICES} [x, y] vertices.")
        pts: list[list[float]] = []
        for v in verts:
            if not isinstance(v, (list, tuple)) or len(v) != 2 or not (is_number(v[0]) and is_number(v[1])):
                raise OptionError("REGION_INVALID", f"Region {n}: vertices must be [finite x, finite y].")
            pts.append([float(v[0]), float(v[1])])
        # Reject self-intersecting polygon edges (e.g. bowtie polygons).
        m = len(pts)
        for a in range(m):
            p1, p2 = pts[a], pts[(a + 1) % m]
            for b in range(a + 2, m):
                if a == 0 and b == m - 1:
                    continue
                if _segments_intersect(p1, p2, pts[b], pts[(b + 1) % m]):
                    raise OptionError("REGION_INVALID", f"Region {n}: polygon edges cannot self-intersect.")
        out.append({"id": rid, "label": label, "color": color, "vertices": pts})
    return out


def validate_option(spec: OptionSpec, value: Any, *, variable_ids: frozenset[str] | set[str] = frozenset()) -> Any:
    """Return the normalized value of one option or raise :class:`OptionError`."""
    if value is None:
        if spec.nullable:
            return None
        raise OptionError("REQUIRED", "A value is required.")
    t = spec.type
    if t == "boolean":
        if not isinstance(value, bool):
            raise OptionError("INVALID_TYPE", "Must be true or false.")
        return value
    if t == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            raise OptionError("INVALID_TYPE", "Must be an integer.")
        _check_range(spec, value)
        return value
    if t == "number":
        if not is_number(value):
            raise OptionError("INVALID_TYPE", "Must be a finite number.")
        _check_range(spec, float(value))
        return value
    if t in ("string", "text"):
        if not isinstance(value, str):
            raise OptionError("INVALID_TYPE", "Must be a string.")
        if spec.max_length is not None and len(value) > spec.max_length:
            raise OptionError("TOO_LONG", f"At most {spec.max_length} characters.")
        if t == "text":
            bad = unsafe_links(value)
            if bad:
                raise OptionError("LINK_INVALID", f"Links must point to http(s) URLs or internal paths: {bad[0][:60]}")
        return value
    if t == "color":
        if not is_color(value):
            raise OptionError("INVALID_COLOR", "Must be a #RRGGBB color.")
        return value
    if t == "enum":
        if value not in (spec.choices or ()):
            raise OptionError("INVALID_CHOICE", f"Must be one of: {', '.join(map(str, spec.choices or ()))}.")
        return value
    if t == "enum_list":
        if not isinstance(value, list):
            raise OptionError("INVALID_TYPE", "Must be a list of choices.")
        if len(value) > MAX_LIST_ITEMS:
            raise OptionError("OUT_OF_RANGE", f"At most {MAX_LIST_ITEMS} items.")
        allowed = spec.choices or ()
        seen: set[str] = set()
        out_list: list[str] = []
        for item in value:
            if not isinstance(item, str) or item not in allowed:
                raise OptionError("INVALID_CHOICE", f"Items must be from: {', '.join(map(str, allowed))}.")
            if item not in seen:
                seen.add(item)
                out_list.append(item)
        return out_list
    if t == "string_list":
        if not isinstance(value, list) or len(value) > MAX_LIST_ITEMS:
            raise OptionError("INVALID_TYPE", f"Must be a list of at most {MAX_LIST_ITEMS} strings.")
        for item in value:
            if not isinstance(item, str) or len(item) > 120:
                raise OptionError("INVALID_TYPE", "Each item must be a string of at most 120 chars.")
        return list(value)
    if t == "number_list":
        if not isinstance(value, list) or len(value) > MAX_LIST_ITEMS:
            raise OptionError("INVALID_TYPE", f"Must be a list of at most {MAX_LIST_ITEMS} finite numbers.")
        for item in value:
            if not is_number(item):
                raise OptionError("INVALID_TYPE", "Each item must be a finite number.")
        return [float(x) for x in value]
    if t == "page_ref":
        if value not in PAGES:
            raise OptionError("INVALID_CHOICE", f"Must be one of: {', '.join(PAGES)}.")
        return value
    if t == "thresholds":
        return _thresholds_value(value)
    if t == "mappings":
        return _mappings_value(value)
    if t == "ranges":
        return _ranges_value(value)
    if t == "columns":
        return _columns_value(value)
    if t == "regions":
        return _regions_value(value)
    if t == "image":
        if not isinstance(value, str):
            raise OptionError("IMAGE_INVALID", "The image must be a data URL string.")
        check_image(value)
        return value
    if t in ("dashboard_ref", "resource_ref"):
        canonical = canonical_uuid(value)
        if canonical is None:
            raise OptionError("INVALID_REF", "Must be an identifier (UUID).")
        return canonical
    if t == "variable_ref":
        if not isinstance(value, str) or not _VARIABLE_ID_RE.match(value):
            raise OptionError("INVALID_REF", "Must be a variable id.")
        if value not in variable_ids:
            raise OptionError("VARIABLE_UNKNOWN", f"Variable '{value}' is not defined in this dashboard.")
        return value
    raise OptionError("INVALID_TYPE", f"Unsupported option type {t}.")  # pragma: no cover - registry invariant


def default_options(wt: WidgetType) -> dict[str, Any]:
    return {spec.key: _copy(spec.default) for spec in wt.all_options}


def normalize_options(
    wt: WidgetType,
    options: Any,
    *,
    variable_ids: frozenset[str] | set[str] = frozenset(),
    has_bindings: bool = True,
) -> tuple[dict[str, Any], list[tuple[str, str, str, str]]]:
    """Validate ``options`` against the registry spec of ``wt``.

    Returns ``(normalized, problems)``; ``normalized`` has every declared key (missing ones from the defaults),
    ``problems`` is a list of ``(severity, code, option key, message)``. Unknown keys are errors.
    """
    problems: list[tuple[str, str, str, str]] = []
    if options is None:
        options = {}
    if not isinstance(options, dict):
        return default_options(wt), [("error", "INVALID_TYPE", "", "Options must be an object.")]
    out = default_options(wt)
    for key in sorted(set(options) - {s.key for s in wt.all_options}, key=str):
        problems.append(("error", "OPTION_UNKNOWN", str(key), f"Unknown option '{key}' for widget type {wt.type}."))
    for spec in wt.all_options:
        if spec.key not in options:
            continue
        try:
            out[spec.key] = validate_option(spec, options[spec.key], variable_ids=variable_ids)
        except OptionError as exc:
            problems.append(("error", exc.code, spec.key, f"{spec.label}: {exc.message}"))
    problems.extend(_cross_checks(wt, out, has_bindings=has_bindings))
    return out, problems


def _pair(out: dict[str, Any], lo_key: str, hi_key: str, label: str) -> list[tuple[str, str, str, str]]:
    lo, hi = out.get(lo_key), out.get(hi_key)
    if is_number(lo) and is_number(hi) and not lo < hi:
        return [("error", "OUT_OF_RANGE", hi_key, f"{label}: the maximum must be greater than the minimum.")]
    return []


def _cross_checks(wt: WidgetType, out: dict[str, Any], *, has_bindings: bool) -> list[tuple[str, str, str, str]]:
    problems: list[tuple[str, str, str, str]] = []
    if out.get("background") == "custom" and out.get("background_color") is None:
        problems.append(("warning", "OPTION_MISSING", "background_color", "Custom background without a color uses the theme surface."))
    if wt.type in ("gauge", "bullet"):
        problems += _pair(out, "min", "max", f"{wt.label} range")
        target = out.get("target") if wt.type == "gauge" else out.get("target_value")
        if wt.type == "gauge" and is_number(target) and is_number(out.get("min")) and is_number(out.get("max")) and not out["min"] <= target <= out["max"]:
            problems.append(("warning", "OUT_OF_RANGE", "target", "The target is outside the gauge range."))
    elif wt.type == "progress":
        problems += _pair(out, "min", "target_value", "Progress range")
    elif wt.type in ("timeseries", "bar", "deviation_chart"):
        problems += _pair(out, "y_min", "y_max", "Y axis")
    elif wt.type == "scatter":
        problems += _pair(out, "x_min", "x_max", "X axis") + _pair(out, "y_min", "y_max", "Y axis")
    elif wt.type == "operating_envelope":
        if not out["show_points"] and not out["show_trajectory"]:
            problems.append(("warning", "OPTION_MISSING", "show_points", "Show points or enable the XY trajectory."))
        if out["regions"] and out["region_kind"] == "polygon" and "log" in {out["x_scale"], out["y_scale"]}:
            problems.append(("warning", "REGION_INVALID", "region_kind", "Use linear scales to draw polygon edges."))
        for region in out["regions"]:
            vertices = region["vertices"]
            if vertices[0] == vertices[-1]:
                vertices = vertices[:-1]
            if out["region_kind"] == "rectangle" and (len(vertices) != 4 or any(
                x != vertices[i - 1][0] and y != vertices[i - 1][1] for i, (x, y) in enumerate(vertices)
            )):
                problems.append(("warning", "REGION_INVALID", "regions",
                                 "Use four axis-aligned corners per rectangle or switch the region kind to Polygon."))
                break
            if any((out["x_scale"] == "log" and x <= 0) or (out["y_scale"] == "log" and y <= 0)
                   for x, y in vertices):
                problems.append(("warning", "REGION_INVALID", "regions",
                                 "Logarithmic axes need positive region coordinates."))
                break
    elif wt.type == "range_indicator":
        problems += _pair(out, "low", "high", "Operating range") + _pair(out, "axis_min", "axis_max", "Axis")
    elif wt.type == "sparkline_matrix":
        problems += _pair(out, "fixed_min", "fixed_max", "Fixed scale")
    elif wt.type in ("heatmap_matrix", "calendar_heatmap", "spatial_heatmap"):
        problems += _pair(out, "color_min", "color_max", "Color scale")
    elif wt.type == "heatmap_distribution":
        edges = out.get("bin_edges") or []
        if edges and (len(edges) < 3 or any(edges[i] >= edges[i + 1] for i in range(len(edges) - 1))):
            problems.append(("error", "OUT_OF_RANGE", "bin_edges", "Bin edges must have at least 3 strictly increasing numbers."))
    elif wt.type == "wind_rose":
        edges = out.get("magnitude_edges") or []
        if edges and (len(edges) < 2 or any(e < 0 for e in edges) or any(edges[i] >= edges[i + 1] for i in range(len(edges) - 1))):
            problems.append(("error", "OUT_OF_RANGE", "magnitude_edges", "Magnitude edges must be >= 0 and strictly increasing."))
    elif wt.type == "spc":
        problems += _pair(out, "lcl", "ucl", "Control limits") + _pair(out, "lsl", "usl", "Spec limits")
        cl, ucl, lcl = out.get("center_line"), out.get("ucl"), out.get("lcl")
        if out["chart_type"] != "individuals_mr":
            problems.append(("warning", "OPTION_MISSING", "chart_type",
                             "Only Individuals / MR is available. Subgroup and attribute charts will not be drawn."))
        if out["limit_mode"] == "supplied":
            if not is_number(ucl) and not is_number(lcl):
                # An unbound default draft has no process to specify limits for yet.
                if has_bindings or is_number(cl):
                    problems.append(("warning", "OPTION_MISSING", "limit_mode",
                                     "Enter UCL or LCL, or select Baseline compute to estimate limits for the displayed range."))
            elif (is_number(cl) and (cl == lcl or cl == ucl)) or (is_number(ucl) and ucl == lcl):
                problems.append(("warning", "OUT_OF_RANGE", "center_line",
                                 "Control limits and center must be distinct to display this chart."))
            elif not (is_number(cl) and is_number(ucl) and is_number(lcl)
                      and abs((ucl - cl) - (cl - lcl)) <= (ucl - lcl) * 1e-9):
                problems.append(("warning", "OPTION_MISSING", "center_line",
                                 "Only direct limit crossings will be flagged. Western Electric zones require symmetric limits and a center."))
        if is_number(cl) and is_number(ucl) and float(cl) > float(ucl):
            problems.append(("error", "OUT_OF_RANGE", "ucl", "UCL must be >= center line."))
        if is_number(cl) and is_number(lcl) and float(lcl) > float(cl):
            problems.append(("error", "OUT_OF_RANGE", "lcl", "LCL must be <= center line."))
    elif wt.type == "capability_distribution":
        problems += _pair(out, "lsl", "usl", "Spec limits")
    elif wt.type == "frequency_spectrum":
        problems += _pair(out, "frequency_min", "frequency_max", "Frequency range")
        size = out["fft_size"]
        if size & (size - 1):
            problems.append(("warning", "OUT_OF_RANGE", "fft_size", "Choose a power of two for FFT. No spectrum will be drawn."))
        elif size > out["max_points"]:
            problems.append(("warning", "OUT_OF_RANGE", "fft_size",
                             "FFT size exceeds the point limit. Only the available power-of-two window can be analyzed."))
        if has_bindings and out["input_kind"] == "spectrum":
            problems.append(("warning", "OPTION_MISSING", "input_kind",
                             "Spectrum requires explicit frequency bins. Select Waveform only for raw time-domain samples."))
        if out["view"] == "spectrogram":
            problems.append(("warning", "OPTION_MISSING", "view", "Select Spectrum for a single FFT window."))
        rate = out["sample_rate_hz"]
        if is_number(rate) and out["frequency_min"] >= rate / 2:
            problems.append(("warning", "OUT_OF_RANGE", "frequency_min", "Check the frequency range against half the sample rate."))
    return problems
