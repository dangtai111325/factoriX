"""Dashboard Studio Dynamic Property Engine (§17): strict allowlisted property specs and validators.

Properties are strictly one-way visual overrides (source -> rule -> display). They never mutate
documents, sources, permissions, URLs, queries, HTML, CSS strings, or control commands.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

MAX_PROPERTY_BINDINGS = 16
MAX_PROPERTY_RULES = 20
MAX_IN_VALUES = 30
MAX_FORMAT_LENGTH = 200

_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,60}$")
_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_UNSAFE_RE = re.compile(r"(<\s*script|javascript\s*:|expression\s*\(|url\s*\(|\bon[a-z]+\s*=)", re.IGNORECASE)
_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z0-9_]+)\}")
_ALLOWED_PLACEHOLDERS = frozenset({"value", "unit", "label"})

PROPERTY_MODES = ("direct", "rules", "linear_scale", "format")
RULE_OPS = ("eq", "ne", "lt", "lte", "gt", "gte", "between", "in")
NUMERIC_RULE_OPS = ("lt", "lte", "gt", "gte")
BAD_QUALITY_MODES = ("unknown", "last_known_marked")
ANIMATION_CHOICES = ("none", "slow_blink", "rotate", "flow")


@dataclass(frozen=True)
class PropertySpec:
    target: str
    label: str
    value_type: str  # color | number | boolean | text | enum
    allowed_modes: tuple[str, ...]
    default: Any
    min: float | None = None
    max: float | None = None
    max_length: int | None = None
    choices: tuple[str, ...] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "target": self.target,
            "label": self.label,
            "value_type": self.value_type,
            "allowed_modes": list(self.allowed_modes),
            "default": self.default,
        }
        if self.min is not None:
            out["min"] = self.min
        if self.max is not None:
            out["max"] = self.max
        if self.max_length is not None:
            out["max_length"] = self.max_length
        if self.choices is not None:
            out["choices"] = list(self.choices)
        return out


_SPECS: tuple[PropertySpec, ...] = (
    PropertySpec("frame.title_text", "Title text", "text", ("direct", "rules", "format"), "", max_length=200),
    PropertySpec("frame.text_color", "Title / text color", "color", ("direct", "rules"), "#111B37"),
    PropertySpec("frame.background_color", "Background color", "color", ("direct", "rules"), "#FFFFFF"),
    PropertySpec("frame.border_color", "Border color", "color", ("direct", "rules"), "#E3EAF3"),
    PropertySpec("content.text", "Content text", "text", ("direct", "rules", "format"), "", max_length=200),
    PropertySpec("chart.series_visible", "Series visible", "boolean", ("direct", "rules"), True),
    PropertySpec("symbol.fill", "Symbol fill", "color", ("direct", "rules"), "#94A3B8"),
    PropertySpec("symbol.stroke", "Symbol stroke", "color", ("direct", "rules"), "#334568"),
    PropertySpec("symbol.opacity", "Symbol opacity", "number", ("direct", "rules", "linear_scale"), 1.0, min=0.0, max=1.0),
    PropertySpec("symbol.visible", "Symbol visible", "boolean", ("direct", "rules"), True),
    PropertySpec("symbol.icon_state", "Icon state", "text", ("direct", "rules"), "neutral", max_length=40),
    PropertySpec("symbol.rotation", "Symbol rotation (deg)", "number", ("direct", "rules", "linear_scale"), 0.0, min=-360.0, max=360.0),
    PropertySpec("symbol.fill_fraction", "Fill level (0..1)", "number", ("direct", "rules", "linear_scale"), 0.0, min=0.0, max=1.0),
    PropertySpec("symbol.animation", "Symbol animation", "enum", ("direct", "rules"), "none", choices=ANIMATION_CHOICES),
    PropertySpec("symbol.animation_speed", "Animation speed", "number", ("direct", "rules", "linear_scale"), 1.0, min=0.25, max=4.0),
)

PROPERTY_SPECS: dict[str, PropertySpec] = {s.target: s for s in _SPECS}

FRAME_PROPERTY_TARGETS: tuple[str, ...] = (
    "frame.title_text",
    "frame.text_color",
    "frame.background_color",
    "frame.border_color",
    "content.text",
    "chart.series_visible",
)

SYMBOL_PROPERTY_TARGETS: tuple[str, ...] = (
    "symbol.fill",
    "symbol.stroke",
    "symbol.opacity",
    "symbol.visible",
    "symbol.icon_state",
    "symbol.rotation",
    "symbol.fill_fraction",
    "symbol.animation",
    "symbol.animation_speed",
    "frame.title_text",
    "frame.text_color",
)


def property_specs_payload() -> list[dict[str, Any]]:
    return [s.to_dict() for s in _SPECS]


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _issue(code: str, message: str, *, owner_id: str | None, binding_id: str | None, path: str) -> dict[str, Any]:
    out: dict[str, Any] = {"severity": "error", "code": code, "message": message, "path": path}
    if owner_id:
        out["widget_id"] = owner_id[:80]
    if binding_id:
        out["binding_id"] = binding_id[:80]
    return out


def _validate_output_value(spec: PropertySpec, value: Any, path: str, *, owner_id: str | None, binding_id: str | None
                           ) -> tuple[Any, dict[str, Any] | None]:
    vt = spec.value_type
    if vt == "color":
        if not isinstance(value, str) or not _COLOR_RE.match(value):
            return None, _issue("RULE_TYPE_MISMATCH", f"{spec.target}: expected a #RRGGBB color.", owner_id=owner_id, binding_id=binding_id, path=path)
        return value.upper(), None
    if vt == "boolean":
        if not isinstance(value, bool):
            return None, _issue("RULE_TYPE_MISMATCH", f"{spec.target}: expected a boolean.", owner_id=owner_id, binding_id=binding_id, path=path)
        return value, None
    if vt == "number":
        if not _is_finite_number(value):
            return None, _issue("RULE_TYPE_MISMATCH", f"{spec.target}: expected a finite number.", owner_id=owner_id, binding_id=binding_id, path=path)
        num = float(value)
        if (spec.min is not None and num < spec.min) or (spec.max is not None and num > spec.max):
            return None, _issue("OUT_OF_RANGE", f"{spec.target}: must be between {spec.min} and {spec.max}.", owner_id=owner_id, binding_id=binding_id, path=path)
        return num, None
    if vt == "enum":
        if not isinstance(value, str) or value not in (spec.choices or ()):
            return None, _issue("RULE_TYPE_MISMATCH", f"{spec.target}: must be one of {', '.join(spec.choices or ())}.", owner_id=owner_id, binding_id=binding_id, path=path)
        return value, None
    if vt == "text":
        if not isinstance(value, str):
            return None, _issue("RULE_TYPE_MISMATCH", f"{spec.target}: expected text.", owner_id=owner_id, binding_id=binding_id, path=path)
        if spec.max_length is not None and len(value) > spec.max_length:
            return None, _issue("OUT_OF_RANGE", f"{spec.target}: at most {spec.max_length} characters.", owner_id=owner_id, binding_id=binding_id, path=path)
        if _UNSAFE_RE.search(value):
            return None, _issue("INVALID_VALUE", f"{spec.target}: unsafe script or CSS token rejected.", owner_id=owner_id, binding_id=binding_id, path=path)
        return value, None
    return None, _issue("INVALID_VALUE", f"Unsupported property type {vt}.", owner_id=owner_id, binding_id=binding_id, path=path)


def _validate_when(when: Any, path: str, *, owner_id: str | None, binding_id: str | None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not isinstance(when, dict):
        return None, _issue("RULE_TYPE_MISMATCH", "Rule condition 'when' must be an object.", owner_id=owner_id, binding_id=binding_id, path=path)
    op = when.get("op")
    if op not in RULE_OPS:
        return None, _issue("RULE_TYPE_MISMATCH", f"Unsupported rule operator {op!r}.", owner_id=owner_id, binding_id=binding_id, path=f"{path}.op")
    extra = set(when) - {"op", "value", "from", "to", "inclusive", "values"}
    if extra:
        return None, _issue("UNKNOWN_KEY", f"Unknown keys in rule condition: {', '.join(sorted(extra))}.", owner_id=owner_id, binding_id=binding_id, path=path)

    if op == "between":
        lo, hi = when.get("from"), when.get("to")
        if not (_is_finite_number(lo) and _is_finite_number(hi)):
            return None, _issue("RULE_TYPE_MISMATCH", "between requires finite numeric 'from' and 'to'.", owner_id=owner_id, binding_id=binding_id, path=path)
        if float(lo) > float(hi):
            return None, _issue("OUT_OF_RANGE", "between requires from <= to.", owner_id=owner_id, binding_id=binding_id, path=path)
        inc = when.get("inclusive", True)
        if not isinstance(inc, bool):
            return None, _issue("RULE_TYPE_MISMATCH", "between.inclusive must be a boolean.", owner_id=owner_id, binding_id=binding_id, path=f"{path}.inclusive")
        return {"op": "between", "from": float(lo), "to": float(hi), "inclusive": inc}, None

    if op == "in":
        raw_vals = when.get("values") if "values" in when else when.get("value")
        if not isinstance(raw_vals, list) or not raw_vals or len(raw_vals) > MAX_IN_VALUES:
            return None, _issue("RULE_TYPE_MISMATCH", f"in requires 1..{MAX_IN_VALUES} scalar values.", owner_id=owner_id, binding_id=binding_id, path=path)
        cleaned: list[Any] = []
        for idx, item in enumerate(raw_vals):
            if isinstance(item, (str, bool)):
                if isinstance(item, str) and (len(item) > 120 or _UNSAFE_RE.search(item)):
                    return None, _issue("INVALID_VALUE", "Invalid string in 'in' list.", owner_id=owner_id, binding_id=binding_id, path=f"{path}[{idx}]")
                cleaned.append(item)
            elif _is_finite_number(item):
                cleaned.append(item)
            else:
                return None, _issue("RULE_TYPE_MISMATCH", "'in' values must be finite numbers, booleans or strings.", owner_id=owner_id, binding_id=binding_id, path=f"{path}[{idx}]")
        return {"op": "in", "values": cleaned}, None

    if "value" not in when:
        return None, _issue("REQUIRED", f"Operator '{op}' requires 'value'.", owner_id=owner_id, binding_id=binding_id, path=path)
    val = when["value"]
    if op in NUMERIC_RULE_OPS:
        if not _is_finite_number(val):
            return None, _issue("RULE_TYPE_MISMATCH", f"Operator '{op}' requires a finite number.", owner_id=owner_id, binding_id=binding_id, path=f"{path}.value")
        return {"op": op, "value": float(val)}, None

    if isinstance(val, (str, bool)):
        if isinstance(val, str) and (len(val) > 120 or _UNSAFE_RE.search(val)):
            return None, _issue("INVALID_VALUE", "Unsafe or overlong rule string.", owner_id=owner_id, binding_id=binding_id, path=f"{path}.value")
        return {"op": op, "value": val}, None
    if _is_finite_number(val):
        return {"op": op, "value": val}, None
    return None, _issue("RULE_TYPE_MISMATCH", "Rule 'value' must be string, boolean or finite number.", owner_id=owner_id, binding_id=binding_id, path=f"{path}.value")


def validate_property_bindings(
    raw: Any,
    *,
    binding_ids: set[str],
    allowed_targets: tuple[str, ...] | frozenset[str],
    prefix: str,
    owner_id: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate and normalize ``property_bindings`` for one widget or canvas object."""
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], [_issue("INVALID_TYPE", f"{prefix}.property_bindings must be a list.", owner_id=owner_id, binding_id=None, path=f"{prefix}.property_bindings")]
    if len(raw) > MAX_PROPERTY_BINDINGS:
        return [], [_issue("LIMIT", f"At most {MAX_PROPERTY_BINDINGS} property bindings per element.", owner_id=owner_id, binding_id=None, path=f"{prefix}.property_bindings")]

    allowed_set = set(allowed_targets)
    normalized: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_targets: set[str] = set()

    for idx, item in enumerate(raw):
        p_path = f"{prefix}.property_bindings[{idx}]"
        if not isinstance(item, dict):
            issues.append(_issue("INVALID_TYPE", f"{p_path} must be an object.", owner_id=owner_id, binding_id=None, path=p_path))
            continue

        pid = item.get("id")
        if not isinstance(pid, str) or not _ID_RE.match(pid):
            issues.append(_issue("INVALID_VALUE", f"{p_path}.id must be a valid identifier.", owner_id=owner_id, binding_id=None, path=f"{p_path}.id"))
            continue
        if pid in seen_ids:
            issues.append(_issue("DUPLICATE_ID", f"Duplicate property binding id '{pid}'.", owner_id=owner_id, binding_id=pid, path=f"{p_path}.id"))
            continue
        seen_ids.add(pid)

        target = item.get("target")
        spec = PROPERTY_SPECS.get(target) if isinstance(target, str) else None
        if spec is None or target not in allowed_set:
            issues.append(_issue("INVALID_PROPERTY_TARGET", f"Property target {target!r} is not allowed on this element.", owner_id=owner_id, binding_id=pid, path=f"{p_path}.target"))
            continue
        if target in seen_targets:
            issues.append(_issue("INVALID_PROPERTY_TARGET", f"Only one property binding may target '{target}'.", owner_id=owner_id, binding_id=pid, path=f"{p_path}.target"))
            continue
        seen_targets.add(target)

        bid = item.get("binding_id")
        if bid is not None:
            if not isinstance(bid, str) or not _ID_RE.match(bid):
                issues.append(_issue("INVALID_REF", f"{p_path}.binding_id must be a binding id string.", owner_id=owner_id, binding_id=pid, path=f"{p_path}.binding_id"))
                continue
            if binding_ids and bid not in binding_ids:
                issues.append(_issue("INVALID_REF", f"Property binding references unknown binding_id '{bid}'.", owner_id=owner_id, binding_id=pid, path=f"{p_path}.binding_id"))
                continue

        mode = item.get("mode", "rules")
        if mode not in spec.allowed_modes:
            issues.append(_issue("INVALID_VALUE", f"Mode {mode!r} is not allowed for '{target}' (allowed: {', '.join(spec.allowed_modes)}).", owner_id=owner_id, binding_id=pid, path=f"{p_path}.mode"))
            continue

        bad_q = item.get("bad_quality", "unknown")
        if bad_q not in BAD_QUALITY_MODES:
            issues.append(_issue("INVALID_VALUE", f"bad_quality must be 'unknown' or 'last_known_marked'.", owner_id=owner_id, binding_id=pid, path=f"{p_path}.bad_quality"))
            continue

        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            issues.append(_issue("INVALID_TYPE", "enabled must be boolean.", owner_id=owner_id, binding_id=pid, path=f"{p_path}.enabled"))
            continue

        out_entry: dict[str, Any] = {
            "id": pid,
            "target": target,
            "binding_id": bid,
            "mode": mode,
            "enabled": enabled,
            "bad_quality": bad_q,
        }

        if "default" in item and item["default"] is not None:
            d_val, d_err = _validate_output_value(spec, item["default"], f"{p_path}.default", owner_id=owner_id, binding_id=pid)
            if d_err is not None:
                issues.append(d_err)
                continue
            out_entry["default"] = d_val
        else:
            out_entry["default"] = spec.default

        if mode == "rules":
            raw_rules = item.get("rules", [])
            if not isinstance(raw_rules, list):
                issues.append(_issue("INVALID_TYPE", "rules must be a list.", owner_id=owner_id, binding_id=pid, path=f"{p_path}.rules"))
                continue
            if len(raw_rules) > MAX_PROPERTY_RULES:
                issues.append(_issue("LIMIT", f"At most {MAX_PROPERTY_RULES} rules per property binding.", owner_id=owner_id, binding_id=pid, path=f"{p_path}.rules"))
                continue
            clean_rules: list[dict[str, Any]] = []
            rule_failed = False
            for r_idx, r in enumerate(raw_rules):
                r_path = f"{p_path}.rules[{r_idx}]"
                if not isinstance(r, dict):
                    issues.append(_issue("INVALID_TYPE", "Rule must be an object.", owner_id=owner_id, binding_id=pid, path=r_path))
                    rule_failed = True
                    continue
                when_norm, w_err = _validate_when(r.get("when"), f"{r_path}.when", owner_id=owner_id, binding_id=pid)
                if w_err is not None:
                    issues.append(w_err)
                    rule_failed = True
                    continue
                then_norm, t_err = _validate_output_value(spec, r.get("then"), f"{r_path}.then", owner_id=owner_id, binding_id=pid)
                if t_err is not None:
                    issues.append(t_err)
                    rule_failed = True
                    continue
                clean_rules.append({"when": when_norm, "then": then_norm})
            if rule_failed:
                continue
            out_entry["rules"] = clean_rules

        elif mode == "linear_scale":
            ls = item.get("linear_scale")
            if not isinstance(ls, dict):
                issues.append(_issue("REQUIRED", "linear_scale mode requires 'linear_scale' object.", owner_id=owner_id, binding_id=pid, path=f"{p_path}.linear_scale"))
                continue
            in_min, in_max = ls.get("input_min"), ls.get("input_max")
            out_min, out_max = ls.get("output_min"), ls.get("output_max")
            clamp = ls.get("clamp", True)
            if not all(_is_finite_number(v) for v in (in_min, in_max, out_min, out_max)) or not isinstance(clamp, bool):
                issues.append(_issue("RULE_TYPE_MISMATCH", "linear_scale bounds must be finite numbers and clamp boolean.", owner_id=owner_id, binding_id=pid, path=f"{p_path}.linear_scale"))
                continue
            if float(in_min) >= float(in_max):
                issues.append(_issue("OUT_OF_RANGE", "linear_scale requires input_min < input_max.", owner_id=owner_id, binding_id=pid, path=f"{p_path}.linear_scale.input_max"))
                continue
            for val, bound_name in ((out_min, "output_min"), (out_max, "output_max")):
                _, v_err = _validate_output_value(spec, val, f"{p_path}.linear_scale.{bound_name}", owner_id=owner_id, binding_id=pid)
                if v_err is not None:
                    issues.append(v_err)
                    break
            else:
                out_entry["linear_scale"] = {
                    "input_min": float(in_min),
                    "input_max": float(in_max),
                    "output_min": float(out_min),
                    "output_max": float(out_max),
                    "clamp": clamp,
                }
                normalized.append(out_entry)
            continue

        elif mode == "format":
            fmt = item.get("format", "{value}")
            if not isinstance(fmt, str) or len(fmt) > MAX_FORMAT_LENGTH:
                issues.append(_issue("OUT_OF_RANGE", f"format template must be a string of at most {MAX_FORMAT_LENGTH} chars.", owner_id=owner_id, binding_id=pid, path=f"{p_path}.format"))
                continue
            if _UNSAFE_RE.search(fmt):
                issues.append(_issue("INVALID_VALUE", "Unsafe token in format template.", owner_id=owner_id, binding_id=pid, path=f"{p_path}.format"))
                continue
            unknown_ph = [m for m in _PLACEHOLDER_RE.findall(fmt) if m not in _ALLOWED_PLACEHOLDERS]
            if unknown_ph:
                issues.append(_issue("INVALID_VALUE", f"Unsupported format placeholder(s): {', '.join(unknown_ph)}.", owner_id=owner_id, binding_id=pid, path=f"{p_path}.format"))
                continue
            out_entry["format"] = fmt

        normalized.append(out_entry)

    return normalized, issues
