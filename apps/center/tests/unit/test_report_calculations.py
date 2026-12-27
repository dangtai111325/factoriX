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
        interpolation=kw.pop("interpolation", "step"),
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


def test_integer_counters_keep_unit_differences_and_exact_whole_totals():
    value = 2**53 + 1
    for a, b in [(value, value + 1), (-value, -value + 1), (0, value), (-(2**63), 2**63 - 1)]:
        data = [read(0, a), read(1, b)]
        delta = summarize(data, period(1), binding("counter_delta"), None)[0]["counter_delta"]
        assert type(delta) is int and delta == b - a
    data = [read(0, value - 1), read(1, value + 1)]
    assert summarize(data, period(2), binding("sample_mean"), None)[0]["sample_mean"] == value
    text = [read(0, "0012"), read(1, "9007199254740993")]
    assert summarize(text, period(2), binding("min"), None)[2] == 0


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

def test_step_linear_and_missing_interpolation_are_distinct():
    data = [read(0, 10), read(10, 20)]
    assert summarize(data, period(10), binding("time_mean", interpolation="step"), None)[0]["time_mean"] == 10
    assert summarize(data, period(10), binding("time_mean", interpolation="linear"), None)[0]["time_mean"] == 15
    values, spans, _, flags = summarize(data, period(10), binding("integral", unit="kW", interpolation="none"), None)
    assert not values and not spans and "INTERPOLATION_REQUIRED" in flags
    values, _, _, _ = summarize([read(0, 10), read(20, 30)], period(10),
                                 binding("time_mean", interpolation="linear"), None)
    assert values["time_mean"] == 15  # clipped at the window boundary


def test_quality_durations_do_not_fill_unobserved_time():
    data = [read(0, 1), Reading(START + timedelta(minutes=2), None, "STALE", "stale"),
            Reading(START + timedelta(minutes=4), None, "BAD", "bad")]
    values, spans, _, _ = summarize(data, period(10), binding("quality_summary", max_gap_ms=120000), None)
    assert values == dict(good_s=120, stale_s=120, unknown_s=360)
    assert coverage(spans, period(10)) == (0.2, 480000)
    values, _, _, flags = summarize(data, period(10), binding("quality_summary", max_gap_ms=None), None)
    assert not values and "NO_VALIDITY_INTERVAL" in flags
    values, _, _, flags = summarize([], period(10), binding("quality_summary"), None)
    assert not values and "NO_VALID_RESULT" in flags


def test_simultaneous_coverage_is_intersection_not_minimum():
    from factorix.application.reports.calculations import Segment
    from factorix.application.reports.engine import common_spans
    from factorix.application.reports.worker import combine
    p = period(10)
    a = [Segment(START, START + timedelta(minutes=5), 1, 1)]
    b = [Segment(START + timedelta(minutes=5), START + timedelta(minutes=10), 1, 1)]
    assert coverage(a, p)[0] == coverage(b, p)[0] == 0.5
    assert coverage(common_spans([a, b]), p) == (0, 600000)
    stats = dict(required_sources=1, valid_sources=1, valid_samples=1, expected_samples=2,
                 time_fraction=0.5, longest_gap_ms=300000)
    result = combine([dict(coverage=stats, _coverage_spans=x, issues=[]) for x in (a, b)], p, sample=True)
    assert result["coverage"]["time_fraction"] == 0
    assert result["coverage"]["longest_gap_ms"] == 600000
    assert "_coverage_spans" not in result["blocks"][0]
    assert common_spans([a, None]) is None


def test_extrema_only_use_valid_numeric_samples_in_window():
    from factorix.application.reports.calculations import sample_extrema
    data = [read(-1, -100), read(0, 10), Reading(START + timedelta(minutes=1), 100, "BAD", "bad"),
            read(2, 20), read(10, 999)]
    assert sample_extrema(data, period(10), binding("min")) == dict(min=10, max=20)
    assert sample_extrema([read(0, True)], period(10), binding("min")) == dict(min=None, max=None)

@pytest.mark.asyncio
async def test_preview_provenance_is_scoped_to_bound_sources(monkeypatch):
    from types import SimpleNamespace
    from factorix.application.reports import engine, worker
    from factorix.application.reports.contracts import Kpi

    a = binding("integral", unit="kW")
    b = binding("integral", unit="t/h")
    block = Kpi(id=uuid4(), title="Intensity", kind="kpi", calculation="ratio", decimals=2, bindings=[a, b])
    catalog = {z.source_id: dict(id=z.source_id, origin_id=z.origin_id, label=name, epoch=2,
                expected_interval_ms=60000, valid_from=None) for z, name in [(a, "Power"), (b, "Production")]}
    catalog[uuid4()] = dict(label="Unselected")
    async def history(*args):
        return [read(0, 100), read(10, 100)]
    monkeypatch.setattr(engine, "read", history)
    result, _ = await engine.evaluate_block(None, SimpleNamespace(tenant=uuid4()), block, period(10),
                                            catalog, sample=True, remaining=100)
    public = worker.combine([result], period(10), sample=True)
    sources = public["blocks"][0]["sources"]
    assert [s["label"] for s in sources] == ["Power", "Production"]
    assert all(s["epoch"] == 2 and s["mode"] == "recorded" for s in sources)
    assert public["blocks"][0]["rows"][0]["ratio_inputs"][1]["source_id"] == str(b.source_id)
    assert "Unselected" not in repr(public)


@pytest.mark.asyncio
async def test_alarm_summary_uses_journal_not_ack_as_activation(monkeypatch):
    from types import SimpleNamespace
    from factorix.application.reports import engine
    start = START
    before = start - timedelta(minutes=5)
    ack = start + timedelta(minutes=2)
    clear = start + timedelta(minutes=4)
    entries = [dict(origin_id=uuid4(), origin_incident_id=uuid4(), rule_name="Pressure", severity="CRITICAL",
                    source_label="Pump", activated_at=before, acked_at=ack, cleared_at=clear,
                    activation=before, ack=ack, closure=clear, activations=1,
                    events=[dict(transition="ACK", at=ack.isoformat()), dict(transition="CLEAR", at=clear.isoformat())])]
    async def fetch(session, sql, params):
        assert "alarm_transitions" in sql
        return entries
    monkeypatch.setattr(engine, "fetch_all", fetch)
    source = dict(id=uuid4(), origin_id=uuid4(), label="Alarm journal", journal_visibility="[]", journal_origins=None)
    block = SimpleNamespace(kind="kpi")
    rows, flags = await engine.alarms(None, SimpleNamespace(tenant=uuid4()), block, period(10), source)
    assert not flags
    values = {r["metric"]: r["value"] for r in rows}
    assert values == dict(opening=1, activated=0, critical=0, remaining=0, unacknowledged=0)
    entries[0]["activations"] = 0
    rows, flags = await engine.alarms(None, SimpleNamespace(tenant=uuid4()), block, period(10), source)
    assert not rows and {"JOURNAL_INCOMPLETE", "NO_JOURNAL_COVERAGE"} <= flags


@pytest.mark.asyncio
async def test_metrics_use_measured_minutes_and_histogram_bounds(monkeypatch):
    from types import SimpleNamespace
    from factorix.application.reports import engine
    rows = [dict(bucket=START + timedelta(minutes=i), channel="REST", category="read", succeeded=2,
                 failed=0, bytes_sent=10, retries=0, histogram=[0, 0, 0, 0, 0, 0, 0, 0, 2, 0]) for i in (0, 2)]
    async def fetch(*args):
        return rows
    monkeypatch.setattr(engine, "fetch_all", fetch)
    async def no_activity(*args):
        return []
    monkeypatch.setattr(engine, "delivery_activity", no_activity)
    result, spans = await engine.metrics(None, SimpleNamespace(tenant=uuid4(), installation=uuid4()),
                                         dict(id=uuid4(), origin_id=uuid4(), label="Integration"), period(3))
    assert coverage(spans, period(3)) == (2 / 3, 60000)
    assert next(r["value"] for r in result if r["metric"].endswith("p99_upper_ms")) == 10000



@pytest.mark.asyncio
async def test_integration_report_keeps_durable_delivery_counts_and_latency_separate(monkeypatch):
    from types import SimpleNamespace
    from factorix.application.reports import engine

    async def fetch(*args):
        return [dict(bucket=START, channel="api", category="latest", succeeded=3, failed=1,
                     bytes_sent=20, retries=0, histogram=[3, 0, 0, 0, 1, 0, 0, 0, 0, 0])]

    async def activity(*args):
        return [dict(channel="mqtt", unique_events=1, deliveries=2, attempts=3, retries=1,
                     succeeded=2, best_effort=0, failed=1, cancelled=0, in_flight=0,
                     timed_attempts=3, histogram=[1, 1, 1, 0, 0, 0, 0, 0, 0, 0], p95_upper_ms=100)]

    monkeypatch.setattr(engine, "fetch_all", fetch)
    monkeypatch.setattr(engine, "delivery_activity", activity)
    rows, _ = await engine.metrics(None, SimpleNamespace(tenant=uuid4(), installation=uuid4()),
                                   dict(id=uuid4(), origin_id=uuid4(), label="Integration"), period(1))
    values = {row["metric"]: row["value"] for row in rows}
    assert values["api.latest.observations"] == 4
    assert values["mqtt.delivery.unique_events"] == 1
    assert values["mqtt.delivery.attempts"] == 3
    assert values["mqtt.delivery.retries"] == 1
    assert values["mqtt.delivery.p99_upper_ms"] == 100


def test_combined_ratio_rejects_mixed_units_and_partial_counter_intervals():
    from factorix.application.reports.calculations import combined_ratio, Segment
    from factorix.application.reports.engine import common_spans

    end = START + timedelta(minutes=10)
    complete = [Segment(START, end, 10, 10)]
    partial = [Segment(START + timedelta(minutes=5), end, 20, 20)]
    totals = [(binding("integral", unit=unit), complete) for unit in ("kW", "t/h", "kW", "t/h")]
    totals[-1] = (totals[-1][0], partial)
    common = common_spans([spans for _, spans in totals])
    value, spans = combined_ratio(totals, common)
    assert value == pytest.approx(2 / 3)
    assert coverage(spans, period(10)) == (0.5, 300000)
    totals[0] = (binding("integral", unit="MW"), complete)
    assert combined_ratio(totals, common) == (None, [])
    totals[0] = (binding("counter_delta", unit="kWh"), [Segment(START, end, 1, 11, 10)])
    assert combined_ratio(totals, common) == (None, [])


def test_longest_gap_preserves_exact_boundaries_including_head_tail_and_ties():
    from factorix.application.reports.calculations import Segment, coverage_evidence

    p = period(10)
    at = lambda minutes: START + timedelta(minutes=minutes)
    span = lambda a, b: Segment(at(a), at(b), 1, 1)
    assert coverage_evidence([], p) == (0.0, 600000, (at(0), at(10)))
    assert coverage_evidence([span(-1, 5), span(4, 12)], p) == (1.0, 0, None)
    assert coverage_evidence([span(1, 4), span(7, 9)], p) == (0.5, 180000, (at(4), at(7)))
    assert coverage_evidence([span(2, 8)], p) == (0.6, 120000, (at(0), at(2)))
    assert coverage_evidence([span(0, 8)], p) == (0.8, 120000, (at(8), at(10)))
