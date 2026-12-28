"""Data Model v2 body: spec tree validation, reference resolution, rendering and evaluation.

Pure: no framework, database or network imports.

A model's body definition (``spec``) is a tree::

    {"version": 2, "root": {"type": "object", "children": [node, ...]}, "labels": {...}}

``object`` nodes have keyed children, ``array`` nodes have unkeyed children, ``field`` nodes
produce one value: ``mapping`` (latest valid value of one signal) or ``calculated`` (a Custom
Rule, see :mod:`factorix.domain.rules`). Node order is the key order of the output body, which
is serialized as ordered JSON text (never JSONB, which reorders keys).

``labels`` maps ``"sig:<id>"``/``"res:<id>"`` to the last known display text of each referenced
target, so a deleted target can still be shown as ``$⚠missing[<label>]``.
"""

from __future__ import annotations

import copy
import json
import math
import re
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from factorix.domain import rules as R
from factorix.domain import strict_model as SM

SPEC_VERSION = 2
NODE_TYPES = ("object", "array", "field")
FIELD_MODES = ("mapping", "calculated")
VALUE_TYPES = ("auto", "float", "int", "string", "bool", "timestamp", "json")
STRICT_MODE_MULTI_EDGE_SUMMARY = "multi_edge_summary"
STRICT_FACTORY_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
MAX_DEPTH = 16
MAX_FIELDS = 2000
MAX_KEY_LEN = 128
MAX_NODE_ID_LEN = 64
MAX_LABEL_LEN = 1000
MAX_ROUND_DIGITS = 12
# Calculated numbers are normalised to 15 significant digits (DBL_DIG: every decimal of up to 15
# significant digits survives a round trip through a double), which removes binary noise such as
# avg() -> 30.364800000000002 without losing information from any real source (R4-DM-17).
FLOAT_SIG_DIGITS = 15
DATA_TYPE_VALUE_TYPE = {
    "bool": "bool",
    "boolean": "bool",
    "int64": "int",
    "float64": "float",
    "string": "string",
    "enum": "string",
    "json": "json",
}
_LABEL_KEY_RE = re.compile(r"^(sig|res):[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def empty_spec() -> dict[str, Any]:
    return {"version": SPEC_VERSION, "root": {"type": "object", "children": []}, "labels": {}}


def pointer(parts: list[str | int]) -> str:
    """JSON pointer (RFC 6901) of a node: ``/electrical/voltage_1``, ``/temps/0``; root is ``""``."""
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


def _issue(path: str, node_id: str | None, code: str, message: str, *, severity: str = "error", **extra: Any) -> dict[str, Any]:
    item: dict[str, Any] = {"path": path, "severity": severity, "code": code, "message": message}
    if node_id:
        item["node_id"] = node_id
    for key, value in extra.items():
        if value is not None and value != []:
            item[key] = value
    return item


def _rule_issue(path: str, node_id: str | None, err: R.RuleError, pos: int | None = None, end: int | None = None) -> dict[str, Any]:
    return _issue(
        path,
        node_id,
        err.code,
        err.message,
        severity=err.severity,
        pos=err.pos if pos is None else pos,
        end=err.end if end is None else end,
        suggestions=err.suggestions or None,
    )


def has_errors(issues: list[dict[str, Any]]) -> bool:
    return any(item.get("severity", "error") == "error" for item in issues)


def _uuid_text(value: Any) -> str | None:
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        return None


# ============================================================================================
# Structure
# ============================================================================================


def _normalize_strict(raw: Any) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Optional per-model strict multi-Edge summary config; absent keeps old models byte-identical."""
    issues: list[dict[str, Any]] = []
    if raw is None:
        return None, issues
    if not isinstance(raw, Mapping):
        return None, [_issue("/strict", None, "INVALID_STRICT", "The strict configuration must be an object.")]
    mode = raw.get("mode")
    if mode != STRICT_MODE_MULTI_EDGE_SUMMARY:
        issues.append(_issue("/strict/mode", None, "INVALID_STRICT_MODE", f"Unsupported strict mode {mode!r}."))
    units: dict[str, str] = {}
    for field_name in ("production_unit", "power_unit", "specific_energy_unit"):
        unit = raw.get(field_name)
        if not isinstance(unit, str) or not unit.strip() or len(unit.strip()) > 32:
            issues.append(_issue(f"/strict/{field_name}", None, "INVALID_STRICT_UNIT", "Enter the exact unit (1 to 32 characters)."))
            continue
        units[field_name] = unit.strip()
    raw_factories = raw.get("factories")
    factories: list[dict[str, Any]] = []
    if not isinstance(raw_factories, list) or len(raw_factories) < SM.STRICT_MIN_ORIGINS:
        issues.append(_issue("/strict/factories", None, "STRICT_TWO_ORIGINS", "A multi-Edge summary requires at least two distinct origins."))
    elif len(raw_factories) > SM.STRICT_MAX_ORIGINS:
        issues.append(_issue("/strict/factories", None, "STRICT_ORIGIN_LIMIT", f"Choose at most {SM.STRICT_MAX_ORIGINS} Edge origins."))
    else:
        seen_keys: set[str] = set()
        seen_origins: set[str] = set()
        seen_signals: set[str] = set()
        for index, item in enumerate(raw_factories):
            base = f"/strict/factories/{index}"
            if not isinstance(item, Mapping):
                issues.append(_issue(base, None, "INVALID_STRICT_FACTORY", "Each origin must be an object."))
                continue
            key = item.get("key")
            if not isinstance(key, str) or not STRICT_FACTORY_KEY_RE.match(key) or key in seen_keys:
                issues.append(_issue(f"{base}/key", None, "INVALID_STRICT_KEY", "Each output prefix must be a unique short identifier."))
                continue
            seen_keys.add(key)
            factory: dict[str, Any] = {"key": key}
            raw_origin = item.get("origin_installation_id")
            origin = _uuid_text(raw_origin) if raw_origin else None
            if origin is None:
                issues.append(_issue(f"{base}/origin_installation_id", None, "STRICT_ORIGIN_ID", "Each source requires a confirmed Edge origin UUID."))
            elif origin in seen_origins:
                issues.append(_issue(f"{base}/origin_installation_id", None, "STRICT_DUPLICATE_ORIGIN", "Each source must use a distinct Edge origin."))
            else:
                seen_origins.add(origin)
                factory["origin_installation_id"] = origin
            for role in ("production_rate_signal_id", "power_signal_id"):
                raw_sid = item.get(role)
                sid = _uuid_text(raw_sid) if raw_sid else None
                if sid is None:
                    issues.append(_issue(f"{base}/{role}", None, "STRICT_SIGNAL_ID", "A strict source must be a stable signal UUID."))
                    continue
                if sid in seen_signals:
                    issues.append(_issue(f"{base}/{role}", None, "STRICT_DUPLICATE_SOURCE", "Each strict source signal may be used only once."))
                seen_signals.add(sid)
                factory[role] = sid
            factories.append(factory)
    if issues:
        return None, issues
    return {"mode": STRICT_MODE_MULTI_EDGE_SUMMARY, **units, "factories": factories}, issues


def normalize_spec(raw: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Validate the tree structure. Returns a clean copy (known keys only) and structural issues.

    Invalid nodes are dropped from the clean copy; every problem is reported with its path.
    """
    issues: list[dict[str, Any]] = []
    if not isinstance(raw, Mapping):
        return empty_spec(), [_issue("", None, "INVALID_SPEC", "The body definition must be an object.")]
    version = raw.get("version", SPEC_VERSION)
    if version != SPEC_VERSION:
        issues.append(_issue("", None, "INVALID_SPEC", f"Unsupported body definition version {version!r}; expected {SPEC_VERSION}."))
    root = raw.get("root")
    if not isinstance(root, Mapping) or root.get("type", "object") != "object" or not isinstance(root.get("children", []), list):
        issues.append(_issue("", None, "INVALID_SPEC", "The body root must be an object node with a children list."))
        return empty_spec(), issues
    counter = {"fields": 0}
    children = _children(root.get("children") or [], [], "object", 1, counter, issues)
    labels: dict[str, str] = {}
    raw_labels = raw.get("labels")
    if isinstance(raw_labels, Mapping):
        for key, label in raw_labels.items():
            key_text = str(key).lower()
            if _LABEL_KEY_RE.match(key_text) and isinstance(label, str) and 0 < len(label) <= MAX_LABEL_LEN:
                labels[key_text] = label
    strict, strict_issues = _normalize_strict(raw.get("strict"))
    issues.extend(strict_issues)
    out: dict[str, Any] = {"version": SPEC_VERSION, "root": {"type": "object", "children": children}, "labels": labels}
    if strict is not None:
        out["strict"] = strict
    return out, issues


def _children(
    items: list[Any], path: list[str | int], parent_type: str, depth: int, counter: dict[str, int], issues: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        if not isinstance(item, Mapping):
            issues.append(_issue(pointer([*path, index]), None, "INVALID_NODE", "A node must be an object."))
            continue
        node_id = item.get("id")
        node_id = node_id if isinstance(node_id, str) and 0 < len(node_id) <= MAX_NODE_ID_LEN else None
        node_type = item.get("type")
        key = item.get("key")
        if parent_type == "object":
            if not isinstance(key, str) or not key.strip():
                issues.append(_issue(pointer([*path, index]), node_id, "KEY_EMPTY", "Every key must be non-empty."))
                continue
            node_path = [*path, key]
            if len(key) > MAX_KEY_LEN:
                issues.append(_issue(pointer(node_path), node_id, "KEY_TOO_LONG", f"Keys are limited to {MAX_KEY_LEN} characters."))
                continue
            if key in seen:
                issues.append(_issue(pointer(node_path), node_id, "KEY_DUPLICATE", f"Duplicate key '{key}' in the same object."))
                continue
            seen.add(key)
        else:
            key = None
            node_path = [*path, len(out)]
        where = pointer(node_path)
        if node_type not in NODE_TYPES:
            issues.append(_issue(where, node_id, "INVALID_NODE", f"Unknown node type {node_type!r}."))
            continue
        if depth > MAX_DEPTH:
            issues.append(_issue(where, node_id, "DEPTH_LIMIT", f"The body is limited to {MAX_DEPTH} levels."))
            continue
        node: dict[str, Any] = {"type": node_type}
        if key is not None:
            node["key"] = key
        if node_id:
            node["id"] = node_id
        if node_type in ("object", "array"):
            kids = item.get("children") or []
            if not isinstance(kids, list):
                issues.append(_issue(where, node_id, "INVALID_NODE", "children must be a list."))
                kids = []
            node["children"] = _children(kids, node_path, node_type, depth + 1, counter, issues)
            out.append(node)
            continue
        counter["fields"] += 1
        if counter["fields"] > MAX_FIELDS:
            if counter["fields"] == MAX_FIELDS + 1:
                issues.append(_issue(where, node_id, "FIELD_LIMIT", f"A model is limited to {MAX_FIELDS} fields."))
            continue
        mode = item.get("mode")
        if mode not in FIELD_MODES:
            issues.append(_issue(where, node_id, "INVALID_MODE", "A field is a mapping or a calculated rule."))
            continue
        value_type = item.get("value_type")
        if value_type is not None and value_type not in VALUE_TYPES:
            issues.append(_issue(where, node_id, "INVALID_VALUE_TYPE", f"value_type must be one of {', '.join(VALUE_TYPES)}."))
            value_type = None
        node["mode"] = mode
        if mode == "mapping":
            ref = item.get("ref")
            ref_out: dict[str, Any] = {}
            if isinstance(ref, Mapping):
                signal_id = _uuid_text(ref.get("signal_id")) if ref.get("signal_id") else None
                if signal_id:
                    ref_out["signal_id"] = signal_id
                elif isinstance(ref.get("text"), str) and ref["text"].strip():
                    ref_out["text"] = ref["text"].strip()
            if not ref_out:
                issues.append(_issue(where, node_id, "BAD_REF", "A mapping field needs a data point."))
            node["ref"] = ref_out
            node["value_type"] = value_type
        else:
            expr = item.get("expr")
            if not isinstance(expr, str) or not expr.strip():
                issues.append(_issue(where, node_id, "EXPR_EMPTY", "The rule is empty."))
                expr = ""
            else:
                too_long = R.expr_too_long(expr)
                if too_long is not None:
                    issues.append(_issue(where, node_id, too_long.code, too_long.message))
            node["expr"] = expr
            node["value_type"] = value_type or "auto"
        if item.get("round_digits") is not None:
            digits = item.get("round_digits")
            if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= MAX_ROUND_DIGITS:
                issues.append(_issue(where, node_id, "INVALID_ROUND", f"Round digits must be a whole number from 0 to {MAX_ROUND_DIGITS}."))
            else:
                node["round_digits"] = digits
        out.append(node)
    return out


def iter_nodes(spec: Mapping[str, Any]) -> Iterator[tuple[list[str | int], dict[str, Any]]]:
    """Every node with its path parts, depth first in order."""
    stack: list[tuple[list[str | int], dict[str, Any]]] = []
    root = spec.get("root") or {}
    for index, child in reversed(list(enumerate(root.get("children") or []))):
        stack.append(([child.get("key", index)] if "key" in child else [index], child))
    while stack:
        path, node = stack.pop()
        yield path, node
        kids = node.get("children") or []
        for index, child in reversed(list(enumerate(kids))):
            stack.append(([*path, child["key"]] if node.get("type") == "object" and "key" in child else [*path, index], child))


def iter_fields(spec: Mapping[str, Any]) -> Iterator[tuple[list[str | int], dict[str, Any]]]:
    for path, node in iter_nodes(spec):
        if node.get("type") == "field":
            yield path, node


def field_count(spec: Mapping[str, Any]) -> int:
    return sum(1 for _ in iter_fields(spec))


def spec_refs(spec: Mapping[str, Any]) -> tuple[set[str], set[str]]:
    """(signal ids, resource ids) referenced by a stored spec."""
    signals: set[str] = set()
    resources: set[str] = set()
    for _path, node in iter_fields(spec):
        if node.get("mode") == "mapping":
            sid = (node.get("ref") or {}).get("signal_id")
            if sid:
                signals.add(str(sid).lower())
        else:
            for ref in R.token_refs(str(node.get("expr") or "")):
                (signals if ref.kind == "sig" else resources).add(ref.id)
    strict = spec.get("strict")
    if isinstance(strict, Mapping):
        for factory in strict.get("factories") or []:
            if isinstance(factory, Mapping):
                for role in ("production_rate_signal_id", "power_signal_id"):
                    sid = factory.get(role)
                    if sid:
                        signals.add(str(sid).lower())
    return signals, resources


# ============================================================================================
# Resolution (on save / validate) and rendering (on load)
# ============================================================================================


def _strip_assignment(expr: str, key: str | None) -> str:
    if not key:
        return expr
    match = re.match(r"^\s*" + re.escape(key) + r"\s*=(?!=)", expr)
    return expr[match.end() :].lstrip() if match else expr


def resolve_spec(raw: Any, catalog: R.Catalog, labels: Mapping[str, str] | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Structural validation + reference resolution + compile check.

    Returns the stored spec (canonical tokens, mapping ``signal_id``s, default value types and
    refreshed ``labels``) and every issue (``severity`` error blocks a save, warning does not).
    """
    spec, issues = normalize_spec(raw)
    known = dict(labels or {})
    known.update(spec.get("labels") or {})
    new_labels: dict[str, str] = {}
    for path_parts, node in iter_fields(spec):
        path = pointer(path_parts)
        node_id = node.get("id")
        if node["mode"] == "mapping":
            ref = node.get("ref") or {}
            signal_id = ref.get("signal_id")
            if not signal_id and ref.get("text"):
                resolved = R.resolve(ref["text"], catalog, known)
                sig_tokens = [t for t in resolved.refs if t.kind == "sig"]
                if not resolved.ok:
                    issues.extend(_rule_issue(path, node_id, e) for e in resolved.issues)
                elif len(sig_tokens) != 1 or resolved.stored.strip() != sig_tokens[0].token():
                    issues.append(_issue(path, node_id, "BAD_REF", "A mapping field takes exactly one data point reference."))
                else:
                    signal_id = sig_tokens[0].id
                    issues.extend(_rule_issue(path, node_id, e) for e in resolved.issues)
            if signal_id:
                node["ref"] = {"signal_id": signal_id}
                label = R.refresh_label(catalog, "sig", signal_id, known.get(f"sig:{signal_id}"))
                if label:
                    new_labels[f"sig:{signal_id}"] = label
                if not catalog.signal_live(signal_id):
                    issues.append(_issue(path, node_id, "MISSING_REF", R.missing_message(catalog, "sig", signal_id, label), severity="warning"))
                if node.get("value_type") is None:
                    sig = catalog.signal(signal_id)
                    node["value_type"] = DATA_TYPE_VALUE_TYPE.get(sig.data_type, "auto") if sig else "auto"
            else:
                node["value_type"] = node.get("value_type") or "auto"
            continue
        expr = _strip_assignment(node.get("expr") or "", node.get("key"))
        if not expr.strip():
            node["expr"] = ""
            continue
        resolved = R.resolve(expr, catalog, known)
        node["expr"] = resolved.stored
        issues.extend(_rule_issue(path, node_id, e) for e in resolved.issues)
        for label_key, label in resolved.labels.items():
            kind, _sep, ident = label_key.partition(":")
            new_labels[label_key] = R.refresh_label(catalog, kind, ident, label) or label
        if resolved.ok:
            try:
                R.compile_rule(resolved.stored)
            except R.RuleError as err:
                issues.append(_rule_issue(path, node_id, err, pos=resolved.original_pos(err.pos), end=resolved.original_pos(err.end)))
    strict = spec.get("strict")
    if isinstance(strict, dict):
        for index, factory in enumerate(strict.get("factories") or []):
            # Legacy models can still be read. Do not let a new write shadow
            # the aggregate keys with an individual origin's values.
            if factory.get("key") == "total":
                issues.append(_issue(
                    pointer(["strict", "factories", index, "key"]), None, "STRICT_KEY_OUTPUT_CONFLICT",
                    "Choose a prefix other than total. It is reserved for summary outputs.",
                ))
            for role, unit_key in (("production_rate_signal_id", "production_unit"), ("power_signal_id", "power_unit")):
                sid = factory.get(role)
                if not sid:
                    continue
                label = R.refresh_label(catalog, "sig", sid, known.get(f"sig:{sid}"))
                if label:
                    new_labels[f"sig:{sid}"] = label
                path = pointer(["strict", "factories", index, role])
                sig = catalog.signal(sid)
                if sig is None or not catalog.signal_live(sid):
                    issues.append(_issue(path, None, "STRICT_MISSING_SOURCE", "A strict source signal is missing, inactive or not authorized."))
                elif sig.unit != strict.get(unit_key):
                    issues.append(_issue(
                        path, None, "STRICT_UNIT_MISMATCH",
                        f"Strict source unit {sig.unit!r} does not match the required {strict.get(unit_key)!r}.",
                    ))
    spec["labels"] = new_labels
    return spec, issues


def render_spec(
    stored: Mapping[str, Any],
    catalog: R.Catalog,
    signal_meta: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Display copy of a stored spec: ``expr_display``, ``ref_display``, ``ref_info`` and ``missing``.

    Returns (rendered spec, warnings for missing targets).
    """
    spec = copy.deepcopy(dict(stored))
    labels = refresh_labels(spec.get("labels") or {}, catalog)
    spec["labels"] = labels
    issues: list[dict[str, Any]] = []
    meta = signal_meta or {}
    for path_parts, node in iter_fields(spec):
        path = pointer(path_parts)
        if node.get("mode") == "mapping":
            signal_id = (node.get("ref") or {}).get("signal_id")
            text = R.current_label(catalog, "sig", signal_id) if signal_id else None
            node["missing"] = text is None
            if text is None:
                label = labels.get(f"sig:{signal_id}") or (node.get("ref") or {}).get("text")
                text = R.missing_text(label or "data point")
                message = R.missing_message(catalog, "sig", str(signal_id or ""), label)
                node["missing_reason"] = message
                issues.append(_issue(path, node.get("id"), "MISSING_REF", message, severity="warning"))
                node["ref_info"] = None
            else:
                sig = catalog.signal(signal_id)
                res = catalog.resource(sig.resource_id) if sig else None
                extra = meta.get(str(signal_id), {})
                node["ref_info"] = {
                    "signal_id": signal_id,
                    "signal_key": sig.key if sig else None,
                    "signal_name": sig.name if sig else None,
                    "data_type": sig.data_type if sig else None,
                    "unit": sig.unit if sig else None,
                    "resource_id": res.id if res else None,
                    "resource_name": res.name if res else None,
                    "resource_type": res.type_key if res else None,
                    "path": " › ".join(catalog.path_names(res.id)) if res else None,
                    "protocol": extra.get("protocol"),
                    "connection_name": extra.get("connection_name"),
                }
            node["ref_display"] = text
            continue
        display, missing = R.render(str(node.get("expr") or ""), catalog, labels)
        node["expr_display"] = display
        node["missing"] = bool(missing)
        if missing:
            kind, _sep, ident = missing[0].partition(":")
            message = R.missing_message(catalog, kind, ident, labels.get(missing[0]))
            if len(missing) > 1:
                message += f" ({len(missing)} references are missing.)"
            node["missing_reason"] = message
            issues.append(_issue(path, node.get("id"), "MISSING_REF", message, severity="warning"))
    strict = spec.get("strict")
    if isinstance(strict, Mapping):
        for index, factory in enumerate(strict.get("factories") or []):
            if not isinstance(factory, Mapping):
                continue
            for role, unit_key in (("production_rate_signal_id", "production_unit"), ("power_signal_id", "power_unit")):
                sid = factory.get(role)
                if not sid:
                    continue
                path = pointer(["strict", "factories", index, role])
                sig = catalog.signal(sid)
                if sig is None or not catalog.signal_live(sid):
                    issues.append(_issue(path, None, "STRICT_MISSING_SOURCE", "A strict source signal is missing, inactive or not authorized.", severity="warning"))
                elif sig.unit != strict.get(unit_key):
                    issues.append(_issue(
                        path, None, "STRICT_UNIT_MISMATCH",
                        f"Strict source unit {sig.unit!r} does not match the required {strict.get(unit_key)!r}.",
                        severity="warning",
                    ))
    return spec, issues


def refresh_labels(labels: Mapping[str, str], catalog: R.Catalog) -> dict[str, str]:
    """Labels with current names (a renamed-then-deleted target shows its latest name, R4-DM-12)."""
    out: dict[str, str] = {}
    for key, label in labels.items():
        kind, _sep, ident = str(key).partition(":")
        out[key] = R.refresh_label(catalog, kind, ident, label) or label
    return out


def retarget_spec(stored: Mapping[str, Any], mapping: Mapping[str, str]) -> dict[str, Any]:
    """Copy of ``stored`` with tokens re-pointed (``{"sig:<old>": "<new>", "res:<old>": "<new>"}``)."""
    spec = copy.deepcopy(dict(stored))
    for _path, node in iter_fields(spec):
        if node.get("mode") == "mapping":
            signal_id = (node.get("ref") or {}).get("signal_id")
            if signal_id and f"sig:{signal_id}" in mapping:
                node["ref"] = {"signal_id": mapping[f"sig:{signal_id}"]}
        elif node.get("expr"):
            node["expr"] = R.replace_tokens(node["expr"], mapping)
    strict = spec.get("strict")
    if isinstance(strict, dict):
        for factory in strict.get("factories") or []:
            if not isinstance(factory, dict):
                continue
            for role in ("production_rate_signal_id", "power_signal_id"):
                sid = factory.get(role)
                if sid and f"sig:{sid}" in mapping:
                    factory[role] = mapping[f"sig:{sid}"]
    return spec


# ============================================================================================
# Compilation and evaluation
# ============================================================================================


@dataclass
class CompiledField:
    index: int
    path: str
    node_id: str | None
    mode: str
    value_type: str
    signal_id: str | None = None
    program: R.Program | None = None
    error: R.RuleError | None = None
    round_digits: int | None = None


@dataclass
class CompiledSpec:
    tree: tuple[Any, ...]
    fields: list[CompiledField]
    signal_ids: frozenset[str]
    resource_ids: frozenset[str]
    labels: dict[str, str]
    issues: list[dict[str, Any]] = field(default_factory=list)
    strict: dict[str, Any] | None = None


def compile_spec(stored: Mapping[str, Any]) -> CompiledSpec:
    """Compile a stored spec (tokens only). Never raises: broken fields carry their error."""
    spec, issues = normalize_spec(stored)
    fields: list[CompiledField] = []
    signals: set[str] = set()
    resources: set[str] = set()

    def build(node: dict[str, Any], path: list[str | int]) -> tuple[Any, ...]:
        kind = node["type"]
        if kind == "object":
            return ("obj", tuple((child["key"], build(child, [*path, child["key"]])) for child in node.get("children", [])))
        if kind == "array":
            return ("arr", tuple(build(child, [*path, index]) for index, child in enumerate(node.get("children", []))))
        item = CompiledField(
            len(fields), pointer(path), node.get("id"), node["mode"], node.get("value_type") or "auto", round_digits=node.get("round_digits")
        )
        if node["mode"] == "mapping":
            item.signal_id = (node.get("ref") or {}).get("signal_id")
            if item.signal_id:
                signals.add(item.signal_id)
            else:
                item.error = R.RuleError("BAD_REF", "A mapping field needs a data point.")
        else:
            try:
                item.program = R.compile_rule(node.get("expr") or "")
                signals.update(item.program.signal_ids)
                resources.update(item.program.resource_ids)
            except R.RuleError as err:
                item.error = err
        fields.append(item)
        return ("field", item.index)

    tree = ("obj", tuple((child["key"], build(child, [child["key"]])) for child in spec["root"]["children"]))
    strict_raw = spec.get("strict")
    strict = dict(strict_raw) if isinstance(strict_raw, Mapping) else None
    if isinstance(strict, dict):
        for factory in strict.get("factories") or []:
            for role in ("production_rate_signal_id", "power_signal_id"):
                sid = factory.get(role)
                if sid:
                    signals.add(str(sid).lower())
    return CompiledSpec(tree, fields, frozenset(signals), frozenset(resources), dict(spec.get("labels") or {}), issues, strict)


@dataclass
class BodyContext:
    """Everything an evaluation may read besides the latest values."""

    catalog: R.Catalog | None = None
    lookup: Callable[[str, datetime], R.Sample | None] | None = None
    qualities: Mapping[str, str | None] = field(default_factory=dict)
    capture_coalesce: bool = False


@dataclass
class EvalResult:
    text: str
    body: Any
    errors: list[dict[str, Any]]
    fields: list[dict[str, Any]]
    pending: list[tuple[str, datetime]]
    coalesce_traces: dict[str, R.CoalesceTrace] = field(default_factory=dict)


def cast_value(value: Any, value_type: str) -> Any:
    """Output value of a field (raises :class:`RuleRuntimeError` ``CAST`` on failure)."""
    if value is None:
        return None
    if value_type == "auto":
        if isinstance(value, datetime):
            return R.fmt_ts(value)
        if isinstance(value, float) and not math.isfinite(value):
            raise R.RuleRuntimeError("CAST", "The value is not a finite number.")
        return value
    if value_type == "float":
        return R.to_float(value)
    if value_type == "int":
        return R.to_int(value)
    if value_type == "string":
        return R.to_text(value)
    if value_type == "bool":
        return R.to_bool(value)
    if value_type == "timestamp":
        if isinstance(value, datetime):
            return R.fmt_ts(value)
        if isinstance(value, str):
            parsed = R.as_utc(value)
            if parsed is None:
                raise R.RuleRuntimeError("CAST", f"'{value[:40]}' is not a timestamp.")
            return R.fmt_ts(parsed)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                return R.fmt_ts(datetime.fromtimestamp(float(value) / 1000.0, tz=timezone.utc))
            except (OverflowError, OSError, ValueError):
                raise R.RuleRuntimeError("CAST", "Timestamp out of range.") from None
        raise R.RuleRuntimeError("CAST", f"Cannot convert {R._tname(value)} to a timestamp.")
    if value_type == "json":
        if isinstance(value, str):
            try:
                return json.loads(value)
            except (ValueError, RecursionError):
                raise R.RuleRuntimeError("CAST", "The text is not valid JSON.") from None
        if isinstance(value, datetime):
            return R.fmt_ts(value)
        return value
    raise R.RuleRuntimeError("CAST", f"Unknown value type {value_type}.")


def normalize_number(value: Any) -> Any:
    """Float result without binary noise: 15 significant digits (see FLOAT_SIG_DIGITS)."""
    if isinstance(value, float) and math.isfinite(value) and value != 0.0:
        return float(f"{value:.{FLOAT_SIG_DIGITS}g}")
    return value


def round_number(value: Any, digits: int) -> Any:
    """Field-level "Round digits": numbers rounded half away from zero; other values unchanged."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    if isinstance(value, float) and not math.isfinite(value):
        return value
    rounded = R._round_half_up(value, digits)
    return int(rounded) if isinstance(value, int) else float(rounded)


def dumps_ordered(body: Any) -> str:
    """Exact output text: key order kept, compact, UTF-8 (no ASCII escaping)."""
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _output_json(value: Any) -> str:
    text = dumps_ordered(value)
    if not text.isascii():
        # ensure_ascii=False accepts lone surrogates that cannot reach UTF-8
        # transport or a text column. Reject them before committing filter state.
        text.encode("utf-8")
    return text


def _field_error(item: CompiledField, code: str, message: str) -> dict[str, Any]:
    if not message.isascii():
        message = message.encode("utf-8", errors="replace").decode("utf-8")
    error: dict[str, Any] = {"path": item.path, "code": code, "message": message}
    if item.node_id:
        error["node_id"] = item.node_id
    return error


def evaluate_detailed(
    spec: CompiledSpec | Mapping[str, Any],
    values: Mapping[str, R.Sample | None],
    context: BodyContext | None = None,
    now: datetime | None = None,
    state: R.FilterState | None = None,
    *,
    commit: bool = True,
) -> EvalResult:
    """Evaluate every field once. Runtime problems make that field null and are listed in ``errors``.

    ``values`` maps signal id -> latest valid :class:`~factorix.domain.rules.Sample` (or None).
    When a ``value_at`` lookup is not available yet (``LookupPending`` from ``context.lookup``) the
    field is null and the request is listed in ``pending``; the caller fetches and evaluates again.
    The filter state is committed only when nothing is pending (and ``commit`` is true).
    """
    compiled = spec if isinstance(spec, CompiledSpec) else compile_spec(spec)
    ctx = context or BodyContext()
    moment = R.as_utc(now) or datetime.now(timezone.utc)
    filter_state = state if state is not None else R.FilterState()
    eval_ctx = R.EvalContext(
        now=moment,
        samples=values,
        qualities=ctx.qualities,
        catalog=ctx.catalog,
        lookup=ctx.lookup,
        state=filter_state,
        labels=compiled.labels,
    )
    outputs: list[Any] = [None] * len(compiled.fields)
    errors: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    pending: list[tuple[str, datetime]] = []
    traces: dict[str, R.CoalesceTrace] = {}
    for item in compiled.fields:
        eval_ctx.coalesce_trace = None
        value: Any = None
        error: dict[str, Any] | None = None
        if item.error is not None:
            error = _field_error(item, item.error.code, item.error.message)
        elif item.mode == "mapping":
            assert item.signal_id is not None
            if ctx.catalog is not None and not ctx.catalog.signal_live(item.signal_id):
                label = compiled.labels.get(f"sig:{item.signal_id}")
                error = _field_error(item, "MISSING_REF", R.missing_message(ctx.catalog, "sig", item.signal_id, label))
            else:
                sample = values.get(item.signal_id)
                value = None if sample is None else sample.value
        else:
            assert item.program is not None
            # A latest sample cannot prove value_at() or a stateful filter.
            # Keep the optional trace small, even in a large model.
            if (ctx.capture_coalesce and len(traces) < 16
                    and 0 < len(item.program.signal_ids) <= 8 and not item.program.resource_ids
                    and not item.program.stateful_calls and "coalesce" in item.program.text
                    and "value_at" not in item.program.text):
                eval_ctx.coalesce_trace = R.CoalesceTrace()
            try:
                if not item.program.stateful_calls or all(
                    (sample := values.get(sid)) is not None and sample.value is not None
                    for sid in item.program.signal_ids
                ):
                    value = R.evaluate_rule(item.program, eval_ctx, scope=item.path)
            except R.LookupPending as wait:
                pending.append((wait.signal_id, wait.at))
                value = None
            except R.RuleRuntimeError as exc:
                error = _field_error(item, exc.code, exc.message)
        if error is None:
            try:
                value = cast_value(value, item.value_type)
                if item.mode == "calculated":
                    value = normalize_number(value)
                if item.round_digits is not None:
                    value = round_number(value, item.round_digits)
            except R.RuleRuntimeError as exc:
                error = _field_error(item, exc.code, exc.message)
            except (ValueError, TypeError, OverflowError, RecursionError):
                error = _field_error(item, "CAST", f"Cannot represent this field as {item.value_type}.")
        if error is not None:
            value = None
            errors.append(error)
        trace = eval_ctx.coalesce_trace
        if trace is not None and trace.calls and trace.reads and not error:
            traces[item.path] = trace
        outputs[item.index] = value
        row: dict[str, Any] = {"path": item.path, "value": value, "error": None if error is None else error["message"]}
        if item.node_id:
            row["node_id"] = item.node_id
        rows.append(row)

    def build(node: tuple[Any, ...]) -> Any:
        if node[0] == "obj":
            return {key: build(child) for key, child in node[1]}
        if node[0] == "arr":
            return [build(child) for child in node[1]]
        return outputs[node[1]]

    body = build(compiled.tree)
    try:
        text = _output_json(body)
    except (ValueError, TypeError, OverflowError, RecursionError):
        # Keep the common case to one serialization. A "json" cast may
        # accept nested NaN, infinity or unpaired Unicode escapes. Isolate
        # only the affected leaves, including values that arrived as objects.
        for item, row in zip(compiled.fields, rows, strict=True):
            candidate = outputs[item.index]
            if candidate is None:
                continue
            # Account for the enclosing objects / arrays in the depth check.
            for _ in range(item.path.count("/")):
                candidate = [candidate]
            try:
                _output_json(candidate)
            except (ValueError, TypeError, OverflowError, RecursionError):
                issue = _field_error(item, "CAST", "This field cannot be encoded as finite, UTF-8 JSON.")
                errors.append(issue)
                traces.pop(item.path, None)
                outputs[item.index] = None
                row.update(value=None, error=issue["message"])
        body = build(compiled.tree)
        text = _output_json(body)
    if commit and not pending:
        filter_state.commit()
    else:
        filter_state.discard()
    return EvalResult(text, body, errors, rows, pending, traces if not pending and commit else {})


# ============================================================================================
# Data quality of the fields (R4-DM-08)
# ============================================================================================


@dataclass(frozen=True)
class SignalStatus:
    """Effective status of a source signal (``factorix.domain.signal_state`` codes)."""

    status: str  # GOOD | UNCERTAIN | BAD | STALE | NO_DATA | DISABLED | PAUSED
    reason: str | None = None
    connection_id: str | None = None
    connection_name: str | None = None


# Worst first. "missing" = a referenced signal / resource was deleted or archived.
QUALITY_ORDER = ("missing", "bad", "disabled", "no_data", "paused", "stale", "uncertain", "good")
_QUALITY_RANK = {q: i for i, q in enumerate(QUALITY_ORDER)}
_QUALITY_REASON = {
    "missing": "A referenced data point was deleted or archived.",
    "bad": "The source reports bad quality.",
    "disabled": "The data point is disabled.",
    "no_data": "No value received yet.",
    "paused": "The source connection is paused; the last value is repeated.",
    "stale": "No fresh value from the source; the last value is repeated.",
    "uncertain": "The source reports uncertain quality.",
}


def _worst(qualities: list[str]) -> str:
    return min(qualities, key=lambda q: _QUALITY_RANK.get(q, 0)) if qualities else "good"


def field_qualities(
    compiled: CompiledSpec, states: Mapping[str, SignalStatus], catalog: R.Catalog | None = None
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Per-field data quality and a model summary.

    A mapping field has the quality of its signal; a rule the worst quality of the signals it reads
    (a rule without signal references, e.g. a constant or ``now()``, is ``good``). Rows are in the
    order of ``compiled.fields`` (= the ``fields`` of an evaluation).
    """
    rows: list[dict[str, Any]] = []
    paused: dict[str, str] = {}
    stale: dict[str, str] = {}
    counts: dict[str, int] = {}
    for item in compiled.fields:
        if item.mode == "mapping":
            signal_ids = [item.signal_id] if item.signal_id else []
            resource_ids: list[str] = []
        elif item.program is not None:
            signal_ids = sorted(item.program.signal_ids)
            resource_ids = sorted(item.program.resource_ids)
        else:
            signal_ids, resource_ids = [], []
        found: list[str] = []
        for sid in signal_ids:
            if catalog is not None and not catalog.signal_live(sid):
                found.append("missing")
                continue
            state = states.get(sid)
            quality = (state.status if state else "NO_DATA").lower()
            found.append(quality)
            if state and state.connection_name:
                if quality == "paused":
                    paused[state.connection_id or state.connection_name] = state.connection_name
                elif quality == "stale":
                    stale[state.connection_id or state.connection_name] = state.connection_name
        if catalog is not None and any(not catalog.resource_live(rid) for rid in resource_ids):
            found.append("missing")
        if item.mode == "mapping" and not item.signal_id:
            found.append("no_data")  # not mapped yet
        quality = _worst(found)
        counts[quality] = counts.get(quality, 0) + 1
        row: dict[str, Any] = {"path": item.path, "quality": quality}
        if item.node_id:
            row["node_id"] = item.node_id
        if quality != "good":
            row["reason"] = _QUALITY_REASON.get(quality)
        rows.append(row)
    overall = _worst(list(counts))
    summary = {
        "status": overall,
        "counts": counts,
        "affected_fields": sum(n for q, n in counts.items() if q != "good"),
        "paused_sources": sorted(paused.values(), key=str.lower),
        "stale_sources": sorted(stale.values(), key=str.lower),
    }
    return rows, summary


def evaluate(
    spec: CompiledSpec | Mapping[str, Any],
    values: Mapping[str, R.Sample | None],
    context: BodyContext | None = None,
    now: datetime | None = None,
    state: R.FilterState | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Pure evaluation: ``(ordered_json_text, errors)``."""
    result = evaluate_detailed(spec, values, context, now, state)
    return result.text, result.errors
