"""Isolated PostgreSQL minute telemetry, without collector or production traffic."""

import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.application.integration_metrics import Metrics, snapshot


@pytest.mark.asyncio
async def test_metric_bucket_upserts_tenant_isolation_and_missingness():
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    tenant, other, installation = uuid4(), uuid4(), uuid4()
    try:
        async with AsyncSession(engine) as session:
            await session.execute(text("""INSERT INTO installation_profile(singleton_id,installation_id,role,display_name)
                VALUES (1,:inst,'EDGE','Fixture') ON CONFLICT(singleton_id) DO UPDATE SET installation_id=excluded.installation_id"""),
                {"inst": installation})
            for org in (tenant, other):
                await session.execute(text("""INSERT INTO tenants(id,code,display_name,created_at)
                    VALUES (:tenant,:code,'Fixture',now())"""), {"tenant": org, "code": org.hex})
            first = SimpleNamespace(tenant_id=tenant, installation_id=installation)
            second = SimpleNamespace(tenant_id=other, installation_id=installation)
            buffer = Metrics()
            for _ in range(2):
                buffer.record(first, "api", "latest", True, 200, 41)
                buffer.record(first, "api", "latest", False, 20, 400)
                buffer.record(second, "api", "latest", True, 1234, 60)
                buffer.record(None, "api", "other", False, 5, 3)
                assert await buffer.flush(session, buffer.take()) == 3
            result = await snapshot(session, tenant, installation, 60)
            scoped = next(c for c in result["channels"] if not c["anonymous"])
            assert (scoped["succeeded"], scoped["failed"], scoped["bytes_sent"]) == (2, 2, 440)
            assert scoped["p95_upper_ms"] == 500 and sum(scoped["histogram"]) == 4
            assert next(c for c in result["channels"] if c["anonymous"])["failed"] == 2
            assert not (await snapshot(session, tenant, uuid4(), 60))["channels"]
            await session.rollback()
    finally:
        await engine.dispose()
