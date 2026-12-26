"""G10/K04/F02/G11: isolated PostgreSQL row-lock and audit regression."""
import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.application.alarms import service
from factorix.transport.http.routers import audit


@pytest.mark.asyncio
async def test_concurrent_ack_is_idempotent_and_auditable():
    # Integration conftest refuses non-ephemeral targets before running.
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    tenant, origin, rule, incident, source = (uuid4() for _ in range(5))
    actors = [uuid4(), uuid4()]
    params = dict(t=tenant, o=origin, r=rule, i=incident, s=source)
    ready = asyncio.Event()

    async def acknowledge(actor):
        async with AsyncSession(engine) as session:
            await ready.wait()
            row = await service.ack(session, tenant, actor, incident, str(actor), 1)
            await session.commit()
            return row

    try:
        async with AsyncSession(engine) as session:
            await session.execute(text(
                "INSERT INTO tenants(id,code,display_name,created_at) VALUES (:t,:code,'Synthetic',now())"
            ), {**params, "code": tenant.hex})
            await session.execute(text("""
                INSERT INTO alarm_rules(id,tenant_id,origin_id,name,source_kind,source_id,source_label,
                                        enabled,revision,spec)
                VALUES (:r,:t,:o,'High','signal',:s,'Signal',true,1,'{"destination_ids":[]}'::jsonb)
            """), params)
            await session.execute(text("""
                INSERT INTO alarm_incidents(id,tenant_id,origin_id,origin_epoch,origin_incident_id,rule_id,
                    rule_revision,rule_name,source_kind,source_id,source_label,severity,condition,
                    quality,state,activated_at,revision,replica)
                VALUES (:i,:t,:o,1,:i,:r,1,'High','signal',:s,'Signal','HIGH','HIGH',
                        'GOOD','ACTIVE',now(),1,false)
            """), params)
            await session.commit()

        tasks = [asyncio.create_task(acknowledge(actor)) for actor in actors]
        ready.set()
        first, second = await asyncio.wait_for(asyncio.gather(*tasks), timeout=15)
        assert first["revision"] == second["revision"] == 2
        assert first["ack_by"] == second["ack_by"]
        assert first["ack_note"] == second["ack_note"] == str(first["ack_by"])

        async with AsyncSession(engine) as session:
            transitions = (await session.execute(text("""
                SELECT transition, sequence, actor FROM alarm_transitions WHERE tenant_id=:t
            """), params)).mappings().all()
            assert len(transitions) == 1
            assert transitions[0]["transition"] == "ACK"
            assert transitions[0]["sequence"] == 1
            assert transitions[0]["actor"] == first["ack_by"]
            result = await audit.audit_events(
                limit=1, severity=None, entity_type="alarm_incident", entity_id=incident,
                actor_id=None, event_type="ALARM_ACKNOWLEDGED", outcome="SUCCESS",
                from_time=None, to_time=None, cursor=None,
                principal={"tenant_id": tenant, "admin_id": actors[0]}, session=session,
            )
            assert len(result["items"]) == 1 and result["next_cursor"] is None
            event = result["items"][0]
            assert event["actor_id"] == first["ack_by"]
            assert event["before_json"] == {"revision": 1}
            assert event["after_json"] == {"revision": 2}
            other = await audit.audit_events(
                limit=1, severity=None, entity_type="alarm_incident", entity_id=incident,
                actor_id=None, event_type="ALARM_ACKNOWLEDGED", outcome="SUCCESS",
                from_time=None, to_time=None, cursor=None,
                principal={"tenant_id": uuid4(), "admin_id": actors[0]}, session=session,
            )
            assert not other["items"]
    finally:
        # Delete only the unique synthetic tenant's records in dependency order.
        try:
            async with AsyncSession(engine) as session:
                for table in ("alarm_delivery_intents", "alarm_transitions", "alarm_journal_heads",
                              "alarm_rule_revisions", "alarm_pending_samples", "alarm_incidents",
                              "alarm_rules", "audit_events"):
                    await session.execute(text(f"DELETE FROM {table} WHERE tenant_id=:t"), params)
                await session.execute(text("DELETE FROM tenants WHERE id=:t"), params)
                await session.commit()
        finally:
            await engine.dispose()
