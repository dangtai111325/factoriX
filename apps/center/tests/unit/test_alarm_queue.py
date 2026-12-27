"""Queue ownership, exact acknowledgements and timer parity with Preview."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.alarms import service
from factorix.application.alarms.contracts import Preview, RuleDraft, Sample
from factorix.application.alarms.evaluator import preview


START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def rule():
    draft = RuleDraft(name="Temperature", source_kind="signal", source_id=uuid4(), threshold=80,
                      condition="HIGH", clear_threshold=75, activation_delay_ms=5000, clear_delay_ms=5000)
    return {
        "id": uuid4(), "tenant_id": uuid4(), "revision": 4, "source_kind": "signal", "source_id": draft.source_id,
        "name": draft.name, "source_label": draft.name, "origin_id": uuid4(), "epoch": 3,
        "runtime": {}, "active_incident": None, "owner_generation": None,
        "spec": draft.model_dump(mode="json"),
    }


def queue(monkeypatch, size):
    row = rule()
    cutoff = None
    queued = []

    async def read(_session, sql, params):
        nonlocal cutoff
        if "SKIP LOCKED" in sql:
            cutoff = params["now"]
            return [row]
        assert params == {"ids": [row["id"]], "epochs": [3], "now": cutoff}
        assert "s.received_at <= :now" in sql and "s.epoch <= due.epoch" in sql
        assert "LIMIT 65" in sql
        for index in range(size):
            stamp = cutoff - timedelta(milliseconds=size - index)
            queued.append(dict(id=row["id"], epoch=3, event_id=f"v{index}", quality="GOOD",
                               value_json=90, received_at=stamp, source_at=stamp))
        return queued

    monkeypatch.setattr(service, "fetch_all", read)
    monkeypatch.setattr(service, "readings", AsyncMock(return_value={}))
    monkeypatch.setattr(service, "execute", AsyncMock())
    monkeypatch.setattr(service, "process_rule", AsyncMock())
    return row, queued


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [0, 1, 63, 64, 65])
async def test_acknowledges_only_processed_primary_keys(monkeypatch, size):
    row, _ = queue(monkeypatch, size)
    assert await service.tick(None, uuid4()) == 1
    calls = service.execute.await_args_list
    assert bool(calls) == bool(size)
    samples = [call.args[2].source_event_id for call in service.process_rule.await_args_list]
    handled = [f"v{i}" for i in range(min(size, 64))]
    assert samples == (handled if size > 64 else [*handled, None])
    if calls:
        _, sql, params = calls[0].args
        assert "p.epoch=done.epoch" in sql and "p.event_id=done.event_id" in sql
        assert "received_at" not in sql
        assert params == {"tenant": row["tenant_id"], "rule": row["id"], "rev": 4,
                          "epochs": [3] * len(handled), "events": handled}
        if size > 64:
            assert "next_due=now()" in calls[1].args[1]


@pytest.mark.asyncio
async def test_future_time_and_new_epoch_are_never_acknowledged(monkeypatch):
    _, events = queue(monkeypatch, 4)
    # Simulate stale rows returned by a queue adapter, even though the SELECT
    # normally excludes these future entries before taking the 65-row slice.
    async def change_after_read(*args):
        events[0]["epoch"] = 2
        events[2]["epoch"] = 4
        events[3]["received_at"] += timedelta(minutes=1)
        return {}

    monkeypatch.setattr(service, "readings", change_after_read)
    await service.tick(None, uuid4())
    assert [call.args[2].source_event_id for call in service.process_rule.await_args_list] == ["v1", None]
    ack = service.execute.await_args.args[2]
    assert list(zip(ack["epochs"], ack["events"])) == [(2, "v0"), (3, "v1")]


@pytest.mark.asyncio
async def test_processing_failure_cannot_acknowledge_the_batch(monkeypatch):
    queue(monkeypatch, 3)
    service.process_rule.side_effect = [None, RuntimeError("journal failed")]
    with pytest.raises(RuntimeError, match="journal failed"):
        await service.tick(None, uuid4())
    service.execute.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("times, clear, expected", [
    ([0, 5], [], []),
    ([0, 3.000001, 5], [], []),
    ([0, 3, 5], [], [("ACTIVATE", 5)]),
    ([0, 2, 5], [6, 11], [("ACTIVATE", 5)]),
    ([0, 2, 5], [6, 9, 11], [("ACTIVATE", 5), ("CLEAR", 11)]),
    ([0, 2, 5], [6, 11, 13, 16], [("ACTIVATE", 5), ("CLEAR", 16)]),
])
async def test_preview_and_owner_require_identical_continuous_evidence(monkeypatch, times, clear, expected):
    row, worker = rule(), uuid4()
    samples = [Sample(at=START + timedelta(seconds=t), value=90 if t in times else 70,
                      freshness="FRESH", quality="GOOD") for t in [*times, *clear]]
    prediction = preview(Preview(rule=row["spec"], samples=samples))
    monkeypatch.setattr(service, "execute", AsyncMock())
    monkeypatch.setattr(service, "fetch_one", AsyncMock(return_value={"id": uuid4()}))
    monkeypatch.setattr(service, "journal", AsyncMock())
    for sample in samples:
        await service.process_rule(None, row, sample, row["epoch"], worker)
    transitions = [(name, START + timedelta(seconds=t)) for name, t in expected]
    assert [(e["transition"], e["at"]) for e in prediction["transitions"]] == transitions
    assert [(call.args[2], call.args[3]) for call in service.journal.await_args_list] == transitions
    if row["runtime"].get("pending"):
        assert prediction["state"] == row["runtime"]["pending"] + "_PENDING"


@pytest.mark.asyncio
async def test_owner_restart_still_resets_the_timer(monkeypatch):
    row = rule()
    worker = uuid4()
    monkeypatch.setattr(service, "execute", AsyncMock())
    for seconds in (0, 3, 5):
        sample = Sample(at=START + timedelta(seconds=seconds), value=90, quality="GOOD", freshness="FRESH")
        await service.process_rule(None, row, sample, row["epoch"], worker if seconds < 5 else uuid4())
    assert row["runtime"]["pending"] == "ACTIVATE"
    assert row["runtime"]["since"] == sample.at.isoformat()
