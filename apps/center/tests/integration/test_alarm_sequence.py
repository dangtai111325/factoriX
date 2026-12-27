"""Alarm evaluate and resume across a tied batch, without a running device."""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from apps.center.tests.integration.test_edge_review_integration import _pg, _seed_tenant, _sql
from factorix.application.alarms import service
from factorix.application.alarms.contracts import RuleDraft


@pytest.mark.asyncio
async def test_tied_samples_follow_source_sequence_across_tick_and_owner_change(monkeypatch):
    tenant, origin, rule, source = (uuid4() for _ in range(4))
    spec = RuleDraft(name="Threshold", source_kind="signal", source_id=source, condition="HIGH",
                     threshold=80, clear_threshold=70, activation_delay_ms=0, clear_delay_ms=0)
    monkeypatch.setattr(service, "readings", AsyncMock(return_value={}))
    async with _pg() as session:
        await _seed_tenant(session, tenant)
        keys = dict(tid=tenant, origin=origin, rid=rule, sid=source)
        await _sql(session, """
            INSERT INTO installation_profile (singleton_id, installation_id, role, display_name)
            VALUES (1, :origin, 'EDGE', 'Station')
            ON CONFLICT (singleton_id) DO UPDATE SET installation_id=excluded.installation_id
        """, **keys)
        await _sql(session, """
            INSERT INTO alarm_rules (id, tenant_id, origin_id, name, source_kind, source_id,
                                     source_label, enabled, revision, spec)
            VALUES (:rid, :tid, :origin, 'Threshold', 'signal', :sid, 'Reading', true, 1, CAST(:spec AS jsonb))
        """, **keys, spec=spec.model_dump_json())
        # Legacy scalar, then 66 sequenced samples with UIDs in reverse order.
        await _sql(session, """
            INSERT INTO alarm_pending_samples (tenant_id,rule_id,rule_revision,epoch,event_id,
                                                source_at,received_at,value_json,quality)
            SELECT :tid,:rid,1,1,CAST(1000-i AS text),now(),now(),
                   CASE WHEN i=0 THEN '10'::jsonb ELSE jsonb_build_object(
                       'version',1,'sequence',i,'value',CASE WHEN i%2=1 THEN 90 ELSE 10 END) END,'GOOD'
            FROM generate_series(0,66) i
        """, **keys)
        for remaining, last in ((3, 63), (0, 66), (0, 66)):
            await _sql(session, "UPDATE alarm_rules SET next_due=now() WHERE id=:rid", **keys)
            assert await service.tick(session, uuid4()) == 1
            count = await _sql(session, "SELECT count(*) FROM alarm_pending_samples WHERE rule_id=:rid", **keys)
            assert count.scalar_one() == remaining
            state = (await _sql(session, "SELECT runtime FROM alarm_rules WHERE id=:rid", **keys)).scalar_one()
            assert state["last_event_sequence"] == last
            assert state["last_event"][1] == str(1000 - last)
        journal = await _sql(session, """
            SELECT transition FROM alarm_transitions WHERE tenant_id=:tid ORDER BY sequence
        """, **keys)
        assert journal.scalars().all() == ["ACTIVATE", "CLEAR"] * 33
