"""Exercise the synchronization wire contract with the migrated isolated PG database."""

from datetime import datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from apps.center.tests.integration.test_edge_review_integration import _pg, _seed_tenant, _sql
from factorix.application.replication import delivery
from factorix.platform.errors import AppError
from factorix.transport.http.routers import sync


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["EDGE", "CENTER"])
async def test_sync_pages_and_progress_are_typed_and_role_local(monkeypatch, role):
    tenant, peer, origin, generation = (uuid4() for _ in range(4))
    monkeypatch.setattr(delivery, "get_profile", AsyncMock(return_value={"role": role}))
    async with _pg() as session:
        await _seed_tenant(session, tenant)
        params = dict(tid=tenant, peer=peer, origin=origin, gen=generation)
        await _sql(session, """
            INSERT INTO peer_trust (id,tenant_id,direction,peer_installation_id,peer_tenant_id,
                peer_role,peer_endpoint,peer_tls_fingerprint,credential_id)
            VALUES (:peer,:tid,'EDGE_TO_CENTER',:origin,gen_random_uuid(),'CENTER',
                    'https://center.invalid','fixture',gen_random_uuid())
        """, **params)
        await _sql(session, """
            INSERT INTO replication_checkpoints (tenant_id,peer_installation_id,stream_kind,stream_generation,
                received_ranges_json,applied_ranges_json)
            VALUES (:tid,:origin,'signal_operational',:gen,'[[2,7]]','[[4,5]]')
        """, **params)
        await _sql(session, """
            INSERT INTO replication_gap_ranges (id,tenant_id,origin_installation_id,stream_kind,
                reason,stream_generation,peer_trust_id)
            VALUES (gen_random_uuid(),:tid,:origin,'signal_operational','CAPTURE_FAILED',:gen,:peer)
        """, **params)
        if role == "EDGE":
            table, stamp = "replication_outbox", "updated_at"
            await _sql(session, """
                INSERT INTO replication_outbox (id,tenant_id,peer_trust_id,stream_kind,stream_generation,
                    seq,source_kind,source_id,event_key,payload_json,content_hash,state,error_code)
                SELECT gen_random_uuid(),:tid,:peer,'signal_operational',:gen,n,'signal',gen_random_uuid(),
                    CAST(n AS text),'{}','fixture',CASE WHEN n=429 THEN 'READY' ELSE 'QUARANTINED' END,'TEST'
                FROM generate_series(1,429) n
            """, **params)
        else:
            table, stamp = "replication_inbox", "received_at"
            await _sql(session, """
                INSERT INTO replication_inbox (id,tenant_id,origin_installation_id,origin_tenant_id,
                    stream_kind,stream_generation,seq,source_kind,origin_source_id,event_key,
                    payload_json,content_hash,state,reason_code)
                SELECT gen_random_uuid(),:tid,:origin,:tid,'signal_operational',:gen,n,'signal',gen_random_uuid(),
                    CAST(n AS text),'{}','fixture',CASE WHEN n=429 THEN 'RECEIVED' ELSE 'QUARANTINED' END,'TEST'
                FROM generate_series(1,429) n
            """, **params)

        app = FastAPI()
        sync.router.register(app)
        app.dependency_overrides[sync.db_session] = lambda: session
        app.dependency_overrides[sync.admin] = lambda: {"tenant_id": tenant, "admin_id": uuid4()}
        schema = app.openapi()
        for route in ("progress", "gaps", "quarantine"):
            operation = schema["paths"]["/api/v1/sync/" + route]["get"]
            assert "$ref" in operation["responses"]["200"]["content"]["application/json"]["schema"]

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver") as client:
            full = (await client.get("/api/v1/sync/progress")).json()
            assert set(full) == {"role", "stream_counts", "checkpoints"}
            assert full["checkpoints"][0]["received_ranges_json"] == [[2, 7]]
            active = (await client.get("/api/v1/sync/progress?view=active")).json()
            assert active["stream_counts"][0]["cnt"] == 1 and not active["checkpoints"]
            ledger = (await client.get("/api/v1/sync/progress?view=ledger")).json()
            assert ledger["checkpoints"][0]["applied_after_break"] == 2
            assert "received_ranges_json" not in ledger["checkpoints"][0]
            gaps = (await client.get("/api/v1/sync/gaps")).json()
            assert gaps["total"] == 1 and gaps["items"][0]["peer_trust_id"] == str(peer)

            first = (await client.get("/api/v1/sync/quarantine")).json()
            assert first["scope"] == "LOCAL" and len(first["items"]) == 200
            row = first["items"][0]
            assert row["error_code"] == "TEST" and row["stream_generation"] == str(generation)
            assert ("error_message" in row) == (role == "EDGE")
            assert ("origin_installation_id" in row) == (role == "CENTER")
            assert "payload_json" not in row
            assert datetime.fromisoformat(first["as_of"]).tzinfo is not None
            await _sql(session, f"""
                UPDATE {table} SET state='QUARANTINED', {stamp}=statement_timestamp()
                WHERE tenant_id=:tid AND seq=429
            """, tid=tenant)
            ids = [row["id"] for row in first["items"]]
            page = first
            for count in (200, 28):
                page = (await client.get("/api/v1/sync/quarantine", params={"cursor": page["next_cursor"]})).json()
                assert page["as_of"] == first["as_of"] and len(page["items"]) == count
                ids.extend(row["id"] for row in page["items"])
            assert page["next_cursor"] is None and len(set(ids)) == 428
            assert (await client.get("/api/v1/sync/quarantine?limit=1")).json()["items"][0]["seq"] == 429
            assert not (await delivery.list_quarantine_page(session, tenant_id=uuid4()))["items"]
            with pytest.raises(AppError) as exc:
                await delivery.list_quarantine_page(session, tenant_id=tenant, cursor=first["next_cursor"][4:])
            assert exc.value.code == "INVALID_QUARANTINE_CURSOR"


@pytest.mark.asyncio
async def test_gap_cursor_retains_all_428_same_time_groups_during_new_capture():
    tenant, origin, generation = uuid4(), uuid4(), uuid4()
    async with _pg() as session:
        await _seed_tenant(session, tenant)
        rows = await _sql(session, """
            WITH sources AS MATERIALIZED (SELECT gen_random_uuid() AS source FROM generate_series(1,214))
            INSERT INTO replication_gap_ranges (id,tenant_id,origin_installation_id,mapped_source_id,
                stream_kind,reason,stream_generation,created_at)
            SELECT gen_random_uuid(), :tid, :origin, source, kind, 'CAPTURE_FAILED', :gen, now()
            FROM sources CROSS JOIN (VALUES ('signal_operational'), ('signal_recorded')) AS streams(kind)
            RETURNING id
        """, tid=tenant, origin=origin, gen=generation)
        original = sorted((str(value) for value in rows.scalars()), reverse=True)
        assert len(set(original)) == 428
        app = FastAPI()
        sync.router.register(app)
        app.dependency_overrides[sync.db_session] = lambda: session
        app.dependency_overrides[sync.admin] = lambda: {"tenant_id": tenant, "admin_id": uuid4()}
        path = "/api/v1/sync/gaps"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver") as client:
            first = (await client.get(path)).json()
            new = uuid4()
            await _sql(session, """
                INSERT INTO replication_gap_ranges (id,tenant_id,origin_installation_id,
                    stream_kind,reason,stream_generation,resolution,created_at)
                VALUES (:id,:tid,:origin,'signal_recorded','CAPTURE_FAILED',:gen,'RECOVERED',statement_timestamp())
            """, id=new, tid=tenant, origin=origin, gen=generation)
            items, page = [], first
            for count in (200, 200, 28):
                assert len(page["items"]) == count
                assert page["total"] == page["unresolved"] == 428
                assert page["scope"] == "LOCAL" and page["as_of"] == first["as_of"]
                items.extend(page["items"])
                if count == 200:
                    assert page["next_cursor"]
                    page = (await client.get(path, params={"cursor": page["next_cursor"]})).json()
            assert page["next_cursor"] is None
            assert [item["id"] for item in items] == original
            sources = {item["mapped_source_id"] for item in items}
            assert len(sources) == 214 and None not in sources
            assert {(item["mapped_source_id"], item["stream_kind"]) for item in items} == {
                (source, stream) for source in sources for stream in ("signal_operational", "signal_recorded")
            }
            assert all(item["estimated_count"] is None for item in items)
            newer = (await client.get(path, params={"limit": 1})).json()
            assert newer["total"] == 429 and newer["unresolved"] == 428
            assert newer["items"][0]["id"] == str(new)
            other = await delivery.list_gap_page(session, tenant_id=uuid4(), cursor=first["next_cursor"])
            assert not other["items"] and other["total"] == 0 and other["scope"] == "LOCAL"

@pytest.mark.asyncio
async def test_fleet_state_tracks_local_work_and_sender_receipts_for_one_origin():
    from factorix.application.fleet import service
    from factorix.application.replication import adapters

    async with _pg() as session:
        tenant, fleet, origin, source, generation = (uuid4() for _ in range(5))
        await _seed_tenant(session, tenant)
        params = dict(tid=tenant, fid=fleet, edge=origin, source=source, generation=generation)
        await _sql(session, """
            INSERT INTO fleet_installations(id,tenant_id,origin_installation_id,origin_tenant_id,
                label,peer_endpoint,tls_fingerprint,enrollment_state,link_status,sync_state,last_seen_at,
                desired_policy_revision,applied_policy_revision,health_summary_json)
            VALUES (:fid,:tid,:edge,:source,'Sender','https://edge.invalid','fixture','CONFIRMED',
                'ONLINE','UP_TO_DATE',now(),1,1,'{"axes":{"sync_health":{"pending_streams": 0}}}')
        """, **params)
        await _sql(session, """
            INSERT INTO replication_checkpoints (tenant_id,peer_installation_id,stream_kind,stream_generation,
                received_ranges_json,applied_ranges_json)
            VALUES (:tid,:edge,'signal_operational',:generation,'[[3,7]]','[[5,5]]')
        """, **params)

        async def verify(state, progress, catching_up=0):
            by_id = await service.get_fleet_edge(session, tenant_id=tenant, fleet_id=fleet)
            listing = await service.list_fleet_edges(session, tenant_id=tenant, sync_state=state)
            overview = await adapters.center_fleet_overview(session, tenant)
            assert listing["summary"]["catching_up"] == overview["catching_up"] == catching_up
            for item in (by_id, listing["items"][0], overview["edges"][0]):
                assert item["sync_state"] == state and item["sync_progress"] == progress

        # A discontinuous historical checkpoint alone is not evidence of current work.
        await verify("UP_TO_DATE", "EMPTY")
        await _sql(session, """
            INSERT INTO replication_inbox (id,tenant_id,origin_installation_id,origin_tenant_id,
                stream_kind,stream_generation,seq,source_kind,origin_source_id,event_key,
                payload_json,content_hash,state)
            VALUES (gen_random_uuid(),:tid,:edge,gen_random_uuid(),'signal_operational',:generation,3,
                'signal',gen_random_uuid(),'event','{}','fixture','RECEIVED')
        """, **params)
        await verify("UP_TO_DATE", "EMPTY")  # unrelated tenant at the same installation
        for pending in ("RECEIVED", "APPLYING", "WAITING_METADATA"):
            await _sql(session, """
                UPDATE replication_inbox SET origin_tenant_id=:source, state=:state,
                    received_at=statement_timestamp() WHERE tenant_id=:tid
            """, state=pending, **params)
            await verify("CATCHING_UP", "TRANSMITTING")
            await _sql(session, """
                UPDATE replication_inbox SET received_at=statement_timestamp()-interval '13 seconds'
                WHERE tenant_id=:tid
            """, **params)
            await verify("CATCHING_UP", "CATCHING_UP", catching_up=1)
        await _sql(session, "UPDATE replication_inbox SET state='POLICY_EXCLUDED' WHERE tenant_id=:tid", **params)
        await _sql(session, "UPDATE fleet_installations SET desired_policy_revision=2 WHERE id=:fid", **params)
        await verify("CATCHING_UP", "EMPTY", catching_up=1)
        # Lost terminal ACK. A new heartbeat still advertises a live RECEIPTED stream.
        await _sql(session, """
            UPDATE fleet_installations SET applied_policy_revision=2,
                health_summary_json='{"axes":{"sync_health":{"pending_streams": 1,"oldest_pending_s": 0.2}}}'
            WHERE id=:fid
        """, **params)
        await verify("CATCHING_UP", "TRANSMITTING")
        await _sql(session, """
            UPDATE fleet_installations SET health_summary_json='{"axes":{"sync_health":{"pending_outbox": 0}}}'
            WHERE id=:fid
        """, **params)
        await verify("UP_TO_DATE", "EMPTY")
        await _sql(session, "UPDATE fleet_installations SET last_seen_at=now()-interval '1 day' WHERE id=:fid", **params)
        await verify("UNKNOWN", "EMPTY")


@pytest.mark.asyncio
async def test_heartbeat_only_counts_currently_shared_signal_history():
    from factorix.application.fleet.service import _shared_gap_counts

    tenant, origin, peer, source, resource, denied = (uuid4() for _ in range(6))
    async with _pg() as session:
        await _seed_tenant(session, tenant)
        params = dict(tid=tenant, origin=origin, sid=source, denied=denied)
        await _sql(session, """
            INSERT INTO replication_gap_ranges (id, tenant_id, origin_installation_id,
                mapped_source_id, stream_kind, resolution, reason)
            SELECT gen_random_uuid(), :tid, :origin, :sid, 'signal_operational',
                   CASE WHEN i = 1 THEN 'RECOVERED' ELSE 'UNRESOLVED' END, 'CAPTURE_FAILED'
            FROM generate_series(1, 428) AS i
        """, **params)
        await _sql(session, """
            INSERT INTO replication_gap_ranges (id, tenant_id, origin_installation_id,
                mapped_source_id, stream_kind, reason) VALUES
            (gen_random_uuid(), :tid, :origin, :denied, 'signal_operational', 'CAPTURE_FAILED'),
            (gen_random_uuid(), :tid, :origin, :sid, 'signal_recorded', 'CAPTURE_FAILED'),
            (gen_random_uuid(), :tid, gen_random_uuid(), :sid, 'signal_operational', 'CAPTURE_FAILED')
        """, **params)
        scope = {"mode": "SELECTED", "resource_ids": [str(resource)], "denied_signal_ids": [str(denied)]}
        policy = {"revision": 7, "default_mode": "FULL_HISTORY"}

        async def measure():
            return await _shared_gap_counts(
                session, tenant_id=tenant, origin=origin, trust={"id": peer, "export_scope_json": scope},
                policy=policy, signals=[{"id": sid, "resource_id": resource} for sid in (source, denied)],
                ancestors={},
            )

        assert await measure() == {"revision": 7, "total": 428, "unresolved": 427}
        policy["default_mode"] = "LATEST"
        assert await measure() is None
        policy["default_mode"] = "FULL_HISTORY"
        scope["denied_signal_ids"].append(str(source))
        assert await measure() is None
        scope["denied_signal_ids"].pop()
        await _sql(session, """
            INSERT INTO replication_gap_ranges (id, tenant_id, origin_installation_id,
                mapped_source_id, stream_kind, reason)
            SELECT gen_random_uuid(), :tid, :origin, :sid, 'signal_operational', 'CAPTURE_FAILED'
            FROM generate_series(1, 600)
        """, **params)
        assert await measure() is None
