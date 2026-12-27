from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from factorix.application.alarms.contracts import Preview, RuleDraft, Sample
from factorix.application.alarms.evaluator import advance, preview


START = datetime(2026, 1, 1, tzinfo=timezone.utc)
RULE = RuleDraft(
    name="Equipment",
    source_kind="signal",
    source_id=uuid4(),
    condition="HIGH",
    threshold=1500,
    clear_threshold=1480,
    activation_delay_ms=5000,
    clear_delay_ms=10000,
)


def sample(offset, value, quality="GOOD", freshness="FRESH"):
    return Sample(at=START + timedelta(seconds=offset), value=value, quality=quality, freshness=freshness)


def test_comparator_boundaries_hysteresis_and_elapsed_confirmation():
    times = [
        sample(0, 1500),
        sample(5, 1500),
        sample(6, 1501),
        sample(7, 1499),
        sample(8, 1502),
        sample(11, 1502),
        sample(13, 1502),
        sample(14, 1480),
        sample(25, 1480),
        sample(26, 1479),
        sample(29, 1479),
        sample(32, 1479),
        sample(35, 1479),
        sample(36, 1479),
    ]
    view = preview(Preview(rule=RULE, samples=times))
    assert [(v["transition"], v["at"]) for v in view["transitions"]] == [
        ("ACTIVATE", START + timedelta(seconds=13)),
        ("CLEAR", times[-1].at),
    ]


def test_bad_or_stale_sample_resets_pending_and_never_clears_active():
    first, _ = advance(RULE, {}, sample(0, 1502), active=False)
    unknown, event = advance(RULE, first, sample(5, None, "BAD"), active=False)
    assert event is None and "pending" not in unknown
    state, event = advance(RULE, unknown, sample(6, 1502), active=False)
    assert event is None and state["since"] == sample(6, 1502).at.isoformat()
    cleared, event = advance(RULE, {}, sample(20, 1400, "GOOD", "STALE"), active=True)
    assert event is None and not cleared["known"]


def test_restart_cannot_extend_pending_timer_and_false_is_a_value():
    first, _ = advance(RULE, {}, sample(0, 1502), active=False)
    next_state, action = advance(RULE, first, sample(1000, 1502), active=False, continuous=False)
    assert action is None and next_state["since"] == sample(1000, 1502).at.isoformat()
    rule = RuleDraft(name="Stopped", source_kind="signal", source_id=uuid4(), condition="BOOLEAN", threshold=False)
    assert advance(rule, {}, sample(0, False), active=False)[1] == "ACTIVATE"
    assert advance(rule, {}, sample(0, 0), active=False)[1] is None


@pytest.mark.parametrize(
    "change", [{"deadband": 20}, {"clear_threshold": 1600}, {"threshold": True}, {"activation_delay_ms": -1}]
)
def test_invalid_rule_config(change):
    with pytest.raises(ValidationError):
        RuleDraft.model_validate({**RULE.model_dump(), **change})


@pytest.mark.parametrize("kind,condition,failed,indeterminate,recovered", [
    ("connection", "CONNECTION_LOST", "DEGRADED", "IDLE", "HEALTHY"),
    ("edge", "EDGE_OFFLINE", "OFFLINE", "AUTH_ERROR", "ONLINE"),
])
def test_status_alarm_needs_explicit_fresh_recovery(kind, condition, failed, indeterminate, recovered):
    rule = RuleDraft(name="Link", source_kind=kind, source_id=uuid4(), condition=condition)
    request = Preview(rule=rule, samples=[sample(0, failed), sample(1, indeterminate),
        sample(2, recovered, freshness="STALE"), sample(3, recovered)])
    assert [(r["transition"], r["at"]) for r in preview(request)["transitions"]] == [
        ("ACTIVATE", sample(0, failed).at), ("CLEAR", sample(3, recovered).at)]


@pytest.mark.parametrize("kind,condition", [
    ("model_field", "MODEL_INVALID"), ("signal", "BAD_QUALITY"), ("system", "BAD_QUALITY"),
])
def test_quality_recovery_uses_current_evidence_not_last_value(kind, condition):
    rule = RuleDraft(name="Quality", source_kind=kind, source_id=uuid4(), condition=condition)
    # False is a valid field result. Missing committed data can have a null value.
    view = preview(Preview(rule=rule, samples=[sample(0, None, "BAD", "NO_DATA"),
        sample(1, None, "BAD"), sample(2, None, "UNKNOWN"), sample(3, False, "GOOD", "STALE"),
        sample(4, False)]))
    assert [r["at"] for r in view["transitions"]] == [sample(1, None).at, sample(4, False).at]
    assert view["state"] == "NORMAL"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,raw,age,expected", [
    ("system", "DOWN", 1, ("DOWN", "BAD", "FRESH")),
    ("system", "DEGRADED", 1, ("DEGRADED", "BAD", "FRESH")),
    ("system", "HEALTHY", 1, ("HEALTHY", "GOOD", "FRESH")),
    ("system", "HEALTHY", 100, ("HEALTHY", "GOOD", "STALE")),
    ("system", "HEALTHY", -1, ("UNKNOWN", "UNKNOWN", "NO_DATA")),
    ("system", None, None, ("UNKNOWN", "UNKNOWN", "NO_DATA")),
    ("edge", "ONLINE", 21, ("OFFLINE", "GOOD", "FRESH")),
    ("edge", "ONLINE", 20, ("ONLINE", "GOOD", "FRESH")),
    ("connection", "DEGRADED", 1, ("DEGRADED", "GOOD", "FRESH")),
    ("connection", "HEALTHY", 100, ("UNKNOWN", "UNKNOWN", "UNKNOWN")),
])
async def test_owner_source_evidence(monkeypatch, kind, raw, age, expected):
    from unittest.mock import AsyncMock
    from factorix.application.alarms import sources

    sid = uuid4()
    at = START - timedelta(seconds=age) if age is not None else None
    rows = [{"id": sid, "health": raw, "status": "ACTIVE", "bound": True, "link_status": raw,
             "heartbeat": at, "last_heartbeat": at, "last_seen_at": at}] if raw else []
    monkeypatch.setattr(sources, "fetch_all", AsyncMock(return_value=rows))
    found = await sources.readings(None, uuid4(), [{"source_kind": kind, "source_id": sid}], START)
    observed = found[kind, sid]
    assert (observed.value, observed.quality, observed.freshness) == expected


@pytest.mark.asyncio
async def test_latest_owner_rule_ignores_non_live_evidence(monkeypatch):
    from unittest.mock import AsyncMock
    from factorix.application.alarms import sources

    ids = [uuid4() for _ in range(5)]
    rows = [{"signal_id": sid, "value_json": {"v": True}, "quality": "GOOD", "freshness": "FRESH",
             "origin": origin, "last_acquired_at": stamp} for sid, origin, stamp in zip(ids,
                ["LIVE", "REPLAYED", "TEST", "LIVE", "LIVE"],
                [START.isoformat(), START, START, None, START + timedelta(seconds=1)])]
    monkeypatch.setattr(sources, "latest_states", AsyncMock(return_value=rows))
    observed = await sources.readings(None, uuid4(), [{"source_kind": "signal", "source_id": sid} for sid in ids], START)
    assert list(observed) == [("signal", ids[0])]


@pytest.mark.parametrize("direction,activation,band,normal,at_clear,beyond_clear", [
    ("HIGH_HIGH", 90, 2, 91, 88, 87), ("LOW_LOW", 50, 5, 49, 55, 56),
])
def test_effective_deadband_matches_clear_boundary_saved_in_journal(direction, activation, band, normal, at_clear, beyond_clear):
    from factorix.application.alarms.evaluator import clear_threshold

    rule = RuleDraft(name="Band", source_kind="signal", source_id=uuid4(), condition=direction,
                     threshold=activation, deadband=band)
    assert clear_threshold(rule) == at_clear
    events = preview(Preview(rule=rule, samples=[sample(0, normal), sample(1, at_clear), sample(2, beyond_clear)]))
    assert [row["at"] for row in events["transitions"]] == [sample(0, normal).at, sample(2, beyond_clear).at]



def test_stale_alarm_cannot_clear_on_delayed_bad_or_unknown_evidence():
    rule = RuleDraft(name="Stale", source_kind="signal", source_id=uuid4(), condition="STALE")
    state, action = advance(rule, {}, sample(0, 1, "GOOD", "STALE"), active=False)
    assert action == "ACTIVATE"
    for at, quality, freshness in ((1, "GOOD", "DELAYED"), (2, "BAD", "FRESH"),
                                    (3, "UNKNOWN", "FRESH"), (4, "GOOD", "NO_DATA")):
        state, action = advance(rule, state, sample(at, 1, quality, freshness), active=True)
        assert action is None and not state["known"]
    _, action = advance(rule, state, sample(5, 1, "GOOD", "FRESH"), active=True)
    assert action == "CLEAR"

def test_k05_heartbeat_evidence_and_restart_reset_both_delays():
    state = {}
    active = False
    transitions = []
    # One valid observation per second holds the activation timer. Missing
    # evidence interrupts it, and a scheduler restart interrupts clearing.
    values = [(0, 1501), (1, 1501), (2, None), (3, 1501), (4, 1501),
              (5, 1501), (6, 1501), (7, 1501), (8, 1501), (9, 1479),
              (10, 1479), (11, None), (12, 1479), (13, 1479)]
    values += [(t, 1479) for t in range(14, 26)]
    for t, value in values:
        observation = sample(t, value, "UNKNOWN" if value is None else "GOOD",
                             "NO_DATA" if value is None else "FRESH")
        state, edge = advance(RULE, state, observation, active=active, continuous=t != 15)
        if edge:
            transitions.append((edge, t))
            active = edge == "ACTIVATE"
    assert transitions == [("ACTIVATE", 8), ("CLEAR", 25)]


@pytest.mark.parametrize("condition,threshold,clear,values", [
    ("LOW_LOW", 1400, 1420, [(1399, True), (1420, False), (1421, True)]),
    ("LOW", 1450, 1470, [(1449, True), (1470, False), (1471, True)]),
    ("HIGH", 1500, 1480, [(1501, True), (1480, False), (1479, True)]),
    ("HIGH_HIGH", 1600, 1580, [(1601, True), (1580, False), (1579, True)]),
])
def test_k02_level_boundaries(condition, threshold, clear, values):
    from factorix.application.alarms.evaluator import evidence
    rule = RuleDraft(name=condition, source_kind="signal", source_id=uuid4(),
                     condition=condition, threshold=threshold, clear_threshold=clear)
    assert evidence(rule, sample(0, values[0][0]), False) is True
    assert evidence(rule, sample(1, values[1][0]), True) is values[1][1]
    assert evidence(rule, sample(2, values[2][0]), True) is values[2][1]
