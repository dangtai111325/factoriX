from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from factorix.application.reports.contracts import Binding, Period, Shift, Schedule
from factorix.application.reports.calendar import shifts, upcoming
from factorix.application.reports.calculations import Reading, coverage, summarize, ratio
from factorix.platform.errors import AppError

START = datetime(2026, 12, 24, tzinfo=UTC)


def period(minutes):
    return Period.model_validate({"from": START, "to": START + timedelta(minutes=minutes), "timezone": "UTC"})


def binding(method, **kw):
    return Binding(
        source_id=uuid4(),
        origin_id=uuid4(),
        kind="signal",
        mode="recorded",
        method=method,
        max_gap_ms=kw.pop("max_gap_ms", 3600000),
        **kw,
    )


def read(minute, value, **kw):
    return Reading(START + timedelta(minutes=minute), value, "GOOD", str(minute), **kw)


def test_hand_calculations():
    data = [read(0, 10), read(1, 20)]
    assert summarize(data, period(10), binding("sample_mean"), None)[0]["sample_mean"] == 15
    assert summarize(data, period(10), binding("time_mean"), None)[0]["time_mean"] == 19
    rates = [read(0, 100), read(15, 200)]
    assert summarize(rates, period(60), binding("integral", unit="t/h"), None)[0]["integral"] == 175
    history = [read(0, 990), read(1, 1000), read(2, 0, reset=True), read(3, 20)]
    result, segments, _, flags = summarize(
        history, period(3), binding("counter_delta", reset_policy="declared_reset"), None
    )
    assert result["counter_delta"] == 30 and not flags
    assert coverage(segments, period(3)) == (1, 0)
    history[2] = read(2, 0)
    assert (
        "UNEXPLAINED_RESET"
        in summarize(history, period(3), binding("counter_delta", reset_policy="declared_reset"), None)[3]
    )
    duplicate = [read(i, 42, batch_id="018") for i in (1, 2)]
    assert summarize(duplicate, period(4), binding("batch_sum"), None)[0]["batch_sum"] == 42


def test_carry_in_gap_and_exact_boundary():
    data = [read(-1, "RUN"), read(9, "RUN"), read(10, "STOP"), read(30, "TRIP")]
    values, segments, n, _ = summarize(data, period(30), binding("state_duration", max_gap_ms=600000), None)
    assert n == 2 and values["run_s"] == values["stop_s"] == values["unknown_s"] == 600
    assert values["trip_s"] == 0
    assert coverage(segments, period(30)) == (2 / 3, 600000)


def test_ratio_intersects_valid_intervals_before_aggregation():
    def evidence(value, minutes, unit):
        return summarize(
            [read(0, value)], period(480), binding("integral", unit=unit, max_gap_ms=minutes * 60000), None
        )[1]

    energy = evidence(9700, 480, "kW")
    production = evidence(275, 470, "t/h")
    value, overlap = ratio(energy, production, "integral", "integral")
    assert round(value, 2) == 35.27
    assert coverage(overlap, period(480)) == (470 / 480, 600000)
    assert ratio(energy, evidence(0, 470, "t/h"), "integral", "integral")[0] is None


def test_overnight_shift_and_overlap():
    shift = Shift(
        name="Factory",
        timezone="Asia/Ho_Chi_Minh",
        periods=[
            dict(name=str(a), start_local=f"{a:02}:00", end_local=f"{b:02}:00") for a, b in [(6, 14), (14, 22), (22, 6)]
        ],
    )
    report = shifts(shift, date(2026, 12, 24))
    assert not report["issues"]
    night = report["windows"][2]
    assert night["production_date"] == "2026-12-24"
    assert night["range"]["from"] == "2026-12-24T15:00:00+00:00"
    assert night["range"]["to"] == "2026-12-24T23:00:00+00:00"
    shift.periods[0].start_local = "05:59"
    with pytest.raises(AppError):
        shifts(shift, date.today())


def test_calendar_period_across_dst_and_short_month():
    schedule = Schedule(
        name="Audit",
        frequency="daily",
        timezone="America/New_York",
        template_id=uuid4(),
        enabled=True,
        local_time="00:10",
        weekdays=[],
        grace_minutes=20,
        missed_policy="catch_up_one",
    )
    next_three = upcoming(schedule, None, datetime(2026, 3, 8, 7, tzinfo=UTC))["next"]
    assert len(next_three) == 3
    window = next_three[0]["range"]
    assert datetime.fromisoformat(window["to"]) - datetime.fromisoformat(window["from"]) == timedelta(hours=23)
    schedule.frequency = "monthly"
    schedule.month_day = 31
    next_three = upcoming(schedule, None, datetime(2026, 2, 5, tzinfo=UTC))["next"]
    assert next_three[0]["scheduled_at"].startswith("2026-02-28")
    assert next_three[1]["range"]["from"] == next_three[0]["range"]["to"]


def test_report_and_dashboard_template_ownership_are_independent():
    from factorix.platform.permissions import explicit_path_object_refs
    from factorix.transport.http.routers.reports import router

    ident = uuid4()
    assert explicit_path_object_refs({"template_id": str(ident)}) == [("template_id", "dashboard_templates", ident)]
    assert explicit_path_object_refs({"report_template_id": str(ident)}) == [
        ("report_template_id", "report_templates", ident)
    ]
    paths = {path for _, path, _, _ in router.calls if "/templates/{" in path}
    assert paths == {
        "/api/v1/reports/templates/{report_template_id}",
        "/api/v1/reports/templates/{report_template_id}/duplicate",
    }


@pytest.mark.asyncio
async def test_alarm_permissions_cannot_expand_after_queueing(monkeypatch):
    import json
    from types import SimpleNamespace
    from factorix.application.reports import jobs
    from factorix.application.reports.contracts import Template

    owner, peer, journal = uuid4(), uuid4(), uuid4()
    context = SimpleNamespace(tenant=uuid4())
    draft = Template(
        name="Origin filter",
        template_kind="alarm_event",
        timezone="UTC",
        scope={"origin_ids": [peer]},
        blocks=[
            dict(
                id=uuid4(),
                title="Alarms",
                kind="alarm_table",
                severity=[],
                bindings=[
                    dict(
                        source_id=journal,
                        origin_id=owner,
                        schema_revision=1,
                        kind="alarm_journal",
                        method="alarm_summary",
                    )
                ],
            )
        ],
    )
    first = dict(source=str(uuid4()), kind="signal", epoch=1, origin=str(peer))
    visible = [first, dict(first, origin=str(uuid4()))]

    async def sources(*args):
        return {journal: dict(kind="alarm_journal", epoch=1, schema_revision=1, origin_id=owner, modes={})}

    async def grants(*args):
        return json.dumps(visible)

    monkeypatch.setattr(jobs, "resolve", sources)
    monkeypatch.setattr(jobs, "visible_mirrors", grants)
    items, proof = await jobs.authorization(None, context, draft)
    assert json.loads(items[journal]["journal_visibility"]) == [first]
    stored = {"snapshot": dict(template=draft.payload(), proof=proof)}
    visible.append(dict(first, source=str(uuid4())))
    _, current = await jobs.authorize_run(None, context, stored)
    assert json.loads(current[journal]["journal_visibility"]) == [first]
    incomplete = {"snapshot":dict(template=draft.payload(),proof={str(journal):proof[str(journal)]})}
    with pytest.raises(AppError):
        await jobs.authorize_run(None,context,incomplete)
    visible.remove(first)
    with pytest.raises(AppError):
        await jobs.authorize_run(None, context, stored)
