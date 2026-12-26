"""Bounded operator queries against fresh disposable PG only, no network or provider reads."""

import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.application.health import system
from factorix.transport.http.routers.system_health import _bundle


@pytest.mark.asyncio
async def test_system_health_on_both_installation_roles(monkeypatch):
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    tenant, installation = uuid4(), uuid4()
    monkeypatch.setattr(system, "_historian", AsyncMock(return_value={"state": "UNKNOWN", "bytes": None}))
    try:
        async with AsyncSession(engine) as session:
            await session.execute(text("""INSERT INTO tenants(id,code,display_name,created_at)
                VALUES(:tenant,:code,'Fixture',now())"""), {"tenant": tenant, "code": tenant.hex})
            for role in ("EDGE", "CENTER"):
                await session.execute(text("""INSERT INTO installation_profile(singleton_id,installation_id,role,display_name)
                    VALUES (1,:inst,:role,'Fixture') ON CONFLICT(singleton_id)
                    DO UPDATE SET installation_id=excluded.installation_id,role=excluded.role"""),
                    {"inst": installation, "role": role})
                result = await system.system_health(session, tenant, 15)
                assert result["role"] == role and result["installation_id"] == installation
                assert result["postgres"]["bytes"] > 0 and result["storage"]["postgres_groups"]["delivery"] > 0
                assert result["freshness"]["sampled"] == 0 and result["peers"] == []
                assert _bundle(result, uuid4())["window"]["minutes"] == 15
            await session.rollback()
    finally:
        await engine.dispose()
