"""Preview uses the same transition evidence and timers without side effects."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.alarms.contracts import Preview, RuleDraft, Sample
from factorix.application.integration_outputs import events
from factorix.transport.http.routers import alarms


@pytest.mark.asyncio
@pytest.mark.parametrize("milestones,phase,transitions", [
    ([0, 1], "ACTIVATE_PENDING", []),
    ([0, 1, 2], "ACTIVE", ["ACTIVATE"]),
    ([0, 1, None], "UNKNOWN", []),
    ([0, None, 2], "ACTIVATE_PENDING", []),
    ([0, 4], "ACTIVATE_PENDING", []),
])
async def test_sample_grid_respects_delay_and_never_enqueues(monkeypatch, milestones, phase, transitions):
    lookup = AsyncMock(return_value=[{"data_type": "float64"}])
    enqueue = AsyncMock()
    save = AsyncMock()
    monkeypatch.setattr(alarms, "catalog", lookup)
    monkeypatch.setattr(events, "enqueue_event", enqueue)
    monkeypatch.setattr(alarms.service, "save_rule", save)
    ctx = alarms.AlarmContext(object(), uuid4(), uuid4(), set(), uuid4(), "EDGE")
    rule = RuleDraft(name="Equipment", source_kind="signal", source_id=uuid4(), condition="HIGH",
                     threshold=80, clear_threshold=70, activation_delay_ms=2000, enabled=True,
                     destination_ids=[uuid4()])
    start = datetime(2026, 12, 28, tzinfo=timezone.utc)
    samples = [
        Sample(at=start + timedelta(seconds=index), value=None, quality="UNKNOWN", freshness="NO_DATA")
        if second is None else
        Sample(at=start + timedelta(seconds=second), value=81, quality="GOOD", freshness="FRESH")
        for index, second in enumerate(milestones)
    ]
    result = await alarms.preview(Preview(rule=rule, samples=samples), ctx)
    assert result["state"] == phase
    assert [t["transition"] for t in result["transitions"]] == transitions
    lookup.assert_awaited_once()
    enqueue.assert_not_awaited()
    save.assert_not_awaited()
