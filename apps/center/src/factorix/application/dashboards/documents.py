"""Dashboard document schema v1: strict models, legacy upgrade and structural validation (contract ``dashboard.md`` §1–§3).

Validation never raises for user input: it returns a list of *issues*
``{severity, code, message, widget_id?, binding_id?, path?}``. A document is structurally valid when no issue
has severity ``error``; :func:`validate_structure` then also returns the *normalized* document (every key
present, option defaults filled, identifiers canonical), which is what the API stores.

Two levels of checks live here (both without database access):

* **structural** (:func:`validate_structure`) — shape, types, bounds, unknown keys, ids, layout, limits. A
  draft with structural errors is rejected (``PATCH`` → 422 ``VALIDATION``).
* **completeness** (:func:`completeness_issues`) — what a draft may lack but a published dashboard may not
  (bindings below the widget minimum, required roles, unbound template roles, link targets). Source
  resolution and value-kind fit need the database and live in :mod:`.validation`.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal, Union

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, model_validator

from factorix.application.dashboards import properties as P
from factorix.application.dashboards import registry as R
from factorix.application.dashboards import symbols as SY
from factorix.modules.common import iso_ms
from factorix.modules.storage_bindings import normalize_field_path

WIDGET_ID_RE = re.compile(r"^[a-z0-9_]{3,40}$")
OBJECT_ID_RE = re.compile(r"^[a-z0-9_]{3,40}$")
BINDING_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
VARIABLE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
ROLE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
SOURCE_KINDS = ("signal", "model_field", "signal_key", "role")
TOP_LEVEL_KEYS = ("schema_version", "settings", "variables", "widgets")
TOP_LEVEL_KEYS_V2 = ("schema_version", "settings", "variables", "widgets", "objects", "custom_symbols")
OBJECT_KINDS = ("widget", "symbol", "shape", "connector", "group", "label", "image")
SHAPE_KINDS = ("rect", "rounded_rect", "ellipse", "diamond", "line", "arrow")
MAX_GROUP_DEPTH = 3
MAX_POLYLINE_POINTS = 64
MAX_DISPLAY_BINDINGS = 3
#: Custom symbol ids are document-scoped (``custom_symbols``); ``^cs_[A-Za-z0-9_-]{1,40}$``.
CUSTOM_SYMBOL_ID_RE = re.compile(r"^cs_[A-Za-z0-9_-]{1,40}$")
#: Reserved connector anchor namespace: ``bbox_00`` … ``bbox_15``.
BBOX_PORT_PREFIX = "bbox_"
BBOX_PORT_RE = re.compile(r"^bbox_(0[0-9]|1[0-5])$")
#: A bbox anchor may attach to a placed object only, never to a connector, widget proxy or group.
BBOX_EXCLUDED_TARGET_KINDS = ("connector", "widget", "group")

#: Legacy (pre-v1) widget types that have a direct v1 equivalent; any other legacy type becomes ``text``.
LEGACY_TYPE_MAP = {
    "kpi": "kpi", "gauge": "gauge", "timeseries": "timeseries", "chart": "timeseries",
    "latest_table": "latest_table", "machine_status": "status",
}


# ---------------------------------------------------------------------------------------------------------
# Issues
# ---------------------------------------------------------------------------------------------------------


def issue(severity: str, code: str, message: str, *, widget_id: Any = None, binding_id: Any = None,
          path: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"severity": severity, "code": code, "message": message}
    if isinstance(widget_id, str) and widget_id:
        out["widget_id"] = widget_id[:80]
    if isinstance(binding_id, str) and binding_id:
        out["binding_id"] = binding_id[:80]
    if path:
        out["path"] = path
    return out


def has_errors(issues: list[dict[str, Any]]) -> bool:
    return any(i["severity"] == "error" for i in issues)


_PYDANTIC_CODES = {
    "extra_forbidden": "UNKNOWN_KEY", "missing": "REQUIRED", "literal_error": "INVALID_VALUE",
    "string_too_long": "TOO_LONG", "string_too_short": "REQUIRED", "too_long": "LIMIT",
    "greater_than_equal": "OUT_OF_RANGE", "less_than_equal": "OUT_OF_RANGE", "greater_than": "OUT_OF_RANGE",
    "less_than": "OUT_OF_RANGE", "union_tag_invalid": "INVALID_VALUE", "union_tag_not_found": "REQUIRED",
    "finite_number": "INVALID_VALUE",
}


def _path(prefix: str, loc: tuple[Any, ...]) -> str:
    out = prefix
    for part in loc:
        out += f"[{part}]" if isinstance(part, int) else (f".{part}" if out else str(part))
    return out


def _pydantic_issues(exc: ValidationError, prefix: str, *, widget_id: Any = None, binding_id: Any = None) -> list[dict[str, Any]]:
    out = []
    for err in exc.errors(include_url=False):
        loc = tuple(err.get("loc") or ())
        code = _PYDANTIC_CODES.get(err.get("type", ""), "INVALID_VALUE")
        if err.get("type", "").endswith("_type"):
            code = "INVALID_TYPE"
        path = _path(prefix, loc)
        msg = str(err.get("msg") or "Invalid value.")
        if msg.startswith("Value error, "):
            msg = msg[len("Value error, "):]
        out.append(issue("error", code, f"{path}: {msg}" if path else msg, widget_id=widget_id, binding_id=binding_id, path=path))
    return out


# ---------------------------------------------------------------------------------------------------------
# Strict models
# ---------------------------------------------------------------------------------------------------------


def _color(value: str) -> str:
    if not R.COLOR_RE.match(value):
        raise ValueError("must be a #RRGGBB color")
    return value


def _uuid(value: str) -> str:
    canonical = R.canonical_uuid(value)
    if canonical is None:
        raise ValueError("must be a UUID")
    return canonical


def _timestamp(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("must be an ISO-8601 timestamp") from None
    if parsed.tzinfo is None:
        raise ValueError("must include a timezone")
    return str(iso_ms(parsed))


def _pattern(regex: re.Pattern[str], what: str) -> Any:
    def check(value: str) -> str:
        if not regex.match(value):
            raise ValueError(f"must be a valid {what} ({regex.pattern})")
        return value

    return AfterValidator(check)


Color = Annotated[str, AfterValidator(_color)]
Uuid = Annotated[str, AfterValidator(_uuid)]
Timestamp = Annotated[str, AfterValidator(_timestamp)]
VariableId = Annotated[str, _pattern(VARIABLE_ID_RE, "variable id")]
RoleId = Annotated[str, _pattern(ROLE_ID_RE, "role id")]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Theme(_Strict):
    preset: Literal["factorix_light", "control_room_dark", "industrial_neutral"] = "factorix_light"
    accent: Color | None = None
    canvas: Color | None = None
    surface: Color | None = None
    text: Color | None = None
    radius: int = Field(12, ge=0, le=24)
    gap: int = Field(12, ge=4, le=32)
    font_scale: float = Field(1.0, ge=0.8, le=1.4)


class RelativeRange(_Strict):
    kind: Literal["relative"]
    last: Literal["5m", "15m", "30m", "1h", "3h", "6h", "12h", "24h", "2d", "7d", "30d"] = "1h"


class AbsoluteRange(_Strict):
    kind: Literal["absolute"]
    start: Timestamp
    end: Timestamp

    @model_validator(mode="after")
    def _ordered(self) -> "AbsoluteRange":
        start = datetime.fromisoformat(self.start.replace("Z", "+00:00"))
        end = datetime.fromisoformat(self.end.replace("Z", "+00:00"))
        if start >= end:
            raise ValueError("the start of the range must be before its end")
        if end - start > timedelta(days=R.MAX_WINDOW_DAYS):
            raise ValueError(f"the range is limited to {R.MAX_WINDOW_DAYS} days")
        return self


TimeRange = Annotated[Union[RelativeRange, AbsoluteRange], Field(discriminator="kind")]


def _default_range() -> RelativeRange:
    return RelativeRange(kind="relative", last="1h")


class CanvasSettings(_Strict):
    width: int = Field(1920, ge=320, le=8192)
    height: int = Field(1080, ge=320, le=8192)
    scale_mode: Literal["fit", "actual", "fill"] = "fit"
    background: Color | None = None
    grid_size: int = Field(10, ge=4, le=100)
    snap: bool = True


class Settings(_Strict):
    theme: Theme = Field(default_factory=Theme)
    time_range: TimeRange = Field(default_factory=_default_range)
    refresh: Literal["live", "10s", "30s", "1m", "5m", "off"] = "live"
    row_height: int = Field(40, ge=24, le=96)


class SettingsV2(_Strict):
    theme: Theme = Field(default_factory=Theme)
    time_range: TimeRange = Field(default_factory=_default_range)
    refresh: Literal["live", "10s", "30s", "1m", "5m", "off"] = "live"
    row_height: int = Field(40, ge=24, le=96)
    layout_mode: Literal["grid", "canvas"] = "grid"
    canvas: CanvasSettings | None = None


class Variable(_Strict):
    id: VariableId
    label: str = Field("", max_length=80)
    type: Literal["resource"] = "resource"
    resource_type: str | None = Field(None, min_length=1, max_length=80)
    default: Uuid | None = None


class Cell(_Strict):
    x: int = Field(ge=0)
    y: int = Field(ge=0, le=R.MAX_Y)
    w: int = Field(ge=1)
    h: int = Field(ge=1, le=R.MAX_WIDGET_HEIGHT)


class Layout(_Strict):
    lg: Cell
    md: Cell | None = None
    sm: Cell | None = None


class Hidden(_Strict):
    lg: bool = False
    md: bool = False
    sm: bool = False


class DashboardTime(_Strict):
    mode: Literal["dashboard"]


class CustomTime(_Strict):
    mode: Literal["custom"]
    range: TimeRange


WidgetTime = Annotated[Union[DashboardTime, CustomTime], Field(discriminator="mode")]


class SignalSource(_Strict):
    kind: Literal["signal"]
    signal_id: Uuid


class ModelFieldSource(_Strict):
    kind: Literal["model_field"]
    point_id: Uuid | None = None
    field_id: Uuid | None = None
    model_id: Uuid
    field_path: str = Field(min_length=1, max_length=512)


class SignalKeySource(_Strict):
    kind: Literal["signal_key"]
    variable: VariableId
    key: str = Field(min_length=1, max_length=120)


class RoleSource(_Strict):
    kind: Literal["role"]
    role: RoleId


_SOURCE_MODELS: dict[str, type[_Strict]] = {
    "signal": SignalSource, "model_field": ModelFieldSource, "signal_key": SignalKeySource, "role": RoleSource,
}


class Binding(_Strict):
    id: Annotated[str, _pattern(BINDING_ID_RE, "binding id")]
    role: str | None = None
    source: dict[str, Any]
    label: str | None = Field(None, max_length=120)
    color: Color | None = None
    unit: str | None = Field(None, max_length=24)
    scale: float = 1.0
    offset: float = 0.0


class MarkerPosition(_Strict):
    """Local coordinates measured right and down from the panel's top-left corner."""

    x: float = Field(ge=0, le=8192)
    y: float = Field(ge=0, le=8192)
    space: Literal["normalized", "pixels"] = "normalized"


class PositionedBinding(Binding):
    position: MarkerPosition | None = None


_POSITION_TYPES = {"spatial_heatmap", "geomap", "node_graph"}


class Widget(_Strict):
    id: Annotated[str, _pattern(WIDGET_ID_RE, "widget id")]
    type: str = Field(min_length=1, max_length=40)
    version: int = 1
    title: str = Field("", max_length=120)
    layout: Layout
    hidden: Hidden = Field(default_factory=Hidden)
    time: WidgetTime = Field(default_factory=lambda: DashboardTime(mode="dashboard"))
    bindings: list[dict[str, Any]] = Field(default_factory=list)
    property_bindings: list[dict[str, Any]] | None = None
    options: dict[str, Any] = Field(default_factory=dict)


class ObjectGeometry(_Strict):
    x: float = Field(0.0, ge=-4096.0, le=16384.0)
    y: float = Field(0.0, ge=-4096.0, le=16384.0)
    w: float = Field(100.0, ge=4.0, le=8192.0)
    h: float = Field(100.0, ge=4.0, le=8192.0)
    rotation: float = Field(0.0, ge=-360.0, le=360.0)
    z_index: int = Field(0, ge=-1000, le=10000)


class SymbolRef(_Strict):
    id: str = Field(min_length=1, max_length=64)
    version: int = 1


class CustomSymbol(_Strict):
    """A dashboard-scoped imported PNG symbol (``custom_symbols`` of a schema v2 document).

    ``width``/``height`` are metadata only: they must equal the pixel size read from the PNG IHDR,
    which is verified when the document is validated (:func:`factorix.application.dashboards
    .registry.check_png_image`).
    """

    id: Annotated[str, _pattern(CUSTOM_SYMBOL_ID_RE, "custom symbol id")]
    name: str = Field(min_length=1, max_length=120)
    width: int = Field(ge=1, le=R.MAX_CUSTOM_SYMBOL_PX)
    height: int = Field(ge=1, le=R.MAX_CUSTOM_SYMBOL_PX)
    image_data: str = Field(min_length=1, max_length=R.MAX_IMAGE_CHARS)


class CanvasObjectAction(_Strict):
    kind: Literal["none", "inspect", "trend", "dashboard", "page", "live_data"] = "none"
    dashboard_id: Uuid | None = None
    page: Literal["overview", "factory_structure", "factory_graph", "connections", "signals", "models", "storage", "historian"] | None = None
    carry_variables: bool = True


class CanvasObjectStyle(_Strict):
    fill: Color | None = None
    stroke: Color | None = None
    stroke_width: float = Field(2.0, ge=0.5, le=12.0)
    dash: str = Field("", max_length=24)
    opacity: float = Field(1.0, ge=0.0, le=1.0)
    text_color: Color | None = None
    font_size: int = Field(14, ge=8, le=72)
    variant: str = Field("schematic", max_length=24)
    fill_direction: Literal["bottom_up", "left_right"] = "bottom_up"
    min: float = 0.0
    max: float = 100.0
    show_label: bool = True
    show_value: bool = True
    image_data: str | None = None


class CanvasObject(_Strict):
    id: Annotated[str, _pattern(OBJECT_ID_RE, "object id")]
    kind: Literal["widget", "symbol", "shape", "connector", "group", "label", "image"]
    label: str = Field("", max_length=120)
    geometry: ObjectGeometry = Field(default_factory=ObjectGeometry)
    locked: bool = False
    hidden: bool = False
    parent_id: str | None = None
    symbol_ref: SymbolRef | None = None
    shape_kind: Literal["rect", "rounded_rect", "ellipse", "diamond", "line", "arrow"] | None = None
    widget_id: str | None = None
    text: str = Field("", max_length=500)
    style: CanvasObjectStyle = Field(default_factory=CanvasObjectStyle)
    bindings: list[dict[str, Any]] = Field(default_factory=list)
    property_bindings: list[dict[str, Any]] = Field(default_factory=list)
    from_endpoint: dict[str, Any] | None = Field(None, alias="from")
    to_endpoint: dict[str, Any] | None = Field(None, alias="to")
    route: Literal["straight", "orthogonal"] = "orthogonal"
    points: list[list[float]] = Field(default_factory=list)
    action: CanvasObjectAction = Field(default_factory=CanvasObjectAction)
    custom_symbol_id: str | None = Field(None, min_length=1, max_length=64)
    display_binding_ids: list[str] = Field(default_factory=list)
    anchor_geometry: Literal["rotated"] | None = None

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, populate_by_name=True)


# ---------------------------------------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------------------------------------


def normalize_source(raw: Any) -> tuple[dict[str, Any] | None, str | None, str]:
    """``(normalized source, error code, message)`` of one binding source (structural only)."""
    if not isinstance(raw, dict):
        return None, "INVALID_REF", "The source must be an object."
    kind = raw.get("kind")
    model = _SOURCE_MODELS.get(kind) if isinstance(kind, str) else None
    if model is None:
        return None, "INVALID_SOURCE_KIND", (
            f"Unsupported source kind {kind!r}: only signal, model_field and signal_key sources exist "
            "(no URL, SQL, table or script source)."
        )
    try:
        parsed = model.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors(include_url=False)[0]
        where = ".".join(str(p) for p in first.get("loc") or ())
        return None, "INVALID_REF", f"Invalid {kind} source{f' ({where})' if where else ''}: {first.get('msg')}"
    out = parsed.model_dump(mode="json", exclude_none=True)
    if kind == "model_field":
        if ("point_id" in out) != ("field_id" in out):
            return None, "INVALID_REF", "Expected both serving point and origin field identities."
        path = normalize_field_path(out["field_path"])
        if not path:
            return None, "INVALID_REF", "The field path is empty."
        out["field_path"] = path
    return out, None, ""


def source_key(source: dict[str, Any]) -> str:
    return json.dumps(source, sort_keys=True, separators=(",", ":"))


def default_document() -> dict[str, Any]:
    return {"schema_version": R.SCHEMA_VERSION, "settings": Settings().model_dump(mode="json"), "variables": [], "widgets": []}


def document_bytes(document: Any) -> int:
    return len(json.dumps(document, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8"))


# ---------------------------------------------------------------------------------------------------------
# Legacy upgrade
# ---------------------------------------------------------------------------------------------------------


def _clamp(value: Any, lo: int, hi: int, fallback: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        value = fallback
    return max(lo, min(hi, value))


def _legacy_id(raw: Any, index: int, taken: set[str]) -> str:
    text = re.sub(r"[^a-z0-9_]", "_", str(raw or "").strip().lower())[:40]
    if not WIDGET_ID_RE.match(text) or text in taken:
        text = f"w_legacy_{index + 1}"
    while text in taken:
        text += "_"
    taken.add(text)
    return text


def _legacy_cell(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    if isinstance(raw.get("lg"), dict):
        raw = raw["lg"]
    if all(isinstance(raw.get(k), int) and not isinstance(raw.get(k), bool) for k in ("x", "y", "w", "h")):
        return {k: raw[k] for k in ("x", "y", "w", "h")}
    return None


def _legacy_binding(raw: Any, index: int) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    source: dict[str, Any] | None = None
    if isinstance(raw.get("source"), dict):
        source = raw["source"]
    elif R.canonical_uuid(raw.get("signal_id")):
        source = {"kind": "signal", "signal_id": R.canonical_uuid(raw["signal_id"])}
    elif R.canonical_uuid(raw.get("model_id")) and isinstance(raw.get("field_path"), str):
        source = {"kind": "model_field", "model_id": R.canonical_uuid(raw["model_id"]), "field_path": raw["field_path"]}
    if source is None:
        return None
    out: dict[str, Any] = {"id": f"b_{index + 1}", "source": source}
    for key, limit in (("label", 120), ("unit", 24)):
        if isinstance(raw.get(key), str):
            out[key] = raw[key][:limit]
    if R.is_color(raw.get("color")):
        out["color"] = raw["color"]
    return out


def upgrade_document(raw: Any) -> tuple[Any, list[str]]:
    """Upgrade a pre-v1 draft (``{"widgets": [...]}``, no ``schema_version``) to schema v1.

    Deterministic (the same legacy draft always gives the same v1 document, so ids are stable across reads).
    Widgets and their bindings are kept; a legacy widget type without a v1 equivalent becomes a ``text``
    widget that quotes its legacy configuration. A v1 (or unknown-version) document is returned unchanged.
    """
    if not isinstance(raw, dict) or "schema_version" in raw:
        return raw, []
    notes: list[str] = []
    doc = default_document()
    legacy_widgets = raw.get("widgets") if isinstance(raw.get("widgets"), list) else []
    dropped_keys = sorted(str(k) for k in raw if k != "widgets")
    if dropped_keys:
        notes.append(f"Legacy draft keys not used by schema v1 were dropped: {', '.join(dropped_keys)}.")
    taken: set[str] = set()
    placed: list[tuple[int, dict[str, Any], dict[str, Any] | None]] = []
    for index, w in enumerate(legacy_widgets):
        if not isinstance(w, dict):
            notes.append(f"Legacy widget #{index + 1} is not an object and was skipped.")
            continue
        legacy_type = str(w.get("type") or "")
        new_type = LEGACY_TYPE_MAP.get(legacy_type, "text")
        raw_bindings = w.get("bindings") if isinstance(w.get("bindings"), list) else []
        bindings = [b for b in (_legacy_binding(item, j) for j, item in enumerate(raw_bindings)) if b]
        if len(bindings) < len(raw_bindings) and new_type != "text":
            notes.append(f"Legacy widget '{w.get('id')}': {len(raw_bindings) - len(bindings)} binding(s) without a signal or model field were dropped.")
        wt = R.WIDGET_TYPES[new_type]
        if new_type != "text" and len(bindings) > wt.max_bindings:
            notes.append(f"Legacy widget '{w.get('id')}' has {len(bindings)} sources; it became a latest_table to keep them all.")
            new_type, wt = "latest_table", R.WIDGET_TYPES["latest_table"]
            bindings = bindings[: wt.max_bindings]
        widget: dict[str, Any] = {
            "id": _legacy_id(w.get("id"), index, taken), "type": new_type, "version": 1,
            "title": str(w.get("title") or w.get("name") or "")[:120], "bindings": bindings, "options": {},
        }
        if new_type == "text":
            quoted = json.dumps(w, ensure_ascii=False, indent=2, default=str)
            content = (f"**Legacy widget `{legacy_type or 'unknown'}`** is not available in this version. "
                       f"Its configuration is kept below.\n\n```json\n{quoted}\n```")
            if len(content) > 10_000:
                content = content[:9_980] + "\n…(truncated)\n```"
                notes.append(f"Legacy widget '{w.get('id')}': its quoted configuration was truncated.")
            widget["options"] = {"content": content}
            widget["bindings"] = []
            notes.append(f"Legacy widget type '{legacy_type or 'unknown'}' is not available; widget '{widget['id']}' became a text widget.")
        else:
            options = w.get("options") if isinstance(w.get("options"), dict) else (w.get("config") if isinstance(w.get("config"), dict) else {})
            kept = {}
            for key, value in options.items():
                spec = wt.option(str(key))
                if spec is None:
                    continue
                try:
                    kept[spec.key] = R.validate_option(spec, value)
                except R.OptionError:
                    continue
            if len(kept) < len(options):
                notes.append(f"Legacy widget '{widget['id']}': unsupported settings were dropped.")
            widget["options"] = kept
        placed.append((index, widget, _legacy_cell(w.get("layout")) or _legacy_cell(w)))
    bottom = max((c["y"] + c["h"] for _i, _w, c in placed if c), default=0)
    cursor_x, cursor_y, row_h = 0, bottom, 0
    for _index, widget, cell in placed:
        wt = R.WIDGET_TYPES[widget["type"]]
        min_w, min_h = wt.min_size
        if cell is None:
            w, h = wt.default_size
            if cursor_x + w > R.COLUMNS["lg"]:
                cursor_x, cursor_y, row_h = 0, cursor_y + row_h, 0
            cell = {"x": cursor_x, "y": cursor_y, "w": w, "h": h}
            cursor_x += w
            row_h = max(row_h, h)
        w = _clamp(cell["w"], min_w, R.COLUMNS["lg"], wt.default_size[0])
        h = _clamp(cell["h"], min_h, R.MAX_WIDGET_HEIGHT, wt.default_size[1])
        widget["layout"] = {"lg": {"x": _clamp(cell["x"], 0, R.COLUMNS["lg"] - w, 0), "y": _clamp(cell["y"], 0, R.MAX_Y, 0), "w": w, "h": h},
                            "md": None, "sm": None}
        doc["widgets"].append(widget)
    if legacy_widgets:
        notes.insert(0, "Upgraded from the legacy dashboard draft format to schema v1.")
    return doc, notes


# ---------------------------------------------------------------------------------------------------------
# Structural validation
# ---------------------------------------------------------------------------------------------------------


def _validate_binding(wt: R.WidgetType, raw: Any, index: int, widget_id: str, prefix: str,
                      variable_ids: set[str], issues: list[dict[str, Any]]) -> dict[str, Any] | None:
    path = f"{prefix}.bindings[{index}]"
    if not isinstance(raw, dict):
        issues.append(issue("error", "INVALID_TYPE", f"{path}: a binding must be an object.", widget_id=widget_id, path=path))
        return None
    bid = raw.get("id") if isinstance(raw.get("id"), str) else None
    try:
        binding_cls = PositionedBinding if wt.type in _POSITION_TYPES else Binding
        b = binding_cls.model_validate(raw)
    except ValidationError as exc:
        issues.extend(_pydantic_issues(exc, path, widget_id=widget_id, binding_id=bid))
        return None
    ok = True
    source, code, message = normalize_source(b.source)
    if source is None:
        issues.append(issue("error", code or "INVALID_REF", message, widget_id=widget_id, binding_id=b.id, path=f"{path}.source"))
        ok = False
    elif source["kind"] == "signal_key" and source["variable"] not in variable_ids:
        issues.append(issue("error", "VARIABLE_UNKNOWN", f"Variable '{source['variable']}' is not defined in this dashboard.",
                            widget_id=widget_id, binding_id=b.id, path=f"{path}.source.variable"))
        ok = False
    if wt.roles is not None:
        if b.role is None:
            issues.append(issue("error", "ROLE_REQUIRED", f"Widget type {wt.type} needs a role on every binding "
                                f"({', '.join(r.id for r in wt.roles)}).", widget_id=widget_id, binding_id=b.id, path=f"{path}.role"))
            ok = False
        elif wt.role(b.role) is None:
            issues.append(issue("error", "ROLE_UNKNOWN", f"Role '{b.role}' is not a role of widget type {wt.type}.",
                                widget_id=widget_id, binding_id=b.id, path=f"{path}.role"))
            ok = False
    elif b.role is not None:
        issues.append(issue("error", "ROLE_UNKNOWN", f"Widget type {wt.type} has no roles; remove 'role'.",
                            widget_id=widget_id, binding_id=b.id, path=f"{path}.role"))
        ok = False
    if not ok or source is None:
        return None
    out: dict[str, Any] = {"id": b.id}
    if wt.roles is not None:
        out["role"] = b.role
    if isinstance(b, PositionedBinding) and b.position is not None:
        pos = b.position
        if pos.space == "pixels" and wt.type != "spatial_heatmap":
            issues.append(issue("error", "INVALID_GEOMETRY", "Only Spatial overlay accepts pixel positions.",
                                widget_id=widget_id, binding_id=b.id, path=f"{path}.position.space"))
            return None
        if pos.space == "normalized" and max(pos.x, pos.y) > 100:
            issues.append(issue("error", "INVALID_GEOMETRY", "Use local X and Y from 0 to 100 percent.",
                                widget_id=widget_id, binding_id=b.id, path=f"{path}.position"))
            return None
        out["position"] = pos.model_dump()
    out.update(source=source, label=b.label, color=b.color, unit=b.unit, scale=b.scale, offset=b.offset)
    return out


def _validate_widget(raw: Any, index: int, variable_ids: set[str], issues: list[dict[str, Any]]) -> dict[str, Any] | None:
    prefix = f"widgets[{index}]"
    if not isinstance(raw, dict):
        issues.append(issue("error", "INVALID_TYPE", f"{prefix}: a widget must be an object.", path=prefix))
        return None
    wid = raw.get("id") if isinstance(raw.get("id"), str) else None
    try:
        w = Widget.model_validate(raw)
    except ValidationError as exc:
        issues.extend(_pydantic_issues(exc, prefix, widget_id=wid))
        return None
    wt = R.widget_type(w.type)
    if wt is None:
        issues.append(issue("error", "UNKNOWN_WIDGET_TYPE", f"Unknown widget type '{w.type}'.", widget_id=w.id, path=f"{prefix}.type"))
        return None
    if w.version != wt.version:
        issues.append(issue("error", "UNSUPPORTED_VERSION", f"Widget type {wt.type} version {w.version} is not supported "
                            f"(supported: {wt.version}).", widget_id=w.id, path=f"{prefix}.version"))
        return None
    ok = True
    for bp, cell in (("lg", w.layout.lg), ("md", w.layout.md), ("sm", w.layout.sm)):
        if cell is None:
            continue
        cols = R.COLUMNS[bp]
        min_w, min_h = min(wt.min_size[0], cols), wt.min_size[1]
        problems = []
        if cell.w < min_w:
            problems.append(f"w ≥ {min_w}")
        if cell.h < min_h:
            problems.append(f"h ≥ {min_h}")
        if cell.x + cell.w > cols:
            problems.append(f"x + w ≤ {cols}")
        if problems:
            issues.append(issue("error", "LAYOUT", f"Layout {bp} of widget '{w.id}' must satisfy {', '.join(problems)}.",
                                widget_id=w.id, path=f"{prefix}.layout.{bp}"))
            ok = False
    if len(w.bindings) > wt.max_bindings:
        issues.append(issue("error", "TOO_MANY_BINDINGS", f"Widget type {wt.type} accepts at most {wt.max_bindings} binding(s).",
                            widget_id=w.id, path=f"{prefix}.bindings"))
        ok = False
    bindings = []
    seen: set[str] = set()
    for j, raw_b in enumerate(w.bindings):
        b = _validate_binding(wt, raw_b, j, w.id, prefix, variable_ids, issues)
        if b is None:
            ok = False
            continue
        if b["id"] in seen:
            issues.append(issue("error", "DUPLICATE_ID", f"Binding id '{b['id']}' is used twice in widget '{w.id}'.",
                                widget_id=w.id, binding_id=b["id"], path=f"{prefix}.bindings[{j}].id"))
            ok = False
        seen.add(b["id"])
        bindings.append(b)
    for role in wt.roles or ():
        count = sum(1 for b in bindings if b.get("role") == role.id)
        if count > role.max:
            issues.append(issue("error", "ROLE_LIMIT", f"Role '{role.id}' of widget '{w.id}' accepts at most {role.max} binding(s).",
                                widget_id=w.id, path=f"{prefix}.bindings"))
            ok = False
    options, problems = R.normalize_options(wt, w.options, variable_ids=variable_ids, has_bindings=bool(bindings))
    for severity, code, key, message in problems:
        opt_path = f"{prefix}.options.{key}" if key else f"{prefix}.options"
        issues.append(issue(severity, code, message, widget_id=w.id, path=opt_path))
        if severity == "error":
            ok = False
    if w.property_bindings is not None:
        prop_bindings, prop_issues = P.validate_property_bindings(
            w.property_bindings,
            binding_ids=seen,
            allowed_targets=wt.property_targets,
            prefix=prefix,
            owner_id=w.id,
        )
        issues.extend(prop_issues)
        if prop_issues:
            ok = False
    else:
        prop_bindings = []

    if not ok:
        return None
    out_w: dict[str, Any] = {
        "id": w.id, "type": wt.type, "version": wt.version, "title": w.title,
        "layout": w.layout.model_dump(mode="json"), "hidden": w.hidden.model_dump(mode="json"),
        "time": w.time.model_dump(mode="json"), "bindings": bindings, "options": options,
    }
    if prop_bindings:
        out_w["property_bindings"] = prop_bindings
    return out_w


def _missing_native_port(target: dict[str, Any], port: Any) -> bool:
    """Legacy center anchors and bbox anchors do not use a manifest port."""
    if target.get("kind") != "symbol" or not isinstance(port, str) or not port or port.startswith(BBOX_PORT_PREFIX):
        return False
    symbol = SY.symbol_type((target.get("symbol_ref") or {}).get("id"))
    return symbol is not None and all(declared["id"] != port for declared in symbol.ports)


def _validate_connector_endpoint(raw: Any, label: str, prefix: str, oid: str, issues: list[dict[str, Any]]) -> dict[str, Any] | None:
    if raw is None:
        issues.append(issue("error", "REQUIRED", f"{prefix}.{label}: connector requires '{label}' endpoint.", widget_id=oid, path=f"{prefix}.{label}"))
        return None
    if not isinstance(raw, dict):
        issues.append(issue("error", "INVALID_TYPE", f"{prefix}.{label} must be an object.", widget_id=oid, path=f"{prefix}.{label}"))
        return None
    if "object_id" in raw:
        extra = set(raw) - {"object_id", "port_id"}
        if extra:
            issues.append(issue("error", "UNKNOWN_KEY", f"Unknown keys in endpoint: {', '.join(sorted(extra))}.", widget_id=oid, path=f"{prefix}.{label}"))
            return None
        ref_id = raw.get("object_id")
        if not isinstance(ref_id, str) or not OBJECT_ID_RE.match(ref_id):
            issues.append(issue("error", "INVALID_REF", f"{prefix}.{label}.object_id must be a valid object id.", widget_id=oid, path=f"{prefix}.{label}.object_id"))
            return None
        port_id = raw.get("port_id")
        if port_id is not None and (not isinstance(port_id, str) or len(port_id) > 40):
            issues.append(issue("error", "INVALID_REF", f"{prefix}.{label}.port_id is invalid.", widget_id=oid, path=f"{prefix}.{label}.port_id"))
            return None
        if isinstance(port_id, str) and port_id.startswith(BBOX_PORT_PREFIX) and not BBOX_PORT_RE.match(port_id):
            issues.append(issue("error", "INVALID_REF", f"{prefix}.{label}.port_id: reserved anchor ids are bbox_00..bbox_15.",
                                widget_id=oid, path=f"{prefix}.{label}.port_id"))
            return None
        out: dict[str, Any] = {"object_id": ref_id}
        if port_id is not None:
            out["port_id"] = port_id
        return out
    extra = set(raw) - {"x", "y"}
    if extra or not (R.is_number(raw.get("x")) and R.is_number(raw.get("y"))):
        issues.append(issue("error", "INVALID_GEOMETRY", f"{prefix}.{label} needs finite x, y or object_id.", widget_id=oid, path=f"{prefix}.{label}"))
        return None
    return {"x": float(raw["x"]), "y": float(raw["y"])}


def _validate_object_binding(raw: Any, index: int, oid: str, prefix: str, variable_ids: set[str],
                             issues: list[dict[str, Any]], allowed_roles: set[str] | None) -> dict[str, Any] | None:
    path = f"{prefix}.bindings[{index}]"
    if not isinstance(raw, dict):
        issues.append(issue("error", "INVALID_TYPE", f"{path}: a binding must be an object.", widget_id=oid, path=path))
        return None
    bid = raw.get("id") if isinstance(raw.get("id"), str) else None
    try:
        b = Binding.model_validate(raw)
    except ValidationError as exc:
        issues.extend(_pydantic_issues(exc, path, widget_id=oid, binding_id=bid))
        return None
    source, code, message = normalize_source(b.source)
    if source is None:
        issues.append(issue("error", code or "INVALID_REF", message, widget_id=oid, binding_id=b.id, path=f"{path}.source"))
        return None
    if source["kind"] == "signal_key" and source["variable"] not in variable_ids:
        issues.append(issue("error", "VARIABLE_UNKNOWN", f"Variable '{source['variable']}' is not defined in this dashboard.",
                            widget_id=oid, binding_id=b.id, path=f"{path}.source.variable"))
        return None
    if b.role is not None and allowed_roles is not None and b.role not in allowed_roles:
        issues.append(issue("error", "ROLE_UNKNOWN", f"Role '{b.role}' is not defined on symbol.",
                            widget_id=oid, binding_id=b.id, path=f"{path}.role"))
        return None
    out: dict[str, Any] = {"id": b.id, "source": source, "label": b.label, "color": b.color, "unit": b.unit, "scale": b.scale, "offset": b.offset}
    if b.role is not None:
        out["role"] = b.role
    return out


def _validate_canvas_object(raw: Any, index: int, variable_ids: set[str], widget_ids: set[str],
                            custom_symbol_ids: set[str], issues: list[dict[str, Any]]) -> dict[str, Any] | None:
    prefix = f"objects[{index}]"
    if not isinstance(raw, dict):
        issues.append(issue("error", "INVALID_TYPE", f"{prefix}: an object must be a JSON object.", path=prefix))
        return None
    oid = raw.get("id") if isinstance(raw.get("id"), str) else None
    try:
        obj = CanvasObject.model_validate(raw)
    except ValidationError as exc:
        issues.extend(_pydantic_issues(exc, prefix, widget_id=oid))
        return None
    ok = True
    allowed_roles: set[str] | None = None
    allowed_props: tuple[str, ...] = P.SYMBOL_PROPERTY_TARGETS

    if obj.kind == "symbol":
        if obj.symbol_ref is None:
            issues.append(issue("error", "REQUIRED", f"{prefix}.symbol_ref is required for symbol objects.", widget_id=obj.id, path=f"{prefix}.symbol_ref"))
            ok = False
        else:
            sym = SY.symbol_type(obj.symbol_ref.id)
            if sym is None:
                issues.append(issue("error", "UNKNOWN_SYMBOL_TYPE", f"Unknown symbol '{obj.symbol_ref.id}'.", widget_id=obj.id, path=f"{prefix}.symbol_ref.id"))
                ok = False
            elif obj.symbol_ref.version != sym.version:
                issues.append(issue("error", "UNSUPPORTED_VERSION", f"Unsupported version {obj.symbol_ref.version} for symbol '{sym.id}'.", widget_id=obj.id, path=f"{prefix}.symbol_ref.version"))
                ok = False
            else:
                allowed_roles = {r["id"] for r in sym.roles}
                allowed_props = sym.properties
    elif obj.kind == "shape" and obj.shape_kind is None:
        issues.append(issue("error", "REQUIRED", f"{prefix}.shape_kind is required for shape objects.", widget_id=obj.id, path=f"{prefix}.shape_kind"))
        ok = False
    elif obj.kind == "widget":
        if not obj.widget_id or obj.widget_id not in widget_ids:
            issues.append(issue("error", "INVALID_REF", f"{prefix}.widget_id must reference an existing widget.", widget_id=obj.id, path=f"{prefix}.widget_id"))
            ok = False
    elif obj.kind == "image":
        if obj.style.image_data is not None:
            try:
                R.check_image(obj.style.image_data)
            except R.OptionError as exc:
                issues.append(issue("error", exc.code, exc.message, widget_id=obj.id, path=f"{prefix}.style.image_data"))
                ok = False

    if obj.custom_symbol_id is not None:
        if obj.kind != "image":
            issues.append(issue("error", "INVALID_REF", f"{prefix}.custom_symbol_id is only valid on image objects.",
                                widget_id=obj.id, path=f"{prefix}.custom_symbol_id"))
            ok = False
        elif obj.style.image_data is not None:
            issues.append(issue("error", "INVALID_VALUE", f"{prefix}: custom_symbol_id cannot be combined with style.image_data.",
                                widget_id=obj.id, path=f"{prefix}.custom_symbol_id"))
            ok = False
        elif obj.custom_symbol_id not in custom_symbol_ids:
            issues.append(issue("error", "INVALID_REF", f"{prefix}.custom_symbol_id must reference a custom symbol of this document.",
                                widget_id=obj.id, path=f"{prefix}.custom_symbol_id"))
            ok = False
    if obj.anchor_geometry is not None and obj.kind != "connector":
        issues.append(issue("error", "INVALID_GEOMETRY", f"{prefix}.anchor_geometry is only valid on connector objects.",
                            widget_id=obj.id, path=f"{prefix}.anchor_geometry"))
        ok = False
    if obj.action.kind == "live_data" and not (obj.kind == "symbol" or (obj.kind == "image" and obj.custom_symbol_id is not None)):
        issues.append(issue("error", "INVALID_VALUE", f"{prefix}.action.kind 'live_data' is only valid on symbol objects and custom image symbols.",
                            widget_id=obj.id, path=f"{prefix}.action.kind"))
        ok = False

    if obj.style.min is not None and obj.style.max is not None and not (math.isfinite(obj.style.min) and math.isfinite(obj.style.max) and obj.style.min < obj.style.max):
        issues.append(issue("error", "OUT_OF_RANGE", f"{prefix}.style.min must be less than style.max.", widget_id=obj.id, path=f"{prefix}.style.max"))
        ok = False

    from_ep = to_ep = None
    clean_pts: list[list[float]] = []
    if obj.kind == "connector":
        from_ep = _validate_connector_endpoint(obj.from_endpoint, "from", prefix, obj.id, issues)
        to_ep = _validate_connector_endpoint(obj.to_endpoint, "to", prefix, obj.id, issues)
        if from_ep is None or to_ep is None:
            ok = False
        if len(obj.points) > MAX_POLYLINE_POINTS:
            issues.append(issue("error", "INVALID_GEOMETRY", f"Connector may have at most {MAX_POLYLINE_POINTS} points.", widget_id=obj.id, path=f"{prefix}.points"))
            ok = False
        for p_idx, pt in enumerate(obj.points):
            if not isinstance(pt, (list, tuple)) or len(pt) != 2 or not (R.is_number(pt[0]) and R.is_number(pt[1])):
                issues.append(issue("error", "INVALID_GEOMETRY", f"{prefix}.points[{p_idx}] must be [x, y].", widget_id=obj.id, path=f"{prefix}.points[{p_idx}]"))
                ok = False
            else:
                clean_pts.append([float(pt[0]), float(pt[1])])

    if len(obj.bindings) > 20:
        issues.append(issue("error", "TOO_MANY_BINDINGS", "Canvas object accepts at most 20 bindings.", widget_id=obj.id, path=f"{prefix}.bindings"))
        ok = False
    bindings: list[dict[str, Any]] = []
    seen_bids: set[str] = set()
    for j, rb in enumerate(obj.bindings):
        nb = _validate_object_binding(rb, j, obj.id, prefix, variable_ids, issues, allowed_roles)
        if nb is None:
            ok = False
            continue
        if nb["id"] in seen_bids:
            issues.append(issue("error", "DUPLICATE_ID", f"Duplicate binding id '{nb['id']}' on object '{obj.id}'.", widget_id=obj.id, binding_id=nb["id"], path=f"{prefix}.bindings[{j}].id"))
            ok = False
        seen_bids.add(nb["id"])
        bindings.append(nb)

    # Presence (even an explicit ``[]``) is meaningful on the two symbol kinds; elsewhere it is an error.
    display_refs_set = "display_binding_ids" in obj.model_fields_set
    display_refs_allowed = obj.kind == "symbol" or (obj.kind == "image" and obj.custom_symbol_id is not None)
    if display_refs_set and not display_refs_allowed:
        issues.append(issue("error", "INVALID_REF", f"{prefix}.display_binding_ids is only valid on symbol objects and custom image symbols.",
                            widget_id=obj.id, path=f"{prefix}.display_binding_ids"))
        ok = False
    if obj.display_binding_ids:
        if len(obj.display_binding_ids) > MAX_DISPLAY_BINDINGS:
            issues.append(issue("error", "LIMIT", f"{prefix}.display_binding_ids accepts at most {MAX_DISPLAY_BINDINGS} ids.",
                                widget_id=obj.id, path=f"{prefix}.display_binding_ids"))
            ok = False
        seen_display: set[str] = set()
        for d_idx, display_id in enumerate(obj.display_binding_ids):
            if display_id in seen_display:
                issues.append(issue("error", "DUPLICATE_ID", f"{prefix}.display_binding_ids[{d_idx}]: duplicate binding id '{display_id}'.",
                                    widget_id=obj.id, binding_id=display_id, path=f"{prefix}.display_binding_ids[{d_idx}]"))
                ok = False
            elif display_id not in seen_bids:
                issues.append(issue("error", "INVALID_REF", f"{prefix}.display_binding_ids[{d_idx}] must reference a binding of object '{obj.id}'.",
                                    widget_id=obj.id, binding_id=display_id, path=f"{prefix}.display_binding_ids[{d_idx}]"))
                ok = False
            seen_display.add(display_id)

    prop_bindings, prop_issues = P.validate_property_bindings(
        obj.property_bindings, binding_ids=seen_bids, allowed_targets=allowed_props, prefix=prefix, owner_id=obj.id,
    )
    issues.extend(prop_issues)
    if prop_issues:
        ok = False
    if not ok:
        return None
    out = obj.model_dump(mode="json", by_alias=True)
    out["bindings"] = bindings
    out["property_bindings"] = prop_bindings
    # The new optional fields stay absent when unused so a legacy document serializes byte-identically.
    if not display_refs_set:
        out.pop("display_binding_ids", None)
    if out.get("custom_symbol_id") is None:
        out.pop("custom_symbol_id", None)
    if out.get("anchor_geometry") is None:
        out.pop("anchor_geometry", None)
    if obj.kind == "connector":
        out["from"] = from_ep
        out["to"] = to_ep
        out["points"] = clean_pts
    else:
        out.pop("from", None)
        out.pop("to", None)
    return out


def validate_structure(raw: Any) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Structural validation of a dashboard document (schema v1 or v2).

    Returns ``(normalized document or None, issues)``. A legacy draft is upgraded first (its upgrade notes are
    reported as ``LEGACY_UPGRADED`` warnings). The normalized document is returned only without errors.
    """
    issues: list[dict[str, Any]] = []
    if not isinstance(raw, dict):
        return None, [issue("error", "INVALID_TYPE", "The document must be a JSON object.")]
    doc, notes = upgrade_document(raw)
    issues.extend(issue("warning", "LEGACY_UPGRADED", note) for note in notes)
    sv = doc.get("schema_version")
    if sv not in R.SUPPORTED_SCHEMA_VERSIONS:
        return None, issues + [issue("error", "UNSUPPORTED_SCHEMA_VERSION",
                                     f"Unsupported schema_version {sv!r} (supported: {', '.join(map(str, R.SUPPORTED_SCHEMA_VERSIONS))}).",
                                     path="schema_version")]
    size = document_bytes(raw)
    max_bytes = R.MAX_V2_DOCUMENT_BYTES if sv == 2 else R.MAX_DOCUMENT_BYTES
    if size > max_bytes:
        return None, issues + [issue("error", "DOCUMENT_TOO_LARGE", f"The document is {size} bytes; the limit is {max_bytes} bytes.")]
    allowed_top = TOP_LEVEL_KEYS_V2 if sv == 2 else TOP_LEVEL_KEYS
    for key in sorted(set(doc) - set(allowed_top), key=str):
        issues.append(issue("error", "UNKNOWN_KEY", f"Unknown document key '{key}'.", path=str(key)))

    settings_cls = SettingsV2 if sv == 2 else Settings
    settings: dict[str, Any] = settings_cls().model_dump(mode="json")
    try:
        settings_model = settings_cls.model_validate(doc.get("settings", {}) if doc.get("settings") is not None else {})
        if sv == 2 and getattr(settings_model, "layout_mode", "grid") == "canvas" and getattr(settings_model, "canvas", None) is None:
            settings_model.canvas = CanvasSettings()
        settings = settings_model.model_dump(mode="json")
    except ValidationError as exc:
        issues.extend(_pydantic_issues(exc, "settings"))

    raw_vars = doc.get("variables", [])
    variables: list[dict[str, Any]] = []
    if not isinstance(raw_vars, list):
        issues.append(issue("error", "INVALID_TYPE", "variables must be a list.", path="variables"))
        raw_vars = []
    if len(raw_vars) > R.MAX_VARIABLES:
        issues.append(issue("error", "LIMIT", f"At most {R.MAX_VARIABLES} variables per dashboard.", path="variables"))
    variable_ids: set[str] = set()
    for i, rv in enumerate(raw_vars):
        try:
            v = Variable.model_validate(rv)
        except ValidationError as exc:
            issues.extend(_pydantic_issues(exc, f"variables[{i}]"))
            continue
        if v.id in variable_ids:
            issues.append(issue("error", "DUPLICATE_ID", f"Variable id '{v.id}' is used twice.", path=f"variables[{i}].id"))
            continue
        variable_ids.add(v.id)
        variables.append(v.model_dump(mode="json"))

    raw_widgets = doc.get("widgets", [])
    if not isinstance(raw_widgets, list):
        issues.append(issue("error", "INVALID_TYPE", "widgets must be a list.", path="widgets"))
        raw_widgets = []
    if len(raw_widgets) > R.MAX_WIDGETS:
        issues.append(issue("error", "LIMIT", f"At most {R.MAX_WIDGETS} widgets per dashboard ({len(raw_widgets)} given).", path="widgets"))
    widgets: list[dict[str, Any]] = []
    widget_ids: set[str] = set()
    for i, rw in enumerate(raw_widgets):
        w = _validate_widget(rw, i, variable_ids, issues)
        if w is None:
            continue
        if w["id"] in widget_ids:
            issues.append(issue("error", "DUPLICATE_ID", f"Widget id '{w['id']}' is used twice.", widget_id=w["id"], path=f"widgets[{i}].id"))
            continue
        widget_ids.add(w["id"])
        widgets.append(w)

    custom_symbols: list[dict[str, Any]] = []
    custom_symbol_ids: set[str] = set()
    objects: list[dict[str, Any]] = []
    object_ids: set[str] = set()
    if sv == 2:
        raw_symbols = doc.get("custom_symbols", [])
        if not isinstance(raw_symbols, list):
            issues.append(issue("error", "INVALID_TYPE", "custom_symbols must be a list.", path="custom_symbols"))
            raw_symbols = []
        if len(raw_symbols) > R.MAX_CUSTOM_SYMBOLS:
            issues.append(issue("error", "LIMIT", f"At most {R.MAX_CUSTOM_SYMBOLS} custom symbols per dashboard ({len(raw_symbols)} given).",
                                path="custom_symbols"))
        for s_idx, rs in enumerate(raw_symbols):
            sp = f"custom_symbols[{s_idx}]"
            if not isinstance(rs, dict):
                issues.append(issue("error", "INVALID_TYPE", f"{sp}: a custom symbol must be a JSON object.", path=sp))
                continue
            try:
                cs = CustomSymbol.model_validate(rs)
            except ValidationError as exc:
                issues.extend(_pydantic_issues(exc, sp))
                continue
            if cs.id in custom_symbol_ids:
                issues.append(issue("error", "DUPLICATE_ID", f"Custom symbol id '{cs.id}' is used twice.", path=f"{sp}.id"))
                continue
            custom_symbol_ids.add(cs.id)
            try:
                png_w, png_h = R.check_png_image(cs.image_data)
            except R.OptionError as exc:
                issues.append(issue("error", exc.code, exc.message, path=f"{sp}.image_data"))
                continue
            if (png_w, png_h) != (cs.width, cs.height):
                issues.append(issue("error", "IMAGE_INVALID", f"{sp}: the PNG is {png_w}x{png_h} but width/height declare "
                                    f"{cs.width}x{cs.height}.", path=f"{sp}.width"))
                continue
            custom_symbols.append(cs.model_dump(mode="json"))
        raw_objects = doc.get("objects", [])
        if not isinstance(raw_objects, list):
            issues.append(issue("error", "INVALID_TYPE", "objects must be a list.", path="objects"))
            raw_objects = []
        if len(raw_objects) > R.MAX_CANVAS_OBJECTS:
            issues.append(issue("error", "LIMIT", f"At most {R.MAX_CANVAS_OBJECTS} canvas objects per dashboard ({len(raw_objects)} given).", path="objects"))
        for i, ro in enumerate(raw_objects):
            obj = _validate_canvas_object(ro, i, variable_ids, widget_ids, custom_symbol_ids, issues)
            if obj is None:
                continue
            if obj["id"] in object_ids:
                issues.append(issue("error", "DUPLICATE_ID", f"Object id '{obj['id']}' is used twice.", widget_id=obj["id"], path=f"objects[{i}].id"))
                continue
            object_ids.add(obj["id"])
            objects.append(obj)

        # Parent cycle & depth checks + dangling connector warnings on draft.
        by_oid = {o["id"]: o for o in objects}
        for i, o in enumerate(objects):
            cur = o.get("parent_id")
            if cur is not None:
                seen_anc = {o["id"]}
                depth = 0
                while cur is not None:
                    if cur in seen_anc:
                        issues.append(issue("error", "TEMPLATE_CYCLE", f"Object '{o['id']}' has a cyclic parent_id chain.", widget_id=o["id"], path=f"objects[{i}].parent_id"))
                        break
                    if cur not in by_oid or by_oid[cur].get("kind") != "group":
                        issues.append(issue("error", "INVALID_REF", f"Parent group '{cur}' does not exist.", widget_id=o["id"], path=f"objects[{i}].parent_id"))
                        break
                    seen_anc.add(cur)
                    depth += 1
                    if depth > MAX_GROUP_DEPTH:
                        issues.append(issue("error", "INVALID_GEOMETRY", f"Group nesting exceeds max depth {MAX_GROUP_DEPTH}.", widget_id=o["id"], path=f"objects[{i}].parent_id"))
                        break
                    cur = by_oid[cur].get("parent_id")
            if o.get("kind") == "connector":
                from_ep = o.get("from") or {}
                to_ep = o.get("to") or {}
                for ep_name, ep in (("from", from_ep), ("to", to_ep)):
                    ref_id = ep.get("object_id")
                    if ref_id is None:
                        continue
                    if ref_id not in by_oid:
                        issues.append(issue("warning", "DANGLING_CONNECTOR", f"Connector '{o['id']}' endpoint '{ep_name}' references missing object '{ref_id}'.", widget_id=o["id"], path=f"objects[{i}].{ep_name}"))
                        continue
                    port_id = ep.get("port_id")
                    if _missing_native_port(by_oid[ref_id], port_id):
                        issues.append(issue("warning", "DANGLING_CONNECTOR",
                                            f"Port '{port_id}' does not exist on '{ref_id}'. Reconnect the {ep_name} end before publishing.",
                                            widget_id=o["id"], path=f"objects[{i}].{ep_name}.port_id"))
                    if not (isinstance(port_id, str) and port_id.startswith(BBOX_PORT_PREFIX)):
                        continue
                    target = by_oid[ref_id]
                    if target.get("kind") in BBOX_EXCLUDED_TARGET_KINDS:
                        issues.append(issue("error", "INVALID_REF", f"Connector '{o['id']}' bbox anchor '{ep_name}' cannot attach to {target.get('kind')} object '{ref_id}'.",
                                            widget_id=o["id"], path=f"objects[{i}].{ep_name}.object_id"))
                    if (to_ep if ep_name == "from" else from_ep).get("object_id") == ref_id:
                        issues.append(issue("error", "INVALID_REF", f"Connector '{o['id']}' anchors both endpoints to object '{ref_id}'.",
                                            widget_id=o["id"], path=f"objects[{i}].{ep_name}.object_id"))

    total = sum(len(w["bindings"]) for w in widgets) + sum(len(o["bindings"]) for o in objects)
    if total > R.MAX_BINDINGS_PER_DOCUMENT:
        issues.append(issue("error", "LIMIT", f"At most {R.MAX_BINDINGS_PER_DOCUMENT} bindings per dashboard ({total} given).", path="widgets"))
    if has_errors(issues):
        return None, issues
    out_doc: dict[str, Any] = {"schema_version": sv, "settings": settings, "variables": variables, "widgets": widgets}
    if sv == 2:
        out_doc["objects"] = objects
        if custom_symbols:
            out_doc["custom_symbols"] = custom_symbols
    return out_doc, issues


# ---------------------------------------------------------------------------------------------------------
# Completeness (publish requirements that need no database)
# ---------------------------------------------------------------------------------------------------------


def iter_bindings(document: dict[str, Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    items = [(w, b) for w in document.get("widgets", []) for b in w.get("bindings", [])]
    items.extend((o, b) for o in document.get("objects", []) for b in o.get("bindings", []))
    return items


def completeness_issues(document: dict[str, Any]) -> list[dict[str, Any]]:
    """Issues of a *normalized* document that block publishing but not saving a draft."""
    issues: list[dict[str, Any]] = []
    widgets = document.get("widgets", [])
    objects = document.get("objects", [])
    if not widgets and not objects:
        issues.append(issue("error", "EMPTY_DASHBOARD", "The dashboard has no widgets or canvas objects yet."))
    for w in widgets:
        wt = R.WIDGET_TYPES[w["type"]]
        bindings = w["bindings"]
        if len(bindings) < wt.min_bindings:
            issues.append(issue("error", "TOO_FEW_BINDINGS", f"Widget '{w['title'] or w['id']}' needs at least {wt.min_bindings} "
                                f"source(s).", widget_id=w["id"]))
        for role in wt.roles or ():
            if role.required and not any(b.get("role") == role.id for b in bindings):
                issues.append(issue("error", "ROLE_MISSING", f"Widget '{w['title'] or w['id']}' needs a source for role "
                                    f"'{role.label}'.", widget_id=w["id"]))
        for b in bindings:
            if b["source"]["kind"] == "role":
                issues.append(issue("error", "UNBOUND", f"Template role '{b['source']['role']}' is not mapped to a source yet.",
                                    widget_id=w["id"], binding_id=b["id"]))
        opts = w["options"]
        if wt.type == "equipment":
            if opts.get("resource_source") == "variable" and not opts.get("variable"):
                issues.append(issue("error", "OPTION_MISSING", "Choose the variable that selects the equipment resource.", widget_id=w["id"]))
            if opts.get("resource_source") == "fixed" and not opts.get("resource_id"):
                issues.append(issue("warning", "OPTION_MISSING", "No resource is selected for this equipment tile.", widget_id=w["id"]))
        if wt.type == "link" and opts.get("target_type") == "dashboard" and not opts.get("dashboard_id"):
            issues.append(issue("error", "LINK_TARGET_MISSING", "Choose the dashboard this link opens.", widget_id=w["id"]))
        if wt.type == "image" and not opts.get("image_data"):
            issues.append(issue("warning", "IMAGE_EMPTY", "The image widget has no image.", widget_id=w["id"]))
    by_oid = {o["id"]: o for o in objects}
    for o in objects:
        for b in o.get("bindings", []):
            if b["source"]["kind"] == "role":
                issues.append(issue("error", "UNBOUND", f"Template role '{b['source']['role']}' is not mapped to a source yet.",
                                    widget_id=o["id"], binding_id=b["id"]))
        if o.get("kind") == "connector":
            for ep_name in ("from", "to"):
                ep = o.get(ep_name) or {}
                ref_id = ep.get("object_id")
                if ref_id is not None and ref_id not in by_oid:
                    issues.append(issue("error", "DANGLING_CONNECTOR", f"Connector '{o['id']}' has unresolved '{ep_name}' endpoint '{ref_id}'.",
                                        widget_id=o["id"]))
                elif ref_id is not None and _missing_native_port(by_oid[ref_id], ep.get("port_id")):
                    issues.append(issue("error", "DANGLING_CONNECTOR",
                                        f"Reconnect '{ep_name}' on '{ref_id}'. Port '{ep['port_id']}' is unavailable.",
                                        widget_id=o["id"]))
    return issues
