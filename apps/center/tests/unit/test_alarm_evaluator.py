from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from factorix.application.alarms.contracts import Preview, RuleDraft, Sample
from factorix.application.alarms.evaluator import advance, preview


START = datetime(2026, 1, 1, tzinfo=timezone.utc)
RULE = RuleDraft(
    name="Kiln",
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
        sample(13, 1502),
        sample(14, 1480),
        sample(25, 1480),
        sample(26, 1479),
        sample(36, 1479),
    ]
    view = preview(Preview(rule=RULE, samples=times))
    assert [(v["transition"], v["at"]) for v in view["transitions"]] == [
        ("ACTIVATE", times[5].at),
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
