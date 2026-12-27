"""Isolated PostgreSQL report journeys. The history provider is a bounded, deterministic fixture."""

import asyncio
import csv
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from io import StringIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from factorix.application.data_api import history, signal_reader
from factorix.application.data_api.history_contracts import HistoryPoint
from factorix.application.reports import calendar, catalog, definitions, engine, jobs, worker
from factorix.application.reports.contracts import Period, Preview, Revision, Schedule, ScheduleEdit, Shift, Template, TemplateEdit
from factorix.platform.errors import AppError
from factorix.transport.http.routers import reports as routes

from test_output_acceptance_delivery import lab, report_job

START = datetime(2024, 2, 29, tzinfo=UTC)


def window(minutes, start=START):
    return Period.model_validate({"from": start, "to": start + timedelta(minutes=minutes), "timezone": "UTC"})


def block(kind, title, bindings=(), **options):
    data = dict(id=uuid4(), title=title, kind=kind, **options)
    if bindings:
        data.update(bindings=bindings)
    if kind in {"kpi", "trend", "bar", "table"}:
        data.update(decimals=2)
    if kind == "kpi":
        data.setdefault("calculation", "value")
    if kind == "table":
        data.update(sort="time_asc")
    if kind == "alarm_table":
        data.update(severity=[])
    return data


def draft(kind, blocks):
    return Template(name=kind, template_kind=kind, scope={}, timezone="UTC", blocks=blocks)


async def bind(session, lab, unit, method, **options):
    point = uuid4()
    await session.execute(text("""INSERT INTO signal_definitions(id,tenant_id,resource_id,key,display_name,
        data_type,category,status,version,created_at,updated_at,unit) SELECT :id,tenant_id,resource_id,:name,:name,
        'float64','COLLECTED','ACTIVE',1,now(),now(),:unit FROM signal_definitions WHERE id=:source"""),
        dict(id=point, name=point.hex, unit=unit, source=lab.point))
    return dict(source_id=point, origin_id=lab.node, kind="signal", schema_revision=1, mode="operational",
                method=method, unit=unit, interpolation="step", max_gap_ms=options.get("max_gap_ms", 86400000))


def fixture_history(monkeypatch, lab):
    monkeypatch.setattr(signal_reader, "history_state", lambda: {"history": True})
    monkeypatch.setattr(worker, "session_factory", lambda: lab.factory)
    by_id = {}

    async def points(provider, session, tenant, row, series, dataset, start, end, limit):
        assert tenant == lab.tenant and str(row["id"]) == series.point_id
        return [p for p in by_id.get(row["id"], []) if start <= p.timestamp < end][:limit + 1]

    monkeypatch.setattr(engine, "_points", points)
    return by_id


def point(minutes, value, quality="GOOD", start=START):
    return SimpleNamespace(timestamp=start + timedelta(minutes=minutes), value=value, quality=quality, id=str(uuid4()))


async def run(lab, template, period):
    async with lab.factory.begin() as session:
        ctx = await catalog.access(session, lab.tenant, lab.actor)
        saved = await definitions.save(session, ctx, "templates", template)
        row = await definitions.get(session, lab.tenant, "templates", saved["id"])
        job = await jobs.enqueue(session, ctx, row, period)
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert await worker.process(pool)
    async with lab.factory.begin() as session:
        job = await jobs.find(session, ctx, job["id"])
        data = await jobs.download(session, ctx, job["id"], "csv")
        return job, list(csv.DictReader(StringIO(data.decode("utf-8"))))


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["EDGE", "CENTER"])
async def test_l01_six_templates_use_authorized_sources_and_reject_unmapped(lab, monkeypatch, role):
    data = fixture_history(monkeypatch, lab)
    async with lab.factory.begin() as session:
        await session.execute(text("UPDATE installation_profile SET role=:role WHERE singleton_id=1"), {"role": role})
        ctx = await catalog.access(session, lab.tenant, lab.actor)
        assert ctx.role == role
        sources, _ = await catalog.sources(session, ctx)
        journal, metrics = [next(r for r in sources if r["kind"] == kind)
                            for kind in ("alarm_journal", "operational_metric")]
        alarm = dict(source_id=journal["id"], origin_id=lab.node, kind="alarm_journal",
                     schema_revision=1, method="alarm_summary")
        metric = dict(source_id=metrics["id"], origin_id=lab.node, kind="operational_metric",
                      schema_revision=1, method="metric_summary")
        rate = await bind(session, lab, "t/h", "integral")
        power = await bind(session, lab, "kW", "integral")
        machine = await bind(session, lab, None, "state_duration")
        data.update({rate["source_id"]: [point(0, 100)], power["source_id"]: [point(0, 4000)],
                     machine["source_id"]: [point(0, "RUN"), point(15, "STOP")]})
        templates = {
            "production": block("kpi", "Mass", [rate]),
            "energy": block("kpi", "Energy", [power, rate], calculation="ratio"),
            "equipment_downtime": block("kpi", "Downtime", [machine]),
            "alarm_event": block("alarm_table", "Journal", [alarm]),
            "data_quality_connectivity": block("kpi", "Quality", [{**power, "method": "quality_summary"}]),
            "integration": block("table", "Activity", [metric]),
        }
        for kind, section in templates.items():
            template = draft(kind, [section])
            saved = await definitions.save(session, ctx, "templates", template)
            preview = await routes.preview(routes.c.Preview(template=template, range=window(30)), routes.Context(session, ctx))
            assert saved["template_kind"] == kind and preview["sample"]
            if kind in {"alarm_event", "integration"}:
                assert preview["issues"][0]["code"] in {"NO_METRICS", "NO_JOURNAL_COVERAGE"}
                assert not preview["blocks"][0]["rows"]
            else:
                assert not preview["issues"] and preview["blocks"][0]["rows"]
        missing = draft("production", [block("kpi", "Unknown", [{**rate, "source_id": uuid4()}])])
        with pytest.raises(AppError):
            await definitions.save(session, ctx, "templates", missing)


@pytest.mark.asyncio
async def test_l05_combined_energy_ratio_and_l06_variable_rates(lab, monkeypatch):
    data = fixture_history(monkeypatch, lab)
    async with lab.factory.begin() as session:
        bindings = [await bind(session, lab, unit, "integral") for unit in ("kW", "t/h", "kW", "t/h")]
        for binding, value in zip(bindings, (4500, 125, 5200, 150)):
            data[binding["source_id"]] = [point(0, value)]
    ratio = block("kpi", "Energy intensity", bindings, calculation="ratio")
    template = draft("energy", [block("kpi", "Energy", bindings[::2]), block("kpi", "Mass", bindings[1::2]), ratio])
    job, rows = await run(lab, template, window(1440))
    assert job["status"] == "COMPLETED"
    assert [float(r["value"]) for r in rows] == [108000, 124800, 3000, 3600, 232800 / 6600]
    assert rows[-1]["unit"] == "kWh/t"
    for binding, readings in zip(bindings, [(100, 300), (100, 200), (300, 600), (50, 100)]):
        data[binding["source_id"]] = [point(0, readings[0]), point(15, readings[1])]
    job, rows = await run(lab, template, window(60))
    assert float(rows[-1]["value"]) == pytest.approx((250 + 525) / (175 + 87.5))
    assert float(rows[2]["value"]) == 175
    data[bindings[0]["source_id"]] = [point(0, 10), point(1, 20)]
    mean = block("kpi", "Temperature", [{**bindings[0], "method": "time_mean"}])
    job, rows = await run(lab, draft("production", [mean]), window(10))
    assert float(rows[0]["value"]) == 19


@pytest.mark.asyncio
async def test_l02_blank_eight_blocks_preview_copy_and_immutable_revision(lab, monkeypatch):
    data = fixture_history(monkeypatch, lab)
    period = window(10)
    async with lab.factory.begin() as session:
        ctx = await catalog.access(session, lab.tenant, lab.actor)
        journal = (await catalog.sources(session, ctx, kind="alarm_journal"))[0][0]
        alarm = dict(source_id=journal["id"], origin_id=lab.node, kind="alarm_journal",
                     schema_revision=1, method="alarm_summary")
        signal = await bind(session, lab, "°C", "sample_mean")
        data[signal["source_id"]] = [point(0, 86), point(5, 88)]
        sections = [block("header", "Header", company="Đơn vị"), block("text", "Notes", text="Nhiệt độ"),
                    *[block(kind, kind, [signal]) for kind in ("kpi", "trend", "bar", "table")],
                    block("alarm_table", "Alarms", [alarm]), block("footer", "Footer", show_revision=True, show_page=True)]
        original = draft("blank", sections)
        saved = await definitions.save(session, ctx, "templates", original)
        route = routes.Context(session, ctx)
        preview = await routes.preview(routes.c.Preview(template=original, range=period), route)
        assert len(preview["blocks"]) == 8 and preview["sample"]
        schedule = Schedule(name="Job", template_id=saved["id"], frequency="daily", timezone="UTC", local_time="06:00",
                            weekdays=[], enabled=True, grace_minutes=0, missed_policy="catch_up_one")
        await definitions.save(session, ctx, "schedules", schedule)
        copy = await routes.duplicate(saved["id"], routes.c.Revision(expected_revision=1), route)
        assert copy["id"] != saved["id"] and not copy["destination_ids"]
        assert not (await session.execute(text("SELECT id FROM report_schedules WHERE template_id=:id"),
                                          {"id": copy["id"]})).all()
        current = await definitions.get(session, lab.tenant, "templates", saved["id"])
        old = await jobs.enqueue(session, ctx, current, period)
        claimed = await worker.claim(session)
        assert old["id"] == claimed["id"]
        sections[2], sections[3] = sections[3], sections[2]
        changes = TemplateEdit.model_validate({**original.payload(), "blocks": sections,
                                               "name": "Revised", "expected_revision": 1})
        await definitions.save(session, ctx, "templates", changes, saved["id"])
        with pytest.raises(AppError):
            await definitions.save(session, ctx, "templates", changes, saved["id"])
    with ThreadPoolExecutor(max_workers=1) as pool:
        await worker.generate(claimed, pool)
    async with lab.factory.begin() as session:
        data = await jobs.download(session, ctx, old["id"], "csv")
        rows = list(csv.DictReader(StringIO(data.decode("utf-8"))))
        assert rows[0]["template_revision"] == "1" and rows[0]["block_title"] == "kpi"
        assert (await jobs.find(session, ctx, old["id"]))["template_name"] == "blank"


@pytest.mark.asyncio
@pytest.mark.parametrize("day", [date(2023, 12, 31), date(2024, 2, 28), date(2024, 2, 29)])
async def test_l03_night_shift_counts_each_boundary_once(lab, monkeypatch, day):
    data = fixture_history(monkeypatch, lab)
    shift = Shift(name="Night", timezone="Asia/Ho_Chi_Minh", periods=[
        dict(name="A", start_local="06:00", end_local="14:00"),
        dict(name="B", start_local="14:00", end_local="22:00"),
        dict(name="C", start_local="22:00", end_local="06:00")])
    async with lab.factory.begin() as session:
        ctx = await catalog.access(session, lab.tenant, lab.actor)
        saved = await definitions.save(session, ctx, "shifts", shift)
        night = calendar.shifts(shift, day)["windows"][2]
        following = calendar.shifts(shift, day + timedelta(days=1))["windows"][0]
        assert night["production_date"] == day.isoformat()
        assert night["range"]["to"] == following["range"]["from"]
        assert night["range"]["from"].startswith(day.isoformat() + "T15:00")
        signal = await bind(session, lab, "°C", "sample_mean")
    period = Period.model_validate(night["range"])
    data[signal["source_id"]] = [point(0, 10, start=period.start), point(480, 20, start=period.start)]
    template = draft("blank", [block("table", "Samples", [signal])])
    template.shift_id = saved["id"]
    template.timezone = shift.timezone
    for segment, expected in [(night, 10), (following, 20)]:
        job, rows = await run(lab, template, Period.model_validate(segment["range"]))
        assert job["status"] == "COMPLETED" and [int(row["value"]) for row in rows] == [expected]
        assert job["snapshot"]["shift"]["revision"] == 1


@pytest.mark.asyncio
async def test_l08_backfill_versions_and_l09_missing_retention(lab, monkeypatch):
    data = fixture_history(monkeypatch, lab)
    async with lab.factory.begin() as session:
        ctx = await catalog.access(session, lab.tenant, lab.actor)
        signal = await bind(session, lab, "kW", "integral", max_gap_ms=600000)
        template = draft("energy", [block("kpi", "Energy", [signal])])
    data[signal["source_id"]] = [point(0, 20), point(10, 30)]
    job, rows = await run(lab, template, window(30))
    assert job["status"] == "PARTIAL" and job["coverage"]["longest_gap_ms"] == 600000
    assert job["coverage"]["time_fraction"] == pytest.approx(2 / 3)
    async with lab.factory.begin() as session:
        saved = await jobs.download(session, ctx, job["id"], "pdf")
        data[signal["source_id"]].append(point(20, 40))
        rebuilt = await routes.regenerate(job["id"], routes.Context(session, ctx))
        assert rebuilt["id"] != job["id"] and rebuilt["version"] == 2 and rebuilt["previous_run_id"] == job["id"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert await worker.process(pool)
    async with lab.factory.begin() as session:
        second = await jobs.find(session, ctx, rebuilt["id"])
        assert second["status"] == "COMPLETED" and second["coverage"]["time_fraction"] == 1
        assert saved == await jobs.download(session, ctx, job["id"], "pdf")
        assert saved != await jobs.download(session, ctx, rebuilt["id"], "pdf")
        assert second["actor_id"] == lab.actor
        data.clear()
        preview = await routes.preview(routes.c.Preview(template=template, range=window(30)), routes.Context(session, ctx))
        assert not preview["blocks"][0]["rows"]
        assert "NO_VALID_RESULT" in {i["code"] for i in preview["issues"]}
        monkeypatch.setattr(signal_reader, "history_state", lambda: {"history": False})
        with pytest.raises(AppError) as error:
            await jobs.authorization(session, ctx, template)
        assert error.value.code == "HISTORY_UNAVAILABLE"


@pytest.mark.asyncio
async def test_l10_carry_in_machine_state_and_gap(lab, monkeypatch):
    data = fixture_history(monkeypatch, lab)
    async with lab.factory.begin() as session:
        signal = await bind(session, lab, None, "state_duration", max_gap_ms=600000)
        data[signal["source_id"]] = [point(-1, "RUN"), point(9, "RUN"), point(10, "STOP"), point(30, "TRIP")]
    job, rows = await run(lab, draft("equipment_downtime", [block("kpi", "Uptime", [signal])]), window(30))
    assert job["status"] == "PARTIAL"
    values = {r["metric"]: float(r["value"]) for r in rows}
    assert values["run_s"] == values["stop_s"] == values["unknown_s"] == 600
    assert values["trip_s"] == 0 and values["longest_stop_s"] == 600


@pytest.mark.asyncio
async def test_l11_scheduler_restart_and_skip_audit(lab, monkeypatch):
    job, _ = await report_job(lab, monkeypatch)
    now = START
    async with lab.factory.begin() as session:
        ctx = await catalog.access(session, lab.tenant, lab.actor)
        schedule = Schedule(name="Daily", template_id=job["template_id"], frequency="daily", timezone="UTC",
                            local_time="00:00", weekdays=[], enabled=True, grace_minutes=0, missed_policy="skip")
        saved = await definitions.save(session, ctx, "schedules", schedule)
        sid = saved["id"]
        for expected in ("REPORT_SCHEDULE_SKIPPED", "REPORT_SCHEDULE_CAUGHT_UP", "REPORT_SCHEDULE_CAUGHT_UP"):
            if expected != "REPORT_SCHEDULE_SKIPPED" and schedule.missed_policy == "skip":
                schedule.missed_policy = "catch_up_one"
                update = ScheduleEdit.model_validate({**schedule.payload(), "expected_revision": 1})
                await definitions.save(session, ctx, "schedules", update, sid)
            await session.execute(text("UPDATE report_schedules SET next_run_at=:due WHERE id=:id"),
                                  {"id": sid, "due": now - timedelta(days=3)})
            assert await jobs.run_due(session, now)
            assert not await jobs.run_due(session, now)
            events = (await session.execute(text("SELECT event_type FROM audit_events WHERE entity_id=:id"),
                                            {"id": sid})).scalars().all()
            assert expected in events
        assert (await session.execute(text("SELECT count(*) FROM report_runs WHERE schedule_id=:id"),
                                      {"id": sid})).scalar_one() == 1
        for revision, status in [(2, False), (3, True)]:
            update = ScheduleEdit.model_validate({**schedule.payload(), "enabled": status, "expected_revision": revision})
            saved = await definitions.save(session, ctx, "schedules", update, sid)
            assert bool(saved["next_run_at"]) == status


@pytest.mark.asyncio
async def test_l12_queue_cancel_expired_lease_and_artifact_transaction_rollback(lab, monkeypatch):
    job, destination = await report_job(lab, monkeypatch, notify=True)
    async with lab.factory.begin() as session:
        ctx = await catalog.access(session, lab.tenant, lab.actor)
        await jobs.cancel(session, ctx, job["id"])
        assert not await worker.claim(session)
        template = await definitions.get(session, lab.tenant, "templates", job["template_id"])
        period = Period.model_validate(job["snapshot"]["range"])
        current = await jobs.enqueue(session, ctx, template, period, prior=job)
        stale = await worker.claim(session)
        await session.execute(text("UPDATE report_runs SET lease_until=now()-interval '1 second' WHERE id=:id"),
                              {"id": current["id"]})
        claimed = await worker.claim(session)
        assert stale["lease_id"] != claimed["lease_id"] and claimed["attempts"] == 2
        with pytest.raises(worker.LeaseLost):
            await worker.refresh(session, stale, 99)
        result = dict(issues=[], coverage={})
        artifacts = {"pdf": b"%PDF-1.4\n%%EOF", "csv": b"fixture"}
        execute = worker.execute

        async def crash_after_first_insert(conn, query, params):
            await execute(conn, query, params)
            if "INSERT INTO report_artifacts" in query:
                raise OSError("simulated interruption")

        with monkeypatch.context() as mock:
            mock.setattr(worker, "execute", crash_after_first_insert)
            with pytest.raises(OSError):
                async with session.begin_nested():
                    await worker.finish(session, claimed, result, artifacts)
        with pytest.raises(AppError):
            await jobs.download(session, ctx, current["id"], "pdf")
        assert not (await session.execute(text("SELECT format FROM report_artifacts WHERE run_id=:id"),
                                          {"id": current["id"]})).all()
        await session.execute(text("UPDATE report_runs SET lease_until=now()-interval '1 second' WHERE id=:id"),
                              {"id": current["id"]})
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert await worker.process(pool)
        assert not await worker.process(pool)
    async with lab.factory.begin() as session:
        result = await jobs.find(session, ctx, current["id"])
        assert result["status"] == "COMPLETED" and result["attempts"] == 3
        assert (await session.execute(text("SELECT count(*) FROM integration_deliveries WHERE output_id=:id"),
                                      {"id": destination.id})).scalar_one() == 1


@pytest.mark.asyncio
async def test_l14_permission_change_during_render_and_after_publication(lab, monkeypatch):
    job, _ = await report_job(lab, monkeypatch)
    async with lab.factory.begin() as session:
        ctx = await catalog.access(session, lab.tenant, lab.actor)
        claimed = await worker.claim(session)
        await session.execute(text("UPDATE admin_accounts SET disabled_at=now() WHERE id=:id"), {"id": lab.actor})
        with pytest.raises(AppError):
            await worker.finish(session, claimed, dict(issues=[], coverage={}), {"pdf": b"%PDF-1.4\n%%EOF", "csv": b"data"})
        assert not (await session.execute(text("SELECT * FROM report_artifacts WHERE run_id=:id"),
                                          {"id": job["id"]})).all()
        await session.execute(text("UPDATE admin_accounts SET disabled_at=NULL WHERE id=:id"), {"id": lab.actor})
    with ThreadPoolExecutor(max_workers=1) as pool:
        await worker.generate(claimed, pool)
    async with lab.factory.begin() as session:
        assert (await jobs.download(session, ctx, job["id"], "pdf")).startswith(b"%PDF-")
        await session.execute(text("UPDATE resources SET archived_at=now() WHERE tenant_id=:id"), {"id": lab.tenant})
        with pytest.raises(AppError):
            await jobs.download(session, ctx, job["id"], "pdf")
        with pytest.raises(AppError):
            await jobs.download(session, ctx, job["id"], "csv")
        with pytest.raises(AppError):
            await routes.regenerate(job["id"], routes.Context(session, ctx))


@pytest.mark.asyncio
async def test_l04_local_calendar_and_utc_window_are_distinct(lab):
    async with lab.factory.begin() as session:
        ctx = await catalog.access(session, lab.tenant, lab.actor)
        schedule = Schedule(name="Local", template_id=uuid4(), frequency="daily", timezone="America/New_York",
                            local_time="00:10", weekdays=[], enabled=True, grace_minutes=20, missed_policy="skip")
        spring = datetime(2024, 3, 10, 12, tzinfo=UTC)
        local = await definitions.preview_schedule(session, ctx, schedule, spring)
        assert len(local["next"]) == 3
        ny = Period.model_validate(local["next"][0]["range"])
        assert ny.end - ny.start == timedelta(hours=23)
        schedule.timezone = "Asia/Ho_Chi_Minh"
        another = await definitions.preview_schedule(session, ctx, schedule, spring)
        vn = Period.model_validate(another["next"][0]["range"])
        assert vn.start != ny.start and vn.end - vn.start == timedelta(days=1)
        schedule.frequency = "weekly"
        schedule.weekdays = [1]
        weeks = await definitions.preview_schedule(session, ctx, schedule, spring)
        assert len(weeks["next"]) == 3
        assert all(Period.model_validate(w["range"]).end - Period.model_validate(w["range"]).start ==
                   timedelta(days=7) for w in weeks["next"])
        schedule.frequency = "monthly"
        schedule.month_day = 31
        months = await definitions.preview_schedule(session, ctx, schedule, START - timedelta(days=7))
        assert [m["range"]["to"][:10] for m in months["next"]] == ["2024-02-28", "2024-03-30", "2024-04-29"]


@pytest.mark.asyncio
@pytest.mark.parametrize("selection, reason", [
    ({"method": "batch_sum"}, "BATCH_PROVENANCE_UNAVAILABLE"),
    ({"reset_policy": "declared_reset"}, "RESET_PROVENANCE_UNAVAILABLE"),
])
async def test_report_draft_requires_evidence_without_invalidating_old_templates(lab, monkeypatch, selection, reason):
    fixture_history(monkeypatch, lab)
    async with lab.factory.begin() as session:
        who = await catalog.access(session, lab.tenant, lab.actor)
        ctx = routes.Context(session, who)
        assert (await routes.info(ctx))["history_evidence"] == []
        counter = await bind(session, lab, "kWh", "counter_delta")
        unsupported = draft("production", [block("kpi", "Quantity", [{**counter, **selection}])])
        with pytest.raises(AppError) as error:
            await routes.create_template(unsupported, ctx)
        assert error.value.code == reason
        with pytest.raises(AppError) as error:
            await routes.preview(Preview(template=unsupported, range=window(3)), ctx)
        assert error.value.code == reason
        # Simulate an existing template. Reads and correction must remain available.
        saved = await definitions.save(session, who, "templates", unsupported)
        with pytest.raises(AppError) as error:
            await routes.duplicate(saved["id"], Revision(expected_revision=1), ctx)
        assert error.value.code == reason
        edit = TemplateEdit.model_validate({**unsupported.payload(), "expected_revision": 1})
        with pytest.raises(AppError) as error:
            await routes.update_template(saved["id"], edit, ctx)
        assert error.value.code == reason
        corrected = {**counter, "reset_policy": "declared_rollover", "rollover_value": 1000}
        edit = TemplateEdit.model_validate({**draft("production", [block("kpi", "Quantity", [corrected])]).payload(),
                                            "expected_revision": 1})
        assert (await routes.update_template(saved["id"], edit, ctx))["revision"] == 2


@pytest.mark.asyncio
async def test_history_points_preserve_counter_unit_increments_and_text_through_reports(lab, monkeypatch):
    data = fixture_history(monkeypatch, lab)
    big = 2**53 + 1
    async with lab.factory.begin() as session:
        who = await catalog.access(session, lab.tenant, lab.actor)
        counter = await bind(session, lab, "pcs", "counter_delta")
        code = await bind(session, lab, "code", "quality_summary")
        for binding, kind, values in [(counter, "int64", [big, big + 1]), (code, "string", ["0012"])]:
            await session.execute(text("UPDATE signal_definitions SET data_type=:kind WHERE id=:id"),
                                  {"id": binding["source_id"], "kind": kind})
            data[binding["source_id"]] = [
                HistoryPoint(id=str(uuid4()), timestamp=START + timedelta(minutes=n), value=value,
                             source_time=None, unit=binding["unit"], quality="GOOD")
                for n, value in enumerate(values)
            ]
        template = draft("production", [
            block("kpi", "Minimum", [{**counter, "method": "min"}]),
            block("kpi", "Change", [counter]),
            block("table", "Code", [code]),
        ])
        preview = await routes.preview(Preview(template=template, range=window(1)), routes.Context(session, who))
        assert [block["rows"][0]["value"] for block in preview["blocks"]] == [str(big), 1, "0012"]
        assert preview["blocks"][0]["sources"][0]["extrema"] == {"min": str(big), "max": str(big)}
    job, rows = await run(lab, template, window(1))
    assert [row["value"] for row in rows] == [str(big), "1", "0012"]
    assert job["status"] == "COMPLETED"


@pytest.mark.asyncio
async def test_l07_rollover_and_missing_provenance_never_infer_reset_or_batch(lab, monkeypatch):
    data = fixture_history(monkeypatch, lab)
    async with lab.factory.begin() as session:
        counter = await bind(session, lab, "kWh", "counter_delta")
    data[counter["source_id"]] = [point(i, value) for i, value in enumerate((990, 1000, 0, 20))]
    reset = {**counter, "reset_policy": "declared_reset"}
    batch = {**counter, "method": "batch_sum"}
    template = draft("production", [block("kpi", "Reset", [reset]), block("kpi", "Batch", [batch])])
    job, rows = await run(lab, template, window(3))
    assert job["status"] == "PARTIAL" and [float(r["value"]) for r in rows] == [30]
    assert {"UNEXPLAINED_RESET", "BATCH_PROVENANCE_UNAVAILABLE"} <= {i["code"] for i in job["issues"]}
    data[counter["source_id"]] = [point(i, value) for i, value in enumerate((990, 999, 0, 20))]
    rollover = {**counter, "reset_policy": "declared_rollover", "rollover_value": 1000}
    job, rows = await run(lab, draft("energy", [block("kpi", "Rollover", [rollover])]), window(3))
    assert job["status"] == "COMPLETED" and float(rows[0]["value"]) == 30


@pytest.mark.asyncio
async def test_l11_two_schedulers_claim_only_one_window_on_separate_connections():
    db = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    factory = async_sessionmaker(db)
    tenant, actor, node = uuid4(), uuid4(), uuid4()
    params = dict(tenant=tenant, actor=actor, node=node, code=tenant.hex[:12], email=tenant.hex + "@example.invalid")
    try:
        async with factory.begin() as session:
            await session.execute(text("""INSERT INTO installation_profile(singleton_id,installation_id,role,display_name)
                VALUES (1,:node,'EDGE','Fixture') ON CONFLICT(singleton_id) DO NOTHING"""), params)
            await session.execute(text("""INSERT INTO tenants(id,code,display_name,created_at)
                VALUES (:tenant,:code,'Fixture',now())"""), params)
            await session.execute(text("""INSERT INTO admin_accounts(id,tenant_id,login,email,password_hash,full_name,role,created_at)
                VALUES(:actor,:tenant,:code,:email,'synthetic-unused','Fixture','ADMINISTRATOR',now())"""), params)
            ctx = await catalog.access(session, tenant, actor)
            journal = (await catalog.sources(session, ctx, kind="alarm_journal"))[0][0]
            binding = dict(source_id=journal["id"], origin_id=ctx.installation, kind="alarm_journal",
                           schema_revision=1, method="alarm_summary")
            template = draft("alarm_event", [block("alarm_table", "Journal", [binding])])
            saved = await definitions.save(session, ctx, "templates", template)
            schedule = Schedule(name="Daily", template_id=saved["id"], frequency="daily", local_time="00:00",
                                timezone="UTC", weekdays=[], enabled=True, grace_minutes=0, missed_policy="catch_up_one")
            schedule_id = (await definitions.save(session, ctx, "schedules", schedule))["id"]
            await session.execute(text("UPDATE report_schedules SET next_run_at=:now WHERE id=:id"),
                                  dict(now=START, id=schedule_id))

        async def wake():
            async with factory.begin() as session:
                return await jobs.run_due(session, START)

        assert sorted(await asyncio.gather(wake(), wake())) == [False, True]
        async with factory.begin() as session:
            runs = (await session.execute(text("SELECT id,actor_id FROM report_runs WHERE schedule_id=:id"),
                                          {"id": schedule_id})).all()
            assert len(runs) == 1 and runs[0].actor_id == actor
    finally:
        async with factory.begin() as session:
            for table in ("report_runs", "report_schedules", "report_templates", "report_revisions",
                          "audit_events", "admin_accounts"):
                await session.execute(text(f"DELETE FROM {table} WHERE tenant_id=:tenant"), params)
            await session.execute(text("DELETE FROM tenants WHERE id=:tenant"), params)
            await session.execute(text("DELETE FROM installation_profile WHERE installation_id=:node"), params)
        await db.dispose()


@pytest.mark.asyncio
async def test_l09_snapshot_uses_only_committed_current_revision_and_never_latest(lab, monkeypatch):
    model = uuid4()
    spec = {"version": 2, "root": {"type": "object", "children": [
        {"type": "field", "key": "speed", "id": "speed", "value_type": "number", "mode": "rule", "expr": "1"}
    ]}}
    samples = {}

    async def snapshots_at(tenant, group, timestamps, *, epoch):
        assert tenant == lab.tenant and group == model and epoch == 1
        return [samples[t] for t in timestamps if t in samples]

    provider = SimpleNamespace(snapshots_at=snapshots_at)
    monkeypatch.setattr(history, "get_model_snapshot_provider", lambda: provider)
    monkeypatch.setattr(catalog, "get_model_snapshot_provider", lambda: provider)
    monkeypatch.setattr(worker, "session_factory", lambda: lab.factory)
    async with lab.factory.begin() as session:
        await session.execute(text("""
            INSERT INTO output_groups(id,tenant_id,key,display_name,topic_template,projection_policy_json,
                version,status,kind,emit_policy_json,created_at,updated_at,spec_json,sample_ms,state,description)
            VALUES(:model,:tenant,'m','Model','','{}',1,'ACTIVE','STATE','{}',now(),now(),
                CAST(:spec AS jsonb),1000,'RUNNING','')
        """), {"model": model, "tenant": lab.tenant, "spec": json.dumps(spec)})
        boundary = START + timedelta(minutes=5)
        field = (await session.execute(text("""UPDATE integration_model_fields SET valid_from=:at
            WHERE model_id=:model AND field_path='speed' RETURNING point_id,unit"""),
            {"model": model, "at": boundary})).one()
        for minute, version, body in [(4, 1, {"speed": 700}), (5, 0, {"speed": 800}),
                                      (6, 1, {"speed": 10}), (7, 1, {})]:
            instant = START + timedelta(minutes=minute)
            payload = json.dumps(body)
            samples[instant] = SimpleNamespace(sampled_at=instant, body=payload, data_epoch=1, group_id=model)
            await session.execute(text("""
                INSERT INTO integration_model_receipts(tenant_id,model_id,sampled_at,evaluation_id,evaluation_epoch,
                    schema_revision,field_outcomes,body_digest)
                VALUES(:tenant,:model,:ts,:ev,1,:version,CAST(:outcome AS jsonb),:digest)
            """), dict(tenant=lab.tenant, model=model, ts=instant, ev=uuid4(), version=version,
                       outcome=json.dumps({"speed": {"quality": "GOOD"}}),
                       digest=hashlib.sha256(payload.encode()).digest()))
        binding = dict(source_id=field.point_id, origin_id=lab.node, kind="model_field", schema_revision=1,
                       mode="snapshot", method="sample_mean", unit=field.unit, max_gap_ms=60000)
        template = draft("blank", [block("table", "Current revision", [binding])])
    job, rows = await run(lab, template, window(10))
    assert job["status"] == "PARTIAL"
    assert [(r["value"], r["quality"]) for r in rows] == [("10", "GOOD"), ("", "BAD")]
    assert {"SCHEMA_REVISION_BOUNDARY", "PARTIAL_COVERAGE"} <= {i["code"] for i in job["issues"]}
    gap = next(i for i in job["issues"] if i["code"] == "PARTIAL_COVERAGE")
    assert gap["source_id"] == str(field.point_id) and gap["source_label"]
    assert datetime.fromisoformat(gap["gap_from"]) == START
    assert datetime.fromisoformat(gap["gap_to"]) == START + timedelta(minutes=6)
    samples.clear()
    async with lab.factory.begin() as session:
        ctx = await catalog.access(session, lab.tenant, lab.actor)
        preview = routes.c.Preview(template=template, range=window(10))
        with pytest.raises(AppError) as error:
            await routes.preview(preview, routes.Context(session, ctx))
        assert error.value.code == "HISTORY_UNAVAILABLE"
