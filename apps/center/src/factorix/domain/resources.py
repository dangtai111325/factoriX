"""Typed resource graph invariants: codes, cycles, temporal installation, attributes, paths."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

HIERARCHY_RELATIONS = frozenset({"CONTAINS", "PART_OF"})
REFERENCE_RELATION = "REFERENCES"

ATTRIBUTE_TYPES = frozenset({"text", "number", "boolean", "date", "enum"})
ATTRIBUTE_KEY_MAX = 64
ATTRIBUTE_UNIT_MAX = 32
ATTRIBUTE_ENUM_MAX = 100
ATTRIBUTE_VALUE_MAX = 4000

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Attribute keys that describe technical / secret material. They are never copied by a clone and
# cannot be inherited down the asset tree (plan 6.5: no credentials, permissions or PLC addresses).
_SENSITIVE_TOKENS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "token",
        "credential",
        "credentials",
        "authorization",
        "cookie",
        "certificate",
        "endpoint",
        "host",
        "hostname",
        "port",
        "plc",
        "ip",
        "url",
        "uri",
        "connection",
        "connectionstring",
        "binding",
        "address",
    }
)
_SENSITIVE_PAIRS = frozenset(
    {
        ("api", "key"),
        ("apikey",),
        ("private", "key"),
        ("encryption", "key"),
        ("access", "key"),
        ("secret", "key"),
        ("plc", "address"),
        ("node", "id"),
        ("connection", "string"),
        ("data", "key"),
    }
)


class ResourceInvariantError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def validate_code(code: str) -> str:
    cleaned = code.strip()
    if not CODE_RE.fullmatch(cleaned):
        raise ResourceInvariantError("INVALID_CODE", "Invalid resource code.")
    return cleaned


@dataclass(frozen=True, slots=True)
class RelationEdge:
    from_id: UUID
    to_id: UUID
    relation_code: str
    valid_from: datetime
    valid_to: datetime | None


def assert_no_cycle(edges: list[tuple[UUID, UUID]], start: UUID, proposed_parent: UUID) -> None:
    """Reject a CONTAINS edge that would make `proposed_parent` an ancestor loop.

    `edges` are existing child -> parent pairs. Adding child=start, parent=proposed_parent.
    """
    if start == proposed_parent:
        raise ResourceInvariantError("CYCLE", "A resource cannot be linked to itself.")
    parent_of: dict[UUID, list[UUID]] = {}
    for child, parent in edges:
        parent_of.setdefault(child, []).append(parent)
    parent_of.setdefault(start, []).append(proposed_parent)
    seen: set[UUID] = set()
    stack = [start]

    while stack:
        node = stack.pop()
        if node in seen:
            continue
        seen.add(node)
        for parent in parent_of.get(node, []):
            if parent == start:
                raise ResourceInvariantError("CYCLE", "This relationship would create a cycle.")
            stack.append(parent)


def overlaps(a_from: datetime, a_to: datetime | None, b_from: datetime, b_to: datetime | None) -> bool:
    a_end = a_to or datetime.max.replace(tzinfo=a_from.tzinfo)
    b_end = b_to or datetime.max.replace(tzinfo=b_from.tzinfo)
    return a_from < b_end and b_from < a_end


def assert_single_installation(
    existing: list[tuple[datetime, datetime | None]],
    valid_from: datetime,
    valid_to: datetime | None,
) -> None:
    for start, end in existing:
        if overlaps(start, end, valid_from, valid_to):
            raise ResourceInvariantError(
                "INSTALLATION_OVERLAP",
                "An installation position is already active during this time window.",
            )


def close_and_open(
    previous_open: datetime | None,
    at: datetime,
) -> tuple[datetime, datetime]:
    """Close the previous INSTALLED_AT at T and open the next from T."""
    if previous_open is not None and at < previous_open:
        raise ResourceInvariantError("TEMPORAL_ORDER", "The replacement time must be after the current installation time.")
    return at, at


# ------------------------------------------------------------------------------------------------
# Primary paths
# ------------------------------------------------------------------------------------------------


def join_path_code(parent_path: str | None, code: str) -> str:
    """Join a parent path and a child code; top-level resources use their code alone."""
    parent = str(parent_path or "").strip("/")
    return f"{parent}/{code}" if parent else code


def rewrite_descendant_path(path_code: str, old_root_path: str, new_root_path: str) -> str | None:
    """Return the path after replacing `old_root_path` prefix with `new_root_path`; None if unrelated."""
    old_root = str(old_root_path or "").strip("/")
    new_root = str(new_root_path or "").strip("/")
    candidate = str(path_code or "").strip("/")
    if not old_root or not new_root:
        return None
    if candidate == old_root:
        return new_root
    prefix = f"{old_root}/"
    if candidate.startswith(prefix):
        return f"{new_root}/{candidate[len(prefix):]}"
    return None


# ------------------------------------------------------------------------------------------------
# Typed attributes and inheritance
# ------------------------------------------------------------------------------------------------


def _key_tokens(key: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(key or "").strip())
    return [token for token in re.split(r"[^a-z0-9]+", spaced.lower()) if token]


def is_sensitive_attribute_key(key: str) -> bool:
    """True for technical / secret-bearing attribute keys (never inherited or cloned)."""
    tokens = _key_tokens(key)
    if any(token in _SENSITIVE_TOKENS for token in tokens):
        return True
    for index in range(len(tokens)):
        if (tokens[index],) in _SENSITIVE_PAIRS:
            return True
        if index + 1 < len(tokens) and (tokens[index], tokens[index + 1]) in _SENSITIVE_PAIRS:
            return True
    return False


def validate_attribute_key(key: str) -> str:
    cleaned = str(key or "").strip()
    if not cleaned:
        raise ResourceInvariantError("INVALID_ATTRIBUTE_KEY", "Attribute key is required.")
    if len(cleaned) > ATTRIBUTE_KEY_MAX:
        raise ResourceInvariantError("INVALID_ATTRIBUTE_KEY", f"Attribute keys are limited to {ATTRIBUTE_KEY_MAX} characters.")
    if cleaned.startswith("_"):
        raise ResourceInvariantError("INVALID_ATTRIBUTE_KEY", "Attribute keys cannot start with '_'.")
    if re.search(r"[\x00-\x1f\x7f]", cleaned):
        raise ResourceInvariantError("INVALID_ATTRIBUTE_KEY", "Attribute keys cannot contain control characters.")
    return cleaned


def normalize_attribute_type(attr_type: str) -> str:
    value = str(attr_type or "").strip().lower()
    if value not in ATTRIBUTE_TYPES:
        allowed = ", ".join(sorted(ATTRIBUTE_TYPES))
        raise ResourceInvariantError("INVALID_ATTRIBUTE_TYPE", f"Attribute type must be one of: {allowed}.")
    return value


def normalize_attribute_options(attr_type: str, options: Sequence[Any] | None) -> list[str] | None:
    if attr_type != "enum":
        return None
    raw = list(options or [])
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw:
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        cleaned.append(text)
        if len(cleaned) > ATTRIBUTE_ENUM_MAX:
            raise ResourceInvariantError("INVALID_ENUM_OPTIONS", f"Enum attributes support at most {ATTRIBUTE_ENUM_MAX} options.")
    if not cleaned:
        raise ResourceInvariantError("INVALID_ENUM_OPTIONS", "Enum attributes require at least one option.")
    return cleaned


def normalize_attribute_unit(unit: str | None) -> str | None:
    if unit is None:
        return None
    cleaned = str(unit).strip()
    if not cleaned:
        return None
    if len(cleaned) > ATTRIBUTE_UNIT_MAX:
        raise ResourceInvariantError("INVALID_ATTRIBUTE_UNIT", f"Attribute units are limited to {ATTRIBUTE_UNIT_MAX} characters.")
    if re.search(r"[\x00-\x1f\x7f]", cleaned):
        raise ResourceInvariantError("INVALID_ATTRIBUTE_UNIT", "Attribute units cannot contain control characters.")
    return cleaned


def validate_attribute_value(attr_type: str, value: Any, options: Sequence[str] | None = None, *, key: str = "") -> Any:
    """Validate a typed attribute value without coercing numbers/booleans to strings."""
    normalized_type = normalize_attribute_type(attr_type)
    label = f" '{key}'" if key else ""
    if normalized_type == "text":
        if not isinstance(value, str):
            raise ResourceInvariantError("INVALID_ATTRIBUTE_VALUE", f"Attribute{label} expects text.")
        if len(value) > ATTRIBUTE_VALUE_MAX:
            raise ResourceInvariantError("INVALID_ATTRIBUTE_VALUE", f"Attribute{label} is too long (max {ATTRIBUTE_VALUE_MAX}).")
        return value
    if normalized_type == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ResourceInvariantError("INVALID_ATTRIBUTE_VALUE", f"Attribute{label} expects a number.")
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            raise ResourceInvariantError("INVALID_ATTRIBUTE_VALUE", f"Attribute{label} must be a finite number.")
        return value
    if normalized_type == "boolean":
        if not isinstance(value, bool):
            raise ResourceInvariantError("INVALID_ATTRIBUTE_VALUE", f"Attribute{label} expects true or false.")
        return value
    if normalized_type == "date":
        if not isinstance(value, str) or not _DATE_RE.fullmatch(value.strip()):
            raise ResourceInvariantError("INVALID_ATTRIBUTE_VALUE", f"Attribute{label} expects a date in YYYY-MM-DD format.")
        cleaned = value.strip()
        try:
            date.fromisoformat(cleaned)
        except ValueError as exc:
            raise ResourceInvariantError("INVALID_ATTRIBUTE_VALUE", f"Attribute{label} is not a valid date.") from exc
        return cleaned
    allowed = normalize_attribute_options(normalized_type, options)
    if not isinstance(value, str) or value not in (allowed or []):
        raise ResourceInvariantError("INVALID_ATTRIBUTE_VALUE", f"Attribute{label} must be one of its enum options.")
    return value


def infer_attribute_type(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    return "text"


def normalize_attribute_record(
    key: str,
    attr_type: str,
    *,
    value: Any = None,
    inherit: bool = True,
    unit: str | None = None,
    options: Sequence[Any] | None = None,
    reset_to_inherited: bool = False,
) -> dict[str, Any]:
    """Normalize one typed attribute definition. A missing value means inherited / unset."""
    cleaned_key = validate_attribute_key(key)
    normalized_type = normalize_attribute_type(attr_type)
    if inherit and is_sensitive_attribute_key(cleaned_key):
        raise ResourceInvariantError(
            "NON_INHERITABLE_ATTRIBUTE",
            f"Attribute '{cleaned_key}' is technical or sensitive and cannot be inherited.",
        )
    normalized_unit = normalize_attribute_unit(unit)
    normalized_options = normalize_attribute_options(normalized_type, options)
    record: dict[str, Any] = {"type": normalized_type, "inherit": bool(inherit)}
    if normalized_unit is not None:
        record["unit"] = normalized_unit
    if normalized_options is not None:
        record["options"] = normalized_options
    if not reset_to_inherited and value is not None:
        record["value"] = validate_attribute_value(normalized_type, value, normalized_options, key=cleaned_key)
    return record


def _properties_of(resource: Mapping[str, Any]) -> dict[str, Any]:
    raw = resource.get("properties")
    if isinstance(raw, Mapping):
        return dict(raw)
    raw = resource.get("properties_json")
    if isinstance(raw, Mapping):
        return dict(raw)
    return {}


def extract_local_attributes(resource: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Own attribute definitions/value overrides of one resource (typed store plus legacy top-level)."""
    props = _properties_of(resource)
    typed = props.get("_attributes") if isinstance(props.get("_attributes"), Mapping) else {}
    local: dict[str, dict[str, Any]] = {}
    for key, value in props.items():
        name = str(key)
        if name.startswith("_"):
            continue
        inferred = infer_attribute_type(value)
        if inferred == "text" and not isinstance(value, str):
            # Preserve legacy scalar JSON in a readable text form instead of crashing the editor.
            value = str(value)
        local[name] = {
            "key": name,
            "type": inferred,
            "value": value,
            "inherit": False,
            "unit": None,
            "options": None,
            "legacy": True,
            "has_value": True,
        }
    for key, raw in typed.items():
        if not isinstance(raw, Mapping):
            continue
        name = str(key)
        raw_type = str(raw.get("type") or "text").strip().lower()
        attr_type = raw_type if raw_type in ATTRIBUTE_TYPES else "text"
        has_value = "value" in raw and raw.get("value") is not None
        value = raw.get("value") if has_value else None
        options = raw.get("options")
        local[name] = {
            "key": name,
            "type": attr_type,
            "value": value,
            "inherit": bool(raw.get("inherit", True)),
            "unit": raw.get("unit"),
            "options": list(options) if isinstance(options, (list, tuple)) else None,
            "legacy": False,
            "has_value": has_value,
        }
    return local


def resolve_effective_attributes(chain: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Resolve effective typed attributes along a primary-parent chain.

    ``chain`` is ordered nearest-first: [target, parent, grandparent, ...]. Inheritance follows the
    primary parent only (never REFERENCES), is computed on read (never duplicated into the DB), and
    sensitive keys are never inherited.
    """
    if not chain:
        return []
    target = chain[0]
    target_local = extract_local_attributes(target)
    ancestor_locals = [extract_local_attributes(node) for node in chain[1:]]

    def find_inherited(key: str) -> tuple[dict[str, Any], Mapping[str, Any]] | None:
        if is_sensitive_attribute_key(key):
            return None
        for index, node_local in enumerate(ancestor_locals):
            entry = node_local.get(key)
            if entry is None:
                continue
            if not entry.get("inherit"):
                return None
            if entry.get("has_value"):
                return entry, chain[index + 1]
        return None

    keys: set[str] = set(target_local)
    for node_local in ancestor_locals:
        for key, entry in node_local.items():
            if entry.get("inherit") and entry.get("has_value") and not is_sensitive_attribute_key(key):
                keys.add(key)

    result: list[dict[str, Any]] = []
    for key in sorted(keys):
        own = target_local.get(key)
        inherited = find_inherited(key)
        inherited_value = inherited[0].get("value") if inherited else None
        inherited_meta = inherited[0] if inherited else None
        inherited_node = inherited[1] if inherited else None

        own_has_value = bool(own and own.get("has_value"))
        if own_has_value:
            effective_value = own.get("value")
            type_source = own
            source_node = target
            inherited_flag = False
            local_flag = True
            overridden = inherited_meta is not None
            has_value = True
        elif own and not own.get("inherit"):
            effective_value = None
            type_source = own
            source_node = target
            inherited_flag = False
            local_flag = False
            overridden = False
            has_value = False
        elif inherited_meta is not None and inherited_node is not None:
            effective_value = inherited_value
            type_source = inherited_meta
            source_node = inherited_node
            inherited_flag = True
            local_flag = False
            overridden = False
            has_value = True
        else:
            effective_value = None
            type_source = own or {"type": "text", "unit": None, "options": None, "inherit": True}
            source_node = target
            inherited_flag = False
            local_flag = False
            overridden = False
            has_value = False

        result.append(
            {
                "key": key,
                "type": type_source.get("type") or "text",
                "value": effective_value,
                "unit": type_source.get("unit"),
                "options": type_source.get("options"),
                "inherit": bool(own.get("inherit")) if own is not None else True,
                "defined_locally": own is not None,
                "local": local_flag,
                "inherited": inherited_flag,
                "overridden": overridden,
                "has_value": has_value,
                "legacy": bool(own.get("legacy")) if own is not None else False,
                "source_resource_id": str(source_node.get("id")) if source_node.get("id") is not None else None,
                "source_resource_name": str(source_node.get("name") or ""),
                "inherited_value": inherited_value,
                "inherited_from_id": str(inherited_node.get("id")) if inherited_node and inherited_node.get("id") is not None else None,
                "inherited_from_name": str(inherited_node.get("name") or "") if inherited_node else None,
            }
        )
    return result
