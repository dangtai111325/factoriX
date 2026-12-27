"""Bounded coalesce decisions in local model state, separate from snapshots and public results."""
from __future__ import annotations

import json
from typing import Any

from factorix.domain import rules as R


def latest_input_metadata(traces, samples, qualities, catalog) -> dict[str, dict[str, Any]]:
    """Only labels' lookup keys, units, timestamps and status. Never duplicate input values."""
    result = {}
    budget = 8192
    for path, trace in traces.items():
        inputs = []
        for sid in sorted(trace.reads):
            info = catalog.signal(sid)
            if info is None or not info.active:
                break
            sample = samples.get(sid)
            stamp = R.as_utc(sample.ts) if sample is not None else None
            inputs.append({
                "id": sid,
                "origin": info.origin_installation_id,
                "asset": info.resource_id,
                "unit": info.unit,
                "quality": qualities.get(sid) or (sample.quality if sample is not None else None) or "NO_DATA",
                "sample_at": stamp.isoformat() if stamp is not None else None,
                "received_time_used": sample is not None and sample.source_time is None and stamp is not None,
                "availability": "MISSING" if sample is None else "NULL" if sample.value is None else "PRESENT",
            })
        if not inputs or len(inputs) != len(trace.reads):
            continue
        proof = {"calls": trace.calls, "fallbacks": trace.fallbacks, "unresolved": trace.unresolved, "inputs": inputs}
        budget -= len(json.dumps(proof)) + 20
        if budget < 0:
            break
        result[path.removeprefix("/")] = proof
    return result


def latest_outcomes(row):
    """Attach metadata only to this evaluation's latest state. Leave the receipt unchanged."""
    original = row.get("field_outcomes")
    traces = row.get("input_metadata")
    if not original or not traces:
        return original
    return {
        path: {**field, "coalesce": traces[path]} if path in traces else field
        for path, field in original.items()
    }


def display_expression(expression, visible):
    """Render token references only, without rewriting quoted literal text."""
    if not expression:
        return None
    parts = []
    for part in R.scan(expression).parts:
        if isinstance(part, str):
            parts.append(part)
        elif isinstance(part, R.TokenRef) and part.kind == "sig" and part.id in visible:
            source = visible[part.id]
            name = source.get("label") or source.get("key")
            if not name:
                return None
            origin = source.get("origin_label")
            path = source.get("asset_path") or []
            parts.append("[" + " · ".join(str(x) for x in (origin, path[-1] if path else None, name) if x) + "]")
        else:
            return None
    return "".join(parts)


def explain_coalesce(outcome, visible, dependencies, *, node):
    """Fail closed if a dependency disappeared or changed origin, asset or engineering unit."""
    proof = outcome.get("coalesce")
    if not isinstance(proof, dict) or not proof.get("inputs") or set(visible) != dependencies:
        return None
    result = []
    for item in proof["inputs"]:
        sid = item["id"]
        source = visible.get(sid)
        origin = item["origin"]
        if (not source or source.get("kind") != "signal" or str(source["point_id"]) != sid
                or bool(source["replica"]) != bool(origin) or str(source["origin_id"]) != (origin or str(node))
                or str(source["resource_id"]).lower() != item["asset"] or source.get("unit") != item["unit"]):
            return None
        result.append({
            "point_id": sid,
            "label": source["label"] or source["key"],
            "key": source["key"],
            "origin_label": source["origin_label"],
            "asset_path": source.get("asset_path") or [],
            "quality": item["quality"],
            "sample_at": item["sample_at"],
            "received_time_used": item["received_time_used"],
            "unit": item["unit"],
            "availability": item["availability"],
        })
    return {
        "evidence": "COALESCE_METADATA",
        "decisions": {key: proof[key] for key in ("calls", "fallbacks", "unresolved")},
        "observations": result,
    }
