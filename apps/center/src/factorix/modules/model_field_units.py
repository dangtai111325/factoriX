"""Strict summary units for application readers of the 0040 field index.

The historical index can have a NULL unit on an explicit field or a fixed
ratio unit on a generated field. The evaluator always owns these three
top-level values, including when a model also declares the same paths.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from factorix.domain import strict_model as SM


# Match ModelEngine's compatibility defaults for old specifications only.
# New specifications are required to provide all three units.
_AGGREGATES = {
    "total_production_rate": ("production_unit", SM.PRODUCTION_RATE_UNIT),
    "total_power": ("power_unit", SM.POWER_UNIT),
    "specific_energy_rate": ("specific_energy_unit", SM.SPECIFIC_ENERGY_UNIT),
}


def strict_units(spec: Mapping[str, Any]) -> dict[str, str]:
    strict = spec.get("strict")
    if not isinstance(strict, Mapping) or strict.get("mode") != "multi_edge_summary":
        return {}
    return {path: str(strict.get(key) or fallback) for path, (key, fallback) in _AGGREGATES.items()}


def _local_unit_sql(owner: str) -> str:
    """Build constant SQL at import time. Both aliases are fixed in the callers.

    i is the local integration_model_fields row. Each owner is joined on
    tenant, model ID and schema revision. Never apply a local spec to a replica.
    """
    if owner not in {"g", "o"}:
        raise ValueError("Unknown model owner alias")
    strict = f"{owner}.spec_json->'strict'"
    cases = " ".join(
        f"WHEN '{path}' THEN COALESCE(NULLIF({strict}->>'{key}', ''), '{fallback}')"
        for path, (key, fallback) in _AGGREGATES.items()
    )
    paths = ", ".join(f"'{path}'" for path in _AGGREGATES)
    return (
        f"CASE WHEN NOT i.replica AND i.field_path IN ({paths}) "
        f"AND {strict}->>'mode' = 'multi_edge_summary' "
        f"THEN CASE i.field_path {cases} END ELSE i.unit END"
    )


LOCAL_FIELD_UNIT = _local_unit_sql("g")
EXPORT_FIELD_UNIT = _local_unit_sql("o")
