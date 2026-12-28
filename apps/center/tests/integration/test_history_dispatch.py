"""History dispatch on real PostgreSQL, with per-stream sequences and a shared budget."""

from collections import Counter
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from apps.center.tests.integration.test_edge_review_integration import _pg, _seed_tenant, _sql
from factorix.application.replication.delivery import _due_history_rows


@pytest.mark.asyncio
async def test_history_dispatch_interleaves_streams_and_redistributes_unused_slots():
    tenant, peer = uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    offsets = {"signal_operational": 1000000, "signal_recorded": 1, "model_snapshot": 1000, "model_recorded": 700}
    async with _pg() as session:
        await _seed_tenant(session, tenant)
        await _sql(session, """
            INSERT INTO peer_trust (id, tenant_id, direction, peer_installation_id, peer_tenant_id,
                                    peer_role, peer_endpoint, peer_tls_fingerprint, credential_id)
            VALUES (:peer, :tid, 'EDGE_TO_CENTER', gen_random_uuid(), gen_random_uuid(),
                    'CENTER', 'https://center.invalid', 'fixture', gen_random_uuid())
        """, peer=peer, tid=tenant)
        for kind, offset in offsets.items():
            # A later retry and one leased row at each stream head must not block due successors.
            await _sql(session, """
                INSERT INTO replication_outbox (id,tenant_id,peer_trust_id,stream_kind,stream_generation,seq,
                    source_kind,source_id,event_key,payload_json,content_hash,state,next_attempt_at)
                SELECT gen_random_uuid(),:tid,:peer,:kind,:generation,n+:start,'signal',:source,
                    CAST(n AS text),'{}','fixture',CASE WHEN n=1 THEN 'IN_FLIGHT' ELSE 'READY' END,
                    CASE WHEN n=2 THEN now()+interval '1 hour' END
                FROM generate_series(1,250) n
            """, tid=tenant, peer=peer, kind=kind, generation=uuid4(), start=offset, source=uuid4())

        async def due():
            return await _due_history_rows(session, tenant_id=tenant, peer_trust_id=peer, now=now)

        first = await due()
        assert len(first) == 100
        for kind, offset in offsets.items():
            assert [r["seq"] for r in first if r["stream_kind"] == kind] == list(range(offset + 3, offset + 28))
        assert await due() == first
        assert not await _due_history_rows(session, tenant_id=uuid4(), peer_trust_id=peer, now=now)
        assert not await _due_history_rows(session, tenant_id=tenant, peer_trust_id=uuid4(), now=now)
        await _sql(session, """
            UPDATE replication_outbox SET state='ACKED' WHERE tenant_id=:tid AND state='READY'
              AND (stream_kind LIKE 'model_%' OR (stream_kind='signal_recorded' AND seq>6))
        """, tid=tenant)
        assert Counter(r["stream_kind"] for r in await due()) == {"signal_operational": 97, "signal_recorded": 3}
