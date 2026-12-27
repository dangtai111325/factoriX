"""Bounded private coalesce decisions in state and receipts, separate from snapshots and public results."""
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


def receipt_outcomes(row, body, catalog, samples):
    """Private, bounded decisions on existing receipts. Leave output, digest and state unchanged."""
    from factorix.modules.storage_bindings import extract_field

    outcomes = dict(row["field_outcomes"])
    remaining = 2048
    for path, proof in row["input_metadata"].items():
        if path not in outcomes:
            continue
        inputs = []
        for item in proof["inputs"]:
            info = catalog.signal(item["id"])
            if not info or not info.revision:
                break
            sample = samples.get(item["id"])
            epoch = getattr(sample, "origin_epoch", None) if item["origin"] else None
            if item["origin"] and not epoch:
                break
            inputs.append({**item, "revision": info.revision, "origin_epoch": epoch})
        if not inputs or len(inputs) != len(proof["inputs"]):
            continue
        found, value = extract_field(body, path)
        # Follow the inspector's latest-value rule. A withheld result cannot
        # be revealed by a zero marker, even though its fallback decision is known.
        zero = outcomes[path].get("quality") == "GOOD" and found and type(value) in (int, float) and value == 0
        extra = {"inspector_v1": {**proof, "inputs": inputs, "zero": zero}}
        cost = len(json.dumps(extra)) + 2
        if cost <= remaining:
            outcomes[path] = {**outcomes[path], **extra}
            remaining -= cost
    return outcomes


async def recent_decisions(session, tenant, node, row, model, visible, dependencies):
    """Only the five immediately preceding receipts. Never fill holes from old revisions."""
    from factorix.modules.common import fetch_all

    if not visible or set(visible) != dependencies or any(not r.get("revision") for r in visible.values()):
        return []
    rows = await fetch_all(session, """
        SELECT sampled_at, evaluation_id, field_outcomes -> CAST(:path AS text) -> 'inspector_v1' AS proof
        FROM (
            SELECT * FROM integration_model_receipts WHERE tenant_id=:tenant AND model_id=:mid
              AND sampled_at<:at ORDER BY sampled_at DESC LIMIT 5
        ) r WHERE schema_revision=:rev AND evaluation_epoch=:epoch
        ORDER BY sampled_at DESC
    """, dict(tenant=tenant, mid=row["model_id"], at=model["sampled_at"], path=row["field_path"],
              rev=row["revision"], epoch=model["epoch"]))
    origins = [s["origin_id"] for s in visible.values() if s["replica"]]
    epochs = {}
    if origins and rows:
        found = await fetch_all(session, """
            SELECT f.origin_installation_id, COALESCE(e.current_epoch,1) AS epoch
            FROM fleet_installations f LEFT JOIN replica_origin_epochs e
              ON e.tenant_id=f.tenant_id AND e.origin_installation_id=f.origin_installation_id
              AND e.origin_tenant_id=f.origin_tenant_id
            WHERE f.tenant_id=:tid AND f.origin_installation_id=ANY(CAST(:origins AS uuid[]))
              AND f.enrollment_state='CONFIRMED' AND f.revoked_at IS NULL
        """, dict(tid=tenant, origins=origins))
        epochs = {str(item["origin_installation_id"]): item["epoch"] for item in found}
    history = []
    for entry in rows:
        proof = entry["proof"]
        if not isinstance(proof, dict) or not proof.get("inputs"):
            continue
        if any(visible.get(i["id"], {}).get("revision") != i["revision"]
               or (i["origin"] and epochs.get(i["origin"]) != i["origin_epoch"]) for i in proof["inputs"]):
            continue
        explanation = explain_coalesce({"coalesce": proof}, visible, dependencies, node=node)
        if explanation:
            history.append(dict(explanation, evaluated_at=entry["sampled_at"], evaluation_id=entry["evaluation_id"],
                                schema_revision=row["revision"], zero=proof["zero"]))
    return history
