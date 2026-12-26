"""Exercise real output transactions in the isolated PG fixture, without any outbound network."""

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.application.integration_access import Grant, Scope
from factorix.application.integration_outputs import service, worker
from factorix.application.integration_outputs.contracts import OutputInput, OutputState
from factorix.application.integration_outputs.transport import Result
from factorix.platform.errors import AppError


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
                       VALUES (:asset,:tenant,:type_id,'kf','KF-301',now(),now())""")
            await sql("""INSERT INTO signal_definitions(id,tenant_id,resource_id,key,display_name,data_type,
                       category,status,version,created_at,updated_at)
                       VALUES (:point,:tenant,:asset,'temp','Temperature','float64','COLLECTED','ACTIVE',1,now(),now())""")
            owner = service.OutputService(session, tenant, inst)
            scope = Scope(frozenset({"values.read"}), frozenset({Grant(inst, "signal", point)}))
            draft = OutputInput(name="MES", kind="webhook", endpoint="https://receiver.example/events",
                                point_ids=[point], scope=scope.to_dict(), trigger="change", interval_ms=1000)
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
            await worker._finish(session, delivery, Result("RETRY", "HTTP_RETRY", 503))
            events, _ = await owner.deliveries(output.id, limit=10, after=None)
            assert events[0].status == "PENDING" and events[0].attempts == 1
            params["delivery"] = delivery["id"]
            await sql("UPDATE integration_deliveries SET next_attempt_at=now() WHERE id=:delivery")
            retry = await worker._claim(session, row)
            assert retry["event_id"] == delivery["event_id"] and retry["lease_id"] != delivery["lease_id"]
            await worker._finish(session, delivery, Result("SUCCESS"))  # A stale lease cannot acknowledge the new attempt.
            await worker._finish(session, retry, Result("SUCCESS", http_status=204))
            assert (await owner.get(output.id)).last_success_at is not None
            active = await owner.set_state(output.id, OutputState(state="ACTIVE", revision=1))
            assert active.revision == 2
            with pytest.raises(AppError):
                await owner.set_state(output.id, OutputState(state="PAUSED", revision=1))
            row = await owner.lock(output.id)
            sample = SimpleNamespace(model_dump=lambda **kwargs: {
                "point_id": str(point), "origin_id": str(inst), "epoch": 1, "value": 80, "quality": "GOOD",
                "freshness": "FRESH", "usable": True, "reason": None, "unit": "C",
            })
            monkeypatch.setattr(worker, "read_points", AsyncMock(return_value=[sample]))
            await worker._sample(session, row)
            await worker._sample(session, await owner.lock(output.id))
            assert (await owner.get(output.id)).pending == 1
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
            await sql("UPDATE integration_deliveries SET updated_at=now()-interval '8 days' WHERE id=:delivery")
            await worker._purge(session)
            remaining, _ = await owner.deliveries(output.id, limit=10, after=None)
            assert [event.id for event in remaining] == [latest["id"]]
            assert not (await sql("SELECT id FROM integration_delivery_attempts WHERE delivery_id=:delivery")).all()
            await session.rollback()
    finally:
        await engine.dispose()
