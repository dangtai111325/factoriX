"""PostgreSQL evidence for event, delivery and attempt counts in a half-open window."""
from datetime import datetime, timedelta, timezone
import os
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.application.integration_metrics import delivery_activity


@pytest.mark.asyncio
async def test_delivery_activity_counts_distinct_events_retries_and_window():
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    tenant, other, installation, event = (uuid4() for _ in range(4))
    out1, out2, out_other, d1, d2, d_other = (uuid4() for _ in range(6))
    start = datetime(2026, 12, 1, 10, tzinfo=timezone.utc)
    end = start + timedelta(minutes=1)
    try:
        async with AsyncSession(engine) as session:
            async def sql(statement, **params):
                return await session.execute(text(statement), params)

            await sql("""INSERT INTO installation_profile(singleton_id,installation_id,role,display_name)
                VALUES (1,:id,'EDGE','Fixture') ON CONFLICT(singleton_id)
                DO UPDATE SET installation_id=excluded.installation_id""", id=installation)
            for org in (tenant, other):
                await sql("INSERT INTO tenants(id,code,display_name,created_at) VALUES (:id,:code,'Fixture',now())",
                          id=org, code=org.hex)
            for output, org in ((out1, tenant), (out2, tenant), (out_other, other)):
                await sql("""INSERT INTO integration_outputs
                    (id,tenant_id,installation_id,name,kind,endpoint,scope_json,point_ids,trigger,interval_ms,state,qos)
                    VALUES (:id,:tenant,:installation,'Fixture','mqtt','mqtts://fixture.invalid',
                            '{}'::jsonb,ARRAY[CAST(:point AS uuid)],'periodic',1000,'DRAFT',1)""",
                          id=output, tenant=org, installation=installation, point=uuid4())
            for delivery, output, org in ((d1, out1, tenant), (d2, out2, tenant), (d_other, out_other, other)):
                await sql("""INSERT INTO integration_deliveries
                    (id,tenant_id,output_id,revision,event_id,status,expires_at)
                    VALUES (:id,:tenant,:output,1,:event,'SUCCESS',:expires)""",
                          id=delivery, tenant=org, output=output, event=event, expires=end+timedelta(days=1))

            async def attempt(delivery, at, duration, status, reason=None):
                await sql("""INSERT INTO integration_delivery_attempts
                    (id,delivery_id,started_at,finished_at,status,reason,payload_bytes)
                    VALUES (:id,:delivery,:at,:finished,:status,:reason,10)""",
                          id=uuid4(), delivery=delivery, at=at,
                          finished=at+timedelta(milliseconds=duration) if duration is not None else None,
                          status=status, reason=reason)

            await attempt(d1, start-timedelta(seconds=1), 20, "RETRY")
            await attempt(d1, start, 10, "SUCCESS")
            await attempt(d2, start+timedelta(seconds=1), 50, "SUCCESS", "BEST_EFFORT")
            await attempt(d2, start+timedelta(seconds=2), 10001, "FAILED")
            await attempt(d2, end, 2, "SUCCESS")
            await attempt(d_other, start, 1, "SUCCESS")
            [group] = await delivery_activity(session, tenant, installation, start, end)
            assert {k: group[k] for k in ("unique_events","deliveries","attempts","retries",
                                          "succeeded","best_effort","failed","timed_attempts")} == {
                "unique_events": 1, "deliveries": 2, "attempts": 3, "retries": 2,
                "succeeded": 1, "best_effort": 1, "failed": 1, "timed_attempts": 3,
            }
            assert group["histogram"][0:2] == [1, 1] and group["histogram"][-1] == 1
            assert group["p95_upper_ms"] is None
            assert await delivery_activity(session, tenant, uuid4(), start, end) == []
            await session.rollback()
    finally:
        await engine.dispose()
