"""Deterministic owner alarm state machine shared with preview. No wall-clock reads or writes."""

from datetime import datetime, timedelta

from .contracts import Preview, RuleDraft, Sample


def evidence(rule: RuleDraft, sample: Sample, active: bool) -> bool | None:
    """True means the pending edge still holds; None means no continuous evidence."""
    condition = rule.condition
    if condition == "BAD_QUALITY":
        if sample.quality == "UNKNOWN":
            return None
        abnormal = sample.quality in {"BAD", "UNCERTAIN"}
    elif condition == "STALE":
        if sample.freshness in {"UNKNOWN", "NO_DATA"}:
            return None
        abnormal = sample.freshness == "STALE"
    elif condition in {"CONNECTION_LOST", "EDGE_OFFLINE", "MODEL_INVALID"}:
        if sample.value in {None, "UNKNOWN", "NO_DATA"}:
            return None
        abnormal = sample.value in {"INCOMPLETE", "INVALID", "LOST", "OFFLINE", "DOWN", "UNHEALTHY"}
    else:
        if sample.quality != "GOOD" or sample.freshness != "FRESH" or sample.value is None:
            return None
        if condition in {"BOOLEAN", "STATE"}:
            if type(sample.value) is not type(rule.threshold):
                return None
            abnormal = sample.value == rule.threshold
        else:
            if type(sample.value) not in {int, float}:
                return None
            high = condition.startswith("HIGH")
            threshold = rule.threshold
            if active:
                clear = rule.clear_threshold
                if clear is None:
                    clear = threshold - (rule.deadband or 0) if high else threshold + (rule.deadband or 0)
                return sample.value < clear if high else sample.value > clear
            return sample.value > threshold if high else sample.value < threshold
    return not abnormal if active else abnormal


def advance(rule: RuleDraft, state: dict, sample: Sample, *, active: bool, continuous=True):
    condition = evidence(rule, sample, active)
    next_state = {"last_at": sample.at.isoformat(), "known": condition is not None}
    if not condition:
        return next_state, None
    action = "CLEAR" if active else "ACTIVATE"
    since = sample.at
    if continuous and state.get("pending") == action and state.get("since"):
        candidate = datetime.fromisoformat(state["since"])
        if candidate <= sample.at:
            since = candidate
    delay = rule.clear_delay_ms if active else rule.activation_delay_ms
    if sample.at - since >= timedelta(milliseconds=delay):
        return next_state, action
    return {**next_state, "since": since.isoformat(), "pending": action}, None


def preview(request: Preview):
    state = {}
    active = False
    events = []
    for sample in request.samples:
        state, action = advance(request.rule, state, sample, active=active)
        if action:
            active = action == "ACTIVATE"
            events.append({"transition": action, "at": sample.at})
    phase = "UNKNOWN" if not state["known"] else ("ACTIVE" if active else "NORMAL")
    return {"transitions": events, "state": state.get("pending", "") + "_PENDING" if state.get("pending") else phase}
