"""Exercise the deadline look-ahead against the isolated, migrated database."""

import asyncio
import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.application.integration_outputs import worker


@pytest.mark.asyncio
async def test_scheduler_respects_output_state_deadline_and_test_priority():
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    tenant, inst, point, due, future, draft, paused = (uuid4() for _ in range(7))
    params = dict(tenant=tenant, inst=inst, point=point, code=tenant.hex)
    try:
        async with AsyncSession(engine) as session:
            await session.execute(text("""
                INSERT INTO installation_profile(singleton_id,installation_id,role,display_name)
                VALUES (1,:inst,'EDGE','Fixture')
                ON CONFLICT(singleton_id) DO UPDATE SET installation_id=excluded.installation_id
            """), params)
            await session.execute(text("""
                INSERT INTO tenants(id,code,display_name,created_at) VALUES (:tenant,:code,'Fixture',now())
            """), params)
            for output, state, offset in (
                (due, "ACTIVE", -20), (future, "ACTIVE", 225), (draft, "DRAFT", 0), (paused, "PAUSED", -50),
            ):
                await session.execute(text("""
                    INSERT INTO integration_outputs(id,tenant_id,installation_id,name,kind,endpoint,scope_json,
                        point_ids,trigger,interval_ms,state,next_read_at)
                    VALUES (:id,:tenant,:inst,'Fixture','webhook','https://receiver.example/events','{}',
                        ARRAY[CAST(:point AS uuid)],'periodic',1000,:state,now()+interval '1 millisecond' * :offset)
                """), {**params, "id": output, "state": state, "offset": offset})
            await session.execute(text("""
                INSERT INTO integration_deliveries(id,tenant_id,output_id,event_id,revision,test,status,
                   next_attempt_at,expires_at)
                VALUES (:id,:tenant,:output,:event,1,true,'PENDING',now(),now()+interval '1 hour')
            """), {**params, "id": uuid4(), "event": uuid4(), "output": draft})
            active = {}
            run = AsyncMock()
            assert await worker._dispatch(session, active, run) == 0.225
            await asyncio.gather(*active.values())
            assert set(active) == {due, draft}
            assert run.await_count == 2
            assert await worker._dispatch(session, active, run) == 0.225
            assert run.await_count == 2
            await session.execute(text("""
                UPDATE integration_outputs SET next_read_at=now() WHERE id=:id
            """), {"id": future})
            assert await worker._dispatch(session, active, run) == worker._POLL_SECONDS
            await active[future]
            assert set(active) == {due, draft, future}
            assert run.await_count == 3
            # An idle test retry must wake the scheduler before the next 500 ms poll.
            del active[draft]
            await session.execute(text("""
                UPDATE integration_deliveries SET next_attempt_at=now()+interval '75 milliseconds'
                WHERE output_id=:id
            """), {"id": draft})
            assert await worker._dispatch(session, active, run) == 0.075
            assert draft not in active
            await session.execute(text("""
                UPDATE integration_deliveries SET status='SENDING',next_attempt_at=NULL,
                    lease_until=now()+interval '135 milliseconds',lease_id=:lease
                WHERE output_id=:id
            """), {"id": draft, "lease": uuid4()})
            assert await worker._dispatch(session, active, run) == 0.135
            assert draft not in active
            await session.rollback()
    finally:
        await engine.dispose()
