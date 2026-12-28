"""PostgreSQL transaction fencing, authority checks and durable report delivery."""

import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import Request
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.application.reports import catalog, definitions, jobs, worker, engine
from factorix.application.reports.contracts import Template, Period, Schedule
from factorix.application.reports.render import render
from factorix.platform.errors import AppError
from factorix.platform.security import hash_token
from factorix.transport.http.routers import reports


@pytest.mark.asyncio
async def test_report_cleanup_with_immutable_managed_role():
    """Mirror 003_managed_grants.sql in a rolled-back test transaction."""
    db = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    role = "report_fixture_" + uuid4().hex
    try:
        async with AsyncSession(db) as session:
            if not (await session.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname=current_user"))).scalar_one():
                pytest.skip("A disposable role fixture requires the isolated PostgreSQL admin")
            await session.execute(text("CREATE TEMP TABLE report_artifacts (LIKE public.report_artifacts INCLUDING ALL)"))
            await session.execute(text(f"CREATE ROLE {role} NOLOGIN"))
            await session.execute(text(f"GRANT SELECT, INSERT, DELETE ON pg_temp.report_artifacts TO {role}"))
            await session.execute(text(f"SET LOCAL ROLE {role}"))
            assert not (await session.execute(text(
                "SELECT has_table_privilege('report_artifacts', 'UPDATE')"
            ))).scalar_one()
            # Original retention SQL fails even against an empty table.
            with pytest.raises(ProgrammingError) as denied:
                async with session.begin_nested():
                    await session.execute(text("""
                        DELETE FROM report_artifacts WHERE (tenant_id,run_id,format) IN
                        (SELECT tenant_id,run_id,format FROM report_artifacts WHERE expires_at<=now()
                            ORDER BY expires_at LIMIT 16 FOR UPDATE SKIP LOCKED)
                    """))
            assert denied.value.orig.sqlstate == "42501"
            await worker._expire_artifacts(session)
            await session.execute(text("""
                INSERT INTO report_artifacts(tenant_id,run_id,format,sha256,content,expires_at)
                SELECT gen_random_uuid(),gen_random_uuid(),'pdf',repeat('0',64),'x',
                       CASE WHEN n=18 THEN now()+interval '1 day' ELSE now() END
                FROM generate_series(1,18) n
            """))
            for remaining in (2, 1, 1):
                await worker._expire_artifacts(session)
                counts = await session.execute(text("""
                    SELECT count(*), count(*) FILTER (WHERE expires_at>now()) FROM report_artifacts
                """))
                assert counts.one() == (remaining, 1)
            await session.rollback()
    finally:
        await db.dispose()


@pytest.mark.asyncio
async def test_report_fences_and_artifact_lifecycle(monkeypatch):
    db = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    try:
        async with AsyncSession(db) as s:
            tenant, actor, node = uuid4(), uuid4(), uuid4()
            params = dict(tenant=tenant, actor=actor, node=node, code=tenant.hex[:12])

            async def sql(query, **extra):
                return await s.execute(text(query), {**params, **extra})

            await sql("INSERT INTO tenants(id,code,display_name,created_at) VALUES(:tenant,:code,'Fixture',now())")
            await sql("""INSERT INTO installation_profile(singleton_id,installation_id,role,display_name)
                VALUES(1,:node,'EDGE','Test') ON CONFLICT(singleton_id) DO UPDATE SET installation_id=excluded.installation_id,role='EDGE'""")
            await sql(
                """INSERT INTO admin_accounts(id,tenant_id,login,email,password_hash,full_name,role,created_at)
             VALUES(:actor,:tenant,:code,:email,'synthetic-unused-hash','Fixture','ADMINISTRATOR',now())""",
                email=params["code"] + "@example.invalid",
            )
            ctx = await catalog.access(s, tenant, actor)
            entries, _ = await catalog.sources(s, ctx)
            (journal,) = [r for r in entries if r["kind"] == "alarm_journal"]
            binding = dict(
                origin_id=node, source_id=journal["id"], kind="alarm_journal", schema_revision=1, method="alarm_summary"
            )
            draft = Template(
                name="Sự cố",
                scope={},
                timezone="UTC",
                template_kind="alarm_event",
                blocks=[dict(id=uuid4(), title="Alarm", kind="alarm_table", severity=[], bindings=[binding])],
            )
            scoped = draft.model_copy(deep=True)
            scoped.scope.origin_ids = [node]
            local, _ = await jobs.authorization(s, ctx, scoped)
            assert local[journal["id"]]["journal_origins"] == [node]
            scoped.scope.origin_ids = [uuid4()]
            with pytest.raises(AppError):
                await jobs.authorization(s, ctx, scoped)
            saved = await definitions.save(s, ctx, "templates", draft)
            template = await definitions.get(s, tenant, "templates", saved["id"])
            now = datetime.now(UTC)
            period = Period.model_validate({"from": now - timedelta(hours=1), "to": now, "timezone": "UTC"})
            first = await jobs.enqueue(s, ctx, template, period, request_key="same")
            assert first["id"] == (await jobs.enqueue(s, ctx, template, period, request_key="same"))["id"]
            claimed = await worker.claim(s)
            await jobs.cancel(s, ctx, first["id"])
            with pytest.raises(worker.LeaseLost):
                await worker.refresh(s, claimed, 80)
            row = await jobs.enqueue(s, ctx, template, period, prior=first)
            assert row["version"] == 2
            claimed = await worker.claim(s)
            _, _, sources = await worker.verify(s, claimed)
            block, _ = await engine.evaluate_block(
                s, ctx, draft.blocks[0], period, sources, sample=False, remaining=500
            )
            result = worker.combine([block], period, sample=False)
            artifacts = render(
                {**draft.payload(), "id": str(saved["id"]), "revision": 1}, dict(id=str(row["id"]), version=2), result
            )
            # The generating account loses write access after rendering.
            async with s.begin_nested() as savepoint:
                await sql("UPDATE admin_accounts SET role='VIEWER' WHERE id=:actor")
                with pytest.raises(AppError, match="lost access") as denied:
                    await worker.finish(s, claimed, result, artifacts)
                assert denied.value.code == "REPORT_ACCESS_CHANGED"
                count = await sql("SELECT count(*) FROM report_artifacts WHERE run_id=:id", id=row["id"])
                assert count.scalar_one() == 0
                status = await sql("SELECT status FROM report_runs WHERE id=:id", id=row["id"])
                assert status.scalar_one() == "GENERATING"
                await savepoint.rollback()
            await worker.finish(s, claimed, result, artifacts)
            assert await jobs.download(s, ctx, row["id"], "pdf") == artifacts["pdf"]
            assert await jobs.download(s, ctx, row["id"], "csv") == artifacts["csv"]
            await check_download_revocation(s, ctx, row["id"], sql, monkeypatch)
            assert (await jobs.listing(s, ctx, None, 20))["items"][0]["can_download"] or any(
                r["can_download"] for r in (await jobs.listing(s, ctx, None, 20))["items"]
            )
            schedule = Schedule(
                name="Daily",
                template_id=saved["id"],
                frequency="daily",
                local_time="00:05",
                timezone="UTC",
                weekdays=[],
                enabled=True,
                grace_minutes=0,
                missed_policy="catch_up_one",
            )
            scheduled = await definitions.save(s, ctx, "schedules", schedule)
            for _ in range(2):
                await sql(
                    "UPDATE report_schedules SET next_run_at=now()-interval '1 day' WHERE id=:id", id=scheduled["id"]
                )
                assert await jobs.run_due(s, now)
            assert (
                await sql("SELECT count(*) FROM report_runs WHERE schedule_id=:id", id=scheduled["id"])
            ).scalar_one() == 1
            await sql("UPDATE admin_accounts SET disabled_at=now() WHERE id=:actor")
            with pytest.raises(AppError):
                await worker.verify(s, claimed)
            await s.rollback()
    finally:
        await db.dispose()

async def check_download_revocation(session, ctx, run_id, sql, monkeypatch):
    token = uuid4().hex
    await sql(
        """INSERT INTO sessions (id, admin_id, token_hash, csrf_hash, expires_at, created_at)
        VALUES (:id,:actor,:token,:csrf,now()+interval '1 hour',now())""",
        id=uuid4(), token=hash_token(token), csrf=hash_token(uuid4().hex),
    )

    def request(fmt):
        return Request({
            "type": "http", "method": "GET", "path": f"{reports.BASE}/runs/{run_id}/{fmt}",
            "route": SimpleNamespace(path=f"{reports.BASE}/runs/{{run_id}}/{fmt}"),
            "path_params": {"run_id": run_id},
            "headers": [(b"cookie", f"fx_session={token}".encode())],
        })

    console = reports.Context(session, ctx)
    assert (await reports.pdf(run_id, console, request("pdf"))).body.startswith(b"%PDF-")

    async def downloads():
        return (await sql(
            "SELECT count(*) FROM audit_events WHERE entity_id=:id AND event_type='REPORT_DOWNLOADED'",
            id=run_id,
        )).scalar_one()

    assert await downloads() == 3
    fetch_one = jobs.fetch_one
    for fmt, change, code in (
        ("csv", "UPDATE sessions SET revoked_at=now() WHERE admin_id=:actor", "UNAUTHENTICATED"),
        ("pdf", "UPDATE admin_accounts SET disabled_at=now() WHERE id=:actor", "REPORT_UNAVAILABLE"),
        ("pdf", "UPDATE installation_profile SET installation_id=:id WHERE singleton_id=1", "REPORT_UNAVAILABLE"),
    ):
        async def revoke_after_read(db, query, params):
            record = await fetch_one(db, query, params)
            if "FROM report_artifacts" in query:
                await sql(change, id=uuid4())
            return record

        monkeypatch.setattr(jobs, "fetch_one", revoke_after_read)
        async with session.begin_nested() as savepoint:
            with pytest.raises(AppError) as denied:
                await reports.download(console, run_id, fmt, request(fmt))
            assert denied.value.code == code
            assert await downloads() == 3
            await savepoint.rollback()


@pytest.mark.asyncio
async def test_alarm_report_uses_transitions_and_carry_in():
    db = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    try:
        async with AsyncSession(db) as session:
            tenant, origin = uuid4(), uuid4()
            start = datetime(2026, 12, 24, tzinfo=UTC)
            period = Period.model_validate({"from": start, "to": start + timedelta(minutes=10), "timezone": "UTC"})
            async def sql(query, **params):
                return await session.execute(text(query), dict(tenant=tenant, origin=origin, **params))
            await sql("INSERT INTO tenants(id,code,display_name,created_at) VALUES(:tenant,:code,'Fixture',now())",
                      code=tenant.hex[:12])
            ids = [uuid4(), uuid4()]
            active = [start - timedelta(minutes=5), start + timedelta(minutes=1)]
            for i, iid in enumerate(ids):
                await sql("""INSERT INTO alarm_incidents(id,tenant_id,origin_id,origin_epoch,origin_incident_id,
                    rule_id,rule_revision,rule_name,source_kind,source_id,source_label,severity,condition,quality,
                    state,activated_at,acked_at,cleared_at,revision,replica)
                    VALUES(:id,:tenant,:origin,1,:id,:rule,1,'Fixture','signal',:sid,'Pump','CRITICAL','HIGH','GOOD',
                    :state,:active,:ack,:clear,1,false)""", id=iid, rule=uuid4(), sid=uuid4(),
                    state="CLEARED" if i == 0 else "ACTIVE", active=active[i],
                    ack=start+timedelta(minutes=2) if i == 0 else None,
                    clear=start+timedelta(minutes=4) if i == 0 else None)
            events = [(ids[0], "ACTIVATE", active[0]), (ids[1], "ACTIVATE", active[1]),
                      (ids[0], "ACK", start+timedelta(minutes=2)),
                      (ids[0], "CLEAR", start+timedelta(minutes=4))]
            for seq, (iid, transition, at) in enumerate(events, 1):
                await sql("""INSERT INTO alarm_transitions(id,tenant_id,incident_id,origin_id,origin_epoch,sequence,
                    origin_transition_id,transition,occurred_at,payload)
                    VALUES(:id,:tenant,:incident,:origin,1,:seq,:id,:transition,:at,'{}'::jsonb)""",
                    id=uuid4(), incident=iid, seq=seq, transition=transition, at=at)
            source = dict(id=uuid4(), origin_id=origin, label="Journal", journal_visibility="[]", journal_origins=None)
            rows, flags = await engine.alarms(session, SimpleNamespace(tenant=tenant), SimpleNamespace(kind="kpi"),
                                              period, source)
            assert not flags
            assert {r["metric"]: r["value"] for r in rows} == dict(
                opening=1, activated=1, critical=1, remaining=1, unacknowledged=1)
            await sql("DELETE FROM alarm_transitions WHERE tenant_id=:tenant AND sequence=1")
            rows, flags = await engine.alarms(session, SimpleNamespace(tenant=tenant), SimpleNamespace(kind="kpi"),
                                              period, source)
            assert "JOURNAL_INCOMPLETE" in flags
            assert {r["metric"]: r["value"] for r in rows}["activated"] == 1
            await session.rollback()
    finally:
        await db.dispose()
