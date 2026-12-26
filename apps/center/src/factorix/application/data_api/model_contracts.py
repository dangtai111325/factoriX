"""Public Model metadata and projection of one already-committed evaluation."""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from typing import Literal

from pydantic import Field

from factorix.application.data_api.contracts_v1 import Contract, Coverage, Id, Timestamp, Value
from factorix.domain.quality import ensure_utc
from factorix.modules.storage_bindings import extract_field, split_field_path


class ModelSummary(Contract):
    id: Id
    origin_id: Id
    source_id: Id
    name: str
    revision: int = Field(ge=0)
    state: str


class ModelField(Contract):
    point_id: Id
    field_id: Id
    field_path: str
    data_type: str
    unit: str | None
    schema_revision: int


class ModelSchema(Contract):
    model_id: Id
    revision: int
    fields: list[ModelField]


class ModelEvaluation(Contract):
    model_id: Id
    revision: int
    evaluation_id: Id | None
    evaluated_at: Timestamp | None
    status: Literal["NO_DATA", "VALID", "INCOMPLETE", "STALE"]
    coverage: Coverage | None
    data: Value
    field_status: dict[str, Literal["NO_DATA", "VALID", "INCOMPLETE", "STALE"]]
    reason: str | None


def _body(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _place(data, body, path, value):
    """Retain the actual container type; never copy siblings or keys from an unapproved subtree."""
    parts = split_field_path(path)
    node, original = data, body
    for index, part in enumerate(parts):
        key = int(part) if isinstance(original, list) else part
        if isinstance(node, list):
            if not isinstance(key, int) or key < 0 or key >= len(original):
                return
            node.extend([None] * max(0, key + 1 - len(node)))
        if index == len(parts)-1:
            node[key] = value
            return
        original = original[key]
        child = node[key] if isinstance(node, list) else node.get(key)
        if child is None:
            child = [] if isinstance(original, list) else {}
            node[key] = child
        node = child


def scalar_result(data_type: str, value) -> bool:
    if data_type in {"bool", "boolean"}:
        return type(value) is bool
    if data_type in {"integer", "int32", "int64"}:
        return type(value) is int
    return data_type in {"number", "float32", "float64"} and type(value) in {int, float} and (
        type(value) is int or math.isfinite(value)
    )


def field_outcomes(qualities, errors, source_times):
    """Freeze the evaluator's per-field state without diagnostic text or input identities."""
    reasons = {str(e.get("path", "")).removeprefix("/"): e.get("code") for e in errors}
    return {
        path: {"quality": quality, "reason": reasons.get(path),
               "source_time": source_times[path].isoformat() if path in source_times else None}
        for path, (quality, _) in qualities.items()
    }


def project_evaluation(model: ModelSummary, fields: list[ModelField], state: dict | None, *,
                       epoch: int, now: datetime, stale_after_ms: int, expose_coverage: bool,
                       aggregate_paths: frozenset[str] = frozenset()) -> ModelEvaluation:
    status = {f.field_path: "NO_DATA" for f in fields}
    result = ModelEvaluation(model_id=model.id, revision=model.revision, evaluation_id=None, evaluated_at=None,
                             status="NO_DATA", coverage=None, data={}, field_status=status, reason="NO_EVALUATION")
    if (not state or not state.get("evaluation_id") or state.get("schema_revision") != model.revision
            or state.get("evaluation_epoch") != epoch or not isinstance(state.get("sampled_at"), datetime)):
        return result
    observed = ensure_utc(state["sampled_at"])
    now = ensure_utc(now)
    age = now-observed
    stale = age < timedelta(0) or age > timedelta(milliseconds=stale_after_ms) or model.state != "RUNNING"
    body = _body(state.get("body_text"))
    outcomes = state.get("field_outcomes") or {}
    if not isinstance(outcomes, dict):
        return result
    data = {}
    reasons = []
    for field in fields:
        path = field.field_path
        found, value = extract_field(body, path)
        outcome = outcomes.get(path) or {}
        quality = outcome.get("quality")
        if path in aggregate_paths and not scalar_result(field.data_type, value):
            quality = "BAD"
        if not found or quality != "GOOD":
            status[path] = "INCOMPLETE"
            code=outcome.get("reason")
            if path not in aggregate_paths and code in {"MISSING","UNAUTHORIZED","INACTIVE","QUALITY_NOT_GOOD","UNIT_MISMATCH",
                    "INVALID_VALUE","CLOCK_MISSING","CLOCK_INCOMPARABLE","CLOCK_FUTURE","AGE_EXCEEDED","TIME_SKEW","INVALID_DENOMINATOR"}:
                reasons.append(code)
            if found:
                _place(data, body, path, None)
        else:
            status[path] = "STALE" if stale else "VALID"
            _place(data, body, path, value)
    coverage = None
    raw_coverage = body.get("coverage")
    if expose_coverage and isinstance(raw_coverage, str):
        parts = raw_coverage.split("/")
        if len(parts) == 2 and all(p.isascii() and p.isdigit() and len(p) <= 9 for p in parts):
            available, required = map(int, parts)
            if available <= required:
                coverage = Coverage(available=available, required=required)
    overall = "INCOMPLETE" if "INCOMPLETE" in status.values() else ("STALE" if stale else "VALID")
    reason = {"INCOMPLETE": reasons[0] if reasons and not aggregate_paths else "FIELD_INCOMPLETE", "STALE": "EVALUATION_STALE"}.get(overall)
    return ModelEvaluation(model_id=model.id, revision=model.revision, evaluation_id=str(state["evaluation_id"]),
                           evaluated_at=observed, status=overall, coverage=coverage, data=data,
                           field_status=status, reason=reason)


def replica_evaluation(rows, samples):
    """Assemble only fields with the same current evaluation and grant generation."""
    from factorix.modules.storage_bindings import split_field_path

    permitted = {r["point_id"]:r for r in rows}
    visible = [s for s in samples if (r:=permitted.get(s["point_id"])) and
               (s["trust_id"],s["consent_revision"],s["schema_revision"],s["epoch"]) ==
               (r["trust_id"],r["consent_revision"],r["version"],r["epoch"])]
    if not visible:
        return None
    newest = max(s["sampled_at"] for s in visible)
    latest = [s for s in visible if s["sampled_at"]==newest]
    if len({s["evaluation_id"] for s in latest})!=1:
        return None
    data,outcomes={},{}
    for sample in latest:
        path=permitted[sample["point_id"]]["field_path"]
        parts=split_field_path(path)
        payload=sample["value_json"] or {}
        levels=payload.get("array_levels",[])
        if not parts or len(parts)!=len(levels) or levels[0] is not False:
            continue
        node=data
        for pos,part in enumerate(parts):
            if bool(levels[pos])!=isinstance(node,list):
                break
            if isinstance(node,list):
                if not part.isascii() or not part.isdigit() or len(part)>4 or int(part)>=4096:
                    break
                key=int(part)
                node.extend([None]*max(0,key+1-len(node)))
            else:
                key=part
            if pos==len(parts)-1:
                node[key]=payload.get("value")
                outcomes[path]={"quality":sample["quality"]}
                break
            existing=node[key] if isinstance(node,list) else node.get(key)
            if existing is None:
                existing=[] if levels[pos+1] else {}
                node[key]=existing
            if not isinstance(existing,(list,dict)):
                break
            node=existing
    head=latest[0]
    return {"body_text":data,"field_outcomes":outcomes,"sampled_at":newest,"evaluation_id":head["evaluation_id"],
            "evaluation_epoch":head["epoch"],"schema_revision":head["schema_revision"],"clock_bound":head["clock_bound"]}
