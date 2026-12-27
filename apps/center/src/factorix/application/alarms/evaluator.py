"""Deterministic owner alarm state machine shared with preview. No wall-clock reads or writes."""

from datetime import datetime, timedelta

from .contracts import Preview, RuleDraft, Sample

# The owner checks its generation separately. Both owner and Preview require
# actual intermediate evaluations to carry a timer over a longer interval.
MAX_CONTINUITY_GAP = timedelta(seconds=3)


def clear_threshold(rule: RuleDraft):
    if rule.condition not in {"HIGH", "HIGH_HIGH", "LOW", "LOW_LOW"}:
        return None
    if rule.clear_threshold is not None:
        return rule.clear_threshold
    band = rule.deadband or 0
    return rule.threshold - band if rule.condition.startswith("HIGH") else rule.threshold + band


def evidence(rule: RuleDraft, sample: Sample, active: bool) -> bool | None:
    """True means the pending edge still holds; None means no continuous evidence."""
    condition = rule.condition
    if condition == "BAD_QUALITY":
        if sample.freshness != "FRESH" or sample.quality not in {"GOOD", "BAD", "UNCERTAIN"}:
            return None
        abnormal = sample.quality in {"BAD", "UNCERTAIN"}
    elif condition == "STALE":
        # Delayed or bad-quality data does not establish a healthy recovery.
        # A proven stale sample may activate; only fresh good evidence clears.
        if sample.freshness == "STALE":
            abnormal = True
        elif sample.freshness == "FRESH" and sample.quality == "GOOD":
            abnormal = False
        else:
            return None
    elif condition == "MODEL_INVALID":
        if sample.freshness != "FRESH" or sample.quality not in {"GOOD", "BAD", "UNCERTAIN"}:
            return None
        abnormal = sample.quality != "GOOD"
    elif condition in {"CONNECTION_LOST", "EDGE_OFFLINE"}:
        if sample.freshness != "FRESH" or sample.quality != "GOOD":
            return None
        if condition == "CONNECTION_LOST":
            failed = {"DEGRADED", "DOWN", "OFFLINE", "DISCONNECTED", "LOST", "UNHEALTHY"}
            healthy = {"HEALTHY", "UP", "ONLINE"}
        else:
            failed = {"OFFLINE"}
            healthy = {"ONLINE"}
        if sample.value not in failed | healthy:
            return None
        abnormal = sample.value in failed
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
                clear = clear_threshold(rule)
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
    if continuous and state.get("pending") == action and state.get("since") and state.get("last_at"):
        previous = datetime.fromisoformat(state["last_at"])
        candidate = datetime.fromisoformat(state["since"])
        if candidate <= previous and timedelta(0) <= sample.at - previous <= MAX_CONTINUITY_GAP:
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
