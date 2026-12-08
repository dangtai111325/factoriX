"""Declarative Industrial Symbol Library (§21-§22): FactoriX MIT native SVG primitive manifests.

Every symbol manifest is domain-neutral, pure SVG primitive geometry (rect/circle/ellipse/line/
polyline/polygon/path/fill_clip), completely free of external URLs, scripts, or foreignObject.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

SYMBOL_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("vessels", "Vessels & Storage"),
    ("rotating", "Rotating Equipment"),
    ("valves", "Valves & Actuators"),
    ("piping", "Piping & Flow"),
    ("instruments", "Instruments & Sensors"),
    ("electrical", "Electrical & Power"),
    ("material_handling", "Material Handling"),
    ("manufacturing", "Discrete Equipment"),
    ("thermal", "Thermal & Process"),
    ("safety_utility", "Safety & Utility"),
    ("shapes", "Shapes & Annotation"),
)

_LEVEL_PROPS = ("symbol.fill", "symbol.stroke", "symbol.opacity", "symbol.visible", "symbol.fill_fraction", "symbol.animation", "frame.title_text")
_STATE_PROPS = ("symbol.fill", "symbol.stroke", "symbol.opacity", "symbol.visible", "symbol.rotation", "symbol.animation", "symbol.animation_speed", "frame.title_text")
_SIMPLE_PROPS = ("symbol.fill", "symbol.stroke", "symbol.opacity", "symbol.visible", "symbol.rotation", "symbol.animation", "frame.title_text")


def _p_rect(x: float, y: float, w: float, h: float, *, rx: float = 0, role: str = "body", stroke_w: float = 2) -> dict[str, Any]:
    return {"kind": "rect", "x": x, "y": y, "w": w, "h": h, "rx": rx, "role": role, "stroke_width": stroke_w}


def _p_circle(cx: float, cy: float, r: float, *, role: str = "body", stroke_w: float = 2) -> dict[str, Any]:
    return {"kind": "circle", "cx": cx, "cy": cy, "r": r, "role": role, "stroke_width": stroke_w}


def _p_ellipse(cx: float, cy: float, rx: float, ry: float, *, role: str = "body", stroke_w: float = 2) -> dict[str, Any]:
    return {"kind": "ellipse", "cx": cx, "cy": cy, "rx": rx, "ry": ry, "role": role, "stroke_width": stroke_w}


def _p_line(x1: float, y1: float, x2: float, y2: float, *, role: str = "stroke", stroke_w: float = 2, dash: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": "line", "x1": x1, "y1": y1, "x2": x2, "y2": y2, "role": role, "stroke_width": stroke_w}
    if dash:
        out["dash"] = dash
    return out


def _p_poly(points: list[list[float]], *, closed: bool = True, role: str = "body", stroke_w: float = 2) -> dict[str, Any]:
    return {"kind": "polygon" if closed else "polyline", "points": points, "role": role, "stroke_width": stroke_w}


def _p_path(d: str, *, role: str = "body", stroke_w: float = 2) -> dict[str, Any]:
    return {"kind": "path", "d": d, "role": role, "stroke_width": stroke_w}


def _p_fill_clip(x: float, y: float, w: float, h: float, *, rx: float = 4, direction: str = "bottom_up") -> dict[str, Any]:
    return {"kind": "fill_clip", "x": x, "y": y, "w": w, "h": h, "rx": rx, "direction": direction}


def _port(pid: str, x: float, y: float) -> dict[str, Any]:
    return {"id": pid, "x": x, "y": y}


def _role(rid: str, label: str, kind: str = "any", required: bool = False) -> dict[str, Any]:
    return {"id": rid, "label": label, "kind": kind, "required": required}


@dataclass(frozen=True)
class SymbolManifest:
    id: str
    category: str
    display_name: str
    tags: tuple[str, ...]
    view_box: tuple[int, int, int, int]
    default_size: tuple[int, int]
    ports: tuple[dict[str, Any], ...]
    roles: tuple[dict[str, Any], ...]
    properties: tuple[str, ...]
    primitives: tuple[dict[str, Any], ...]
    variants: tuple[str, ...] = ("schematic", "flat", "outline")
    version: int = 1
    license: str = "FactoriX-MIT-Native"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "version": self.version,
            "category": self.category,
            "display_name": self.display_name,
            "tags": list(self.tags),
            "view_box": list(self.view_box),
            "default_size": {"w": self.default_size[0], "h": self.default_size[1]},
            "ports": copy.deepcopy(list(self.ports)),
            "roles": copy.deepcopy(list(self.roles)),
            "properties": list(self.properties),
            "variants": list(self.variants),
            "license": self.license,
            "primitives": copy.deepcopy(list(self.primitives)),
        }


def _sym(
    sid: str,
    cat: str,
    name: str,
    tags: tuple[str, ...],
    vb: tuple[int, int, int, int],
    size: tuple[int, int],
    ports: tuple[dict[str, Any], ...],
    roles: tuple[dict[str, Any], ...],
    props: tuple[str, ...],
    prims: tuple[dict[str, Any], ...],
) -> SymbolManifest:
    return SymbolManifest(sid, cat, name, tags, vb, size, ports, roles, props, prims)


_VESSEL_ROLES = (_role("level", "Level / fraction", "number"), _role("state", "State", "any"))
_EQUIP_ROLES = (_role("state", "Operating state", "any"), _role("value", "Metric / speed", "number"))
_VALVE_ROLES = (_role("state", "State", "any"), _role("position", "Position (%)", "number"))
_INSTR_ROLES = (_role("value", "Measured value", "any"), _role("state", "Status", "any"))

_MANIFESTS: tuple[SymbolManifest, ...] = (
    # ---- 1. Vessels & Storage
    _sym("vessel_vertical", "vessels", "Vertical Vessel / Tank", ("tank", "vessel", "storage", "level"),
         (0, 0, 100, 160), (100, 160),
         (_port("top", 50, 0), _port("bottom", 50, 160), _port("left", 12, 80), _port("right", 88, 80)),
         _VESSEL_ROLES, _LEVEL_PROPS,
         (_p_fill_clip(14, 24, 72, 112, rx=8), _p_rect(14, 16, 72, 128, rx=14), _p_line(14, 34, 86, 34, role="stroke", stroke_w=1.5), _p_line(14, 126, 86, 126, role="stroke", stroke_w=1.5), _p_line(30, 144, 24, 158, role="stroke"), _p_line(70, 144, 76, 158, role="stroke"))),
    _sym("vessel_horizontal", "vessels", "Horizontal Vessel / Drum", ("tank", "drum", "vessel", "horizontal"),
         (0, 0, 160, 100), (160, 100),
         (_port("left", 0, 50), _port("right", 160, 50), _port("top", 80, 14), _port("bottom", 80, 86)),
         _VESSEL_ROLES, _LEVEL_PROPS,
         (_p_fill_clip(18, 18, 124, 60, rx=18), _p_rect(14, 16, 132, 64, rx=28), _p_line(36, 80, 32, 92, role="stroke"), _p_line(124, 80, 128, 92, role="stroke"))),
    _sym("tank_rectangular", "vessels", "Rectangular Reservoir / Basin", ("basin", "reservoir", "sump", "tank"),
         (0, 0, 120, 100), (120, 100),
         (_port("left", 10, 50), _port("right", 110, 50), _port("bottom", 60, 92)),
         _VESSEL_ROLES, _LEVEL_PROPS,
         (_p_fill_clip(12, 18, 96, 70, rx=0), _p_poly([[12, 16], [12, 90], [108, 90], [108, 16]], closed=False, role="stroke", stroke_w=3))),
    _sym("silo", "vessels", "Conical Silo", ("silo", "bulk", "bin", "hopper"),
         (0, 0, 100, 160), (100, 160),
         (_port("top", 50, 6), _port("bottom", 50, 154)),
         _VESSEL_ROLES, _LEVEL_PROPS,
         (_p_fill_clip(18, 28, 64, 92, rx=2), _p_poly([[50, 8], [84, 28], [84, 104], [58, 148], [42, 148], [16, 104], [16, 28]]))),
    _sym("hopper", "vessels", "Feed Hopper", ("hopper", "chute", "funnel"),
         (0, 0, 100, 110), (100, 110),
         (_port("top", 50, 8), _port("bottom", 50, 104)),
         _VESSEL_ROLES, _LEVEL_PROPS,
         (_p_fill_clip(14, 14, 72, 66, rx=0), _p_poly([[10, 12], [90, 12], [60, 96], [40, 96]]))),
    _sym("reactor", "vessels", "Process Reactor", ("reactor", "vessel", "agitator"),
         (0, 0, 110, 160), (110, 160),
         (_port("top", 55, 0), _port("bottom", 55, 160), _port("left", 14, 72), _port("right", 96, 72)),
         _VESSEL_ROLES, _LEVEL_PROPS,
         (_p_fill_clip(18, 28, 74, 104, rx=10), _p_rect(16, 20, 78, 118, rx=18), _p_line(55, 6, 55, 112, role="stroke"), _p_line(34, 112, 76, 112, role="stroke", stroke_w=3))),
    _sym("mixing_tank", "vessels", "Mixing Tank", ("mixer", "tank", "blend"),
         (0, 0, 110, 150), (110, 150),
         (_port("left", 14, 55), _port("right", 96, 95), _port("bottom", 55, 145)),
         _VESSEL_ROLES, _LEVEL_PROPS,
         (_p_fill_clip(16, 30, 78, 96, rx=4), _p_rect(16, 28, 78, 104, rx=6), _p_rect(43, 6, 24, 16, rx=3, role="accent"), _p_line(55, 22, 55, 112, role="stroke"), _p_poly([[38, 104], [72, 118]], closed=False, role="stroke"))),
    _sym("boiler", "vessels", "Boiler / Steam Generator", ("boiler", "steam", "thermal"),
         (0, 0, 120, 150), (120, 150),
         (_port("top", 60, 4), _port("left", 12, 80), _port("right", 108, 80)),
         _VESSEL_ROLES, _LEVEL_PROPS,
         (_p_fill_clip(18, 26, 84, 104, rx=8), _p_rect(16, 18, 88, 120, rx=16), _p_path("M36 118 Q48 100 60 118 Q72 100 84 118", role="accent"))),

    # ---- 2. Rotating Equipment
    _sym("motor", "rotating", "Electric Motor", ("motor", "drive", "rotating"),
         (0, 0, 100, 100), (100, 100),
         (_port("left", 6, 50), _port("right", 94, 50)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_circle(50, 50, 34), _p_line(26, 26, 74, 74, role="accent"), _p_line(74, 26, 26, 74, role="accent"), _p_rect(82, 42, 14, 16, rx=2, role="stroke"))),
    _sym("pump_centrifugal", "rotating", "Centrifugal Pump", ("pump", "centrifugal", "fluid"),
         (0, 0, 110, 100), (110, 100),
         (_port("inlet", 6, 54), _port("outlet", 74, 10)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_poly([[22, 86], [82, 86], [68, 68], [36, 68]], role="stroke"), _p_circle(52, 50, 30), _p_poly([[42, 34], [72, 50], [42, 66]], role="accent"), _p_rect(52, 12, 30, 14, rx=2, role="body"))),
    _sym("pump_pd", "rotating", "Positive-Displacement Pump", ("pump", "metering", "gear"),
         (0, 0, 110, 100), (110, 100),
         (_port("inlet", 6, 50), _port("outlet", 104, 50)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_rect(14, 24, 82, 52, rx=12), _p_circle(42, 50, 14, role="accent"), _p_circle(68, 50, 14, role="accent"))),
    _sym("compressor", "rotating", "Compressor", ("compressor", "gas", "air"),
         (0, 0, 110, 100), (110, 100),
         (_port("inlet", 6, 50), _port("outlet", 104, 50)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_poly([[16, 16], [94, 30], [94, 70], [16, 84]]), _p_circle(52, 50, 16, role="accent"))),
    _sym("fan", "rotating", "Fan / Exhaust", ("fan", "blower", "ventilation"),
         (0, 0, 100, 100), (100, 100),
         (_port("inlet", 6, 50), _port("outlet", 94, 50)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_circle(50, 50, 36), _p_circle(50, 50, 7, role="accent"), _p_path("M50 20 C62 24 62 42 50 43 C38 42 38 24 50 20 Z", role="accent"), _p_path("M50 80 C62 76 62 58 50 57 C38 58 38 76 50 80 Z", role="accent"))),
    _sym("blower", "rotating", "Centrifugal Blower", ("blower", "air", "fan"),
         (0, 0, 110, 100), (110, 100),
         (_port("inlet", 12, 52), _port("outlet", 86, 14)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_circle(48, 54, 30), _p_rect(48, 14, 40, 16, rx=2), _p_circle(48, 54, 12, role="accent"))),
    _sym("turbine", "rotating", "Turbine", ("turbine", "steam", "power"),
         (0, 0, 120, 100), (120, 100),
         (_port("inlet", 8, 50), _port("outlet", 112, 50)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_poly([[16, 30], [104, 14], [104, 86], [16, 70]]), _p_line(46, 25, 46, 75, role="stroke"), _p_line(74, 20, 74, 80, role="stroke"))),
    _sym("agitator", "rotating", "Impeller / Agitator", ("agitator", "impeller", "stirrer"),
         (0, 0, 80, 120), (80, 120),
         (_port("top", 40, 6),),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_rect(26, 6, 28, 18, rx=3, role="accent"), _p_line(40, 24, 40, 98, role="stroke", stroke_w=3), _p_ellipse(26, 98, 14, 6, role="accent"), _p_ellipse(54, 98, 14, 6, role="accent"))),

    # ---- 3. Valves & Actuators
    _sym("valve_gate", "valves", "Gate Valve", ("valve", "gate", "isolation"),
         (0, 0, 100, 80), (100, 80),
         (_port("in", 4, 48), _port("out", 96, 48)),
         _VALVE_ROLES, _STATE_PROPS,
         (_p_poly([[12, 28], [50, 48], [12, 68]]), _p_poly([[88, 28], [50, 48], [88, 68]]), _p_line(50, 48, 50, 14, role="stroke"), _p_line(34, 14, 66, 14, role="stroke", stroke_w=3))),
    _sym("valve_ball", "valves", "Ball Valve", ("valve", "ball", "quarter_turn"),
         (0, 0, 100, 80), (100, 80),
         (_port("in", 4, 48), _port("out", 96, 48)),
         _VALVE_ROLES, _STATE_PROPS,
         (_p_poly([[12, 30], [44, 48], [12, 66]]), _p_poly([[88, 30], [56, 48], [88, 66]]), _p_circle(50, 48, 12, role="accent"), _p_line(50, 36, 50, 16, role="stroke"), _p_line(38, 16, 62, 16, role="stroke", stroke_w=3))),
    _sym("valve_butterfly", "valves", "Butterfly Valve", ("valve", "butterfly", "damper"),
         (0, 0, 100, 80), (100, 80),
         (_port("in", 4, 48), _port("out", 96, 48)),
         _VALVE_ROLES, _STATE_PROPS,
         (_p_line(14, 28, 14, 68, role="stroke", stroke_w=3), _p_line(86, 28, 86, 68, role="stroke", stroke_w=3), _p_line(24, 64, 76, 32, role="accent", stroke_w=3), _p_circle(50, 48, 7, role="body"))),
    _sym("valve_control", "valves", "Control Valve (Diaphragm)", ("valve", "control", "modulating"),
         (0, 0, 100, 96), (100, 96),
         (_port("in", 4, 64), _port("out", 96, 64)),
         _VALVE_ROLES, _STATE_PROPS,
         (_p_poly([[12, 46], [50, 64], [12, 82]]), _p_poly([[88, 46], [50, 64], [88, 82]]), _p_line(50, 64, 50, 28, role="stroke"), _p_path("M26 28 A24 18 0 0 1 74 28 Z", role="accent"))),
    _sym("valve_check", "valves", "Check Valve", ("valve", "check", "non_return"),
         (0, 0, 100, 70), (100, 70),
         (_port("in", 4, 35), _port("out", 96, 35)),
         _VALVE_ROLES, _SIMPLE_PROPS,
         (_p_rect(16, 16, 68, 38, rx=4), _p_line(28, 22, 68, 48, role="accent", stroke_w=3), _p_circle(28, 22, 4, role="stroke"))),
    _sym("valve_solenoid", "valves", "Solenoid Valve", ("valve", "solenoid", "onoff"),
         (0, 0, 100, 92), (100, 92),
         (_port("in", 4, 60), _port("out", 96, 60)),
         _VALVE_ROLES, _STATE_PROPS,
         (_p_poly([[12, 42], [50, 60], [12, 78]]), _p_poly([[88, 42], [50, 60], [88, 78]]), _p_line(50, 60, 50, 34, role="stroke"), _p_rect(34, 12, 32, 22, rx=2, role="accent"))),

    # ---- 4. Piping & Flow
    _sym("pipe_straight", "piping", "Pipe Segment", ("pipe", "line", "conduit"),
         (0, 0, 120, 40), (120, 40),
         (_port("left", 0, 20), _port("right", 120, 20)),
         (_role("flow", "Flow rate", "number"), _role("state", "Line state", "any")), _STATE_PROPS,
         (_p_rect(0, 12, 120, 16, rx=0), _p_line(0, 12, 120, 12, role="stroke"), _p_line(0, 28, 120, 28, role="stroke"))),
    _sym("pipe_elbow", "piping", "Pipe Elbow 90", ("pipe", "elbow", "bend"),
         (0, 0, 80, 80), (80, 80),
         (_port("left", 0, 40), _port("bottom", 40, 80)),
         (_role("state", "Line state", "any"),), _SIMPLE_PROPS,
         (_p_path("M0 32 L32 32 Q48 32 48 48 L48 80 L32 80 L32 48 L0 48 Z"),)),
    _sym("pipe_tee", "piping", "Pipe Tee Junction", ("pipe", "tee", "junction"),
         (0, 0, 100, 80), (100, 80),
         (_port("left", 0, 30), _port("right", 100, 30), _port("bottom", 50, 80)),
         (_role("state", "Line state", "any"),), _SIMPLE_PROPS,
         (_p_rect(0, 22, 100, 16), _p_rect(42, 30, 16, 50))),
    _sym("pipe_reducer", "piping", "Pipe Reducer", ("pipe", "reducer", "transition"),
         (0, 0, 100, 60), (100, 60),
         (_port("in", 0, 30), _port("out", 100, 30)),
         (_role("state", "Line state", "any"),), _SIMPLE_PROPS,
         (_p_poly([[10, 10], [90, 20], [90, 40], [10, 50]]),)),
    _sym("flow_arrow", "piping", "Flow Direction Arrow", ("flow", "arrow", "direction"),
         (0, 0, 100, 48), (100, 48),
         (_port("tail", 6, 24), _port("head", 94, 24)),
         (_role("flow", "Flow", "number"), _role("state", "State", "any")), _STATE_PROPS,
         (_p_poly([[8, 17], [64, 17], [64, 6], [92, 24], [64, 42], [64, 31], [8, 31]], role="accent"),)),

    # ---- 5. Instruments & Sensors
    _sym("sensor_generic", "instruments", "Field Sensor / Probe", ("sensor", "probe", "instrument"),
         (0, 0, 80, 100), (80, 100),
         (_port("stem", 40, 96),),
         _INSTR_ROLES, _SIMPLE_PROPS,
         (_p_circle(40, 36, 26), _p_line(40, 62, 40, 94, role="stroke", stroke_w=3), _p_line(24, 36, 56, 36, role="stroke"))),
    _sym("transmitter", "instruments", "Field Transmitter", ("transmitter", "indicator", "instrument"),
         (0, 0, 90, 100), (90, 100),
         (_port("process", 45, 96), _port("signal", 86, 36)),
         _INSTR_ROLES, _SIMPLE_PROPS,
         (_p_circle(45, 36, 28), _p_rect(25, 24, 40, 20, rx=3, role="accent"), _p_line(45, 64, 45, 94, role="stroke", stroke_w=3))),
    _sym("meter_pressure", "instruments", "Pressure Indicator", ("pressure", "manometer", "gauge"),
         (0, 0, 80, 96), (80, 96),
         (_port("process", 40, 92),),
         _INSTR_ROLES, _SIMPLE_PROPS,
         (_p_circle(40, 36, 28), _p_line(40, 36, 56, 22, role="accent", stroke_w=2.5), _p_circle(40, 36, 4, role="stroke"), _p_line(40, 64, 40, 90, role="stroke", stroke_w=2.5))),
    _sym("meter_temperature", "instruments", "Temperature Probe", ("temperature", "rtd", "thermocouple"),
         (0, 0, 70, 110), (70, 110),
         (_port("tip", 35, 106),),
         _INSTR_ROLES, _SIMPLE_PROPS,
         (_p_rect(27, 14, 16, 58, rx=8), _p_circle(35, 76, 14, role="accent"), _p_line(35, 90, 35, 106, role="stroke", stroke_w=2.5))),
    _sym("meter_flow", "instruments", "Flow Meter", ("flow", "meter", "orifice"),
         (0, 0, 100, 80), (100, 80),
         (_port("in", 4, 40), _port("out", 96, 40)),
         _INSTR_ROLES, _SIMPLE_PROPS,
         (_p_rect(12, 24, 76, 32, rx=4), _p_circle(50, 40, 20, role="accent"), _p_path("M36 28 Q50 40 36 52 M64 28 Q50 40 64 52", role="stroke"))),
    _sym("meter_level", "instruments", "Level Transmitter", ("level", "radar", "ultrasonic"),
         (0, 0, 80, 100), (80, 100),
         (_port("bottom", 40, 94),),
         _INSTR_ROLES, _SIMPLE_PROPS,
         (_p_rect(24, 10, 32, 24, rx=4), _p_poly([[32, 34], [48, 34], [58, 56], [22, 56]], role="accent"), _p_line(28, 66, 52, 66, role="stroke", dash="4 3"), _p_line(24, 78, 56, 78, role="stroke", dash="4 3"))),

    # ---- 6. Electrical & Power
    _sym("transformer", "electrical", "Power Transformer", ("transformer", "electrical", "voltage"),
         (0, 0, 100, 120), (100, 120),
         (_port("primary", 50, 4), _port("secondary", 50, 116)),
         _EQUIP_ROLES, _SIMPLE_PROPS,
         (_p_circle(50, 42, 24), _p_circle(50, 78, 24), _p_line(50, 4, 50, 18, role="stroke"), _p_line(50, 102, 50, 116, role="stroke"))),
    _sym("circuit_breaker", "electrical", "Circuit Breaker", ("breaker", "switchgear", "protection"),
         (0, 0, 80, 100), (80, 100),
         (_port("top", 40, 4), _port("bottom", 40, 96)),
         _VALVE_ROLES, _SIMPLE_PROPS,
         (_p_line(40, 4, 40, 28, role="stroke"), _p_line(40, 72, 40, 96, role="stroke"), _p_rect(22, 28, 36, 44, rx=4), _p_line(30, 40, 50, 60, role="accent"), _p_line(50, 40, 30, 60, role="accent"))),
    _sym("switch_disconnector", "electrical", "Disconnector Switch", ("switch", "isolator", "electrical"),
         (0, 0, 80, 100), (80, 100),
         (_port("top", 40, 4), _port("bottom", 40, 96)),
         _VALVE_ROLES, _SIMPLE_PROPS,
         (_p_line(40, 4, 40, 32, role="stroke"), _p_circle(40, 32, 4, role="stroke"), _p_line(40, 68, 40, 96, role="stroke"), _p_circle(40, 68, 4, role="stroke"), _p_line(40, 68, 58, 34, role="accent", stroke_w=3))),
    _sym("generator", "electrical", "Power Generator", ("generator", "alternator", "power"),
         (0, 0, 100, 100), (100, 100),
         (_port("left", 6, 50), _port("right", 94, 50)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_circle(50, 50, 34), _p_path("M30 52 Q40 36 50 52 Q60 68 70 52", role="accent", stroke_w=3))),
    _sym("busbar", "electrical", "Busbar", ("busbar", "distribution", "panel"),
         (0, 0, 160, 36), (160, 36),
         (_port("left", 4, 18), _port("center", 80, 18), _port("right", 156, 18)),
         (_role("voltage", "Bus value", "number"), _role("state", "State", "any")), _SIMPLE_PROPS,
         (_p_rect(6, 12, 148, 12, rx=2, role="accent"),)),
    _sym("vfd_inverter", "electrical", "VFD / Frequency Inverter", ("vfd", "inverter", "drive"),
         (0, 0, 100, 110), (100, 110),
         (_port("in", 50, 4), _port("out", 50, 106)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_rect(14, 12, 72, 86, rx=6), _p_line(18, 92, 82, 18, role="stroke"), _p_path("M24 38 Q32 28 40 38", role="accent"), _p_path("M56 72 L64 62 L72 72 L80 62", role="accent"))),
    _sym("battery_bank", "electrical", "Battery Bank / UPS", ("battery", "ups", "storage", "energy"),
         (0, 0, 110, 90), (110, 90),
         (_port("left", 4, 48), _port("right", 106, 48)),
         (_role("level", "State of charge", "number"), _role("state", "State", "any")), _LEVEL_PROPS,
         (_p_fill_clip(16, 24, 78, 48, rx=4, direction="left_right"), _p_rect(14, 22, 82, 52, rx=6), _p_rect(30, 12, 14, 10, rx=2, role="stroke"), _p_rect(66, 12, 14, 10, rx=2, role="stroke"))),

    # ---- 7. Material Handling
    _sym("conveyor_belt", "material_handling", "Belt Conveyor", ("conveyor", "belt", "transport"),
         (0, 0, 180, 64), (180, 64),
         (_port("in", 6, 32), _port("out", 174, 32)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_rect(12, 16, 156, 32, rx=16), _p_circle(28, 32, 10, role="accent"), _p_circle(152, 32, 10, role="accent"), _p_line(50, 32, 130, 32, role="stroke", dash="6 4"))),
    _sym("roller_conveyor", "material_handling", "Roller Conveyor", ("roller", "conveyor", "handling"),
         (0, 0, 180, 60), (180, 60),
         (_port("in", 6, 30), _port("out", 174, 30)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_rect(10, 14, 160, 32, rx=4), _p_circle(28, 30, 8, role="accent"), _p_circle(58, 30, 8, role="accent"), _p_circle(88, 30, 8, role="accent"), _p_circle(118, 30, 8, role="accent"), _p_circle(148, 30, 8, role="accent"))),
    _sym("elevator_hoist", "material_handling", "Hoist / Lift Unit", ("lift", "hoist", "elevator"),
         (0, 0, 90, 140), (90, 140),
         (_port("top", 45, 6), _port("bottom", 45, 134)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_rect(18, 12, 54, 116, rx=4, role="stroke"), _p_rect(26, 46, 38, 44, rx=4, role="accent"), _p_line(45, 12, 45, 46, role="stroke", dash="4 3"))),
    _sym("agv_unit", "material_handling", "Autonomous Carrier", ("agv", "cart", "carrier"),
         (0, 0, 120, 80), (120, 80),
         (_port("front", 112, 42), _port("rear", 8, 42)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_rect(14, 18, 92, 36, rx=8), _p_circle(34, 62, 10, role="accent"), _p_circle(86, 62, 10, role="accent"), _p_rect(84, 24, 16, 12, rx=2, role="stroke"))),

    # ---- 8. Discrete Manufacturing
    _sym("machine_enclosure", "manufacturing", "Machine Enclosure / Cell", ("machine", "cell", "workstation"),
         (0, 0, 140, 110), (140, 110),
         (_port("in", 6, 55), _port("out", 134, 55), _port("top", 70, 6)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_rect(10, 14, 120, 84, rx=6), _p_rect(24, 28, 56, 44, rx=4, role="accent"), _p_rect(90, 28, 28, 56, rx=3, role="stroke"), _p_circle(104, 42, 5, role="accent"))),
    _sym("robot_arm", "manufacturing", "Articulated Arm", ("robot", "arm", "manipulator"),
         (0, 0, 120, 120), (120, 120),
         (_port("base", 36, 112), _port("tool", 102, 44)),
         _EQUIP_ROLES, _SIMPLE_PROPS,
         (_p_rect(18, 96, 36, 16, rx=3), _p_poly([[36, 96], [28, 52], [68, 28], [98, 42]], closed=False, role="accent", stroke_w=6), _p_circle(28, 52, 7, role="stroke"), _p_circle(68, 28, 7, role="stroke"))),
    _sym("press_unit", "manufacturing", "Forming Press", ("press", "stamping", "forming"),
         (0, 0, 110, 120), (110, 120),
         (_port("left", 8, 72), _port("right", 102, 72)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_rect(14, 12, 82, 22, rx=3), _p_rect(14, 86, 82, 22, rx=3), _p_line(22, 34, 22, 86, role="stroke", stroke_w=3), _p_line(88, 34, 88, 86, role="stroke", stroke_w=3), _p_rect(34, 46, 42, 22, rx=2, role="accent"))),
    _sym("workstation", "manufacturing", "Workstation / Station", ("station", "assembly", "bench"),
         (0, 0, 130, 100), (130, 100),
         (_port("in", 6, 56), _port("out", 124, 56)),
         _EQUIP_ROLES, _SIMPLE_PROPS,
         (_p_rect(12, 48, 106, 14, rx=2), _p_line(24, 62, 24, 92, role="stroke", stroke_w=3), _p_line(106, 62, 106, 92, role="stroke", stroke_w=3), _p_rect(42, 16, 46, 26, rx=4, role="accent"))),

    # ---- 9. Thermal & Process
    _sym("heat_exchanger", "thermal", "Shell & Tube Heat Exchanger", ("heat_exchanger", "cooler", "heater"),
         (0, 0, 140, 90), (140, 90),
         (_port("hot_in", 4, 45), _port("hot_out", 136, 45), _port("cold_in", 46, 86), _port("cold_out", 94, 4)),
         _EQUIP_ROLES, _SIMPLE_PROPS,
         (_p_rect(14, 20, 112, 50, rx=22), _p_path("M24 45 L42 30 L58 60 L74 30 L90 60 L116 45", role="accent", stroke_w=2.5))),
    _sym("furnace_oven", "thermal", "Furnace / Kiln", ("furnace", "oven", "kiln", "heater"),
         (0, 0, 120, 120), (120, 120),
         (_port("left", 8, 66), _port("right", 112, 66), _port("exhaust", 60, 6)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_poly([[16, 36], [60, 12], [104, 36], [104, 106], [16, 106]]), _p_rect(40, 56, 40, 50, rx=16, role="accent"))),
    _sym("cooling_tower", "thermal", "Cooling Tower", ("cooling_tower", "chiller", "hvac"),
         (0, 0, 110, 130), (110, 130),
         (_port("in", 10, 92), _port("out", 100, 108), _port("top", 55, 10)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_poly([[28, 16], [82, 16], [96, 116], [14, 116]]), _p_line(24, 72, 86, 72, role="stroke", dash="4 3"), _p_ellipse(55, 22, 22, 6, role="accent"))),
    _sym("filter_unit", "thermal", "Process Filter", ("filter", "strainer", "purifier"),
         (0, 0, 90, 110), (90, 110),
         (_port("in", 6, 40), _port("out", 84, 40), _port("drain", 45, 104)),
         _EQUIP_ROLES, _SIMPLE_PROPS,
         (_p_rect(22, 16, 46, 76, rx=8), _p_line(22, 54, 68, 54, role="accent", dash="5 3"))),
    _sym("separator_unit", "thermal", "Cyclone / Separator", ("separator", "cyclone", "classifier"),
         (0, 0, 100, 130), (100, 130),
         (_port("in", 8, 36), _port("top", 50, 6), _port("bottom", 50, 124)),
         _VESSEL_ROLES, _SIMPLE_PROPS,
         (_p_poly([[20, 22], [80, 22], [80, 56], [56, 118], [44, 118], [20, 56]]), _p_line(20, 56, 80, 56, role="stroke"))),

    # ---- 10. Safety & Utility
    _sym("status_lamp", "safety_utility", "Indicator Beacon / Lamp", ("lamp", "beacon", "status", "indicator"),
         (0, 0, 70, 90), (70, 90),
         (_port("bottom", 35, 86),),
         (_role("state", "State", "any"),), _STATE_PROPS,
         (_p_rect(20, 62, 30, 16, rx=3, role="stroke"), _p_path("M20 62 L20 34 A15 15 0 0 1 50 34 L50 62 Z", role="accent"))),
    _sym("warning_marker", "safety_utility", "Generic Attention Marker", ("marker", "badge", "notice"),
         (0, 0, 80, 80), (80, 80),
         (),
         (_role("state", "State", "any"),), _SIMPLE_PROPS,
         (_p_poly([[40, 10], [72, 68], [8, 68]], role="accent"), _p_line(40, 30, 40, 48, role="stroke", stroke_w=3), _p_circle(40, 58, 2.5, role="stroke"))),
    _sym("ventilation_unit", "safety_utility", "Ventilation / Louver", ("ventilation", "damper", "hvac"),
         (0, 0, 100, 90), (100, 90),
         (_port("left", 4, 45), _port("right", 96, 45)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_rect(12, 14, 76, 62, rx=4), _p_line(22, 28, 78, 28, role="accent", stroke_w=3), _p_line(22, 45, 78, 45, role="accent", stroke_w=3), _p_line(22, 62, 78, 62, role="accent", stroke_w=3))),
    _sym("utility_door", "safety_utility", "Access / Interlock Door", ("door", "gate", "access"),
         (0, 0, 80, 110), (80, 110),
         (_port("bottom", 40, 106),),
         (_role("state", "Open/Closed state", "any"),), _SIMPLE_PROPS,
         (_p_rect(16, 12, 48, 88, rx=2), _p_circle(54, 56, 4, role="accent"))),

    # ---- 11. Generic Diagram Building Blocks
    _sym("shape_rect", "shapes", "Panel / Zone Box", ("box", "panel", "zone", "rect"),
         (0, 0, 140, 90), (140, 90),
         (_port("top", 70, 0), _port("right", 140, 45), _port("bottom", 70, 90), _port("left", 0, 45)),
         (_role("state", "State", "any"),), _SIMPLE_PROPS,
         (_p_rect(4, 4, 132, 82, rx=8),)),
    _sym("shape_ellipse", "shapes", "Ellipse / Node", ("circle", "ellipse", "node"),
         (0, 0, 100, 100), (100, 100),
         (_port("top", 50, 0), _port("right", 100, 50), _port("bottom", 50, 100), _port("left", 0, 50)),
         (_role("state", "State", "any"),), _SIMPLE_PROPS,
         (_p_ellipse(50, 50, 44, 44),)),
    _sym("shape_diamond", "shapes", "Decision / Branch Node", ("diamond", "decision", "branch"),
         (0, 0, 100, 100), (100, 100),
         (_port("top", 50, 4), _port("right", 96, 50), _port("bottom", 50, 96), _port("left", 4, 50)),
         (_role("state", "State", "any"),), _SIMPLE_PROPS,
         (_p_poly([[50, 6], [94, 50], [50, 94], [6, 50]]),)),
    _sym("shape_label_box", "shapes", "Data Tag Box", ("tag", "label", "readout"),
         (0, 0, 140, 56), (140, 56),
         (_port("left", 0, 28), _port("right", 140, 28)),
         (_role("value", "Displayed value", "any"),), ("symbol.fill", "symbol.stroke", "symbol.opacity", "symbol.visible", "frame.title_text", "frame.text_color"),
         (_p_rect(4, 4, 132, 48, rx=6),)),
)

SYMBOL_TYPES: dict[str, SymbolManifest] = {m.id: m for m in _MANIFESTS}
assert len(SYMBOL_TYPES) == len(_MANIFESTS), "Duplicate symbol id in SYMBOL_TYPES"


def symbol_type(symbol_id: Any) -> SymbolManifest | None:
    return SYMBOL_TYPES.get(symbol_id) if isinstance(symbol_id, str) else None


def symbol_types_payload() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "categories": [{"id": cid, "label": label} for cid, label in SYMBOL_CATEGORIES],
        "symbol_types": [m.to_dict() for m in _MANIFESTS],
    }
