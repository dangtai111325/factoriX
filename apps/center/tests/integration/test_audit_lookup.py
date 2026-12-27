"""Audit search on a rollback-only fixture. Labels follow current access, IDs remain stable."""
from uuid import uuid4

import pytest
from sqlalchemy import text

from factorix.platform.errors import AppError
from factorix.transport.http.routers.audit import audit_events
from test_output_acceptance_delivery import lab


@pytest.mark.asyncio
async def test_current_labels_are_role_and_tenant_bound_and_json_is_not_searchable(lab):
    async with lab.factory() as session:
        await session.execute(text("""
            INSERT INTO audit_events(id,tenant_id,event_type,actor_id,entity_type,entity_id,
                                     after_json,correlation_id,occurred_at)
            VALUES(:id,:t,'SIGNAL_UPDATED',:actor,'signal',:s,'{"debug":"private-marker"}','test',now())
        """), {"id": uuid4(), "t": lab.tenant, "actor": lab.actor, "s": lab.point})

        async def lookup(query, role="ADMINISTRATOR", tenant=lab.tenant):
            principal = {"tenant_id": tenant, "admin_id": lab.actor, "role": role}
            return (await audit_events(q=query, principal=principal, session=session))["items"]

        for q in ("Fixture", "tEmperAture", str(lab.point), str(lab.actor), "signal updated"):
            rows = await lookup(q)
            assert len(rows) == 1
            assert rows[0]["actor_label"].startswith("Fixture · ")
            assert rows[0]["object_label"] == "Temperature"
            assert rows[0]["after_json"] is None
        for q in ("private-marker", "%", "nonexistent", "example.invalid"):
            assert not await lookup(q)
        assert not await lookup("Fixture", tenant=uuid4())
        assert not await lookup("Fixture", role="AUDITOR")
        assert not await lookup("Temperature", role="AUDITOR")
        restricted, = await lookup("signal updated", role="AUDITOR")
        assert restricted["actor_label"] is restricted["object_label"] is None
        assert restricted["actor_id"] == lab.actor
        with pytest.raises(AppError):
            await lookup("x" * 121)
