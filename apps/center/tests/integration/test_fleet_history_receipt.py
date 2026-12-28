"""A fleet clock needs durable history for the exact peer and a current grant."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from apps.center.tests.integration.test_edge_review_integration import (
    _map_signal, _pg, _seed_replica_peer, _seed_tenant, _sql,
)
from factorix.application.fleet import service
from factorix.application.replication import delivery
from factorix.transport.http.routers import fleet


@pytest.mark.asyncio
async def test_fleet_history_clock_tracks_only_retained_and_readable_applied_history():
    tid, origin, otid, source, mapped = (uuid4() for _ in range(5))
    async with _pg() as session:
        await _seed_tenant(session, tid, materializer=True)
        fid = await _seed_replica_peer(session, tid=tid, origin=origin, origin_tenant=otid)
        other = await _seed_replica_peer(session, tid=tid, origin=uuid4(), origin_tenant=uuid4())
        await _map_signal(session, tid, origin, otid, source, mapped)
        trust = (await _sql(session, """
            SELECT id, credential_id, key_version FROM peer_trust WHERE fleet_installation_id=:id
        """, id=fid)).one()
        peer = dict(tenant_id=tid, origin_installation_id=origin, origin_tenant_id=otid, fleet_installation_id=fid,
                    peer_trust_id=trust.id, credential_id=trust.credential_id, key_version=trust.key_version)

        async def clock():
            edge = await service.get_fleet_edge(session, tenant_id=tid, fleet_id=fid)
            assert "_center_history" not in edge["health_summary"]
            return edge["last_history_applied_at"]

        payload = {"event_time": (datetime.now(timezone.utc) - timedelta(hours=8)).isoformat(),
                   "protocol_version": 1, "data_type": "float64", "quality": "GOOD", "value": 42.5}
        event = {"stream_kind": "signal_operational", "stream_generation": str(uuid4()), "seq": 1,
                 "event_key": "point-1", "source_kind": "signal", "origin_source_id": str(source),
                 "payload": payload, "content_hash": delivery.canonical_hash(payload)}
        assert await clock() is None
        result = await delivery.ingest_replication_batch(session, peer=peer, body={"events": [event]})
        assert result["results"][0]["status"] == "RECEIVED"
        await session.commit()
        assert await clock() is None

        class Writer:
            async def write_replica_records(self, tenant, records):
                assert tenant == tid and records[0]["mapped_id"] == mapped
                return SimpleNamespace(succeeded_ids=[r["inbox_id"] for r in records], failures=[])

        class FailedWriter:
            async def write_replica_records(self, tenant, records):
                raise RuntimeError("No acknowledgement")

        assert (await delivery.run_center_materializer_cycle(session, td_client=FailedWriter()))["td_failed"] == 1
        assert await clock() is None
        assert (await delivery.run_center_materializer_cycle(session, td_client=Writer()))["applied"] == 1
        applied = (await _sql(session, "SELECT applied_at FROM replication_inbox WHERE tenant_id=:tid", tid=tid)).scalar_one()
        assert applied and applied == await clock()
        assert applied > datetime.fromisoformat(payload["event_time"])
        await service.handle_heartbeat(session, peer, {"local_signals": 2, "_center_history": {"id": "invalid"}})
        assert applied == await clock()

        app = FastAPI()
        fleet.router.register(app)
        app.dependency_overrides[fleet.db_session] = lambda: session
        app.dependency_overrides[fleet.admin] = lambda: {"tenant_id": tid, "admin_id": uuid4()}
        app.dependency_overrides[fleet._require_fleet] = lambda: {}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver") as client:
            page = (await client.get("/api/v1/fleet/edges")).raise_for_status().json()
            by_id = {e["id"]: e for e in page["items"]}
            detail = (await client.get(f"/api/v1/fleet/edges/{fid}")).raise_for_status().json()
            assert page["total"] == 2 and by_id[str(other)]["last_history_applied_at"] is None
            for edge in (by_id[str(fid)], detail):
                assert edge["health_summary"]["local_signals"] == 2 and "_center_history" not in edge["health_summary"]
                assert datetime.fromisoformat(edge["last_history_applied_at"]) == applied

        # A later general sync or checkpoint does not advance the history clock.
        await _sql(session, "UPDATE fleet_installations SET last_successful_sync_at=clock_timestamp() WHERE id=:id", id=fid)
        await _sql(session, "UPDATE replication_checkpoints SET updated_at=clock_timestamp() WHERE tenant_id=:t", t=tid)
        assert await clock() == applied
        for sql in (
            """INSERT INTO replication_checkpoints
               (tenant_id, peer_installation_id, stream_kind, stream_generation, updated_at)
               SELECT tenant_id, peer_installation_id, stream_kind, gen_random_uuid(), clock_timestamp()
               FROM replication_checkpoints WHERE tenant_id=:t""",
            "UPDATE replication_inbox SET td_applied=false WHERE tenant_id=:t",
            "UPDATE replication_inbox SET origin_tenant_id=gen_random_uuid() WHERE tenant_id=:t",
            "UPDATE replication_inbox SET state='FENCED' WHERE tenant_id=:t",
            "UPDATE replication_inbox SET source_epoch=2 WHERE tenant_id=:t",
            "DELETE FROM replica_history_records WHERE tenant_id=:t",
            "DELETE FROM replication_inbox WHERE tenant_id=:t",
            "DELETE FROM replication_checkpoints WHERE tenant_id=:t",
            "UPDATE replication_inbox SET stream_generation=gen_random_uuid() WHERE tenant_id=:t",
            "UPDATE replica_history_records SET applied_at=applied_at-interval '1 second' WHERE tenant_id=:t",
            "UPDATE replica_signals SET accessible=false WHERE tenant_id=:t",
            "UPDATE peer_trust SET state='REVOKED' WHERE tenant_id=:t",
            "UPDATE fleet_installations SET enrollment_state='REVOKED' WHERE tenant_id=:t",
            "UPDATE fleet_installations SET health_summary_json='{}' WHERE tenant_id=:t",
        ):
            tx = await session.begin_nested()
            try:
                await _sql(session, sql, t=tid)
                assert await clock() is None, sql
            finally:
                await tx.rollback()
        assert await clock() == applied
        # Next successful batch replaces the receipt, not its event time.
        event.update(seq=2, event_key="point-2")
        result = await delivery.ingest_replication_batch(session, peer=peer, body={"events": [event]})
        assert result["results"][0]["status"] == "RECEIVED"
        await session.commit()
        assert await clock() == applied
        assert (await delivery.run_center_materializer_cycle(session, td_client=Writer()))["applied"] == 1
        newer = (await _sql(session, "SELECT applied_at FROM replication_inbox WHERE tenant_id=:tid AND seq=2",
                            tid=tid)).scalar_one()
        assert newer > applied and await clock() == newer
        await delivery.handle_epoch_transition(session, peer=peer, body={"new_epoch": 2})
        assert await clock() is None


@pytest.mark.asyncio
async def test_recorded_model_clock_requires_the_particular_field_to_remain_visible():
    tid, origin, otid, model, mapped = (uuid4() for _ in range(5))
    async with _pg() as session:
        await _seed_tenant(session, tid, materializer=True)
        fid = await _seed_replica_peer(session, tid=tid, origin=origin, origin_tenant=otid)
        await _sql(session, """INSERT INTO replica_identity_map
            (id, tenant_id, origin_installation_id, origin_tenant_id, kind, origin_id, center_id)
            VALUES (:id, :tid, :origin, :otid, 'model', :model, :mapped)""",
            id=uuid4(), tid=tid, origin=origin, otid=otid, model=model, mapped=mapped)
        await _sql(session, """INSERT INTO replica_models
            (center_id, tenant_id, origin_installation_id, origin_id, name, fields_json)
            VALUES (:cid, :tid, :origin, :oid, 'Model', CAST(:fields AS jsonb))""",
            cid=mapped, tid=tid, origin=origin, oid=model, fields='[{"path":"a"},{"path":"b"}]')
        peer = dict(tenant_id=tid, origin_installation_id=origin, origin_tenant_id=otid)
        payload = {"event_time": datetime.now(timezone.utc).isoformat(), "protocol_version": 1,
                   "data_type": "float64", "source": {"field_path": "a"}, "quality": "GOOD", "value": 42.5}
        event = {"stream_kind": "model_recorded", "stream_generation": str(uuid4()), "seq": 1,
                 "event_key": "field-1", "source_kind": "model", "origin_source_id": str(model),
                 "payload": payload, "content_hash": delivery.canonical_hash(payload)}

        class ModelWriter:
            async def write_replica_records(self, tenant, records):
                return SimpleNamespace(succeeded_ids=[r["inbox_id"] for r in records], failures=[])

        result = await delivery.ingest_replication_batch(session, peer=peer, body={"events": [event]})
        assert result["results"][0]["status"] == "RECEIVED"
        await session.commit()
        assert (await delivery.run_center_materializer_cycle(session, td_client=ModelWriter()))["applied"] == 1
        assert (await service.get_fleet_edge(session, tenant_id=tid, fleet_id=fid))["last_history_applied_at"]
        await _sql(session, """UPDATE peer_trust SET export_scope_json=CAST(:scope AS jsonb) WHERE tenant_id=:t""",
                   scope='{"mode":"ALL","denied_field_paths":["a"]}', t=tid)
        assert (await service.get_fleet_edge(session, tenant_id=tid, fleet_id=fid))["last_history_applied_at"] is None
