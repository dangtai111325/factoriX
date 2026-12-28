"""Exercise real output transactions in the isolated PG fixture, without any outbound network."""

import os
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.application.integration_access import Grant, Scope
from factorix.application.integration_outputs import events as event_routes
from factorix.application.integration_outputs import service, worker
from factorix.application.integration_outputs.contracts import OutputInput, OutputState
from factorix.application.integration_outputs.transport import Result
from factorix.platform.errors import AppError
from tools.diagnostics.output_v1 import validate


@pytest.mark.asyncio
async def test_output_authority_lease_retry_and_revoke(monkeypatch):
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    tenant, inst, type_id, asset, point = (uuid4() for _ in range(5))
    params = dict(tenant=tenant, inst=inst, type_id=type_id, asset=asset, point=point, code=tenant.hex)
    monkeypatch.setattr(service, "resolve", AsyncMock(return_value="192.168.50.3"))
    try:
        async with AsyncSession(engine) as session:

            async def sql(statement):
                return await session.execute(text(statement), params)

            await sql("""INSERT INTO installation_profile(singleton_id,installation_id,role,display_name)
                       VALUES (1,:inst,'EDGE','Fixture')
                       ON CONFLICT(singleton_id) DO UPDATE SET installation_id=excluded.installation_id""")
            await sql("""INSERT INTO tenants(id,code,display_name,created_at) VALUES (:tenant,:code,'Fixture',now())""")
            await sql("""INSERT INTO resource_types(id,tenant_id,key,name,category)
                       VALUES (:type_id,:tenant,'machine','Machine','ASSET')""")
            await sql("""INSERT INTO resources(id,tenant_id,type_id,code,name,created_at,updated_at)
                       VALUES (:asset,:tenant,:type_id,'eq','EQ-7',now(),now())""")
            await sql("""INSERT INTO signal_definitions(id,tenant_id,resource_id,key,display_name,data_type,
                       category,status,version,created_at,updated_at)
                       VALUES (:point,:tenant,:asset,'temp','Temperature','float64','COLLECTED','ACTIVE',1,now(),now())""")
            owner = service.OutputService(session, tenant, inst)
            scope = Scope(frozenset({"values.read"}), frozenset({Grant(inst, "signal", point)}))
            draft = OutputInput(
                name="MES",
                kind="webhook",
                endpoint="https://receiver.example/events",
                point_ids=[point],
                scope=scope.to_dict(),
                trigger="change",
                interval_ms=1000,
            )
            await service.check_topic(session, tenant, f"factorix/{inst}/fixture")
            output, key = await owner.create(draft)
            assert output.state == "DRAFT" and key and key not in repr(output)
            assert key not in repr(await owner.list_outputs())
            assert not await service.OutputService(session, uuid4(), inst).list_outputs()
            duplicate, second = await owner.duplicate(output.id)
            assert duplicate.state == "DRAFT" and second != key
            test = await owner.test(output.id)
            row = await owner.lock(output.id)
            delivery = await worker._claim(session, row)
            assert delivery["id"] == test.id and delivery["test"]
            raw, credentials = await worker._prepare(session, row, delivery)
            assert b'"test":true' in raw and b'"items"' not in raw and credentials["secret"] == key
            assert validate(raw).event_id == test.event_id
            await worker._finish(session, delivery, Result("RETRY", "HTTP_RETRY", 503))
            events, _ = await owner.deliveries(output.id, limit=10, after=None)
            assert events[0].status == "PENDING" and events[0].attempts == 1
            params["delivery"] = delivery["id"]
            await sql("UPDATE integration_deliveries SET next_attempt_at=now() WHERE id=:delivery")
            retry = await worker._claim(session, row)
            assert retry["event_id"] == delivery["event_id"] and retry["lease_id"] != delivery["lease_id"]
            await worker._finish(
                session, delivery, Result("SUCCESS")
            )  # A stale lease cannot acknowledge the new attempt.
            await worker._finish(session, retry, Result("SUCCESS", http_status=204))
            receipt = await owner.get(output.id)
            assert receipt.last_success_at is not None
            assert receipt.last_live_success_at is None and receipt.last_live_failure_at is None
            assert receipt.live_pending == receipt.live_failed == 0
            active = await owner.set_state(output.id, OutputState(state="ACTIVE", revision=1))
            assert active.revision == 2
            with pytest.raises(AppError):
                await owner.set_state(output.id, OutputState(state="PAUSED", revision=1))
            row = await owner.lock(output.id)
            sample = SimpleNamespace(
                model_dump=lambda **kwargs: {
                    "point_id": str(point),
                    "origin_id": str(inst),
                    "epoch": 1,
                    "value": 80,
                    "quality": "GOOD",
                    "freshness": "FRESH",
                    "usable": True,
                    "reason": None,
                    "unit": "C",
                }
            )
            monkeypatch.setattr(worker, "read_points", AsyncMock(return_value=[sample]))
            await worker._sample(session, row)
            await worker._sample(session, await owner.lock(output.id))
            receipt = await owner.get(output.id)
            assert receipt.pending == receipt.live_pending == 1
            latest = await worker._claim(session, row)
            assert not latest["test"]
            await owner.set_state(output.id, OutputState(state="REVOKED", revision=2))
            with pytest.raises(AppError):
                await worker._prepare(session, row, latest)
            await worker._finish(session, latest, Result("SUCCESS"))
            events, _ = await owner.deliveries(output.id, limit=10, after=None)
            assert {event.status for event in events} == {"SUCCESS", "CANCELLED"}
            assert (await owner.lock(output.id))["credential_ciphertext"] is None
            params["latest"] = latest["id"]
            await sql("UPDATE integration_deliveries SET created_at=now()+interval '1 second' WHERE id=:latest")
            recent, cursor = await owner.deliveries(output.id, limit=1, after=None)
            assert recent[0].id == cursor == latest["id"]
            previous, cursor = await owner.deliveries(output.id, limit=1, after=cursor)
            assert previous[0].id == test.id and cursor is None
            assert {attempt.status for attempt in previous[0].attempt_history} == {"SUCCESS", "RETRY"}
            # A revoked route retains a searchable history. Apply filters before paging.
            for trace in (test.event_id, test.id):
                matched, cursor = await owner.deliveries(
                    output.id, limit=1, after=None, status="SUCCESS", trace_id=trace,
                )
                assert [row.id for row in matched] == [test.id] and cursor is None
                assert await owner.deliveries(
                    output.id, limit=1, after=None, status="CANCELLED", trace_id=trace,
                ) == ([], None)
            assert await owner.deliveries(output.id, limit=1, after=None, trace_id=uuid4()) == ([], None)
            await sql("UPDATE integration_deliveries SET updated_at=now()-interval '8 days' WHERE id=:delivery")
            await worker._purge(session)
            remaining, _ = await owner.deliveries(output.id, limit=10, after=None)
            assert [event.id for event in remaining] == [latest["id"]]
            assert not (await sql("SELECT id FROM integration_delivery_attempts WHERE delivery_id=:delivery")).all()
            assert "alarm" in await event_routes.available_triggers(session)
            rule, incident = uuid4(), uuid4()
            params.update(rule=rule, incident=incident)
            await sql("""INSERT INTO alarm_rules(id,tenant_id,origin_id,name,source_kind,source_id,source_label,
                         enabled,revision,spec)
                         VALUES (:rule,:tenant,:inst,'Temperature','signal',:point,'Sensor',true,1,'{}')""")
            alarm = OutputInput(
                name="Alarm",
                kind="webhook",
                endpoint="https://receiver.example/events",
                point_ids=[],
                scope={"rule_ids": [str(rule)]},
                trigger="alarm",
                interval_ms=1000,
            )
            alarm_output, _ = await owner.create(alarm)
            await owner.set_state(alarm_output.id, OutputState(state="ACTIVE", revision=1))
            params["output"] = alarm_output.id
            await sql("""UPDATE alarm_rules SET spec=jsonb_build_object('destination_ids',
                         jsonb_build_array(CAST(:output AS uuid))) WHERE id=:rule""")
            await sql("""INSERT INTO alarm_incidents(id,tenant_id,origin_id,origin_epoch,origin_incident_id,rule_id,
                         rule_revision,rule_name,source_kind,source_id,source_label,severity,condition,quality,
                         state,activated_at,revision,replica)
                         VALUES (:incident,:tenant,:inst,1,:incident,:rule,1,'Temperature','signal',:point,'Sensor',
                         'HIGH','HIGH','GOOD','ACTIVE',now(),1,false)""")
            committed = []
            for seq in (1, 2):
                event = uuid4()
                committed.append(event)
                params.update(event=event, seq=seq)
                await sql("""INSERT INTO alarm_transitions(id,tenant_id,incident_id,origin_id,origin_epoch,sequence,
                         origin_transition_id,transition,occurred_at,payload)
                         VALUES (:event,:tenant,:incident,:inst,1,:seq,:event,'ACTIVATE',now(),'{}')""")
                await sql("""INSERT INTO alarm_delivery_intents(tenant_id,transition_id,output_id)
                         VALUES(:tenant,:event,:output)""")
                envelope = dict(
                    event_id=str(event),
                    type="alarm.transition",
                    rule_id=str(rule),
                    origin_id=str(inst),
                    origin_epoch=1,
                    source_kind="signal",
                    source_id=str(point),
                    rule_revision=1,
                    incident_id=str(incident),
                    sequence=seq,
                    transition="ACTIVATE",
                    occurred_at="2026-01-01T00:00:00Z",
                    severity="HIGH",
                    value=9007199254740993,
                    quality="GOOD",
                )
                assert await event_routes.enqueue_event(session, tenant, [alarm_output.id], envelope) == 1
                assert await event_routes.enqueue_event(session, tenant, [alarm_output.id], envelope) == 0
                assert await event_routes.enqueue_event(session, uuid4(), [alarm_output.id], envelope) == 0
            paused = await owner.set_state(alarm_output.id, OutputState(state="PAUSED", revision=2))
            assert paused.pending == 2
            assert not await worker._claim(session, await owner.lock(alarm_output.id))
            resumed = await owner.set_state(alarm_output.id, OutputState(state="ACTIVE", revision=3))
            assert resumed.pending == 2
            row = await owner.lock(alarm_output.id)
            first = await worker._claim(session, row)
            assert first["event_id"] == committed[0]
            raw, _ = await worker._prepare(session, row, first)
            assert validate(raw).event_id == committed[0]
            assert json.loads(raw)["value"] == "9007199254740993"
            await worker._finish(session, first, Result("RETRY"))
            assert not await worker._claim(session, row)
            params["delivery"] = first["id"]
            await sql("UPDATE integration_deliveries SET next_attempt_at=now() WHERE id=:delivery")
            retry = await worker._claim(session, row)
            assert retry["event_id"] == first["event_id"]
            assert (await worker._prepare(session, row, retry))[0] == raw
            await worker._finish(session, retry, Result("SUCCESS"))
            second = await worker._claim(session, row)
            assert second["event_id"] == committed[1]
            await sql("UPDATE alarm_rules SET revision=2 WHERE id=:rule")
            with pytest.raises(AppError):
                await worker._prepare(session, row, second)
            if "report" in await event_routes.available_triggers(session):
                template, run_id = uuid4(), uuid4()
                params.update(template=template, run_id=run_id)
                await sql("""INSERT INTO report_templates(id,tenant_id,owner_id,name,revision,spec)
                             VALUES(:template,:tenant,:inst,'Fixture',2,'{}')""")
                report = OutputInput(name="Report", kind="webhook", endpoint="https://receiver.example/events",
                                     point_ids=[], scope={"report_ids": [str(template)]}, trigger="report", interval_ms=1000)
                destination, _ = await owner.create(report)
                await owner.set_state(destination.id, OutputState(state="ACTIVE", revision=1))
                params["destination"] = destination.id
                await sql("""UPDATE report_templates SET destination_ids=ARRAY[CAST(:destination AS uuid)]
                             WHERE id=:template""")
                await sql("""INSERT INTO report_runs(id,tenant_id,actor_id,template_id,template_name,template_revision,
                             destination_ids,version,window_start,window_end,snapshot,dedup_key,status,finished_at)
                             VALUES(:run_id,:tenant,:inst,:template,'Fixture',2,ARRAY[CAST(:destination AS uuid)],1,
                             now()-interval '1 hour',now(),'{}',:code,'PARTIAL',now())""")
                report_event = dict(event="report.partial", status="PARTIAL", version=1,
                                    run_id=str(run_id), template_id=str(template))
                assert await event_routes.enqueue_report(session, tenant, [destination.id], report_event) == 1
                assert await event_routes.enqueue_report(session, tenant, [destination.id], report_event) == 0
                row = await owner.lock(destination.id)
                delivery = await worker._claim(session, row)
                raw, _ = await worker._prepare(session, row, delivery)
                payload = json.loads(raw)
                assert payload["event_id"] == str(run_id) and "rows" not in payload
                assert validate(raw).run_id == run_id
                await sql("UPDATE report_templates SET destination_ids='{}' WHERE id=:template")
                with pytest.raises(AppError):
                    await worker._prepare(session, row, delivery)
            await session.rollback()
    finally:
        await engine.dispose()
