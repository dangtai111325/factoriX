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


def _p_rect(x: float, y: float, w: float, h: float, *, rx: float = 0, role: str = "body", stroke_w: float = 2, dash: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": "rect", "x": x, "y": y, "w": w, "h": h, "rx": rx, "role": role, "stroke_width": stroke_w}
    if dash:
        out["dash"] = dash
    return out


def _p_circle(cx: float, cy: float, r: float, *, role: str = "body", stroke_w: float = 2) -> dict[str, Any]:
    return {"kind": "circle", "cx": cx, "cy": cy, "r": r, "role": role, "stroke_width": stroke_w}


def _p_ellipse(cx: float, cy: float, rx: float, ry: float, *, role: str = "body", stroke_w: float = 2) -> dict[str, Any]:
    return {"kind": "ellipse", "cx": cx, "cy": cy, "rx": rx, "ry": ry, "role": role, "stroke_width": stroke_w}


def _p_line(x1: float, y1: float, x2: float, y2: float, *, role: str = "stroke", stroke_w: float = 2, dash: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": "line", "x1": x1, "y1": y1, "x2": x2, "y2": y2, "role": role, "stroke_width": stroke_w}
    if dash:
        out["dash"] = dash
    return out


def _p_poly(points: list[list[float]], *, closed: bool = True, role: str = "body", stroke_w: float = 2, dash: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": "polygon" if closed else "polyline", "points": points, "role": role, "stroke_width": stroke_w}
    if dash:
        out["dash"] = dash
    return out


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
    source: str = "FactoriX"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "version": self.version,
            "category": self.category,
            "display_name": self.display_name,
            "tags": list(self.tags),
            "view_box": list(self.view_box),
            "default_size": {"w": self.default_size[0], "h": self.default_size[1]},
            "port_space": "view_box_v1",
            "source": self.source,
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
    return SymbolManifest(
        sid, cat, name, tags, vb, size, ports, roles, props, prims,
    )


_VESSEL_ROLES = (_role("level", "Level / fraction", "number"), _role("state", "State", "any"))
_EQUIP_ROLES = (_role("state", "Operating state", "any"), _role("value", "Metric / speed", "number"))
_VALVE_ROLES = (_role("state", "State", "any"), _role("position", "Position (%)", "number"))
_INSTR_ROLES = (_role("value", "Measured value", "any"), _role("state", "Status", "any"))

# Monitoring symbols. Ports identify connection intent, never imply actuation or interlocks.
_INLINE = (_port("in", 0, 52), _port("out", 100, 52))
_INLINE_BODY = (
    _p_line(0, 52, 16, 52), _p_line(84, 52, 100, 52),
    _p_poly([[16, 34], [50, 52], [16, 70]]), _p_poly([[84, 34], [50, 52], [84, 70]]),
)
_INLINE_BOX = (0, 0, 100, 80)
_INLINE_SIZE = (100, 80)
_PROCESS_SYMBOLS = (
    _sym("valve_globe", "valves", "Globe Valve", ("globe", "throttling", "steam", "van cầu"),
         _INLINE_BOX, _INLINE_SIZE, _INLINE, _VALVE_ROLES, _STATE_PROPS,
         (*_INLINE_BODY, _p_line(50, 18, 50, 52), _p_line(34, 18, 66, 18, stroke_w=3),
          _p_circle(50, 52, 3, role="solid_accent", stroke_w=10))),
    _sym("valve_motorized", "valves", "Motor-operated Valve", ("mov", "motorized", "water", "van động cơ", "van điện"),
         _INLINE_BOX, _INLINE_SIZE, (*_INLINE, _port("signal", 100, 18)), _VALVE_ROLES, _STATE_PROPS,
         (*_INLINE_BODY, _p_line(50, 52, 50, 33), _p_line(65, 18, 68, 18), _p_line(100, 18, 68, 18, dash="4 3"),
          _p_circle(50, 18, 15, role="accent"),
          _p_poly([[42, 25], [42, 11], [50, 20], [58, 11], [58, 25]], closed=False, role="stroke"))),
    _sym("valve_three_way", "valves", "Three-way Valve", ("3 way", "3-way", "mixing", "diverting", "hvac", "van ba ngả", "van 3 ngã"),
         (0, 0, 100, 100), (100, 100), (_port("a", 0, 52), _port("b", 100, 52), _port("common", 50, 100)),
         _VALVE_ROLES, _STATE_PROPS,
         (*_INLINE_BODY, _p_line(50, 52, 50, 10), _p_line(33, 10, 67, 10, stroke_w=3),
          _p_poly([[34, 83], [50, 52], [66, 83]], role="accent"), _p_line(50, 83, 50, 100))),
    _sym("valve_reducing", "valves", "Pressure Reducing Valve", ("prv", "pcv", "regulator", "steam", "water", "van giảm áp"),
         _INLINE_BOX, _INLINE_SIZE, _INLINE, _VALVE_ROLES, _STATE_PROPS,
         (*_INLINE_BODY, _p_line(50, 52, 50, 25), _p_path("M28 25 Q50 0 72 25 Z", role="accent"),
          _p_poly([[50, 12.5], [50, 5], [92, 5], [92, 52]], closed=False, role="stroke", stroke_w=1),
          _p_circle(92, 52, 2, role="solid_accent"))),
    _sym("valve_safety_relief", "valves", "Safety Relief Valve", ("psv", "srv", "overpressure", "steam", "van an toàn", "xả áp"),
         (0, 0, 96, 104), (96, 104), (_port("in", 40, 104), _port("discharge", 96, 56)),
         _VALVE_ROLES, _SIMPLE_PROPS,
         (_p_line(40, 104, 40, 84), _p_line(68, 56, 96, 56),
          _p_poly([[24, 84], [40, 56], [56, 84]]), _p_poly([[68, 40], [40, 56], [68, 72]]),
          _p_line(40, 56, 40, 4), _p_line(33, 20, 47, 6),
          _p_line(29, 34, 51, 12), _p_line(25, 48, 55, 18))),
    _sym("strainer_y", "piping", "Y Strainer", ("strainer", "screen", "water", "steam", "lọc y", "rọ lọc"),
         (0, 0, 120, 92), (120, 92), (_port("in", 0, 26), _port("out", 120, 26), _port("drain", 94, 92)),
         _INSTR_ROLES, _SIMPLE_PROPS,
         (_p_line(0, 26, 20, 26), _p_line(100, 26, 120, 26),
          _p_poly([[20, 16], [100, 16], [100, 36], [66, 36], [98, 68], [84, 82], [38, 36], [20, 36]]),
          _p_line(48, 32, 90, 74, role="detail", stroke_w=3, dash="4 3"),
          _p_line(80, 84, 102, 62, stroke_w=3), _p_line(94, 70, 94, 92))),
    _sym("steam_trap", "piping", "Steam Trap", ("steam", "condensate", "drain", "bẫy hơi", "bẫy ngưng", "cóc xả"),
         (0, 0, 100, 64), (100, 64), (_port("in", 0, 32), _port("out", 100, 32)),
         _EQUIP_ROLES, _SIMPLE_PROPS,
         (_p_line(0, 32, 25, 32), _p_line(75, 32, 100, 32), _p_circle(50, 32, 25),
          _p_path("M32.32 49.68 L67.68 14.32 A25 25 0 0 1 32.32 49.68 Z", role="solid_accent"))),
    _sym("orifice_plate", "piping", "Orifice Plate", ("restriction", "orifice", "flow element", "fe", "steam", "tấm tiết lưu"),
         (0, 0, 120, 80), (120, 80), (_port("in", 0, 48), _port("out", 120, 48),
                                        _port("upstream", 36, 0), _port("downstream", 84, 0)),
         _INSTR_ROLES, _SIMPLE_PROPS,
         (_p_line(0, 48, 48, 48), _p_line(72, 48, 120, 48),
          _p_line(48, 24, 48, 72), _p_line(72, 24, 72, 72),
          _p_line(60, 24, 60, 41, stroke_w=3), _p_line(60, 55, 60, 72, stroke_w=3),
          _p_line(36, 0, 36, 48, stroke_w=1), _p_line(84, 0, 84, 48, stroke_w=1))),
    _sym("transmitter_dp", "instruments", "Differential Pressure Transmitter",
         ("dp", "pdt", "dpt", "pdit", "flow", "steam", "water", "chênh áp", "áp suất vi sai"),
         (0, 0, 120, 96), (120, 96), (_port("high", 36, 96), _port("low", 84, 96), _port("signal", 120, 36)),
         _INSTR_ROLES, _SIMPLE_PROPS,
         (_p_line(36, 96, 36, 57.17, stroke_w=1), _p_line(84, 96, 84, 57.17, stroke_w=1),
          _p_line(92, 36, 95, 36), _p_line(120, 36, 95, 36, dash="4 3"),
          _p_circle(60, 36, 32), _p_line(39, 36, 53, 36, role="detail", stroke_w=3),
          _p_line(46, 29, 46, 43, role="detail", stroke_w=3), _p_line(67, 36, 81, 36, role="detail", stroke_w=3))),
    _sym("level_switch", "instruments", "Level Switch", ("ls", "lsh", "lsl", "lshh", "lsll", "float", "water", "phao", "công tắc mức"),
         (0, 0, 96, 90), (96, 90), (_port("process", 40, 90), _port("signal", 96, 36)),
         _INSTR_ROLES, _SIMPLE_PROPS,
         (_p_line(40, 64, 40, 90), _p_line(68, 36, 71, 36), _p_line(96, 36, 71, 36, dash="4 3"),
          _p_circle(40, 36, 28),
          _p_line(23, 39, 48, 24, role="detail", stroke_w=3), _p_circle(23, 39, 3), _p_circle(57, 39, 3),
          _p_path("M22 49 q5 -6 10 0 t10 0 t10 0", role="detail"))),
    _sym("loop_controller", "instruments", "Loop Controller (Main Panel)",
         ("pid", "fic", "pic", "lic", "tic", "controller", "bộ điều khiển", "vòng điều khiển"),
         (0, 0, 108, 84), (108, 84), (_port("pv", 0, 42), _port("out", 108, 42), _port("sp", 54, 0)),
         (_role("value", "Process value", "number"), _role("setpoint", "Setpoint", "number"),
          _role("output", "Controller output", "number"), _role("state", "Mode or status")), _SIMPLE_PROPS,
         (_p_line(0, 42, 18, 42, dash="4 3"), _p_line(18, 42, 20, 42),
          _p_line(108, 42, 90, 42, dash="4 3"), _p_line(90, 42, 88, 42), _p_line(54, 0, 54, 8),
          _p_rect(20, 8, 68, 68, rx=3), _p_circle(54, 42, 29, role="accent"), _p_line(25, 42, 83, 42))),
    _sym("sight_glass", "piping", "In-line Sight Glass", ("sight", "window", "water", "steam", "kính quan sát", "kính thủy"),
         (0, 0, 100, 68), (100, 68), (_port("in", 0, 34), _port("out", 100, 34)),
         _INSTR_ROLES, _SIMPLE_PROPS,
         (_p_line(0, 34, 18, 34), _p_line(82, 34, 100, 34), _p_rect(18, 18, 64, 32),
          _p_circle(50, 34, 16, role="stroke"))),
    _sym("rupture_disc", "safety_utility", "Pressure Rupture Disc", ("burst", "disk", "rd", "overpressure", "đĩa nổ", "màng nổ"),
         (0, 0, 84, 96), (84, 96), (_port("in", 42, 96), _port("discharge", 42, 0)),
         _INSTR_ROLES, _SIMPLE_PROPS,
         (_p_line(42, 0, 42, 32), _p_line(42, 64, 42, 96),
          _p_rect(10, 32, 64, 32), _p_poly([[10, 64], [42, 32], [74, 64]], closed=False, role="stroke"))),
    _sym("sample_point", "piping", "Sampling Point", ("sample", "tap", "water", "lấy mẫu", "điểm lấy mẫu"),
         (0, 0, 100, 96), (100, 96), (_port("in", 0, 12), _port("out", 100, 12), _port("sample", 50, 96)),
         _INSTR_ROLES, _SIMPLE_PROPS,
         (_p_line(0, 12, 100, 12), _p_line(50, 12, 50, 31), _p_circle(50, 12, 3, role="solid_accent"),
          _p_poly([[38, 31], [62, 31], [50, 46]]), _p_poly([[38, 61], [62, 61], [50, 46]]),
          _p_line(50, 61, 50, 96), _p_line(50, 46, 76, 46), _p_line(76, 35, 76, 57, stroke_w=3))),
)


_MANIFESTS: tuple[SymbolManifest, ...] = (
    *_PROCESS_SYMBOLS,
    # ---- 1. Vessels & Storage
    _sym("vessel_vertical", "vessels", "Vertical Vessel / Tank", ("tank", "vessel", "storage", "level", "bồn đứng"),
         (0, 0, 100, 160), (100, 160),
         (_port("top", 50, 0), _port("bottom", 50, 160), _port("left", 12, 80), _port("right", 88, 80)),
         _VESSEL_ROLES, _LEVEL_PROPS,
         (_p_rect(14, 128, 10, 30), _p_rect(76, 128, 10, 30),
          _p_path("M14 24 Q50 4 86 24 V136 Q50 156 14 136 Z"),
          _p_fill_clip(14, 24, 72, 112, rx=8),
          _p_line(50, 0, 50, 14), _p_line(50, 146, 50, 160),
          _p_line(12, 80, 14, 80), _p_line(86, 80, 88, 80))),
    _sym("vessel_horizontal", "vessels", "Horizontal Vessel / Drum", ("tank", "drum", "vessel", "horizontal", "bồn ngang"),
         (0, 0, 160, 100), (160, 100),
         (_port("left", 0, 50), _port("right", 160, 50), _port("top", 80, 14), _port("bottom", 80, 86)),
         _VESSEL_ROLES, _LEVEL_PROPS,
         (_p_line(0, 50, 14, 50), _p_line(146, 50, 160, 50),
          _p_line(80, 14, 80, 16), _p_line(80, 80, 80, 86),
          _p_fill_clip(18, 18, 124, 60, rx=18), _p_rect(14, 16, 132, 64, rx=28),
          _p_line(36, 80, 32, 92, role="stroke"),
          _p_line(124, 80, 128, 92, role="stroke"))),
    _sym("tank_rectangular", "vessels", "Rectangular Reservoir / Basin", ("basin", "reservoir", "sump", "tank", "bể chữ nhật"),
         (0, 0, 120, 100), (120, 100),
         (_port("left", 10, 50), _port("right", 110, 50), _port("bottom", 60, 92)),
         _VESSEL_ROLES, _LEVEL_PROPS,
         (_p_line(10, 50, 12, 50), _p_line(108, 50, 110, 50),
          _p_line(60, 90, 60, 92),
          _p_fill_clip(12, 18, 96, 70, rx=0), _p_poly([[12, 16], [12, 90], [108, 90], [108, 16]], closed=False, role="stroke", stroke_w=3))),
    _sym("silo", "vessels", "Conical Silo", ("silo", "bulk", "bin", "hopper", "silô chứa liệu"),
         (0, 0, 100, 160), (100, 160),
         (_port("top", 50, 6), _port("bottom", 50, 154)),
         _VESSEL_ROLES, _LEVEL_PROPS,
         (_p_line(50, 6, 50, 8), _p_line(50, 148, 50, 154),
          _p_fill_clip(18, 28, 64, 92, rx=2), _p_poly([[50, 8], [84, 28], [84, 104], [58, 148], [42, 148], [16, 104], [16, 28]]))),
    _sym("hopper", "vessels", "Feed Hopper", ("hopper", "chute", "funnel", "phễu cấp liệu"),
         (0, 0, 100, 110), (100, 110),
         (_port("top", 50, 8), _port("bottom", 50, 104)),
         _VESSEL_ROLES, _LEVEL_PROPS,
         (_p_line(50, 8, 50, 12), _p_line(50, 96, 50, 104),
          _p_fill_clip(14, 14, 72, 66, rx=0), _p_poly([[10, 12], [90, 12], [60, 96], [40, 96]]))),
    _sym("reactor", "vessels", "Process Reactor", ("reactor", "vessel", "agitator", "bồn phản ứng"),
         (0, 0, 110, 160), (110, 160),
         (_port("top", 55, 0), _port("bottom", 55, 160), _port("left", 14, 72), _port("right", 96, 72)),
         _VESSEL_ROLES, _LEVEL_PROPS,
         (_p_line(14, 72, 16, 72), _p_line(94, 72, 96, 72),
          _p_line(55, 138, 55, 160),
          _p_fill_clip(18, 28, 74, 104, rx=10), _p_rect(16, 20, 78, 118, rx=18),
          _p_line(55, 0, 55, 112, role="stroke"),
          _p_line(34, 112, 76, 112, role="stroke", stroke_w=3))),
    _sym("mixing_tank", "vessels", "Mixing Tank", ("mixer", "tank", "blend", "bồn khuấy trộn"),
         (0, 0, 110, 150), (110, 150),
         (_port("left", 14, 55), _port("right", 96, 95), _port("bottom", 55, 145)),
         _VESSEL_ROLES, _LEVEL_PROPS,
         (_p_line(14, 55, 16, 55), _p_line(94, 95, 96, 95),
          _p_line(55, 132, 55, 145),
          _p_fill_clip(16, 30, 78, 96, rx=4), _p_rect(16, 28, 78, 104, rx=6),
          _p_rect(43, 6, 24, 16, rx=3, role="accent"), _p_line(55, 22, 55, 112, role="stroke"),
          _p_poly([[38, 104], [72, 118]], closed=False, role="stroke"))),
    _sym("boiler", "vessels", "Boiler / Steam Generator", ("boiler", "steam", "thermal", "nồi hơi"),
         (0, 0, 120, 150), (120, 150),
         (_port("top", 60, 4), _port("left", 12, 80), _port("right", 108, 80)),
         _VESSEL_ROLES, _LEVEL_PROPS,
         (_p_line(12, 80, 16, 80), _p_line(104, 80, 108, 80),
          _p_line(60, 4, 60, 18),
          _p_fill_clip(18, 26, 84, 104, rx=8), _p_rect(16, 18, 88, 120, rx=16),
          _p_path("M36 118 Q48 100 60 118 Q72 100 84 118", role="accent"))),

    # ---- 2. Rotating Equipment
    _sym("motor", "rotating", "Electric Motor", ("motor", "drive", "rotating", "động cơ"),
         (0, 0, 100, 100), (100, 100),
         (_port("left", 6, 50), _port("right", 94, 50)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_line(6, 50, 16, 50), _p_line(84, 50, 94, 50),
          _p_circle(50, 50, 34),
          _p_poly([[36, 68], [36, 32], [50, 50], [64, 32], [64, 68]], closed=False, role="accent"))),
    _sym("pump_centrifugal", "rotating", "Centrifugal Pump", ("pump", "centrifugal", "fluid", "bơm ly tâm"),
         (0, 0, 110, 100), (110, 100),
         (_port("inlet", 6, 54), _port("outlet", 74, 10)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_line(6, 54, 20, 54), _p_line(80, 54, 92, 54),
          _p_line(92, 54, 92, 10), _p_line(92, 10, 74, 10),
          _p_circle(50, 54, 30), _p_line(20, 54, 80, 54, role="accent"),
          _p_poly([[50, 24], [80, 54], [50, 84]], closed=False, role="accent"))),
    _sym("pump_pd", "rotating", "Positive-Displacement Pump", ("pump", "metering", "gear", "bơm thể tích"),
         (0, 0, 110, 100), (110, 100),
         (_port("inlet", 6, 50), _port("outlet", 104, 50)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_line(6, 50, 14, 50), _p_line(96, 50, 104, 50),
          _p_rect(14, 24, 82, 52, rx=12), _p_circle(42, 50, 14, role="accent"), _p_circle(68, 50, 14, role="accent"))),
    _sym("compressor", "rotating", "Compressor", ("compressor", "gas", "air", "máy nén"),
         (0, 0, 110, 100), (110, 100),
         (_port("inlet", 6, 50), _port("outlet", 104, 50)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_line(6, 50, 25, 50), _p_line(85, 50, 104, 50),
          _p_circle(55, 50, 30),
          _p_line(40, 24.02, 82, 36.92, role="accent"),
          _p_line(40, 75.98, 82, 63.08, role="accent"))),
    _sym("fan", "rotating", "Fan / Exhaust", ("fan", "blower", "ventilation", "quạt công nghiệp"),
         (0, 0, 100, 100), (100, 100),
         (_port("inlet", 6, 50), _port("outlet", 94, 50)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_line(6, 50, 14, 50), _p_line(86, 50, 94, 50),
          _p_circle(50, 50, 36),
          _p_line(32, 18.82, 82, 33.51, role="accent"),
          _p_line(32, 81.18, 82, 66.49, role="accent"),
          _p_poly([[50, 50], [61, 46], [73, 50], [61, 54], [50, 50]], closed=False, role="accent"),
          _p_poly([[50, 50], [41, 42], [38, 30], [48, 38], [50, 50]], closed=False, role="accent"),
          _p_poly([[50, 50], [41, 58], [38, 70], [48, 62], [50, 50]], closed=False, role="accent"))),
    _sym("blower", "rotating", "Centrifugal Blower", ("blower", "air", "fan", "máy thổi khí"),
         (0, 0, 110, 100), (110, 100),
         (_port("inlet", 12, 52), _port("outlet", 86, 14)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_line(12, 52, 18.07, 52),
          _p_circle(48, 54, 30), _p_rect(48, 14, 40, 16, rx=2), _p_circle(48, 54, 12, role="accent"))),
    _sym("turbine", "rotating", "Turbine", ("turbine", "steam", "power", "tuabin"),
         (0, 0, 120, 100), (120, 100),
         (_port("inlet", 8, 50), _port("outlet", 112, 50)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_line(8, 50, 16, 50), _p_line(104, 50, 112, 50),
          _p_poly([[16, 30], [104, 14], [104, 86], [16, 70]]), _p_line(46, 25, 46, 75, role="stroke"), _p_line(74, 20, 74, 80, role="stroke"))),
    _sym("agitator", "rotating", "Impeller / Agitator", ("agitator", "impeller", "stirrer", "cánh khuấy"),
         (0, 0, 80, 120), (80, 120),
         (_port("top", 40, 6),),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_rect(26, 6, 28, 18, rx=3, role="accent"), _p_line(40, 24, 40, 98, role="stroke", stroke_w=3),
          _p_path("M12 98 C20 110 32 110 40 98 S60 86 68 98", role="detail", stroke_w=3))),

    # ---- 3. Valves & Actuators
    _sym("valve_gate", "valves", "Gate Valve", ("valve", "gate", "isolation", "van cổng"),
         (0, 0, 100, 80), (100, 80),
         (_port("in", 4, 48), _port("out", 96, 48)),
         _VALVE_ROLES, _STATE_PROPS,
         (_p_line(4, 48, 12, 48), _p_line(88, 48, 96, 48),
          _p_poly([[12, 28], [50, 48], [12, 68]]), _p_poly([[88, 28], [50, 48], [88, 68]]),
          _p_line(50, 68, 50, 14, role="stroke"), _p_line(34, 14, 66, 14, role="stroke", stroke_w=3))),
    _sym("valve_ball", "valves", "Ball Valve", ("valve", "ball", "quarter_turn", "van bi"),
         (0, 0, 100, 80), (100, 80),
         (_port("in", 4, 48), _port("out", 96, 48)),
         _VALVE_ROLES, _STATE_PROPS,
         (_p_line(4, 48, 12, 48), _p_line(88, 48, 96, 48),
          _p_poly([[12, 30], [38, 48], [12, 66]]), _p_poly([[88, 30], [62, 48], [88, 66]]),
          _p_circle(50, 48, 12),
          _p_line(50, 36, 50, 16, role="stroke"), _p_line(38, 16, 62, 16, role="stroke", stroke_w=3))),
    _sym("valve_butterfly", "valves", "Butterfly Valve", ("valve", "butterfly", "damper", "van bướm"),
         (0, 0, 100, 80), (100, 80),
         (_port("in", 4, 48), _port("out", 96, 48)),
         _VALVE_ROLES, _STATE_PROPS,
         (_p_line(4, 48, 14, 48), _p_line(86, 48, 96, 48),
          _p_line(14, 28, 14, 68, stroke_w=3), _p_line(86, 28, 86, 68, stroke_w=3),
          _p_line(22, 30, 78, 66, role="accent", stroke_w=3))),
    _sym("valve_control", "valves", "Control Valve (Diaphragm Actuator)", ("valve", "control", "modulating", "(diaphragm)", "van điều khiển"),
         (0, 0, 100, 96), (100, 96),
         (_port("in", 4, 64), _port("out", 96, 64)),
         _VALVE_ROLES, _STATE_PROPS,
         (_p_line(4, 64, 12, 64), _p_line(88, 64, 96, 64),
          _p_poly([[12, 46], [50, 64], [12, 82]]), _p_poly([[88, 46], [50, 64], [88, 82]]),
          _p_line(50, 64, 50, 28, role="stroke"), _p_path("M26 28 A24 18 0 0 1 74 28 Z", role="accent"))),
    _sym("valve_check", "valves", "Check Valve", ("valve", "check", "non_return", "van một chiều"),
         (0, 0, 100, 70), (100, 70),
         (_port("in", 4, 35), _port("out", 96, 35)),
         _VALVE_ROLES, _SIMPLE_PROPS,
         (_p_line(4, 35, 16, 35), _p_line(84, 35, 96, 35),
          _p_rect(16, 16, 68, 38), _p_line(16, 16, 84, 54, role="accent"),
          _p_circle(16, 16, 2, role="solid_accent", stroke_w=7))),
    _sym("valve_solenoid", "valves", "Solenoid Valve", ("valve", "solenoid", "onoff", "van điện từ"),
         (0, 0, 100, 92), (100, 92),
         (_port("in", 4, 60), _port("out", 96, 60)),
         _VALVE_ROLES, _STATE_PROPS,
         (_p_line(4, 60, 12, 60), _p_line(88, 60, 96, 60),
          _p_poly([[12, 42], [50, 60], [12, 78]]), _p_poly([[88, 42], [50, 60], [88, 78]]),
          _p_line(50, 60, 50, 34, role="stroke"),
          _p_rect(34, 2, 32, 32, role="accent"),
          _p_path("M57 11 C54 6 43 7 43 13 C43 20 57 15 57 23 C57 29 46 30 42 25", role="stroke", stroke_w=2.5))),

    # ---- 4. Piping & Flow
    _sym("pipe_straight", "piping", "Pipe Segment", ("pipe", "line", "conduit", "ống thẳng"),
         (0, 0, 120, 40), (120, 40),
         (_port("left", 0, 20), _port("right", 120, 20)),
         (_role("flow", "Flow rate", "number"), _role("state", "Line state", "any")), _STATE_PROPS,
         (_p_rect(0, 12, 120, 16, rx=0), _p_line(0, 12, 120, 12, role="stroke"), _p_line(0, 28, 120, 28, role="stroke"))),
    _sym("pipe_elbow", "piping", "90° Pipe Elbow", ("pipe", "elbow", "bend", "co ống"),
         (0, 0, 80, 80), (80, 80),
         (_port("left", 0, 40), _port("bottom", 40, 80)),
         (_role("state", "Line state", "any"),), _SIMPLE_PROPS,
         (_p_path("M0 32 L32 32 Q48 32 48 48 L48 80 L32 80 L32 48 L0 48 Z"),)),
    _sym("pipe_tee", "piping", "Pipe Tee Junction", ("pipe", "tee", "junction", "tê ống"),
         (0, 0, 100, 80), (100, 80),
         (_port("left", 0, 30), _port("right", 100, 30), _port("bottom", 50, 80)),
         (_role("state", "Line state", "any"),), _SIMPLE_PROPS,
         (_p_rect(0, 22, 100, 16), _p_rect(42, 30, 16, 50))),
    _sym("pipe_reducer", "piping", "Pipe Reducer", ("pipe", "reducer", "transition", "côn thu"),
         (0, 0, 100, 60), (100, 60),
         (_port("in", 0, 30), _port("out", 100, 30)),
         (_role("state", "Line state", "any"),), _SIMPLE_PROPS,
         (_p_line(0, 30, 10, 30), _p_line(90, 30, 100, 30),
          _p_poly([[10, 10], [90, 30], [10, 50]]))),
    _sym("flow_arrow", "piping", "Flow Direction Arrow", ("flow", "arrow", "direction", "hướng dòng chảy"),
         (0, 0, 100, 48), (100, 48),
         (_port("tail", 6, 24), _port("head", 94, 24)),
         (_role("flow", "Flow", "number"), _role("state", "State", "any")), _STATE_PROPS,
         (_p_line(6, 24, 68, 24), _p_poly([[68, 16], [94, 24], [68, 32]], role="solid_accent"))),

    # ---- 5. Instruments & Sensors
    _sym("sensor_generic", "instruments", "Field Sensor / Probe", ("sensor", "probe", "instrument", "cảm biến"),
         (0, 0, 80, 100), (80, 100),
         (_port("stem", 40, 96),),
         _INSTR_ROLES, _SIMPLE_PROPS,
         (_p_circle(40, 36, 26), _p_line(40, 62, 40, 96, stroke_w=3))),
    _sym("transmitter", "instruments", "Field Transmitter", ("transmitter", "indicator", "instrument", "bộ truyền tín hiệu"),
         (0, 0, 90, 100), (90, 100),
         (_port("process", 45, 96), _port("signal", 86, 36)),
         _INSTR_ROLES, _SIMPLE_PROPS,
         (_p_circle(45, 36, 28), _p_rect(25, 24, 40, 20, rx=3, role="accent"), _p_line(45, 64, 45, 96, stroke_w=3),
          _p_line(73, 36, 86, 36, stroke_w=1))),
    _sym("meter_pressure", "instruments", "Pressure Indicator", ("pressure", "manometer", "gauge", "đồng hồ áp suất"),
         (0, 0, 80, 96), (80, 96),
         (_port("process", 40, 92),),
         _INSTR_ROLES, _SIMPLE_PROPS,
         (_p_circle(40, 36, 28), _p_line(40, 36, 56, 22, role="accent", stroke_w=2.5), _p_circle(40, 36, 4, role="stroke"), _p_line(40, 64, 40, 92, role="stroke", stroke_w=2.5))),
    _sym("meter_temperature", "instruments", "Temperature Probe", ("temperature", "rtd", "thermocouple", "đồng hồ nhiệt độ"),
         (0, 0, 70, 110), (70, 110),
         (_port("tip", 35, 106),),
         _INSTR_ROLES, _SIMPLE_PROPS,
         (_p_rect(27, 14, 16, 58, rx=8), _p_circle(35, 76, 14, role="accent"), _p_line(35, 90, 35, 106, role="stroke", stroke_w=2.5))),
    _sym("meter_flow", "instruments", "Flow Meter", ("flow", "meter", "orifice", "lưu lượng kế"),
         (0, 0, 100, 80), (100, 80),
         (_port("in", 4, 40), _port("out", 96, 40)),
         _INSTR_ROLES, _SIMPLE_PROPS,
         (_p_line(4, 40, 12, 40), _p_line(88, 40, 96, 40),
          _p_rect(12, 24, 76, 32, rx=4),
          _p_circle(50, 40, 20, role="accent"), _p_path("M36 28 Q50 40 36 52 M64 28 Q50 40 64 52", role="stroke"))),
    _sym("meter_level", "instruments", "Level Transmitter", ("level", "radar", "ultrasonic", "đo mức"),
         (0, 0, 80, 100), (80, 100),
         (_port("bottom", 40, 94),),
         _INSTR_ROLES, _SIMPLE_PROPS,
         (_p_rect(24, 10, 32, 24, rx=4), _p_poly([[32, 34], [48, 34], [58, 56], [22, 56]], role="accent"), _p_line(28, 66, 52, 66, role="stroke", dash="4 3"), _p_line(24, 78, 56, 78, role="stroke", dash="4 3"))),

    # ---- 6. Electrical & Power
    _sym("transformer", "electrical", "Power Transformer", ("transformer", "electrical", "voltage", "máy biến áp"),
         (0, 0, 100, 120), (100, 120),
         (_port("primary", 50, 4), _port("secondary", 50, 116)),
         _EQUIP_ROLES, _SIMPLE_PROPS,
         (_p_circle(50, 42, 24), _p_circle(50, 78, 24), _p_line(50, 4, 50, 18, role="stroke"), _p_line(50, 102, 50, 116, role="stroke"))),
    _sym("circuit_breaker", "electrical", "Circuit Breaker", ("breaker", "switchgear", "protection", "máy cắt điện"),
         (0, 0, 80, 100), (80, 100),
         (_port("top", 40, 4), _port("bottom", 40, 96)),
         _VALVE_ROLES, _SIMPLE_PROPS,
         (_p_line(40, 4, 40, 28, role="stroke"), _p_line(40, 72, 40, 96, role="stroke"), _p_rect(22, 28, 36, 44, rx=4), _p_line(30, 40, 50, 60, role="accent"), _p_line(50, 40, 30, 60, role="accent"))),
    _sym("switch_disconnector", "electrical", "Disconnector Switch", ("switch", "isolator", "electrical", "dao cách ly"),
         (0, 0, 80, 100), (80, 100),
         (_port("top", 40, 4), _port("bottom", 40, 96)),
         _VALVE_ROLES, _SIMPLE_PROPS,
         (_p_line(40, 4, 40, 32, role="stroke"), _p_circle(40, 32, 4, role="stroke"), _p_line(40, 68, 40, 96, role="stroke"), _p_circle(40, 68, 4, role="stroke"), _p_line(40, 68, 58, 34, role="accent", stroke_w=3))),
    _sym("generator", "electrical", "Power Generator", ("generator", "alternator", "power", "máy phát điện"),
         (0, 0, 100, 100), (100, 100),
         (_port("left", 6, 50), _port("right", 94, 50)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_line(6, 50, 16, 50), _p_line(84, 50, 94, 50),
          _p_circle(50, 50, 34),
          _p_poly([[62, 32], [44, 32], [39, 37], [39, 63], [44, 68], [62, 68], [62, 50], [53, 50]],
                  closed=False, role="accent", stroke_w=3))),
    _sym("busbar", "electrical", "Busbar", ("busbar", "distribution", "panel", "thanh cái"),
         (0, 0, 160, 36), (160, 36),
         (_port("left", 4, 18), _port("center", 80, 18), _port("right", 156, 18)),
         (_role("voltage", "Bus value", "number"), _role("state", "State", "any")), _SIMPLE_PROPS,
         (_p_rect(6, 12, 148, 12, rx=2, role="accent"),)),
    _sym("vfd_inverter", "electrical", "VFD / Frequency Inverter", ("vfd", "inverter", "drive", "biến tần"),
         (0, 0, 100, 110), (100, 110),
         (_port("in", 50, 4), _port("out", 50, 106)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_rect(14, 12, 72, 86, rx=6), _p_line(18, 92, 82, 18, role="stroke"), _p_path("M24 38 Q32 28 40 38", role="accent"), _p_path("M56 72 L64 62 L72 72 L80 62", role="accent"))),
    _sym("battery_bank", "electrical", "Battery Bank / UPS", ("battery", "ups", "storage", "energy", "ắc quy"),
         (0, 0, 110, 90), (110, 90),
         (_port("left", 4, 48), _port("right", 106, 48)),
         (_role("level", "State of charge", "number"), _role("state", "State", "any")), _LEVEL_PROPS,
         (_p_fill_clip(16, 24, 78, 48, rx=4, direction="left_right"), _p_rect(14, 22, 82, 52, rx=6), _p_rect(30, 12, 14, 10, rx=2, role="stroke"), _p_rect(66, 12, 14, 10, rx=2, role="stroke"))),

    # ---- 7. Material Handling
    _sym("conveyor_belt", "material_handling", "Belt Conveyor", ("conveyor", "belt", "transport", "băng tải"),
         (0, 0, 180, 64), (180, 64),
         (_port("in", 6, 32), _port("out", 174, 32)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_line(6, 32, 12, 32), _p_line(168, 32, 174, 32),
          _p_line(28, 16, 152, 16), _p_line(28, 48, 152, 48),
          _p_circle(28, 32, 16), _p_circle(152, 32, 16))),
    _sym("roller_conveyor", "material_handling", "Roller Conveyor", ("roller", "conveyor", "handling", "băng tải con lăn"),
         (0, 0, 180, 60), (180, 60),
         (_port("in", 6, 30), _port("out", 174, 30)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_line(6, 30, 10, 30), _p_line(170, 30, 174, 30),
          _p_rect(10, 30, 160, 13), *(_p_circle(x, 30, 13, role="stroke") for x in (30, 60, 90, 120, 150)))),
    _sym("elevator_hoist", "material_handling", "Hoist / Lift Unit", ("lift", "hoist", "elevator", "tời nâng"),
         (0, 0, 90, 140), (90, 140),
         (_port("top", 45, 6), _port("bottom", 45, 134)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_rect(18, 12, 54, 116, rx=4, role="stroke"), _p_rect(26, 46, 38, 44, rx=4, role="accent"), _p_line(45, 12, 45, 46, role="stroke", dash="4 3"))),
    _sym("agv_unit", "material_handling", "Autonomous Carrier", ("agv", "cart", "carrier", "xe tự hành"),
         (0, 0, 120, 80), (120, 80),
         (_port("front", 112, 42), _port("rear", 8, 42)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_rect(14, 18, 92, 36, rx=8), _p_circle(34, 62, 10, role="accent"), _p_circle(86, 62, 10, role="accent"), _p_rect(84, 24, 16, 12, rx=2, role="stroke"))),

    # ---- 8. Discrete Manufacturing
    _sym("machine_enclosure", "manufacturing", "Machine Enclosure / Cell", ("machine", "cell", "workstation", "vỏ máy"),
         (0, 0, 140, 110), (140, 110),
         (_port("in", 6, 55), _port("out", 134, 55), _port("top", 70, 6)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_rect(10, 14, 120, 84, rx=6), _p_rect(24, 28, 56, 44, rx=4, role="accent"), _p_rect(90, 28, 28, 56, rx=3, role="stroke"), _p_circle(104, 42, 5, role="accent"))),
    _sym("robot_arm", "manufacturing", "Articulated Arm", ("robot", "arm", "manipulator", "cánh tay robot"),
         (0, 0, 120, 120), (120, 120),
         (_port("base", 36, 112), _port("tool", 102, 44)),
         _EQUIP_ROLES, _SIMPLE_PROPS,
         (_p_rect(18, 96, 36, 16, rx=3), _p_poly([[36, 96], [28, 52], [68, 28], [98, 42]], closed=False, role="accent", stroke_w=6), _p_circle(28, 52, 7, role="stroke"), _p_circle(68, 28, 7, role="stroke"))),
    _sym("press_unit", "manufacturing", "Forming Press", ("press", "stamping", "forming", "máy ép"),
         (0, 0, 110, 120), (110, 120),
         (_port("left", 8, 72), _port("right", 102, 72)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_rect(14, 12, 82, 22, rx=3), _p_rect(14, 86, 82, 22, rx=3), _p_line(22, 34, 22, 86, role="stroke", stroke_w=3), _p_line(88, 34, 88, 86, role="stroke", stroke_w=3), _p_rect(34, 46, 42, 22, rx=2, role="accent"))),
    _sym("workstation", "manufacturing", "Workstation", ("workstation / station", "station", "assembly", "bench", "trạm làm việc"),
         (0, 0, 130, 100), (130, 100),
         (_port("in", 6, 56), _port("out", 124, 56)),
         _EQUIP_ROLES, _SIMPLE_PROPS,
         (_p_rect(12, 48, 106, 14, rx=2), _p_line(24, 62, 24, 92, role="stroke", stroke_w=3), _p_line(106, 62, 106, 92, role="stroke", stroke_w=3), _p_rect(42, 16, 46, 26, rx=4, role="accent"))),

    # ---- 9. Thermal & Process
    _sym("heat_exchanger", "thermal", "Shell & Tube Heat Exchanger", ("heat_exchanger", "cooler", "heater", "bộ trao đổi nhiệt"),
         (0, 0, 140, 90), (140, 90),
         (_port("hot_in", 4, 45), _port("hot_out", 136, 45), _port("cold_in", 46, 86), _port("cold_out", 94, 4)),
         _EQUIP_ROLES, _SIMPLE_PROPS,
         (_p_line(4, 45, 14, 45), _p_line(126, 45, 136, 45),
          _p_line(46, 70, 46, 86), _p_line(94, 4, 94, 20),
          _p_rect(14, 20, 112, 50, rx=22), _p_path("M24 45 L42 30 L58 60 L74 30 L90 60 L116 45", role="accent", stroke_w=2.5))),
    _sym("furnace_oven", "thermal", "Furnace / Kiln", ("furnace", "oven", "kiln", "heater", "lò nung"),
         (0, 0, 120, 120), (120, 120),
         (_port("left", 8, 66), _port("right", 112, 66), _port("exhaust", 60, 6)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_line(8, 66, 16, 66), _p_line(104, 66, 112, 66),
          _p_line(60, 6, 60, 12),
          _p_poly([[16, 36], [60, 12], [104, 36], [104, 106], [16, 106]]),
          _p_rect(40, 56, 40, 50, rx=16, role="accent"))),
    _sym("cooling_tower", "thermal", "Cooling Tower", ("cooling_tower", "chiller", "hvac", "tháp giải nhiệt"),
         (0, 0, 110, 130), (110, 130),
         (_port("in", 10, 92), _port("out", 100, 108), _port("top", 55, 10)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_line(10, 92, 15, 92), _p_line(96, 108, 100, 108),
          _p_line(55, 10, 55, 16),
          _p_poly([[34, 16], [76, 16], [96, 96], [96, 116], [14, 116], [14, 96]]),
          _p_line(14, 96, 96, 96))),
    _sym("filter_unit", "thermal", "Process Filter", ("filter", "strainer", "purifier", "bộ lọc"),
         (0, 0, 90, 110), (90, 110),
         (_port("in", 6, 40), _port("out", 84, 40), _port("drain", 45, 104)),
         _EQUIP_ROLES, _SIMPLE_PROPS,
         (_p_line(6, 40, 22, 40), _p_line(68, 40, 84, 40),
          _p_line(45, 92, 45, 104),
          _p_rect(22, 16, 46, 76, rx=8), _p_line(22, 54, 68, 54, role="accent", dash="5 3"))),
    _sym("separator_unit", "thermal", "Cyclone / Separator", ("separator", "cyclone", "classifier", "bộ phân ly"),
         (0, 0, 100, 130), (100, 130),
         (_port("in", 8, 36), _port("top", 50, 6), _port("bottom", 50, 124)),
         _VESSEL_ROLES, _SIMPLE_PROPS,
         (_p_line(8, 36, 20, 36), _p_line(50, 6, 50, 22),
          _p_line(50, 112, 50, 124),
          _p_poly([[20, 22], [80, 22], [80, 82], [50, 112], [20, 82]]),
          _p_path("M45 34 Q58 34 65 43 Q55 61 35 52 Q55 43 65 61 Q58 73 40 69", role="stroke"),
          _p_poly([[35, 67], [44, 66], [42, 73]], role="solid_accent"))),

    # ---- 10. Safety & Utility
    _sym("status_lamp", "safety_utility", "Indicator Beacon / Lamp", ("lamp", "beacon", "status", "indicator", "đèn báo"),
         (0, 0, 70, 90), (70, 90),
         (_port("bottom", 35, 86),),
         (_role("state", "State", "any"),), _STATE_PROPS,
         (_p_rect(20, 62, 30, 16, rx=3, role="stroke"), _p_path("M20 62 L20 34 A15 15 0 0 1 50 34 L50 62 Z", role="accent"))),
    _sym("warning_marker", "safety_utility", "Generic Attention Marker", ("marker", "badge", "notice", "cảnh báo"),
         (0, 0, 80, 80), (80, 80),
         (),
         (_role("state", "State", "any"),), _SIMPLE_PROPS,
         (_p_poly([[40, 10], [72, 68], [8, 68]], role="accent"), _p_line(40, 30, 40, 48, role="stroke", stroke_w=3), _p_circle(40, 58, 2.5, role="stroke"))),
    _sym("ventilation_unit", "safety_utility", "Ventilation / Louver", ("ventilation", "damper", "hvac", "thông gió"),
         (0, 0, 100, 90), (100, 90),
         (_port("left", 4, 45), _port("right", 96, 45)),
         _EQUIP_ROLES, _STATE_PROPS,
         (_p_rect(12, 14, 76, 62, rx=4), _p_line(22, 28, 78, 28, role="accent", stroke_w=3), _p_line(22, 45, 78, 45, role="accent", stroke_w=3), _p_line(22, 62, 78, 62, role="accent", stroke_w=3))),
    _sym("utility_door", "safety_utility", "Access / Interlock Door", ("door", "gate", "access", "cửa kỹ thuật"),
         (0, 0, 80, 110), (80, 110),
         (_port("bottom", 40, 106),),
         (_role("state", "Open/Closed state", "any"),), _SIMPLE_PROPS,
         (_p_rect(16, 12, 48, 88, rx=2), _p_circle(54, 56, 4, role="accent"))),

    # Material processing, packaging, storage and weighing. Keep stable port IDs for existing canvases.
    _sym("crusher_rotor", "rotating", "Rotor Crusher", ("bulk solids", "vật liệu rời", "máy đập rôto", "rotor crusher"),
         (0, 0, 110, 100), (110, 100),
         (_port("feed", 55, 6), _port("discharge", 55, 94)),
         _EQUIP_ROLES, _STATE_PROPS, (
             _p_rect(14, 25, 82, 52, rx=10),
             _p_poly([[27, 6], [83, 6], [72, 25], [38, 25]]),
             _p_poly([[28, 77], [82, 77], [67, 94], [43, 94]]),
             *(_p_circle(x, 51, 16, role="accent") for x in (36, 74)),
             *(_p_line(x - 9, 42, x + 9, 60, stroke_w=3) for x in (36, 74)),
             *(_p_line(x + 9, 42, x - 9, 60, stroke_w=3) for x in (36, 74)),
         )),
    _sym("stockpile_covered", "vessels", "Covered Stockpile", ("bulk solids", "vật liệu rời", "kho đống có mái", "covered storage"),
         (0, 0, 140, 80), (140, 80),
         (_port("feed", 70, 4), _port("reclaim", 70, 66)),
         _EQUIP_ROLES, _STATE_PROPS, (
             _p_line(70, 4, 70, 22), _p_path("M9 66 V32 Q70 -10 131 32 V66 Z"),
             _p_poly([[16, 66], [55, 30], [71, 44], [87, 35], [124, 66]], role="accent"),
             _p_line(3, 66, 137, 66, stroke_w=3), _p_line(70, 58, 70, 74),
         )),
    _sym("reclaimer_bridge", "material_handling", "Bridge Scraper Reclaimer", ("bulk solids", "vật liệu rời", "máy cào liệu cầu", "stockyard"),
         (0, 0, 180, 100), (180, 100),
         (_port("feed", 90, 14), _port("discharge", 28, 90)),
         _EQUIP_ROLES, _STATE_PROPS, (
             _p_line(90, 14, 90, 29), _p_rect(8, 29, 164, 13),
             _p_rect(19, 42, 18, 43), _p_line(158, 42, 158, 85, stroke_w=4),
             _p_poly([[142, 42], [77, 80], [40, 80]], role="detail", closed=False, stroke_w=4),
             *(_p_line(84 + n * 12, 76 - n * 7, 90 + n * 12, 85 - n * 7) for n in range(5)),
             _p_line(28, 85, 28, 90), _p_circle(158, 88, 5),
         )),
    _sym("belt_weigh_feeder", "material_handling", "Belt Weigh Feeder", ("bulk solids", "vật liệu rời", "cân băng định lượng", "belt scale"),
         (0, 0, 180, 86), (180, 86),
         (_port("feed", 22, 18), _port("discharge", 174, 40)),
         _EQUIP_ROLES, _STATE_PROPS, (
             _p_poly([[5, 8], [46, 8], [33, 29], [12, 29]]), _p_line(22, 18, 22, 35),
             _p_rect(5, 35, 169, 22, rx=11), _p_circle(16, 46, 7), _p_circle(163, 46, 7),
             _p_line(172.22, 40, 174, 40),
             _p_poly([[70, 58], [107, 58], [88, 72]], role="accent"), _p_line(88, 72, 88, 79),
             _p_line(60, 79, 116, 79, stroke_w=3), _p_line(44, 46, 132, 46, dash="5 5"),
         )),
    _sym("mill_grinding", "rotating", "Vertical Grinding Mill", ("bulk solids", "vật liệu rời", "máy nghiền đứng", "size reduction"),
         (0, 0, 120, 110), (120, 110),
         (_port("feed", 60, 18), _port("discharge", 60, 92)),
         _EQUIP_ROLES, _STATE_PROPS, (
             _p_rect(16, 25, 88, 53, rx=12), _p_rect(48, 8, 24, 17, rx=3),
             _p_poly([[31, 78], [89, 78], [73, 92], [47, 92]]),
             _p_rect(24, 59, 72, 9, rx=3, role="accent"),
             *(_p_circle(x, 46, 13) for x in (39, 81)), _p_line(60, 18, 60, 53, dash="3 4"),
         )),
    _sym("cyclone_preheater", "thermal", "Cyclone Preheater", ("bulk solids", "vật liệu rời", "tháp trao đổi nhiệt", "multi-stage cyclone"),
         (0, 0, 160, 240), (160, 240),
         (_port("gas_in", 42, 238), _port("gas_out", 42, 2), _port("meal_in", 116, 2), _port("meal_out", 116, 238)),
         _EQUIP_ROLES, _STATE_PROPS, (
             _p_line(42, 2, 42, 238, role="gas", stroke_w=4), _p_line(116, 2, 116, 238, role="detail", stroke_w=4),
             *(_p_line(42, y, 116, y, dash="5 4") for y in (36, 112, 188)),
             *(_p_poly([[58, y], [100, y], [100, y+24], [82, y+48], [76, y+48], [58, y+24]])
               for y in (16, 92, 168)),
             *(_p_rect(58, y, 42, 12, rx=2, role="accent") for y in (16, 92, 168)),
             *(_p_line(79, y, 116, y) for y in (64, 140, 216)),
         )),
    _sym("precalciner", "thermal", "Precalciner", ("bulk solids", "vật liệu rời", "buồng phân hủy", "calcination chamber"),
         (0, 0, 120, 110), (120, 110),
         (_port("feed", 60, 4), _port("discharge", 60, 106)),
         _EQUIP_ROLES, _STATE_PROPS, (
             _p_poly([[45, 4], [75, 4], [75, 15], [96, 30], [96, 75], [72, 94], [72, 106],
                      [48, 106], [48, 94], [24, 75], [24, 30], [45, 15]]),
             _p_path("M60 79 C24 63 64 41 57 24 Q102 68 60 79 Z", role="accent"),
             _p_path("M60 73 Q51 63 64 54 Q75 69 60 73", role="detail"),
         )),
    _sym("kiln_rotary", "thermal", "Rotary Kiln", ("bulk solids", "vật liệu rời", "lò quay", "rotary furnace"),
         (0, 0, 220, 80), (220, 80),
         (_port("feed", 4, 40), _port("discharge", 216, 40)),
         _EQUIP_ROLES, _STATE_PROPS, (
             _p_line(4, 40, 18, 40), _p_line(202, 40, 216, 40),
             _p_rect(18, 15, 184, 50, rx=9), _p_ellipse(30, 40, 12, 25, role="accent"),
             *(_p_rect(x, 11, 9, 58, rx=2, role="accent") for x in (56, 152)),
             *(_p_line(x, 27, x + 12, 53, stroke_w=3) for x in (85, 104, 123)),
         )),
    _sym("cooler_grate", "thermal", "Grate Cooler", ("bulk solids", "vật liệu rời", "ghi làm nguội", "solids cooler"),
         (0, 0, 140, 100), (140, 100),
         (_port("feed", 6, 40), _port("discharge", 134, 40), _port("air", 70, 90)),
         _EQUIP_ROLES, _STATE_PROPS, (
             _p_rect(6, 20, 128, 48, rx=6), _p_line(6, 48, 134, 48, stroke_w=4, dash="8 4"),
             _p_line(70, 90, 70, 68), _p_line(32, 77, 108, 77),
             *(_p_line(x, 77, x, 30, role="detail") for x in (32, 70, 108)),
             *(_p_poly([[x-5, 38], [x, 30], [x+5, 38]], closed=False, role="detail") for x in (32, 70, 108)),
         )),
    _sym("bag_packer_rotary", "manufacturing", "Rotary Bag Packer", ("bulk solids", "vật liệu rời", "máy đóng bao quay", "packing"),
         (0, 0, 100, 120), (100, 120),
         (_port("feed", 50, 4), _port("bags", 50, 116)),
         _EQUIP_ROLES, _STATE_PROPS, (
             _p_line(50, 4, 50, 26), _p_circle(50, 57, 32), _p_circle(50, 57, 11, role="accent"),
             *(_p_rect(x, y, 14, 17, rx=3, role="accent") for x, y in ((43, 17), (43, 81), (11, 49), (75, 49))),
             _p_line(50, 98, 50, 116),
         )),
    _sym("bag_loader_station", "material_handling", "Bag Loading Station", ("bulk solids", "vật liệu rời", "trạm xuất bao", "loader"),
         (0, 0, 120, 80), (120, 80),
         (_port("feed", 4, 40), _port("discharge", 116, 40)),
         _EQUIP_ROLES, _STATE_PROPS, (
             _p_rect(4, 34, 112, 14, rx=6), _p_line(14, 48, 14, 70), _p_line(106, 48, 106, 70),
             *(_p_rect(x, 13, 25, 21, rx=5, role="accent") for x in (18, 49, 80)),
             _p_line(43, 61, 77, 61), _p_poly([[69, 55], [77, 61], [69, 67]], closed=False),
         )),
    _sym("bulk_loading_spout", "material_handling", "Bulk Loading Spout", ("bulk solids", "vật liệu rời", "ống xả vật liệu rời", "telescopic chute"),
         (0, 0, 90, 100), (90, 100),
         (_port("feed", 45, 4), _port("discharge", 45, 88)),
         _EQUIP_ROLES, _STATE_PROPS, (
             _p_rect(15, 4, 60, 11), _p_poly([[18, 15], [72, 15], [60, 37], [30, 37]]),
             _p_rect(30, 37, 30, 39, role="accent"),
             *(_p_line(26, y, 64, y, stroke_w=3) for y in (40, 48, 56, 64, 72)),
             _p_poly([[28, 76], [62, 76], [72, 88], [18, 88]]),
         )),
    _sym("truck_scale", "instruments", "Truck Weighbridge", ("bulk solids", "vật liệu rời", "cân xe tải", "truck scale"),
         (0, 0, 140, 90), (140, 90),
         (_port("entry", 4, 60), _port("exit", 136, 60), _port("weight", 70, 86)),
         _INSTR_ROLES, _SIMPLE_PROPS, (
             _p_line(4, 60, 136, 60, stroke_w=4), _p_rect(18, 14, 68, 32, rx=3),
             _p_poly([[86, 24], [109, 24], [122, 38], [122, 46], [86, 46]], role="accent"),
             *(_p_circle(x, 52, 7) for x in (28, 46, 106)),
             _p_poly([[51, 66], [89, 66], [70, 78]], role="accent"), _p_line(70, 78, 70, 86),
         )),

    # Bulk solids and emissions. These use distinct process ports from the generic units.
    _sym("screw_conveyor", "material_handling", "Screw Conveyor", ("bulk solids", "auger", "vít tải"),
         (0, 0, 160, 72), (160, 72), (_port("feed", 24, 6), _port("discharge", 136, 66)),
         _EQUIP_ROLES, _STATE_PROPS, (
             _p_rect(14, 6, 20, 14), _p_rect(126, 52, 20, 14), _p_rect(4, 20, 152, 32, rx=5),
             _p_line(4, 36, 156, 36),
             _p_poly([[14, 36], [30, 24], [54, 48], [80, 24], [106, 48], [130, 24], [146, 36]],
                     closed=False, role="detail"),
         )),
    _sym("bucket_elevator", "material_handling", "Bucket Elevator", ("bulk solids", "bucket lift", "gầu nâng"),
         (0, 0, 86, 150), (86, 150), (_port("feed", 3, 116), _port("discharge", 83, 28)),
         _EQUIP_ROLES, _STATE_PROPS, (
             _p_poly([[22, 116], [3, 108], [3, 124], [22, 136]]),
             _p_poly([[60, 12], [83, 20], [83, 36], [60, 28]]),
             _p_rect(20, 4, 46, 142, rx=19), _p_rect(34, 14, 18, 122, rx=9, role="stroke"),
             *(_p_poly([[34, y], [24, y], [26, y + 10], [34, y + 12]], role="accent") for y in range(28, 122, 20)),
             _p_poly([[48, 108], [52, 116], [56, 108]], closed=False, role="detail"),
         )),
    _sym("rotary_airlock", "valves", "Rotary Airlock", ("bulk solids", "star feeder", "van xoay cấp liệu"),
         (0, 0, 92, 112), (92, 112), (_port("feed", 46, 4), _port("discharge", 46, 108)),
         _EQUIP_ROLES, _STATE_PROPS, (
             _p_rect(30, 4, 32, 104), _p_circle(46, 56, 40),
             _p_path("M46 20 V92 M15 38 L77 74 M15 74 L77 38", role="rotor", stroke_w=4),
             _p_circle(46, 56, 7, role="accent"),
         )),
    _sym("boom_stacker", "material_handling", "Boom Stacker", ("bulk solids", "stockyard", "máy rải liệu"),
         (0, 0, 160, 96), (160, 96), (_port("feed", 6, 58), _port("discharge", 144, 32)),
         _EQUIP_ROLES, _STATE_PROPS, (
             _p_poly([[6, 52], [38, 52], [138, 12], [152, 22], [40, 66], [6, 66]]),
             _p_line(144, 25, 144, 32, role="detail"), _p_rect(24, 66, 40, 12),
             _p_circle(32, 84, 6), _p_circle(56, 84, 6),
             _p_poly([[76, 90], [126, 46], [156, 90]], role="accent"),
         )),
    _sym("vibrating_screen", "material_handling", "Vibrating Screen", ("bulk solids", "sieve", "sàng rung"),
         (0, 0, 150, 100), (150, 100), (_port("feed", 10, 16), _port("fines", 75, 88), _port("oversize", 144, 52)),
         _EQUIP_ROLES, _STATE_PROPS, (
             _p_poly([[10, 32], [132, 58], [82, 88], [68, 88]], role="accent"),
             _p_poly([[10, 16], [144, 44], [144, 60], [10, 32]]),
             _p_line(12, 24, 142, 52, dash="3 4"),
             _p_path("M18 40 l-8 6 16 6 -16 6 16 6 -8 6 M132 64 l-8 6 16 6 -16 6 8 6", role="stroke"),
         )),
    _sym("dynamic_classifier", "rotating", "Dynamic Classifier", ("bulk solids", "separator", "phân ly động"),
         (0, 0, 110, 130), (110, 130), (_port("feed", 4, 40), _port("fine", 106, 24), _port("reject", 55, 124)),
         _EQUIP_ROLES, _STATE_PROPS, (
             _p_line(4, 40, 18, 40), _p_line(92, 24, 106, 24),
             _p_poly([[18, 16], [92, 16], [92, 74], [62, 124], [48, 124], [18, 74]]),
             _p_rect(38, 26, 34, 46, rx=5, role="accent"),
             *(_p_line(x, 30, x, 68) for x in (44, 51, 58, 65)),
             _p_line(55, 6, 55, 26, stroke_w=4),
         )),
    _sym("baghouse", "thermal", "Baghouse Filter", ("bulk solids", "dust collector", "lọc bụi túi vải"),
         (0, 0, 124, 128), (124, 128), (_port("gas", 4, 72), _port("clean", 120, 16), _port("dust", 62, 124)),
         _EQUIP_ROLES, _SIMPLE_PROPS, (
             _p_poly([[14, 6], [110, 6], [110, 82], [70, 124], [54, 124], [14, 82]]),
             _p_line(14, 26, 110, 26), _p_line(4, 72, 14, 72), _p_line(110, 16, 120, 16),
             *(_p_rect(x, 26, 12, 48, rx=6, role="accent") for x in range(24, 100, 21)),
         )),
    _sym("electrostatic_precipitator", "thermal", "Electrostatic Precipitator", ("bulk solids", "ESP", "lọc bụi tĩnh điện"),
         (0, 0, 160, 114), (160, 114),
         (_port("gas", 4, 46), _port("clean", 156, 46), _port("dust_a", 52, 108), _port("dust_b", 108, 108)),
         _EQUIP_ROLES, _SIMPLE_PROPS, (
             _p_poly([[4, 36], [24, 16], [136, 16], [156, 36], [156, 56], [136, 76], [24, 76], [4, 56]]),
             *(_p_poly([[x - 28, 76], [x + 28, 76], [x, 108]], role="accent") for x in (52, 108)),
             *(_p_line(x, 22, x, 70) for x in (36, 56, 76, 96, 116)),
             _p_path("M86 2 L72 32 H84 L74 56 L100 22 H88 L98 2 Z", role="accent"),
         )),

    # ---- 11. Generic Diagram Building Blocks
    _sym("shape_rect", "shapes", "Panel / Zone Box", ("box", "panel", "zone", "rect", "hình chữ nhật"),
         (0, 0, 140, 90), (140, 90),
         (_port("top", 70, 0), _port("right", 140, 45), _port("bottom", 70, 90), _port("left", 0, 45)),
         (_role("state", "State", "any"),), _SIMPLE_PROPS,
         (_p_rect(4, 4, 132, 82, rx=8),)),
    _sym("shape_ellipse", "shapes", "Ellipse / Node", ("circle", "ellipse", "node", "hình elip"),
         (0, 0, 100, 100), (100, 100),
         (_port("top", 50, 0), _port("right", 100, 50), _port("bottom", 50, 100), _port("left", 0, 50)),
         (_role("state", "State", "any"),), _SIMPLE_PROPS,
         (_p_ellipse(50, 50, 44, 44),)),
    _sym("shape_diamond", "shapes", "Decision / Branch Node", ("diamond", "decision", "branch", "hình thoi"),
         (0, 0, 100, 100), (100, 100),
         (_port("top", 50, 4), _port("right", 96, 50), _port("bottom", 50, 96), _port("left", 4, 50)),
         (_role("state", "State", "any"),), _SIMPLE_PROPS,
         (_p_poly([[50, 6], [94, 50], [50, 94], [6, 50]]),)),
    _sym("shape_label_box", "shapes", "Data Tag Box", ("tag", "label", "readout", "nhãn dữ liệu"),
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
