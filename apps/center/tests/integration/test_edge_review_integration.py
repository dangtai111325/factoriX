"""Isolated PostgreSQL and TDengine coverage for selected Edge review scenarios."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.application.fleet.service import confirm_credential_rotation, handle_heartbeat, rotate_fleet_credential
from factorix.application.replication.catalog_export import canonical_hash, canonical_json
from factorix.application.replication.delivery import (
    ingest_replication_batch,
    run_center_materializer_cycle,
)
from factorix.modules.history_repository import TDengineHistoryRepository
from factorix.platform.security import encrypt_secret, hash_token, new_token
from factorix.platform.tdengine import TDEngineClient, TDEngineConfig


@pytest.mark.asyncio
async def test_real_tdengine_composite_key_and_fidelity_r04_r05() -> None:
    """R04 & R05: Real TDengine 3.4.3.9 preserves same-timestamp distinct event_keys, int64, quotes, and long JSON."""
    dsn = os.environ.get("FACTORIX_TDENGINE_DSN", "")
    if not dsn:
        pytest.skip("FACTORIX_TDENGINE_DSN not set")
    td = TDEngineClient(TDEngineConfig(dsn=dsn, db_prefix="fx_test_rep_"))
    tid = uuid4()
    mapped_id = uuid4()
    oiid = uuid4()
    ts_same = datetime(2026, 12, 2, 10, 0, 0, 123456, tzinfo=timezone.utc)
    big_int = (1 << 62) + 987654321
    quote_str = "Machine 'A1' \\ Temp OK — Tiếng Việt"
    long_json = {"payload": "x" * 12000, "note": "O'Reilly"}

    try:
        res = await td.write_replica_records(
            tid,
            [
                {
                    "inbox_id": "i1",
                    "mapped_id": mapped_id,
                    "origin_inst_id": oiid,
                    "stream_kind": "signal_operational",
                    "event_key": "ek-same-ts-1",
                    "event_time": ts_same,
                    "value_type": "int64",
                    "value": big_int,
                    "source_quality": "GOOD",
                    "origin_epoch": 1,
                    "content_hash": "h1",
                },
                {
                    "inbox_id": "i2",
                    "mapped_id": mapped_id,
                    "origin_inst_id": oiid,
                    "stream_kind": "signal_operational",
                    "event_key": "ek-same-ts-2",
                    "event_time": ts_same,
                    "value_type": "int64",
                    "value": big_int + 1,
                    "source_quality": "GOOD",
                    "origin_epoch": 1,
                    "content_hash": "h2",
                },
                {
                    "inbox_id": "i3",
                    "mapped_id": mapped_id,
                    "origin_inst_id": oiid,
                    "stream_kind": "signal_operational",
                    "event_key": "ek-str",
                    "event_time": ts_same,
                    "value_type": "string",
                    "value": quote_str,
                    "source_quality": "GOOD",
                    "origin_epoch": 1,
                    "content_hash": "h3",
                },
                {
                    "inbox_id": "i4",
                    "mapped_id": mapped_id,
                    "origin_inst_id": oiid,
                    "stream_kind": "model_snapshot",
                    "event_key": "ek-json",
                    "event_time": ts_same,
                    "value_type": "json",
                    "value": long_json,
                    "source_quality": "GOOD",
                    "origin_epoch": 1,
                    "content_hash": "h4",
                },
            ],
        )
        assert set(res.succeeded_ids) == {"i1", "i2", "i3", "i4"}
        assert not res.failures

        repo = TDengineHistoryRepository(td)
        int_rows, trunc = await repo.query_replica_history(
            tid,
            mapped_source_id=mapped_id,
            stream_kinds=("signal_operational",),
            value_type="int64",
            active_epoch=1,
            start_dt=ts_same - timedelta(seconds=1),
            end_dt=ts_same + timedelta(seconds=1),
            max_points=10,
        )
        assert not trunc
        assert len(int_rows) == 2
        assert {r["value"] for r in int_rows} == {big_int, big_int + 1}

        str_rows, _ = await repo.query_replica_history(
            tid,
            mapped_source_id=mapped_id,
            stream_kinds=("signal_operational",),
            value_type="string",
            active_epoch=1,
            start_dt=ts_same - timedelta(seconds=1),
            end_dt=ts_same + timedelta(seconds=1),
            max_points=10,
        )
        assert len(str_rows) == 1
        assert str_rows[0]["value"] == quote_str

        json_rows, _ = await repo.query_replica_history(
            tid,
            mapped_source_id=mapped_id,
            stream_kinds=("model_snapshot",),
            value_type="json",
            active_epoch=1,
            start_dt=ts_same - timedelta(seconds=1),
            end_dt=ts_same + timedelta(seconds=1),
            max_points=10,
        )
        assert len(json_rows) == 1
        assert isinstance(json_rows[0]["value"], dict)
        assert len(json_rows[0]["value"]["payload"]) == 12000
    finally:
        await td.execute_sql(f"DROP DATABASE IF EXISTS fx_test_rep_{tid.hex}")
        await td.close()


@asynccontextmanager
async def _pg(url=None):
    url = url or os.environ.get("FACTORIX_DATABASE_URL")
    if not url:
        pytest.skip("FACTORIX_DATABASE_URL not set")
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            transaction = await conn.begin()
            try:
                async with AsyncSession(bind=conn, join_transaction_mode="create_savepoint") as session:
                    yield session
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


@asynccontextmanager
async def _td(tid: UUID):
    dsn = os.environ.get("FACTORIX_TDENGINE_DSN")
    if not dsn:
        pytest.skip("FACTORIX_TDENGINE_DSN not set")
    client = TDEngineClient(TDEngineConfig(dsn=dsn, db_prefix="fx_test_rep_"))
    try:
        yield client
    finally:
        try:
            await client.execute_sql(f"DROP DATABASE IF EXISTS fx_test_rep_{tid.hex}")
        finally:
            await client.close()


async def _sql(session, sql, **params):
    return await session.execute(text(sql), params)


async def _seed_tenant(session, tid, *, materializer=False):
    await _sql(session, "INSERT INTO tenants (id, code, display_name, created_at) VALUES (:id, :code, 'Edge review test', now())", id=tid, code=tid.hex[:12])
    if materializer:
        # The worker selects across tenants. Refuse a shared queue, and roll back the role change.
        count = await _sql(session, "SELECT count(*) FROM replication_inbox WHERE state IN ('RECEIVED', 'WAITING_METADATA')")
        assert count.scalar_one() == 0
        await _sql(session, """
            INSERT INTO installation_profile (singleton_id, installation_id, role, display_name)
            VALUES (1, :id, 'CENTER', 'Integration Center')
            ON CONFLICT (singleton_id) DO UPDATE SET role = 'CENTER'
        """, id=uuid4())


async def _map_resource(session, tid, origin, origin_tenant, mapped):
    """Include both sides of the catalog identity used to authorize resource ancestry."""
    source = uuid4()
    await _sql(session, """
        INSERT INTO replica_identity_map (id, tenant_id, origin_installation_id, origin_tenant_id, kind, origin_id, center_id)
        VALUES (:id, :tid, :origin, :otid, 'resource', :source, :mapped)
    """, id=uuid4(), tid=tid, origin=origin, otid=origin_tenant, source=source, mapped=mapped)
    await _sql(session, """
        INSERT INTO replica_resources (center_id, tenant_id, origin_installation_id, origin_id, type_key, code, name)
        VALUES (:cid, :tid, :origin, :oid, 'fixture', 'FIX', 'Fixture resource')
    """, cid=mapped, tid=tid, origin=origin, oid=source)


async def _map_signal(session, tid, origin, origin_tenant, source, mapped, *, with_catalog=True):
    await _sql(session, """
        INSERT INTO replica_identity_map (id, tenant_id, origin_installation_id, origin_tenant_id, kind, origin_id, center_id)
        VALUES (:id, :tid, :origin, :otid, 'signal', :source, :mapped)
    """, id=uuid4(), tid=tid, origin=origin, otid=origin_tenant, source=source, mapped=mapped)
    if with_catalog:
        catalog_resource = uuid4()
        await _map_resource(session, tid, origin, origin_tenant, catalog_resource)
        await _sql(session, """
            INSERT INTO replica_signals (center_id, tenant_id, origin_installation_id, origin_id, mapped_resource_id,
                key, display_name, data_type)
            VALUES (:cid, :tid, :origin, :source, :rid, 'fixture_signal', 'Fixture signal', 'float64')
        """, cid=mapped, tid=tid, origin=origin, source=source, rid=catalog_resource)


async def _seed_replica_peer(session, *, tid, origin, origin_tenant, fleet=None, live_transport="LEGACY"):
    fp = "a" * 64
    if fleet is None:
        fleet = uuid4()
        await _sql(session, """
            INSERT INTO fleet_installations (id, tenant_id, origin_installation_id, origin_tenant_id, label,
                peer_endpoint, tls_fingerprint, enrollment_state)
            VALUES (:id, :tid, :origin, :otid, 'Fixture Edge', 'https://edge.invalid', :fp, 'CONFIRMED')
        """, id=fleet, tid=tid, origin=origin, otid=origin_tenant, fp=fp)
    await _sql(session, """
        INSERT INTO peer_trust (id, tenant_id, fleet_installation_id, direction, peer_installation_id, peer_tenant_id,
            peer_role, peer_endpoint, peer_tls_fingerprint, credential_id, live_transport)
        VALUES (:id, :tid, :fleet, 'CENTER_TO_EDGE', :origin, :otid, 'EDGE', 'https://edge.invalid', :fp, :cred, :transport)
    """, id=uuid4(), tid=tid, fleet=fleet, origin=origin, otid=origin_tenant, fp=fp, cred=uuid4(), transport=live_transport)
    return fleet


@pytest.mark.asyncio
async def test_real_pg_migration_0020_schema_columns() -> None:
    async with _pg() as session:
        result = await _sql(session, """
            SELECT column_name FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = 'peer_trust'
        """)
        assert {"local_paused", "center_paused", "security_suspended", "pending_outbox_bytes", "rotation_state"} <= set(result.scalars())
        assert (await _sql(session, "SELECT to_regclass('replication_epoch_transitions') IS NOT NULL")).scalar_one()


@pytest.mark.asyncio
async def test_real_pg_tdengine_strict_ack_and_hash_rejection_r03() -> None:
    class UnavailableWriter:
        async def write_replica_records(self, tid, records):
            raise RuntimeError("simulated TDengine write failure")

    tid, origin, origin_tenant, source, mapped, generation = (uuid4() for _ in range(6))
    event_time = datetime.now(timezone.utc)
    payload = {"event_time": event_time.isoformat(), "protocol_version": 1, "data_type": "float64", "quality": "GOOD", "value": 42.5}
    event = {
        "stream_kind": "signal_operational", "stream_generation": str(generation), "seq": 1,
        "event_key": "point-1", "source_kind": "signal", "origin_source_id": str(source), "payload": payload,
    }
    peer = {"tenant_id": tid, "origin_installation_id": origin, "origin_tenant_id": origin_tenant}
    async with _pg() as session, _td(tid) as td:
        await _seed_tenant(session, tid, materializer=True)
        await _map_signal(session, tid, origin, origin_tenant, source, mapped)
        await _seed_replica_peer(session, tid=tid, origin=origin, origin_tenant=origin_tenant)

        async def inbox():
            return (await _sql(session, "SELECT state, td_applied FROM replication_inbox WHERE tenant_id = :tid", tid=tid)).one_or_none()

        async def checkpoint():
            return (await _sql(session, "SELECT contiguous_received, contiguous_applied FROM replication_checkpoints WHERE tenant_id = :tid", tid=tid)).one()

        reply = await ingest_replication_batch(session, peer=peer, body={"events": [{**event, "content_hash": "0" * 64}]})
        assert (reply["results"][0]["status"], reply["results"][0]["reason"]) == ("REJECTED", "HASH_MISMATCH")
        assert await inbox() is None
        reply = await ingest_replication_batch(session, peer=peer, body={"events": [{**event, "content_hash": canonical_hash(payload)}]})
        assert reply["results"][0]["status"] == "RECEIVED"
        await session.commit()
        assert await inbox() == ("RECEIVED", False)
        assert await checkpoint() == (1, 0)
        assert (await run_center_materializer_cycle(session, td_client=UnavailableWriter()))["td_failed"] == 1
        await session.commit()
        assert await inbox() == ("RECEIVED", False)
        assert await checkpoint() == (1, 0)
        assert (await run_center_materializer_cycle(session, td_client=td))["applied"] == 1
        await session.commit()
        assert await inbox() == ("APPLIED", True)
        assert await checkpoint() == (1, 1)
        rows, _ = await TDengineHistoryRepository(td).query_replica_history(
            tid, mapped_source_id=mapped, stream_kinds=("signal_operational",), value_type="float64", active_epoch=1,
            start_dt=event_time - timedelta(seconds=1), end_dt=event_time + timedelta(seconds=1), max_points=10,
        )
        assert [row["value"] for row in rows] == [42.5]


@pytest.mark.asyncio
async def test_real_pg_pause_heartbeat_and_rotation_confirm_r22_r23() -> None:
    tid, fleet, origin, otid, credential, trust_id = (uuid4() for _ in range(6))
    axes = {
        "link_health": "ONLINE", "runtime_health": {"acquisition_ok": True},
        "ot_connection_health": {"total": 1}, "storage_health": {"postgres_ok": True},
        "sync_health": {"pending_outbox": 1}, "metadata_health": {"pushed_catalog_rev": 2},
        "data_freshness": {"good_signals": 1},
    }
    heartbeat = {"local_paused": True, "effective_paused": True, "axes": axes}
    peer = {"tenant_id": tid, "fleet_installation_id": fleet, "credential_id": credential,
            "peer_trust_id": trust_id, "key_version": 1}
    async with _pg() as session:
        await _seed_tenant(session, tid)
        params = {"fleet": fleet, "tid": tid, "origin": origin, "otid": otid, "fp": "a" * 64}
        await _sql(session, """
            INSERT INTO fleet_installations (id, tenant_id, origin_installation_id, origin_tenant_id, label,
                peer_endpoint, tls_fingerprint, enrollment_state, desired_paused)
            VALUES (:fleet, :tid, :origin, :otid, 'Test Edge', 'https://edge.invalid', :fp, 'CONFIRMED', TRUE)
        """, **params)
        await _sql(session, """
            INSERT INTO peer_trust (id, tenant_id, fleet_installation_id, direction, peer_installation_id, peer_tenant_id,
                peer_role, peer_endpoint, peer_tls_fingerprint, credential_id, token_hash, local_paused, center_paused)
            VALUES (:id, :tid, :fleet, 'CENTER_TO_EDGE', :origin, :otid, 'EDGE', 'https://edge.invalid', :fp, :credential, :digest, TRUE, TRUE)
        """, **params, id=trust_id, credential=credential, digest=hash_token(new_token()))

        async def trust(cred):
            return (await _sql(session, """
                SELECT state, rotation_state, local_paused, center_paused, pending_encrypted_token IS NULL AS pending_cleared
                FROM peer_trust WHERE tenant_id = :tid AND credential_id = :cred
            """, tid=tid, cred=cred)).one()

        reply = await handle_heartbeat(session, peer, heartbeat)
        assert reply["desired_paused"] is True
        assert reply["pending_rotation"] is None
        summary = (await _sql(session, "SELECT health_summary_json FROM fleet_installations WHERE id = :id", id=fleet)).scalar_one()
        assert summary["axes"] == axes
        assert summary["local_paused"] and summary["effective_paused"]
        assert (await trust(credential))[2:4] == (True, True)
        scope = {"mode": "SELECTED", "resource_ids": [str(uuid4())], "fixture_extension": "preserve"}
        await _sql(session, """
            UPDATE peer_trust SET export_scope_json=CAST(:scope AS jsonb), live_transport='WSS_V1'
            WHERE tenant_id=:tid AND credential_id=:credential
        """, scope=canonical_json(scope), tid=tid, credential=credential)
        savepoint = await session.begin_nested()
        rolled_back = await rotate_fleet_credential(session, tenant_id=tid, actor_id=uuid4(), fleet_id=fleet)
        await savepoint.rollback()
        assert (await trust(credential))[:2] == ("ACTIVE", "IDLE")
        assert (await _sql(session, "SELECT count(*) FROM peer_trust WHERE tenant_id=:tid AND credential_id=:cid",
                           tid=tid, cid=UUID(rolled_back["credential_id"]))).scalar_one() == 0
        rotation = await rotate_fleet_credential(session, tenant_id=tid, actor_id=uuid4(), fleet_id=fleet)
        next_credential = UUID(rotation["credential_id"])
        active = (await _sql(session, """
            SELECT export_scope_json, live_transport, local_paused, center_paused, security_suspended, sync_paused
            FROM peer_trust WHERE tenant_id=:tid AND credential_id=:cid
        """, tid=tid, cid=next_credential)).one()
        assert tuple(active) == (scope, "WSS_V1", True, True, False, True)
        from factorix.platform.errors import AppError
        with pytest.raises(AppError) as rejected:
            await rotate_fleet_credential(session, tenant_id=tid, actor_id=uuid4(), fleet_id=fleet)
        assert rejected.value.code == "ROTATION_IN_PROGRESS"
        assert (await _sql(session, "SELECT count(*) FROM peer_trust WHERE tenant_id=:tid", tid=tid)).scalar_one() == 2
        assert rotation["rotation_state"] == "PENDING_DELIVERY"
        assert (await trust(credential))[:2] == ("ROTATING", "PENDING_DELIVERY")
        delivered = (await handle_heartbeat(session, peer, heartbeat))["pending_rotation"]
        assert delivered["credential_id"] == str(next_credential)
        assert delivered["key_version"] == rotation["key_version"]
        assert (await trust(credential))[:2] == ("ROTATING", "DELIVERED")
        await _sql(session, "UPDATE peer_trust SET expires_at=now()-interval '1 second' WHERE id=:id", id=trust_id)
        assert (await handle_heartbeat(session, peer, heartbeat))["pending_rotation"] is None
        with pytest.raises(AppError) as in_progress:
            await rotate_fleet_credential(session, tenant_id=tid, actor_id=uuid4(), fleet_id=fleet)
        assert in_progress.value.code == "ROTATION_IN_PROGRESS"
        successor_id = (await _sql(session, "SELECT id FROM peer_trust WHERE tenant_id=:tid AND credential_id=:cid",
                                   tid=tid, cid=next_credential)).scalar_one()
        successor = {**peer, "credential_id": next_credential, "peer_trust_id": successor_id,
                     "key_version": rotation["key_version"], "origin_installation_id": origin, "origin_tenant_id": otid}
        confirmation = {"credential_id": str(next_credential)}
        with pytest.raises(AppError) as mismatched:
            await confirm_credential_rotation(session, peer=successor, body={"credential_id": str(credential)})
        assert mismatched.value.code == "ROTATION_ID_MISMATCH"
        assert (await trust(credential))[:2] == ("ROTATING", "DELIVERED")
        assert (await handle_heartbeat(session, successor, heartbeat))["pending_rotation"] is None
        reply = await confirm_credential_rotation(session, peer=successor, body=confirmation)
        assert reply["status"] == "CONFIRMED"
        assert (await trust(next_credential))[:2] == ("ACTIVE", "CONFIRMED")
        assert await trust(credential) == ("REVOKED", "CONFIRMED", True, True, True)
        retry = await confirm_credential_rotation(session, peer=successor, body=confirmation)
        assert retry == reply
        assert await trust(credential) == ("REVOKED", "CONFIRMED", True, True, True)
        residue = uuid4()
        await _sql(session, """
            INSERT INTO peer_trust (id, tenant_id, fleet_installation_id, direction, peer_installation_id,
                peer_tenant_id, peer_role, peer_endpoint, peer_tls_fingerprint, credential_id, state, expires_at)
            VALUES (:id, :tid, :fleet, 'CENTER_TO_EDGE', :origin, :otid, 'EDGE', 'https://edge.invalid',
                :fp, :cred, 'ROTATING', now()-interval '1 second')
        """, **params, id=uuid4(), cred=residue)
        following = await rotate_fleet_credential(session, tenant_id=tid, actor_id=uuid4(), fleet_id=fleet)
        assert following["key_version"] == rotation["key_version"] + 1
        assert (await trust(residue))[:2] == ("ROTATING", "IDLE")


@pytest.mark.asyncio
async def test_real_pg_fair_inbox_selection_no_starvation_r24() -> None:
    tid, blocked_origin, ready_origin, otid, blocked_source, ready_source, mapped, generation = (uuid4() for _ in range(8))
    payload = {"event_time": datetime.now(timezone.utc).isoformat(), "protocol_version": 1, "data_type": "float64", "quality": "GOOD", "value": 42.5}
    async with _pg() as session, _td(tid) as td:
        await _seed_tenant(session, tid, materializer=True)
        await _map_signal(session, tid, ready_origin, otid, ready_source, mapped)
        await _seed_replica_peer(session, tid=tid, origin=ready_origin, origin_tenant=otid)
        for origin, source, state, size in [(blocked_origin, blocked_source, "WAITING_METADATA", 500), (ready_origin, ready_source, "RECEIVED", 5)]:
            await _sql(session, """
                INSERT INTO replication_inbox (id, tenant_id, origin_installation_id, origin_tenant_id, stream_kind,
                    stream_generation, seq, event_key, source_kind, origin_source_id, payload_json, content_hash, state, retry_after)
                SELECT gen_random_uuid(), :tid, :origin, :otid, 'signal_operational', :generation,
                    seq, 'point-' || seq, 'signal', :source, CAST(:payload AS jsonb), :digest, :state,
                    CASE WHEN :state = 'WAITING_METADATA' THEN now() + interval '5 minutes' END
                FROM generate_series(1, CAST(:size AS integer)) AS points(seq)
            """, tid=tid, origin=origin, otid=otid, generation=generation, source=source,
                payload=canonical_json(payload), digest=canonical_hash(payload), state=state, size=size)
        assert (await run_center_materializer_cycle(session, td_client=td))["applied"] == 5
        result = await _sql(session, """
            SELECT origin_installation_id, state, td_applied, count(*)
            FROM replication_inbox WHERE tenant_id = :tid GROUP BY origin_installation_id, state, td_applied
        """, tid=tid)
        assert set(result.all()) == {(blocked_origin, "WAITING_METADATA", False, 500), (ready_origin, "APPLIED", True, 5)}

@pytest.mark.asyncio
async def test_real_pg_ingestion_outbox_rollback_and_dedup_r01() -> None:
    from factorix.application.replication.capture import capture_ingestion_batch_in_conn

    tid, source, trust_id = uuid4(), uuid4(), uuid4()
    when = datetime.now(timezone.utc)
    async with _pg() as session:
        await _seed_tenant(session, tid)
        await _sql(session, """
            INSERT INTO installation_profile (singleton_id, installation_id, role, display_name)
            VALUES (1, :id, 'EDGE', 'Integration Edge')
            ON CONFLICT (singleton_id) DO UPDATE SET role = 'EDGE'
        """, id=uuid4())
        peer = uuid4()
        await _sql(session, """
            INSERT INTO peer_trust (id, tenant_id, direction, peer_installation_id, peer_tenant_id,
                                   peer_role, peer_endpoint, peer_tls_fingerprint, credential_id)
            VALUES (:id, :tid, 'EDGE_TO_CENTER', :peer, :other, 'CENTER',
                    'https://example.invalid', 'fixture', :credential)
        """, id=trust_id, tid=tid, peer=peer, other=uuid4(), credential=uuid4())
        raw_conn = await (await session.connection()).get_raw_connection()
        conn = raw_conn.driver_connection
        rows = [{"signal_id": source, "event_uid": "r01-txn", "event_time": when, "value": 42}]
        nested = conn.transaction()
        await nested.start()
        try:
            assert (await capture_ingestion_batch_in_conn(conn, tenant_id=tid, latest_rows=rows, td_records=[]))["captured"] == 1
            assert await conn.fetchval("SELECT count(*) FROM replication_outbox WHERE tenant_id = $1", tid) == 1
        finally:
            await nested.rollback()
        assert await conn.fetchval("SELECT count(*) FROM replication_outbox WHERE tenant_id = $1", tid) == 0
        assert await conn.fetchval("SELECT pending_outbox_bytes FROM peer_trust WHERE id = $1", trust_id) == 0
        assert await conn.fetchval("SELECT count(*) FROM replication_checkpoints WHERE tenant_id = $1", tid) == 0
        assert (await capture_ingestion_batch_in_conn(conn, tenant_id=tid, latest_rows=rows, td_records=[]))["captured"] == 1
        assert (await capture_ingestion_batch_in_conn(conn, tenant_id=tid, latest_rows=rows, td_records=[]))["captured"] == 0
        bytes_before = await conn.fetchval("SELECT pending_outbox_bytes FROM peer_trust WHERE id = $1", trust_id)
        await conn.execute("UPDATE replication_outbox SET state = 'PREPARED' WHERE tenant_id = $1", tid)
        assert (await capture_ingestion_batch_in_conn(conn, tenant_id=tid, latest_rows=rows, td_records=[]))["captured"] == 1
        assert await conn.fetchval("SELECT pending_outbox_bytes FROM peer_trust WHERE id = $1", trust_id) == bytes_before
        saved = await conn.fetchrow("SELECT state, seq, payload_json->>'event_uid' AS uid FROM replication_outbox WHERE tenant_id = $1", tid)
        assert tuple(saved) == ("READY", 1, "r01-txn")


@pytest.mark.asyncio
async def test_real_pg_background_leader_handoff_r21() -> None:
    import asyncpg

    from factorix.platform.db import to_asyncpg_dsn

    url = os.environ.get('FACTORIX_DATABASE_URL')
    if not url:
        pytest.skip('FACTORIX_DATABASE_URL not set')
    first = await asyncpg.connect(to_asyncpg_dsn(url))
    try:
        second = await asyncpg.connect(to_asyncpg_dsn(url))
        try:
            lock = 74200901
            assert await first.fetchval('SELECT pg_try_advisory_lock($1::bigint)', lock)
            assert not await second.fetchval('SELECT pg_try_advisory_lock($1::bigint)', lock)
            assert await first.fetchval('SELECT pg_advisory_unlock($1::bigint)', lock)
            assert await second.fetchval('SELECT pg_try_advisory_lock($1::bigint)', lock)
        finally:
            await second.close()
    finally:
        await first.close()


@pytest.mark.asyncio
async def test_real_pg_catalog_100k_chunk_sizes_r18() -> None:
    import json
    import time
    import tracemalloc

    from factorix.application.replication.catalog_export import build_catalog_snapshot
    from factorix.application.replication.catalog_import import ingest_catalog_snapshot_chunk

    rid, type_id = uuid4(), uuid4()
    async with _pg_pair() as (session, center):
        pair = await _seed_edge_center_pair(session, center)
        tid, center_tid, origin = pair['edge_tid'], pair['center_tid'], pair['edge_inst_id']
        await _sql(session, "INSERT INTO resource_types (id, tenant_id, key, name, category) VALUES (:type, :tid, 'machine', 'Machine', 'ASSET')", type=type_id, tid=tid)
        await _sql(session, "INSERT INTO resources (id, tenant_id, type_id, code, name, created_at, updated_at) VALUES (:rid, :tid, :type, 'asset', 'Asset', now(), now())", rid=rid, tid=tid, type=type_id)
        await _sql(session, """
            INSERT INTO signal_definitions (id, tenant_id, resource_id, key, display_name, data_type, category,
                                            expected_interval_ms, status, version, created_at, updated_at)
            SELECT gen_random_uuid(), :tid, :rid, 'signal_' || n, 'Signal ' || n, 'float64', 'COLLECTED',
                   1000, 'ACTIVE', 1, now(), now()
            FROM generate_series(1, 100000) AS n
        """, tid=tid, rid=rid)
        trace = os.environ.get("FACTORIX_TEST_TRACE_CATALOG") == "1"
        if trace:
            tracemalloc.start()
        start = time.perf_counter()
        try:
            snapshot = await build_catalog_snapshot(session, tenant_id=tid, origin_installation_id=origin)
            elapsed = time.perf_counter() - start
            memory = f" | Python traced peak {tracemalloc.get_traced_memory()[1] / 1024**2:.1f} MiB" if trace else ""
        finally:
            if trace:
                tracemalloc.stop()
        print(f"100k catalog export: {elapsed:.2f}s{memory}")
        assert snapshot['manifest']['counts_by_kind']['signals'] == 100000
        assert len(snapshot['chunks']) == snapshot['manifest']['chunk_count']
        start = time.perf_counter()
        seen = set()
        max_request_bytes = 0
        for index, chunk in enumerate(snapshot['chunks']):
            payload = chunk['payload']
            assert sum(len(rows) for rows in payload.values() if isinstance(rows, list)) <= 250
            assert len(canonical_json(payload).encode('utf-8')) <= 512 * 1024
            for signal in payload['signals']:
                assert signal['origin_id'] not in seen
                seen.add(signal['origin_id'])
            wire = canonical_json(chunk).encode('utf-8')
            max_request_bytes = max(max_request_bytes, len(wire))
            assert len(wire) <= 1024 * 1024
            applied = index == len(snapshot['chunks']) - 1
            reply = await ingest_catalog_snapshot_chunk(center, peer=pair['peer'], body=json.loads(wire))
            assert reply['status'] == ('APPLIED' if applied else 'STAGED')
            if index == 0:
                assert (await _sql(center, 'SELECT count(*) FROM replica_signals WHERE tenant_id = :tid', tid=center_tid)).scalar_one() == 0
            await center.commit()
        print(f"100k catalog stage/activate: {time.perf_counter() - start:.2f}s; {len(snapshot['chunks'])} chunks; max wire body {max_request_bytes} bytes")
        assert len(seen) == 100000
        rows = (await _sql(center, """SELECT origin_id,center_id,mapped_resource_id FROM replica_signals
            WHERE tenant_id=:tid AND origin_installation_id=:origin""", tid=center_tid, origin=origin)).all()
        mappings = (await _sql(center, """SELECT origin_id,center_id FROM replica_identity_map
            WHERE tenant_id=:tid AND origin_installation_id=:origin AND origin_tenant_id=:otid AND kind='signal'""",
            tid=center_tid, origin=origin, otid=tid)).all()
        parent = (await _sql(center, """SELECT center_id FROM replica_resources
            WHERE tenant_id=:tid AND origin_installation_id=:origin AND origin_id=:resource""",
            tid=center_tid, origin=origin, resource=rid)).scalar_one()
        mapped = {r.origin_id: r.center_id for r in mappings}
        assert len(rows) == len(mappings) == len(mapped) == 100000
        assert {str(r.origin_id) for r in rows} == seen == {str(k) for k in mapped}
        assert all(mapped[r.origin_id] == r.center_id and r.mapped_resource_id == parent for r in rows)
        assert (await _sql(center, 'SELECT count(*) FROM replica_catalog_staging WHERE tenant_id = :tid', tid=center_tid)).scalar_one() == 0


@pytest.mark.asyncio
async def test_real_rabbitmq_unacked_channel_close_redelivers_r01() -> None:
    import asyncio

    import aio_pika

    url = os.environ.get('FACTORIX_RABBITMQ_URL')
    if not url:
        pytest.skip('FACTORIX_RABBITMQ_URL not set')
    broker = await aio_pika.connect(url, timeout=10)
    async with broker:
        control = await broker.channel()
        suffix = uuid4().hex
        queue = await control.declare_queue(f'fx-edge-review-{suffix}', durable=True, arguments={
            'x-queue-type': 'quorum', 'x-delivery-limit': 5,
        })
        try:
            await control.default_exchange.publish(aio_pika.Message(body=suffix.encode('ascii')), routing_key=queue.name)
            first = await broker.channel()
            first_queue = await first.declare_queue(queue.name, passive=True)
            original = await first_queue.get(timeout=5)
            assert not original.redelivered
            await first.close()
            for _ in range(50):
                delivery = await queue.get(fail=False, timeout=5)
                if delivery is not None:
                    break
                await asyncio.sleep(0.1)
            else:
                pytest.fail('unACKed message was not requeued')
            assert delivery.body == original.body
            assert delivery.redelivered
            assert int((delivery.headers or {}).get('x-delivery-count', 0)) == 1
            await delivery.ack()
            assert await queue.get(fail=False, timeout=5) is None
        finally:
            await queue.delete(if_unused=False, if_empty=False)


@pytest.mark.asyncio
async def test_real_pg_td_capture_intent_reconciliation_components_r01() -> None:
    import asyncpg

    from factorix.application.replication.capture import build_signal_capture_intent, reconcile_capture_intents
    from factorix.platform.db import to_asyncpg_dsn

    tid, sid, resource, trust, origin, owner = (uuid4() for _ in range(6))
    when = datetime.now(timezone.utc)
    base = {"signal_id": sid, "resource_id": resource, "value_type": "float64", "value": 42.5,
            "event_time": when, "acquired_at": when, "data_epoch": 1, "raw_quality": "GOOD"}
    async with _pg() as session, _td(tid) as td:
        await _seed_tenant(session, tid)
        await _sql(session, """
            INSERT INTO installation_profile (singleton_id, installation_id, role, display_name)
            VALUES (1, :origin, 'EDGE', 'Integration Edge')
            ON CONFLICT (singleton_id) DO UPDATE SET role = 'EDGE'
        """, origin=origin)
        await _sql(session, """
            INSERT INTO peer_trust (id, tenant_id, direction, peer_installation_id, peer_tenant_id,
                peer_role, peer_endpoint, peer_tls_fingerprint, credential_id)
            VALUES (:trust, :tid, 'EDGE_TO_CENTER', :peer, :other, 'CENTER', 'https://example.invalid', 'fixture', :cred)
        """, trust=trust, tid=tid, peer=uuid4(), other=uuid4(), cred=uuid4())
        await _sql(session, """
            INSERT INTO sync_policies (id, tenant_id, origin_installation_id, default_mode, policy_hash)
            VALUES (:id, :tid, (SELECT installation_id FROM installation_profile WHERE singleton_id = 1), 'FULL_HISTORY', 'fixture')
        """, id=uuid4(), tid=tid)
        lock = (owner.int >> 66) or 1
        for uid in ("confirmed", "missing", "x" * 65):
            record, probe = build_signal_capture_intent({**base, "event_uid": uid})
            await _sql(session, """
                INSERT INTO replication_capture_intents (id, tenant_id, batch_id, owner_id, owner_lock_key,
                    stream_kind, source_kind, source_id, resource_id, event_key, event_time, record_json, td_probe_json, lease_until)
                VALUES (:id, :tid, :batch, :owner, :lock, 'signal_operational', 'signal', :sid, :resource,
                    :uid, :when, CAST(:record AS jsonb), CAST(:probe AS jsonb), now() + interval '2 minutes')
            """, id=uuid4(), tid=tid, batch=uuid4(), owner=str(owner), lock=lock, sid=sid, resource=resource,
                uid=uid, when=when, record=canonical_json(record), probe=canonical_json(probe))
        await td.ensure_operational_schema(tid)
        result = await td.write_operational_observations(tid, [{**base, "event_uid": "confirmed"}])
        assert set(result.succeeded_ids) == {"confirmed"}
        lock_conn = await asyncpg.connect(to_asyncpg_dsn(os.environ["FACTORIX_DATABASE_URL"]))
        try:
            await lock_conn.execute("SELECT pg_advisory_lock($1::bigint)", lock)
            assert (await reconcile_capture_intents(session, td_client=td))["recovered"] == 0
            assert (await _sql(session, "SELECT count(*) FROM replication_capture_intents WHERE tenant_id = :tid AND state = 'PENDING'", tid=tid)).scalar_one() == 3
        finally:
            await lock_conn.close()
        assert await reconcile_capture_intents(session, td_client=td) == dict(recovered=1, aborted=0, gapped=2, deferred=0)
        assert await reconcile_capture_intents(session, td_client=td) == dict(recovered=0, aborted=0, gapped=0, deferred=0)
        saved = (await _sql(session, """
            SELECT stream_kind, event_key, seq, state, payload_json->'value' FROM replication_outbox WHERE tenant_id = :tid
        """, tid=tid)).all()
        assert [tuple(row) for row in saved] == [("signal_operational", "confirmed", 1, "READY", 42.5)]
        reasons = (await _sql(session, "SELECT reason FROM replication_gap_ranges WHERE tenant_id = :tid", tid=tid)).scalars()
        assert set(reasons) == {"CAPTURE_RECONCILE_NOT_FOUND", "CAPTURE_RECONCILE_UNVERIFIABLE"}


@asynccontextmanager
async def _committed_edge_worker_fixture():
    import asyncpg

    from apps.center.tests.integration.ingestion.test_ingestion_e2e import _cleanup_tenant_fixture, _seed_tenant_fixture
    from factorix.platform.db import to_asyncpg_dsn

    dsn = to_asyncpg_dsn(os.environ["FACTORIX_DATABASE_URL"])
    async with asyncpg.create_pool(dsn, min_size=1, max_size=3) as pool:
        fixture = await _seed_tenant_fixture(pool, include_formula=False)
        tid = fixture["tenant_id"]
        async with _td(tid) as td:
            previous = await pool.fetchrow("SELECT installation_id, role FROM installation_profile WHERE singleton_id = 1")
            try:
                origin = previous["installation_id"] if previous else uuid4()
                async with pool.acquire() as conn, conn.transaction():
                    await conn.execute("""INSERT INTO installation_profile (singleton_id, installation_id, role, display_name)
                        VALUES (1, $1, 'EDGE', 'Edge review fixture') ON CONFLICT (singleton_id) DO UPDATE SET role = 'EDGE'""", origin)
                    await conn.execute("""INSERT INTO peer_trust (id, tenant_id, direction, peer_installation_id, peer_tenant_id,
                            peer_role, peer_endpoint, peer_tls_fingerprint, credential_id)
                        VALUES ($1, $2, 'EDGE_TO_CENTER', $3, $4, 'CENTER', 'https://example.invalid', 'fixture', $5)""",
                        uuid4(), tid, uuid4(), uuid4(), uuid4())
                    await conn.execute("""INSERT INTO sync_policies (id, tenant_id, origin_installation_id, default_mode, policy_hash)
                        VALUES ($1, $2, $3, 'FULL_HISTORY', 'fixture')""", uuid4(), tid, origin)
                yield fixture, pool, td, dsn
            finally:
                async with pool.acquire() as conn, conn.transaction():
                    for table in ("replication_outbox", "replication_checkpoints", "replication_capture_intents",
                                  "replication_gap_ranges", "sync_policies", "peer_trust"):
                        await conn.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tid)
                    if previous:
                        await conn.execute("UPDATE installation_profile SET role = $1 WHERE singleton_id = 1", previous["role"])
                    else:
                        await conn.execute("DELETE FROM installation_profile WHERE singleton_id = 1 AND installation_id = $1", origin)
                    await conn.execute("DELETE FROM collector_runtime_status WHERE instance_id = $1", f"test-edge-{tid.hex}")
                await _cleanup_tenant_fixture(pool, td, tid)


def _edge_worker_observation(fixture, value, seq=1):
    from factorix.domain.canonical import CanonicalObservation
    from factorix.domain.quality import Origin, Quality

    signal_id, field_id = fixture["sigs"]["float64"]
    when = datetime.now(timezone.utc) - timedelta(seconds=10 - seq)
    return CanonicalObservation(
        event_uid=uuid4().hex, tenant_id=fixture["tenant_id"], site_id=fixture["site_id"],
        connection_id=fixture["connection_id"], acquisition_job_id=fixture["job_id"], source_field_id=field_id,
        signal_id=signal_id, resource_id=fixture["resource_id"], source_time=when, acquired_at=when,
        value_type="float64", value=value, quality=Quality.GOOD, origin=Origin.LIVE,
        data_epoch=1, config_revision=1, source_sequence=seq,
    )


@pytest.mark.asyncio
async def test_real_worker_mixed_td_success_and_perm_failure_r02(monkeypatch) -> None:
    from factorix.modules.ingestion_worker import IngestionWorker, PgIngestionStore
    from factorix.platform.broker import ConsumeOutcome
    from factorix.platform.tdengine import BatchWriteFailure, BatchWriteResult, op_subtable_name, tenant_database_name

    async with _committed_edge_worker_fixture() as (fixture, pool, td, dsn):
        tid = fixture["tenant_id"]
        good, bad = _edge_worker_observation(fixture, 25.5), _edge_worker_observation(fixture, 99.0, seq=2)
        write = td.write_operational_observations
        subtable = op_subtable_name(good.signal_id, good.value_type)

        async def mixed(tenant_id, records, **kwargs):
            assert {r["event_uid"] for r in records} == {good.event_uid, bad.event_uid}
            result = await write(tenant_id, [r for r in records if r["event_uid"] == good.event_uid], **kwargs)
            return BatchWriteResult(result.succeeded_ids, [*result.failures, BatchWriteFailure(
                bad.event_uid, subtable, "FIXTURE_REJECTED", "Injected row-level permanent rejection", retryable=False)])

        monkeypatch.setattr(td, "write_operational_observations", mixed)
        worker = IngestionWorker(pg_store=PgIngestionStore(dsn), tdengine=td, instance_id=f"test-edge-{tid.hex}", enable_gap_sweep=False)
        try:
            await worker.start()
            observations = [good, bad]
            assert await worker.ingest_direct_bytes([(o.to_json_bytes(), {}, o.event_uid, False) for o in observations]) == [
                ConsumeOutcome.ACK, ConsumeOutcome.DEAD_LETTER]
        finally:
            await worker.stop()
        td_rows = await td.query_rows(f"SELECT event_uid, val FROM `{tenant_database_name(tid, td.config.db_prefix)}`.`{subtable}`")
        assert [(row["event_uid"], row["val"]) for row in td_rows] == [(good.event_uid, 25.5)]
        assert await pool.fetchval("SELECT event_uid FROM latest_signal_state WHERE tenant_id = $1", tid) == good.event_uid
        saved = await pool.fetch("SELECT stream_kind, event_key, seq, state FROM replication_outbox WHERE tenant_id = $1 ORDER BY stream_kind", tid)
        assert [tuple(row) for row in saved] == [("latest_signal", good.event_uid, 1, "READY"), ("signal_operational", good.event_uid, 1, "READY")]
        assert await pool.fetchval("SELECT count(*) FROM replication_capture_intents WHERE tenant_id = $1", tid) == 0
        assert await pool.fetchval("SELECT count(*) FROM replication_gap_ranges WHERE tenant_id = $1", tid) == 0


@pytest.mark.asyncio
async def test_real_worker_restart_and_broker_exhaustion_r01(monkeypatch) -> None:
    import asyncio

    import aio_pika
    import asyncpg

    from apps.center.tests.integration.ingestion.test_ingestion_e2e import _cleanup_broker
    from factorix.application.replication.capture import reconcile_capture_intents
    from factorix.modules.ingestion_worker import IngestionWorker, PgIngestionStore
    from factorix.platform.broker import BrokerConfig, RabbitMQPublisher
    from factorix.platform.tdengine import op_subtable_name, tenant_database_name
    from tests.integration_guard import isolated_topology_names

    async with _committed_edge_worker_fixture() as (fixture, pool, td, dsn):
        tid = fixture["tenant_id"]
        obs = _edge_worker_observation(fixture, 37.25)
        cfg = BrokerConfig(amqp_url=os.environ["FACTORIX_RABBITMQ_URL"], delivery_limit=1,
                           **isolated_topology_names("edge_r01", tid.hex[:12]))
        engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
        try:
            for attempt in range(2):
                pg = PgIngestionStore(dsn)
                worker = IngestionWorker(pg_store=pg, tdengine=td, broker_cfg=cfg,
                                         instance_id=f"test-edge-{tid.hex}", flush_ms=5, enable_gap_sweep=False)
                hit_commit, release_commit = asyncio.Event(), asyncio.Event()

                async def fail_commit(**_kwargs):
                    hit_commit.set()
                    await release_commit.wait()
                    raise asyncpg.ConnectionDoesNotExistError("Injected outage after TD write")

                monkeypatch.setattr(pg, "commit_batch_metadata", fail_commit)
                try:
                    await worker.start()
                    if attempt == 0:
                        async with RabbitMQPublisher(cfg) as publisher:
                            await publisher.publish_observation(obs)
                    await asyncio.wait_for(hit_commit.wait(), 20)
                    if attempt == 0:
                        saved = await pool.fetchrow("SELECT owner_id, owner_lock_key, state FROM replication_capture_intents WHERE tenant_id = $1", tid)
                        assert tuple(saved) == (worker._intent_owner_id, worker._intent_owner_lock_key, "PENDING")
                        database = tenant_database_name(tid, td.config.db_prefix)
                        table = op_subtable_name(obs.signal_id, obs.value_type)
                        rows = await td.query_rows(f"SELECT event_uid, val FROM `{database}`.`{table}`")
                        assert [(row["event_uid"], row["val"]) for row in rows] == [(obs.event_uid, 37.25)]
                        assert await pool.fetchval("SELECT count(*) FROM replication_outbox WHERE tenant_id = $1", tid) == 0
                        async with AsyncSession(engine) as session:
                            assert (await reconcile_capture_intents(session, td_client=td))["recovered"] == 0
                finally:
                    stop = asyncio.create_task(worker.stop())
                    try:
                        await asyncio.wait_for(worker._stop_event.wait(), 5)
                    finally:
                        release_commit.set()
                        await stop

            async with await aio_pika.connect(cfg.amqp_url, timeout=5) as connection:
                channel = await connection.channel()
                queue = await channel.get_queue(cfg.dlq_name)
                dead = await queue.get(fail=False, timeout=5)
                assert dead is not None and dead.message_id == obs.event_uid
                await dead.ack()
                assert await (await channel.get_queue(cfg.queue_name)).get(fail=False) is None
            assert await pool.fetchval("SELECT count(*) FROM replication_outbox WHERE tenant_id = $1", tid) == 0
            async with AsyncSession(engine) as session:
                assert await reconcile_capture_intents(session, td_client=td) == dict(recovered=1, aborted=0, gapped=0, deferred=0)
                assert await reconcile_capture_intents(session, td_client=td) == dict(recovered=0, aborted=0, gapped=0, deferred=0)
            saved = await pool.fetch("SELECT stream_kind, event_key, seq, state, (payload_json->>'value')::float8 FROM replication_outbox WHERE tenant_id = $1", tid)
            assert [tuple(row) for row in saved] == [("signal_operational", obs.event_uid, 1, "READY", 37.25)]
            assert await pool.fetchval("SELECT count(*) FROM replication_capture_intents WHERE tenant_id = $1", tid) == 0
        finally:
            await engine.dispose()
            await _cleanup_broker(cfg)


@pytest.mark.asyncio
async def test_real_pg_td_backfill_30d_and_10k_cursor_r06_r07(monkeypatch) -> None:
    from factorix.application.replication.delivery import create_backfill_job, run_backfill_job_on_edge
    from factorix.modules import history_repository

    async with _committed_edge_worker_fixture() as (fixture, pool, td, _dsn), _pg() as session:
        tid = fixture["tenant_id"]
        source, _field = fixture["sigs"]["float64"]
        first = datetime.now(timezone.utc) - timedelta(days=30)
        step = timedelta(seconds=250)
        total = 10_000
        await td.ensure_operational_schema(tid, keep_days=45)
        for offset in range(0, total, 1_000):
            batch = [{"event_uid": f"bf-{i:05d}", "signal_id": source, "resource_id": fixture["resource_id"],
                      "connection_id": fixture["connection_id"], "value_type": "float64", "value": float(i),
                      "event_time": first + step * i, "acquired_at": first + step * i, "data_epoch": 1}
                     for i in range(offset, offset + 1_000)]
            result = await td.write_operational_observations(tid, batch)
            assert not result.failures and len(result.succeeded_ids) == len(batch)
        monkeypatch.setattr(history_repository, "get_history_provider", lambda: TDengineHistoryRepository(td))
        origin = await pool.fetchval("SELECT installation_id FROM installation_profile WHERE singleton_id = 1")
        job = await create_backfill_job(session, tenant_id=tid, actor_id=uuid4(), origin_installation_id=origin,
                                        client_request_id=uuid4().hex, selector={"signal_ids": [str(source)]},
                                        history_mode="signal_operational", from_ts=first, to_ts=first + step * total)
        assert job["status"] == "QUEUED"
        for page in range(1, 11):
            job = await run_backfill_job_on_edge(session, tenant_id=tid, job_id=UUID(job["id"]), page_limit=1_000)
            assert job["status"] == ("COMPLETE" if page == 10 else "RUNNING"), job["error_message"]
            assert job["produced_count"] == 1_000 * page, job["error_message"]
        result = await _sql(session, """SELECT seq, event_key, (payload_json->>'value')::float8
            FROM replication_outbox WHERE tenant_id = :tid ORDER BY seq""", tid=tid)
        assert [tuple(r) for r in result] == [(i + 1, f"bf-{i:05d}", float(i)) for i in range(total)]


_center_test_db_ready: set[str] = set()


async def _ensure_center_test_db(edge_url: str) -> str:
    import asyncio
    import sys
    from pathlib import Path

    import asyncpg
    from sqlalchemy.engine import make_url

    from apps.center.tests.integration.conftest import assert_isolated_test_environment
    from factorix.platform.db import to_asyncpg_dsn

    assert_isolated_test_environment()
    url = make_url(edge_url)
    assert url.database != 'factorix_center_test', 'Edge and Center fixtures require distinct databases'
    center_url = url.set(database='factorix_center_test').render_as_string(hide_password=False)
    if center_url in _center_test_db_ready:
        return center_url
    maintenance = url.set(database='postgres').render_as_string(hide_password=False)
    conn = await asyncpg.connect(to_asyncpg_dsn(maintenance), timeout=5)
    try:
        if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = 'factorix_center_test'"):
            await conn.execute('CREATE DATABASE factorix_center_test')
    finally:
        await conn.close()
    center_dir = Path(__file__).resolve().parents[2]
    proc = await asyncio.create_subprocess_exec(
        sys.executable, '-m', 'alembic', '-c', 'alembic.ini', 'upgrade', 'head', cwd=center_dir,
        env={**os.environ, 'FACTORIX_DATABASE_URL': center_url},
    )
    assert await proc.wait() == 0, 'migrating disposable Center database failed'
    _center_test_db_ready.add(center_url)
    return center_url


@asynccontextmanager
async def _pg_pair():
    edge_url = os.environ['FACTORIX_DATABASE_URL']
    center_url = await _ensure_center_test_db(edge_url)
    async with _pg(edge_url) as edge, _pg(center_url) as center:
        yield edge, center


async def _seed_edge_center_pair(edge, center, *, default_mode='FULL_HISTORY'):
    from factorix.platform.settings import get_settings

    edge_tid, center_tid, edge_inst, center_inst, edge_trust, center_trust, fleet, credential = (uuid4() for _ in range(8))
    raw_token = new_token()
    fp = 'a' * 64
    for session, tid, installation, role in [(edge, edge_tid, edge_inst, 'EDGE'), (center, center_tid, center_inst, 'CENTER')]:
        await _seed_tenant(session, tid)
        await _sql(session, """INSERT INTO installation_profile (singleton_id, installation_id, role, display_name)
            VALUES (1, :inst, :role, 'Review fixture') ON CONFLICT (singleton_id) DO UPDATE SET
            installation_id = EXCLUDED.installation_id, role = EXCLUDED.role""", inst=installation, role=role)
    await _sql(center, """INSERT INTO fleet_installations
        (id, tenant_id, origin_installation_id, origin_tenant_id, label, peer_endpoint, tls_fingerprint, enrollment_state)
        VALUES (:id, :tid, :origin, :otid, 'Review Edge', 'https://edge.test', :fp, 'CONFIRMED')""",
        id=fleet, tid=center_tid, origin=edge_inst, otid=edge_tid, fp=fp)
    await _sql(edge, """INSERT INTO peer_trust (id, tenant_id, direction, peer_installation_id, peer_tenant_id,
        peer_role, peer_endpoint, peer_tls_fingerprint, credential_id, encrypted_token)
        VALUES (:id, :tid, 'EDGE_TO_CENTER', :pi, :pt, 'CENTER', 'https://center.test', :fp, :cred, :token)""",
        id=edge_trust, tid=edge_tid, pi=center_inst, pt=center_tid, fp=fp, cred=credential,
        token=encrypt_secret(get_settings().data_key, raw_token))
    await _sql(center, """INSERT INTO peer_trust (id, tenant_id, direction, peer_installation_id, peer_tenant_id,
        peer_role, peer_endpoint, peer_tls_fingerprint, fleet_installation_id, credential_id, token_hash)
        VALUES (:id, :tid, 'CENTER_TO_EDGE', :pi, :pt, 'EDGE', 'https://edge.test', :fp, :fleet, :cred, :digest)""",
        id=center_trust, tid=center_tid, pi=edge_inst, pt=edge_tid, fp=fp, fleet=fleet, cred=credential, digest=hash_token(raw_token))
    await _sql(edge, """INSERT INTO sync_policies (id, tenant_id, origin_installation_id, default_mode, policy_hash)
        VALUES (:id, :tid, :origin, :mode, 'fixture')""", id=uuid4(), tid=edge_tid, origin=edge_inst, mode=default_mode)
    peer = dict(tenant_id=center_tid, origin_installation_id=edge_inst, origin_tenant_id=edge_tid,
                fleet_installation_id=fleet, credential_id=credential, peer_trust_id=center_trust)
    return dict(edge_tid=edge_tid, center_tid=center_tid, edge_inst_id=edge_inst, center_inst_id=center_inst,
                edge_trust_id=edge_trust, center_trust_id=center_trust, fleet_id=fleet, peer=peer)


@pytest.mark.asyncio
async def test_real_pg_td_backfill_offline_to_reconnect_r08(monkeypatch) -> None:
    from factorix.application.replication import delivery
    from factorix.modules import history_repository

    async with _pg_pair() as (edge, center):
        pair = await _seed_edge_center_pair(edge, center)
        tid, source, resource, type_id = pair['edge_tid'], uuid4(), uuid4(), uuid4()
        await _sql(edge, "INSERT INTO resource_types (id, tenant_id, key, name, category) VALUES (:id, :tid, 'machine', 'Machine', 'ASSET')", id=type_id, tid=tid)
        await _sql(edge, "INSERT INTO resources (id, tenant_id, type_id, code, name, created_at, updated_at) VALUES (:rid, :tid, :type, 'asset', 'Asset', now(), now())", rid=resource, tid=tid, type=type_id)
        await _sql(edge, """INSERT INTO signal_definitions (id, tenant_id, resource_id, key, display_name, data_type, category,
            expected_interval_ms, status, version, created_at, updated_at)
            VALUES (:id, :tid, :rid, 'speed', 'Speed', 'float64', 'COLLECTED', 1000, 'ACTIVE', 1, now(), now())""",
            id=source, tid=tid, rid=resource)
        start = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(microsecond=0)
        async with _td(tid) as td:
            await td.ensure_operational_schema(tid, keep_days=45)
            batch = [dict(event_uid=f'r08-{i}', signal_id=source, resource_id=resource, connection_id=uuid4(), value_type='float64',
                          value=i + 0.25, event_time=start + timedelta(seconds=i), acquired_at=start + timedelta(seconds=i), data_epoch=1)
                     for i in range(5)]
            written = await td.write_operational_observations(tid, batch)
            assert not written.failures and len(written.succeeded_ids) == 5
            monkeypatch.setattr(history_repository, 'get_history_provider', lambda: TDengineHistoryRepository(td))
            online = False
            job = await delivery.create_backfill_job(center, tenant_id=pair['center_tid'], actor_id=uuid4(),
                origin_installation_id=pair['edge_inst_id'], client_request_id=uuid4().hex,
                selector={'signal_ids': [str(source)]}, history_mode='signal_operational', from_ts=start, to_ts=start + timedelta(seconds=5))
            jid = UUID(job['id'])
            await center.commit()

            async def request(base, path, *, method, json_body=None, **_kwargs):
                assert base == 'https://center.test'
                if not online:
                    return 503, {}, None
                if path == '/api/v1/replication/backfill/pending' and method == 'GET':
                    return 200, await delivery.list_pending_backfill_for_peer(center, peer=pair['peer']), None
                assert path == f'/api/v1/replication/backfill/{jid}/progress' and method == 'POST'
                result = await delivery.report_backfill_progress_from_edge(center, peer=pair['peer'], job_id=jid, body=json_body)
                await center.commit()
                return 200, result, None

            monkeypatch.setattr(delivery, 'fetch_peer_json', request)
            assert await delivery.poll_and_run_backfill_jobs_on_edge(edge) == 0
            assert not (await _sql(edge, 'SELECT id FROM replication_backfill_jobs WHERE id = :id', id=jid)).first()
            assert (await _sql(center, 'SELECT status FROM replication_backfill_jobs WHERE id = :id', id=jid)).scalar_one() == 'QUEUED'
            online = True
            assert await delivery.poll_and_run_backfill_jobs_on_edge(edge) == 1
            assert tuple((await _sql(center, 'SELECT status, produced_count FROM replication_backfill_jobs WHERE id = :id', id=jid)).one()) == ('COMPLETE', 5)
            assert tuple((await _sql(edge, 'SELECT status, produced_count FROM replication_backfill_jobs WHERE id = :id', id=jid)).one()) == ('COMPLETE', 5)
            records = await _sql(edge, "SELECT seq, event_key, (payload_json->>'value')::float8 FROM replication_outbox WHERE tenant_id = :tid ORDER BY seq", tid=tid)
            assert [tuple(row) for row in records] == [(i + 1, f'r08-{i}', i + 0.25) for i in range(5)]
            assert await delivery.poll_and_run_backfill_jobs_on_edge(edge) == 0


def _route_pair_replication(monkeypatch, center, peer):
    from factorix.application.replication import delivery

    async def request(base, path, *, method, json_body=None, **_kwargs):
        assert base == 'https://center.test'
        if path == '/api/v1/replication/ingest/batch' and method == 'POST':
            result = await delivery.ingest_replication_batch(center, peer=peer, body=json_body)
            await center.commit()
        elif path.startswith('/api/v1/replication/ingest/acks?keys=') and method == 'GET':
            result = await delivery.query_ingest_acks(center, peer=peer, keys=path.split('keys=', 1)[1])
        elif path == '/api/v1/replication/epoch-transition' and method == 'POST':
            result = await delivery.handle_epoch_transition(center, peer=peer, body=json_body)
            await center.commit()
        else:
            pytest.fail(f'Unexpected transport operation: {method} {path}')
        return 200, result, None

    monkeypatch.setattr(delivery, 'fetch_peer_json', request)
    return request


@pytest.mark.asyncio
async def test_real_pg_td_calculated_and_model_streams_r09_r10(monkeypatch) -> None:
    from factorix.application.replication.capture import capture_model_recorded_safely, capture_model_samples_safely, capture_records
    from factorix.application.replication.delivery import run_edge_sender_cycle

    async with _pg_pair() as (edge, center):
        pair = await _seed_edge_center_pair(edge, center)
        edge_tid, tid, origin = pair['edge_tid'], pair['center_tid'], pair['edge_inst_id']
        signal, mapped, model, mapped_model = (uuid4() for _ in range(4))
        await _map_signal(center, tid, origin, edge_tid, signal, mapped)
        await _sql(center, """INSERT INTO replica_identity_map
            (id, tenant_id, origin_installation_id, origin_tenant_id, kind, origin_id, center_id)
            VALUES (:id, :tid, :origin, :otid, 'model', :model, :mapped)""",
            id=uuid4(), tid=tid, origin=origin, otid=edge_tid, model=model, mapped=mapped_model)
        await _sql(center, """INSERT INTO replica_models
            (center_id, tenant_id, origin_installation_id, origin_id, name)
            VALUES (:cid, :tid, :origin, :oid, 'Fixture Model')""",
            cid=mapped_model, tid=tid, origin=origin, oid=model)
        now = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(seconds=1)
        await capture_records(edge, tenant_id=edge_tid, confirm_ready=True, records=[
            dict(stream_kind='signal_operational', source_kind='signal', source_id=signal,
                 event_key=f'calculated-{i}', value_type='float64', value=v, quality='GOOD',
                 event_time=now + timedelta(milliseconds=i), source_epoch=1) for i, v in enumerate([12.25, -7.5])
        ])
        await _sql(edge, "UPDATE sync_policies SET rules_json = CAST(:rules AS jsonb) WHERE tenant_id = :tid",
            tid=edge_tid, rules=canonical_json([dict(selector_kind='model', selector_id=str(model),
                mode='FULL_HISTORY', history_modes=['model_snapshot', 'model_recorded'])]))
        await capture_model_samples_safely(edge, [dict(tenant_id=edge_tid, group_id=model, data_epoch=1,
            sampled_at=now, body={'temp': 12.25, 'state': 'Đang chạy'}, error_count=0)])
        await capture_model_recorded_safely(edge, edge_tid, [dict(model_id=model, data_epoch=1,
            field_path='temp', event_key='recorded-temp', ts=now, value_type='json', value={'temp': 13.75})])
        await edge.commit()
        _route_pair_replication(monkeypatch, center, pair['peer'])
        async with _td(tid) as td:
            assert (await run_edge_sender_cycle(edge))['receipted'] == 5
            assert (await run_center_materializer_cycle(center, td_client=td))['applied'] == 5
            await center.commit()
            assert (await run_edge_sender_cycle(edge))['acked'] == 5
            result = await _sql(center, """SELECT stream_kind, count(*) FROM replication_inbox
                WHERE tenant_id = :tid AND state = 'APPLIED' AND td_applied GROUP BY stream_kind""", tid=tid)
            assert dict(result.all()) == {'signal_operational': 2, 'model_snapshot': 1, 'model_recorded': 1}
            hp = TDengineHistoryRepository(td)
            common = dict(active_epoch=1, start_dt=now, end_dt=now + timedelta(seconds=2), max_points=10)
            calculated, truncated = await hp.query_replica_history(tid, mapped_source_id=mapped,
                stream_kinds=('signal_operational',), value_type='float64', **common)
            assert not truncated and [(r['event_time'], r['value']) for r in calculated] == [
                (now, 12.25), (now + timedelta(milliseconds=1), -7.5)]
            models, truncated = await hp.query_replica_history(tid, mapped_source_id=mapped_model,
                stream_kinds=('model_snapshot', 'model_recorded'), value_type='json', **common)
            assert not truncated and len(models) == 2 and all(r['event_time'] == now for r in models)
            assert {r['stream_kind']: r['value'] for r in models} == {
                'model_snapshot': {'temp': 12.25, 'state': 'Đang chạy'}, 'model_recorded': {'temp': 13.75}}

            from types import SimpleNamespace
            from factorix.application.replication import adapters
            from factorix.application.replication.read_access import ReadGrant
            from factorix.modules import history_repository

            monkeypatch.setattr(history_repository, "get_history_provider", lambda: hp)
            grant = ReadGrant(origin, "model", frozenset({"temp", "state"}))
            for mode, field, expected in (("recorded", "temp", [13.75]), ("operational", "temp", [12.25]),
                                          ("recorded", "state", [])):
                meta = dict(kind="model_field", mapped_source_id=mapped_model, origin_installation_id=origin,
                            field_path=field, provenance={})
                history = await adapters.query_replica_history(
                    center, tid, SimpleNamespace(), meta, now, now + timedelta(seconds=2), 5, mode=mode,
                    _request_grants={mapped_model: grant},
                )
                assert [p["value"] for p in history["points"]] == expected
                assert any(f"{len(expected)} across {len(expected)} stream" in n for n in history["notes"])
                assert any("UNKNOWN" in n for n in history["notes"])


@pytest.mark.asyncio
async def test_real_pg_td_offline_epoch_transition_and_post_reset_model_r11_r12(monkeypatch) -> None:
    from factorix.application.replication import delivery
    from factorix.application.replication.capture import capture_records

    async with _pg_pair() as (edge, center):
        pair = await _seed_edge_center_pair(edge, center)
        edge_tid, tid, origin = pair['edge_tid'], pair['center_tid'], pair['edge_inst_id']
        model, mapped, generation = (uuid4() for _ in range(3))
        await _sql(center, """INSERT INTO replica_identity_map
            (id, tenant_id, origin_installation_id, origin_tenant_id, kind, origin_id, center_id)
            VALUES (:id, :tid, :origin, :otid, 'model', :model, :mapped)""",
            id=uuid4(), tid=tid, origin=origin, otid=edge_tid, model=model, mapped=mapped)
        await _sql(center, """INSERT INTO replica_models
            (center_id, tenant_id, origin_installation_id, origin_id, name)
            VALUES (:cid, :tid, :origin, :oid, 'Fixture Model')""",
            cid=mapped, tid=tid, origin=origin, oid=model)
        now = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(seconds=1)
        payload = dict(event_time=(now - timedelta(seconds=1)).isoformat(), protocol_version=1,
                       data_type='json', value={'temp': -1}, quality='GOOD')
        reply = await delivery.ingest_replication_batch(center, peer=pair['peer'], body={'events': [
            dict(stream_kind='model_snapshot', stream_generation=str(generation), seq=1, event_key='pre-reset',
                 source_kind='model', origin_source_id=str(model), source_epoch=1, payload=payload,
                 content_hash=canonical_hash(payload))]})
        assert reply['results'][0]['status'] == 'RECEIVED'
        await center.commit()
        await _sql(edge, """INSERT INTO replication_epoch_transitions
            (id, tenant_id, origin_installation_id, previous_epoch, new_epoch, cutoff_at)
            VALUES (:id, :tid, :origin, 1, 2, :cutoff)""", id=uuid4(), tid=edge_tid, origin=origin, cutoff=now)
        await _sql(edge, "UPDATE sync_policies SET rules_json = CAST(:rules AS jsonb) WHERE tenant_id = :tid",
            tid=edge_tid, rules=canonical_json([dict(selector_kind='model', selector_id=str(model),
                mode='FULL_HISTORY', history_modes=['model_snapshot'])]))
        record = dict(stream_kind='model_snapshot', source_kind='model', source_id=model, event_key='post-reset',
            value_type='json', value={'temp': 21}, quality='GOOD', event_time=now, source_epoch=2)
        assert (await capture_records(edge, tenant_id=edge_tid, confirm_ready=True, records=[record]))['captured'] == 1
        await edge.commit()

        async def offline(*_args, **_kwargs):
            return 503, {}, None

        monkeypatch.setattr(delivery, 'fetch_peer_json', offline)
        assert await delivery.flush_pending_epoch_transitions(edge) == 0
        query = 'SELECT state, attempts FROM replication_epoch_transitions WHERE tenant_id = :tid'
        assert tuple((await _sql(edge, query, tid=edge_tid)).one()) == ('PENDING', 1)
        _route_pair_replication(monkeypatch, center, pair['peer'])
        assert (await delivery.run_edge_sender_cycle(edge))['receipted'] == 1
        assert tuple((await _sql(edge, query, tid=edge_tid)).one()) == ('DELIVERED', 2)
        async with _td(tid) as td:
            outcome = await delivery.run_center_materializer_cycle(center, td_client=td)
            assert outcome['fenced'] == outcome['applied'] == 1
            result = await _sql(center, """SELECT event_key, state, td_applied FROM replication_inbox
                WHERE tenant_id = :tid ORDER BY source_epoch""", tid=tid)
            assert [tuple(row) for row in result] == [('pre-reset', 'FENCED', False), ('post-reset', 'APPLIED', True)]
            rows, truncated = await TDengineHistoryRepository(td).query_replica_history(tid, mapped_source_id=mapped,
                stream_kinds=('model_snapshot',), value_type='json', active_epoch=2,
                start_dt=now - timedelta(seconds=2), end_dt=now + timedelta(seconds=2), max_points=10)
            assert not truncated and [(r['event_time'], r['value']) for r in rows] == [(now, {'temp': 21})]


@pytest.mark.asyncio
async def test_real_pg_nested_model_deny_and_policy_change_backlog_r13_r14(monkeypatch) -> None:
    from factorix.application.replication import delivery
    from factorix.application.replication.capture import capture_model_samples_safely, capture_records

    async with _pg_pair() as (edge, center):
        pair = await _seed_edge_center_pair(edge, center)
        tid, model, signal = pair['edge_tid'], uuid4(), uuid4()
        await _sql(edge, "UPDATE peer_trust SET export_scope_json = CAST(:scope AS jsonb) WHERE tenant_id = :tid",
            tid=tid, scope=canonical_json({'mode': 'ALL', 'denied_field_paths': ['secret.pin']}))
        now = datetime.now(timezone.utc)
        await capture_model_samples_safely(edge, [dict(tenant_id=tid, group_id=model, sampled_at=now,
            body={'temp': 21, 'secret': {'pin': 1234, 'state': 'ready'}}, error_count=0)])
        body = (await _sql(edge, "SELECT payload_json->'value' FROM replication_outbox WHERE tenant_id = :tid AND stream_kind = 'latest_model'", tid=tid)).scalar_one()
        assert body == {'temp': 21, 'secret': {'state': 'ready'}}
        records = [dict(stream_kind='signal_operational', source_kind='signal', source_id=signal,
            event_key=f'queued-{i}', value_type='float64', value=float(i), quality='GOOD', event_time=now, source_epoch=1)
            for i in range(3)]
        assert (await capture_records(edge, tenant_id=tid, records=records, confirm_ready=True))['captured'] == 3
        await edge.commit()
        await _sql(edge, "UPDATE sync_policies SET default_mode = 'LOCAL_ONLY' WHERE tenant_id = :tid", tid=tid)
        requests = []

        async def request(*args, **kwargs):
            requests.append((args, kwargs))
            return 503, {}, None

        monkeypatch.setattr(delivery, 'fetch_peer_json', request)
        assert (await delivery.run_edge_sender_cycle(edge))['sent'] == 0
        assert requests == []
        rows = await _sql(edge, """SELECT event_key, state, error_code FROM replication_outbox
            WHERE tenant_id = :tid AND stream_kind = 'signal_operational' ORDER BY seq""", tid=tid)
        assert [tuple(row) for row in rows] == [(f'queued-{i}', 'FENCED', 'POLICY_EXCLUDED') for i in range(3)]


@pytest.mark.asyncio
async def test_real_pg_td_partial_coverage_r15(monkeypatch) -> None:
    from types import SimpleNamespace

    from factorix.application.replication import adapters
    from factorix.modules import history_repository

    tid, origin, edge_tid, signal, mapped, generation = (uuid4() for _ in range(6))
    start = (datetime.now(timezone.utc) - timedelta(hours=24)).replace(microsecond=0)
    async with _pg() as center, _td(tid) as td:
        await _seed_tenant(center, tid, materializer=True)
        await _map_signal(center, tid, origin, edge_tid, signal, mapped)
        await _seed_replica_peer(center, tid=tid, origin=origin, origin_tenant=edge_tid)
        points = [(start + timedelta(hours=h), float(h)) for h in (0, 2, 5)]
        events = []
        for seq, (ts, value) in enumerate(points, 1):
            payload = dict(protocol_version=1, event_time=ts.isoformat(), quality='GOOD', value=value, data_type='float64')
            events.append(dict(stream_kind='signal_operational', stream_generation=str(generation), seq=seq,
                source_kind='signal', origin_source_id=str(signal), event_key=f'point-{seq}', payload=payload,
                content_hash=canonical_hash(payload)))
        peer = dict(tenant_id=tid, origin_installation_id=origin, origin_tenant_id=edge_tid)
        assert [row['status'] for row in (await ingest_replication_batch(center, peer=peer, body={'events': events}))['results']] == ['RECEIVED'] * 3
        assert (await run_center_materializer_cycle(center, td_client=td))['applied'] == 3
        monkeypatch.setattr(history_repository, 'get_history_provider', lambda: TDengineHistoryRepository(td))
        result = await adapters.query_replica_history(center, tid, SimpleNamespace(value_type='float64'),
            dict(mapped_source_id=mapped, origin_installation_id=origin, kind='signal', provenance={'effective_mode': 'FULL_HISTORY'}),
            start, start + timedelta(hours=24), 100)
        assert result['coverage'] == 'PARTIAL' and result['total'] == 3
        assert [row['value'] for row in result['points']] == [v for _, v in points]


@pytest.mark.asyncio
async def test_real_pg_td_stale_center_backup_checkpoint_repair_r25(monkeypatch) -> None:
    from factorix.application.replication import catalog_import, delivery
    from factorix.application.replication.capture import capture_records
    from factorix.platform.tdengine import replica_subtable_name, tenant_database_name

    async with _pg_pair() as (edge, center):
        pair = await _seed_edge_center_pair(edge, center)
        edge_tid, tid, origin = pair['edge_tid'], pair['center_tid'], pair['edge_inst_id']
        signal, mapped = uuid4(), uuid4()
        await _map_signal(center, tid, origin, edge_tid, signal, mapped)
        start = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(microsecond=0)
        records = [dict(stream_kind='signal_operational', source_kind='signal', source_id=signal,
            event_key=f'r25-{i}', value_type='float64', value=float(i), quality='GOOD',
            event_time=start + timedelta(seconds=i), source_epoch=1) for i in range(5)]
        assert (await capture_records(edge, tenant_id=edge_tid, confirm_ready=True, records=records))['captured'] == 5
        await edge.commit()
        ingest = _route_pair_replication(monkeypatch, center, pair['peer'])
        legacy = False

        async def request(base, path, *, method, **kwargs):
            if path == '/api/v1/replication/checkpoints':
                assert base == 'https://center.test' and method == 'GET'
                result = await catalog_import.get_checkpoints(center, peer=pair['peer'])
                if legacy:
                    result.pop('checkpoints')
                return 200, result, None
            return await ingest(base, path, method=method, **kwargs)

        monkeypatch.setattr(delivery, 'fetch_peer_json', request)
        async with _td(tid) as td:
            history = TDengineHistoryRepository(td)

            async def values():
                rows, truncated = await history.query_replica_history(tid, mapped_source_id=mapped,
                    stream_kinds=('signal_operational',), value_type='float64', active_epoch=1,
                    start_dt=start, end_dt=start + timedelta(seconds=5), max_points=10)
                assert not truncated
                return [r['value'] for r in rows]

            async def replicate(count):
                assert (await delivery.run_edge_sender_cycle(edge))['receipted'] == count
                assert (await delivery.run_center_materializer_cycle(center, td_client=td))['applied'] == count
                await center.commit()
                assert (await delivery.run_edge_sender_cycle(edge))['acked'] == count
                assert (await _sql(center, 'SELECT contiguous_applied FROM replication_checkpoints WHERE tenant_id = :tid', tid=tid)).scalar_one() == 5
                assert await values() == [float(i) for i in range(5)]

            async def rewind():
                await _sql(center, 'DELETE FROM replication_inbox WHERE tenant_id = :tid AND seq > 2', tid=tid)
                await _sql(center, "DELETE FROM replica_history_records WHERE tenant_id = :tid AND event_key IN ('r25-2', 'r25-3', 'r25-4')", tid=tid)
                await _sql(center, """UPDATE replication_checkpoints SET contiguous_applied = 2, contiguous_received = 2,
                    applied_ranges_json = '[]'::jsonb, received_ranges_json = '[]'::jsonb WHERE tenant_id = :tid""", tid=tid)
                database = tenant_database_name(tid, td.config.db_prefix)
                table = replica_subtable_name('signal_operational', 'float64', mapped)
                cutoff = (start + timedelta(seconds=2)).isoformat()
                await td.execute_sql(f"DELETE FROM `{database}`.`{table}` WHERE ts >= '{cutoff}'")
                await center.commit()
                assert await values() == [0.0, 1.0]

            await replicate(5)
            await rewind()
            legacy = True
            assert await delivery.reconcile_checkpoints_with_center(edge) == dict(streams_checked=0, requeued=0, gaps_recorded=0)
            legacy = False
            assert await delivery.reconcile_checkpoints_with_center(edge) == dict(streams_checked=1, requeued=3, gaps_recorded=0)
            assert (await _sql(edge, "SELECT seq FROM replication_outbox WHERE tenant_id = :tid AND state = 'READY' ORDER BY seq", tid=edge_tid)).scalars().all() == [3, 4, 5]
            await replicate(3)
            await _sql(edge, 'DELETE FROM replication_outbox WHERE tenant_id = :tid AND seq > 2', tid=edge_tid)
            await rewind()
            assert await delivery.reconcile_checkpoints_with_center(edge) == dict(streams_checked=1, requeued=0, gaps_recorded=1)
            gap = (await _sql(edge, "SELECT reason, estimated_count, resolution FROM replication_gap_ranges WHERE tenant_id = :tid", tid=edge_tid)).one()
            assert tuple(gap) == ('CENTER_BACKUP_REGRESSION', 3, 'UNRESOLVED')
            assert await delivery.reconcile_checkpoints_with_center(edge) == dict(streams_checked=1, requeued=0, gaps_recorded=0)


@pytest.mark.asyncio
@pytest.mark.parametrize('pruned,expected_replay', [((3,), [5, 6]), ((3, 5, 6), [])], ids=['pruned-prefix', 'all-acked-pruned'])
async def test_real_pg_r25_repair_tracks_pruned_sparse_current_epoch(monkeypatch, pruned, expected_replay) -> None:
    from factorix.application.replication import delivery
    from factorix.application.replication.capture import capture_records

    async with _pg_pair() as (edge, center):
        pair = await _seed_edge_center_pair(edge, center)
        edge_tid, center_tid, origin = pair['edge_tid'], pair['center_tid'], pair['edge_inst_id']
        signal, mapped = uuid4(), uuid4()
        await _map_signal(center, center_tid, origin, edge_tid, signal, mapped)
        now = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)

        async def capture_epoch(seqs, epoch):
            records = [dict(stream_kind='signal_operational', source_kind='signal', source_id=signal,
                event_key=f'r25-epoch-{seq}', value_type='float64', value=float(seq), quality='GOOD',
                event_time=now + timedelta(seconds=seq), source_epoch=epoch) for seq in seqs]
            assert (await capture_records(edge, tenant_id=edge_tid, confirm_ready=True, records=records))['captured'] == len(seqs)

        route = _route_pair_replication(monkeypatch, center, pair['peer'])
        rewind = False
        generation = None

        async def request(base, path, *, method, **kwargs):
            if path == '/api/v1/replication/checkpoints':
                assert rewind and generation is not None
                return 200, {'checkpoints': [dict(stream_kind='signal_operational', stream_generation=str(generation),
                    contiguous_applied=2, applied_ranges=[])]}, None
            return await route(base, path, method=method, **kwargs)

        monkeypatch.setattr(delivery, 'fetch_peer_json', request)
        async with _td(center_tid) as td:
            async def apply(count):
                assert (await delivery.run_edge_sender_cycle(edge))['receipted'] == count
                assert (await delivery.run_center_materializer_cycle(center, td_client=td))['applied'] == count
                await center.commit()
                assert (await delivery.run_edge_sender_cycle(edge))['acked'] == count

            await capture_epoch([1, 2], 1)
            await edge.commit()
            await apply(2)
            await _sql(edge, """INSERT INTO telemetry_generations (tenant_id, active_epoch, lifecycle_state)
                VALUES (:tid, 2, 'ACTIVE') ON CONFLICT (tenant_id) DO UPDATE
                SET active_epoch = 2, lifecycle_state = 'ACTIVE'""", tid=edge_tid)
            await _sql(edge, """INSERT INTO replication_epoch_transitions
                (id, tenant_id, origin_installation_id, previous_epoch, new_epoch, cutoff_at)
                VALUES (:id, :tid, :origin, 1, 2, :now)""", id=uuid4(), tid=edge_tid, origin=origin, now=now)
            await capture_epoch([3, 4, 5, 6], 2)
            await _sql(edge, "UPDATE replication_outbox SET state = 'FENCED' WHERE tenant_id = :tid AND seq = 4", tid=edge_tid)
            await edge.commit()
            await apply(3)
            epoch_two = (await _sql(edge, """SELECT seq FROM replication_outbox WHERE tenant_id = :tid
                AND source_epoch = 2 AND state = 'ACKED' ORDER BY seq""", tid=edge_tid)).scalars().all()
            assert epoch_two == [3, 5, 6]
            generation = (await _sql(edge, """SELECT stream_generation FROM replication_outbox
                WHERE tenant_id = :tid AND seq = 3""", tid=edge_tid)).scalar_one()
            for seq in pruned:
                await _sql(edge, 'DELETE FROM replication_outbox WHERE tenant_id = :tid AND seq = :seq', tid=edge_tid, seq=seq)
            await edge.commit()
            rewind = True
            first = await delivery.reconcile_checkpoints_with_center(edge)
            assert first['requeued'] == len(expected_replay) and first['gaps_recorded'] == 1
            ready = await _sql(edge, "SELECT seq FROM replication_outbox WHERE tenant_id = :tid AND state = 'READY' ORDER BY seq", tid=edge_tid)
            assert ready.scalars().all() == expected_replay
            gap = await _sql(edge, "SELECT source_epoch, reason, estimated_count FROM replication_gap_ranges WHERE tenant_id = :tid", tid=edge_tid)
            assert [tuple(row) for row in gap] == [(2, 'CENTER_BACKUP_REGRESSION', len(pruned))]
            repeat = await delivery.reconcile_checkpoints_with_center(edge)
            assert repeat['requeued'] == repeat['gaps_recorded'] == 0


@pytest.mark.asyncio
async def test_real_pg_catalog_delta_create_rename_move_r16_r17(monkeypatch) -> None:
    from factorix.application.replication import catalog_export, catalog_import

    async with _pg_pair() as (edge, center):
        pair = await _seed_edge_center_pair(edge, center)
        tid, center_tid = pair['edge_tid'], pair['center_tid']
        first, second, child, type_id = (uuid4() for _ in range(4))
        await _sql(edge, "INSERT INTO resource_types (id, tenant_id, key, name, category) VALUES (:id, :tid, 'machine', 'Machine', 'ASSET')", id=type_id, tid=tid)

        async def add_resource(rid, code, parent=None):
            await _sql(edge, """INSERT INTO resources (id, tenant_id, type_id, parent_id, code, name, created_at, updated_at)
                VALUES (:id, :tid, :type, :parent, :code, :code, now(), now())""",
                id=rid, tid=tid, type=type_id, parent=parent, code=code)

        async def delta(rid, code, name, parent=None):
            return await catalog_export.record_catalog_change(edge, tenant_id=tid, entity_kind='resource', entity_id=rid,
                operation='UPSERT', payload=dict(code=code, name=name, type_key='machine', status='ACTIVE',
                    origin_parent_id=str(parent) if parent else None))

        async def mirrored(rid):
            rows = await _sql(center, """SELECT center_id, name, mapped_parent_id FROM replica_resources
                WHERE tenant_id = :tid AND origin_id = :rid""", tid=center_tid, rid=rid)
            return rows.one_or_none()

        await add_resource(first, 'first')
        await add_resource(second, 'second')
        assert await delta(first, 'first', 'first') == 1
        snapshot = await catalog_export.build_catalog_snapshot(edge, tenant_id=tid, origin_installation_id=pair['edge_inst_id'])
        for chunk in snapshot['chunks']:
            reply = await catalog_import.ingest_catalog_snapshot_chunk(center, peer=pair['peer'], body=chunk)
        assert reply['status'] == 'APPLIED' and reply['applied_revision'] == 1
        await center.commit()
        await _sql(edge, 'UPDATE peer_trust SET last_pushed_catalog_rev = 1 WHERE tenant_id = :tid', tid=tid)
        online = True

        async def request(base, path, *, method, json_body, **_kwargs):
            if path == "/api/v1/replication/catalog/snapshot":
                assert online and base == "https://center.test" and method == "POST"
                outcome = await catalog_import.ingest_catalog_snapshot_chunk(center, peer=pair["peer"], body=json_body)
                await center.commit()
                return 200, outcome, None
            assert (base, path, method) == ('https://center.test', '/api/v1/replication/catalog/deltas', 'POST')
            if not online:
                return 503, {}, None
            outcome = await catalog_import.ingest_catalog_deltas(center, peer=pair['peer'], body=json_body)
            await center.commit()
            return 200, outcome, None

        monkeypatch.setattr(catalog_export, 'fetch_peer_json', request)
        await add_resource(child, 'child', first)
        assert await delta(child, 'child', 'child', first) == 2
        assert await catalog_export.run_edge_catalog_sync_cycle(edge) == 1
        initial = await mirrored(child)
        assert initial is not None and initial.name == 'child' and initial.mapped_parent_id == (await mirrored(first)).center_id
        online = False
        await _sql(edge, "UPDATE resources SET name = 'Renamed', parent_id = :parent WHERE id = :id", parent=second, id=child)
        assert await delta(child, 'child', 'Renamed', second) == 3
        assert await catalog_export.run_edge_catalog_sync_cycle(edge) == 0
        assert await mirrored(child) == initial
        online = True
        assert await catalog_export.run_edge_catalog_sync_cycle(edge) == 1
        assert tuple(await mirrored(child)) == (initial.center_id, 'Renamed', (await mirrored(second)).center_id)
        assert await catalog_export.run_edge_catalog_sync_cycle(edge) == 0

        # An archived leaf disappears from current choices, but keeps its
        # identity. A compound restore is journaled as a fresh snapshot.
        async def visibility():
            rows = await _sql(center, """SELECT center_id, status, accessible FROM replica_resources
                WHERE tenant_id = :tid AND origin_installation_id = :origin AND origin_id = :id""",
                tid=center_tid, origin=pair["edge_inst_id"], id=child)
            return tuple(rows.one())

        await _sql(edge, "UPDATE resources SET status='ARCHIVED', archived_at=now() WHERE id=:id", id=child)
        await catalog_export.record_catalog_change(
            edge, tenant_id=tid, entity_kind="resource", entity_id=child,
            operation="TOMBSTONE", payload={"status": "ARCHIVED"},
        )
        assert await catalog_export.run_edge_catalog_sync_cycle(edge) == 1
        assert await visibility() == (initial.center_id, "ARCHIVED", False)
        assert await mirrored(second) is not None

        await _sql(edge, "UPDATE resources SET status='ACTIVE', archived_at=NULL WHERE id=:id", id=child)
        await catalog_export.record_catalog_change(
            edge, tenant_id=tid, entity_kind="catalog_snapshot", entity_id=tid, operation="UPSERT", payload={},
        )
        assert await catalog_export.run_edge_catalog_sync_cycle(edge) == 1
        assert await visibility() == (initial.center_id, "ACTIVE", True)
        assert tuple(await mirrored(child)) == (initial.center_id, "Renamed", (await mirrored(second)).center_id)
        assert await catalog_export.run_edge_catalog_sync_cycle(edge) == 0


@pytest.mark.asyncio
async def test_real_pg_wan_backlog_latest_first_history_ordered_r26(monkeypatch) -> None:
    from factorix.application.replication import delivery
    from factorix.application.replication.capture import capture_records

    async with _pg_pair() as (edge, center):
        pair = await _seed_edge_center_pair(edge, center)
        tid, center_tid, origin = pair['edge_tid'], pair['center_tid'], pair['edge_inst_id']
        signals = [uuid4() for _ in range(10)]
        for source in signals:
            await _map_signal(center, center_tid, origin, tid, source, uuid4())
        now = datetime.now(timezone.utc) - timedelta(minutes=30)
        records = [dict(stream_kind=kind, source_kind='signal', source_id=signals[i % 10],
            event_key=f'{kind}-{i}', value_type='float64', value=float(i), quality='GOOD',
            event_time=now + timedelta(seconds=i), source_epoch=1)
            for kind, n in [('latest_signal', 50), ('signal_operational', 200)] for i in range(n)]
        assert (await capture_records(edge, tenant_id=tid, confirm_ready=True, records=records))['captured'] == 250
        await edge.commit()
        route = _route_pair_replication(monkeypatch, center, pair['peer'])
        batches = []

        async def trace(base, path, *, method, json_body=None, **kwargs):
            if path == '/api/v1/replication/ingest/batch':
                batches.extend(json_body['events'])
            return await route(base, path, method=method, json_body=json_body, **kwargs)

        monkeypatch.setattr(delivery, 'fetch_peer_json', trace)
        async with _td(center_tid) as td:
            for _ in range(5):
                await delivery.run_edge_sender_cycle(edge)
                await delivery.run_center_materializer_cycle(center, td_client=td)
                await center.commit()
            latest = batches[:10]
            assert all(row['stream_kind'] == 'latest_signal' for row in latest)
            assert {row['event_key'] for row in latest} == {f'latest_signal-{i}' for i in range(40, 50)}
            assert [(row['stream_kind'], row['seq']) for row in batches[10:]] == [('signal_operational', i) for i in range(1, 201)]
            edge_rows = await _sql(edge, """SELECT state, count(*), count(superseded_by_seq) FROM replication_outbox
                WHERE tenant_id = :tid GROUP BY state""", tid=tid)
            assert tuple(edge_rows.one()) == ('ACKED', 250, 40)
            assert (await _sql(center, """SELECT count(*) FROM replication_inbox WHERE tenant_id = :tid
                AND stream_kind = 'signal_operational' AND state = 'APPLIED' AND td_applied""", tid=center_tid)).scalar_one() == 200


@pytest.mark.asyncio
async def test_real_pg_enterprise_model_multi_edge_and_on_change_r19_r20() -> None:
    from factorix.domain import body as B, rules as R
    from factorix.modules import models_engine

    tid = uuid4()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    async with _pg() as center, _td(tid) as td:
        await _seed_tenant(center, tid, materializer=True)
        signals, resources, peers, sources = [], [], [], []
        for i, value in enumerate((12.5, 25.0)):
            origin, edge_tid, source, mapped, resource, fleet = (uuid4() for _ in range(6))
            await _sql(center, """INSERT INTO fleet_installations
                (id, tenant_id, origin_installation_id, origin_tenant_id, label, peer_endpoint, tls_fingerprint, enrollment_state, link_status, last_seen_at)
                VALUES (:id, :tid, :origin, :otid, :label, 'https://edge.test', :fp, 'CONFIRMED', 'ONLINE', :now)""",
                id=fleet, tid=tid, origin=origin, otid=edge_tid, label=f'Edge {i}', fp='a'*64, now=now)
            await _map_signal(center, tid, origin, edge_tid, source, mapped, with_catalog=False)
            await _seed_replica_peer(center, tid=tid, origin=origin, origin_tenant=edge_tid, fleet=fleet)
            await _map_resource(center, tid, origin, edge_tid, resource)
            await _sql(center, """INSERT INTO replica_signals
                (center_id, tenant_id, origin_installation_id, origin_id, mapped_resource_id, key, display_name, data_type, expected_interval_ms)
                VALUES (:id, :tid, :origin, :source, :rid, 'temperature', 'Temperature', 'float64', 60000)""",
                id=mapped, tid=tid, origin=origin, source=source, rid=resource)
            await _sql(center, """INSERT INTO storage_bindings
                (id, tenant_id, physical_db, physical_subtable, canonical_source_id, source_kind, target_column, policy_config_json)
                VALUES (:id, :tid, 'test_db', :sub, :source, 'signal', 'value', '{"mode":"ON_CHANGE"}'::jsonb)""",
                id=uuid4(), tid=tid, sub=f'edge_{i}', source=f'sig:{mapped}')
            resources.append(dict(id=str(resource), type_key='machine', name=f'Edge {i}', code=f'edge-{i}'))
            signals.append(dict(id=str(mapped), resource_id=str(resource), key='temperature', data_type='float64'))
            peer = dict(tenant_id=tid, origin_installation_id=origin, origin_tenant_id=edge_tid, fleet_installation_id=fleet)
            peers.append(peer)
            sources.append(source)
            payload = dict(event_time=now.isoformat(), protocol_version=1, data_type='float64', value=value, quality='GOOD')
            event = dict(stream_kind='latest_signal', stream_generation=str(uuid4()), seq=1,
                         event_key=f'live-{i}', source_kind='signal', origin_source_id=str(source),
                         payload=payload, content_hash=canonical_hash(payload))
            assert (await ingest_replication_batch(center, peer=peer, body={'events': [event]}))['results'][0]['status'] == 'RECEIVED'
        assert (await run_center_materializer_cycle(center, td_client=td))['applied'] == 2

        async def recordings():
            rows = await _sql(center, 'SELECT physical_subtable, payload_json FROM storage_record_outbox WHERE tenant_id = :tid ORDER BY physical_subtable', tid=tid)
            return [tuple(row) for row in rows]

        baseline = [('edge_0', {'value': 12.5}), ('edge_1', {'value': 25.0})]
        assert await recordings() == baseline
        catalog = R.Catalog(resources, signals, types=['machine'])
        spec, diagnostics = B.resolve_spec({'version': 2, 'root': {'type': 'object', 'children': [
            {'type': 'field', 'mode': 'mapping', 'key': f'edge_{i}', 'ref': {'signal_id': signal['id']}}
            for i, signal in enumerate(signals)]}}, catalog)
        assert not B.has_errors(diagnostics), diagnostics
        compiled = B.compile_spec(spec)
        result = await models_engine.evaluate_once(center, tid, compiled, catalog, now, R.FilterState())
        assert result.body == {'edge_0': 12.5, 'edge_1': 25.0} and not result.errors
        from factorix.modules import data_models
        from factorix.modules.live_state import TDengineLiveStateProvider

        expected_values = {signal['id']: value for signal, value in zip(signals, (12.5, 25.0), strict=True)}
        for provider in (None, TDengineLiveStateProvider()):
            samples, quality = await models_engine.load_samples(center, tid, compiled.signal_ids, live_provider=provider)
            assert {sid: sample.value for sid, sample in samples.items()} == expected_values
            assert quality == {signal['id']: 'GOOD' for signal in signals}
        states = await data_models.signal_states(center, tid, compiled.signal_ids)
        assert {sid: (state.status, state.connection_name) for sid, state in states.items()} == {
            signal['id']: ('GOOD', f'Edge {i}') for i, signal in enumerate(signals)}
        payload = dict(event_time=(now - timedelta(minutes=5)).isoformat(), protocol_version=1,
                       data_type='float64', value=99.0, quality='GOOD')
        event = dict(stream_kind='signal_operational', stream_generation=str(uuid4()), seq=1, event_key='replayed',
                     source_kind='signal', origin_source_id=str(sources[0]), payload=payload, content_hash=canonical_hash(payload))
        assert (await ingest_replication_batch(center, peer=peers[0], body={'events': [event]}))['results'][0]['status'] == 'RECEIVED'
        assert (await run_center_materializer_cycle(center, td_client=td))['applied'] == 1
        assert await recordings() == baseline


_SOURCE_ROOTS = ("", "apps/center/src", "apps/acquisition/src", "apps/shared/src")


def _child_python_env() -> dict[str, str]:
    """Environment for the worker child process.

    The child starts a fresh interpreter, so it needs the source roots itself: derive them from this
    file's location instead of trusting an ambient ``PYTHONPATH`` (CI passes one whose
    ``$GITHUB_WORKSPACE`` prefix is not expanded, and the child then cannot import ``factorix``).
    """
    root = Path(__file__).resolve().parents[4]
    return {**os.environ,
            "PYTHONPATH": os.pathsep.join(str(root / part) if part else str(root) for part in _SOURCE_ROOTS)}


@pytest.mark.asyncio
@pytest.mark.parametrize('commit_before_exit', [False, True], ids=['post-td-pre-pg', 'post-pg-pre-ack'])
async def test_real_subprocess_abrupt_exit_recovery_r01(commit_before_exit) -> None:
    import asyncio
    import json
    import sys

    import aio_pika

    from apps.center.tests.integration.ingestion.test_ingestion_e2e import _cleanup_broker
    from factorix.application.replication.capture import reconcile_capture_intents
    from factorix.platform.broker import BrokerConfig, RabbitMQPublisher
    from factorix.platform.tdengine import op_subtable_name, tenant_database_name
    from tests.integration_guard import isolated_topology_names

    child = '''
import asyncio, json, os, sys
from factorix.modules.ingestion_worker import IngestionWorker, PgIngestionStore
from factorix.platform.broker import BrokerConfig
from factorix.platform.db import to_asyncpg_dsn
from factorix.platform.tdengine import TDEngineClient, TDEngineConfig

async def main():
    fixture = json.load(sys.stdin)
    td = TDEngineClient(TDEngineConfig(dsn=os.environ['FACTORIX_TDENGINE_DSN'], db_prefix='fx_test_rep_'))
    pg = PgIngestionStore(to_asyncpg_dsn(os.environ['FACTORIX_DATABASE_URL']))
    commit = pg.commit_batch_metadata
    async def crash(**kwargs):
        if fixture['commit_before_exit']:
            await commit(**kwargs)
        print('POST_PG_PRE_ACK' if fixture['commit_before_exit'] else 'POST_TD_PRE_PG', flush=True)
        os._exit(137)
    pg.commit_batch_metadata = crash
    cfg = BrokerConfig(amqp_url=os.environ['FACTORIX_RABBITMQ_URL'], delivery_limit=1, **fixture['topology'])
    worker = IngestionWorker(pg_store=pg, tdengine=td, broker_cfg=cfg, instance_id=fixture['instance'], flush_ms=5, enable_gap_sweep=False)
    await worker.start()
    print('WORKER_READY', flush=True)
    await asyncio.Event().wait()

asyncio.run(main())
'''
    async with _committed_edge_worker_fixture() as (fixture, pool, td, _dsn):
        tid = fixture['tenant_id']
        topology = isolated_topology_names('edge_r01_abrupt', tid.hex[:12])
        cfg = BrokerConfig(amqp_url=os.environ['FACTORIX_RABBITMQ_URL'], delivery_limit=1, **topology)
        proc = await asyncio.create_subprocess_exec(sys.executable, '-u', '-c', child,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            env=_child_python_env())
        try:
            proc.stdin.write(json.dumps(dict(topology=topology, instance=f'test-edge-{tid.hex}',
                commit_before_exit=commit_before_exit)).encode())
            await proc.stdin.drain()
            proc.stdin.close()
            async with asyncio.timeout(25):
                while line := await proc.stdout.readline():
                    if line.strip() == b'WORKER_READY':
                        break
                else:
                    pytest.fail('Worker exited before becoming ready')
                obs = _edge_worker_observation(fixture, 17.25)
                async with RabbitMQPublisher(cfg) as publisher:
                    await publisher.publish_observation(obs)
                output = await proc.stdout.read()
                marker = b'POST_PG_PRE_ACK' if commit_before_exit else b'POST_TD_PRE_PG'
                assert await proc.wait() == 137 and marker in output, output.decode(errors='replace')
            async with await aio_pika.connect(cfg.amqp_url, timeout=5) as connection:
                channel = await connection.channel()
                live = await channel.get_queue(cfg.live_queue_name)
                main = await channel.get_queue(cfg.queue_name)
                dlq = await channel.get_queue(cfg.dlq_name)
                # The broker can requeue or dead-letter only after noticing the
                # child connection closed. basic.get does not wait for a message.
                dead = None
                async with asyncio.timeout(5):
                    while dead is None:
                        for queue in (live, main):
                            retry = await queue.get(fail=False)
                            if retry is not None:
                                assert retry.message_id == obs.event_uid and retry.redelivered
                                await retry.reject(requeue=False)
                        dead = await dlq.get(fail=False)
                        if dead is None:
                            await asyncio.sleep(0.1)
                assert dead.message_id == obs.event_uid
                await dead.ack()
                assert await live.get(fail=False) is None
                assert await main.get(fail=False) is None
            assert await pool.fetchval('SELECT count(*) FROM replication_outbox WHERE tenant_id = $1', tid) == (2 if commit_before_exit else 0)
            assert await pool.fetchval("SELECT count(*) FROM replication_capture_intents WHERE tenant_id = $1 AND state = 'PENDING'", tid) == (0 if commit_before_exit else 1)
            database = tenant_database_name(tid, td.config.db_prefix)
            table = op_subtable_name(obs.signal_id, obs.value_type)
            rows = await td.query_rows(f'SELECT event_uid, val FROM `{database}`.`{table}`')
            assert [(r['event_uid'], r['val']) for r in rows] == [(obs.event_uid, 17.25)]
            engine = create_async_engine(os.environ['FACTORIX_DATABASE_URL'])
            try:
                async with AsyncSession(engine) as session:
                    assert await reconcile_capture_intents(session, td_client=td) == dict(
                        recovered=0 if commit_before_exit else 1, aborted=0, gapped=0, deferred=0)
                    assert await reconcile_capture_intents(session, td_client=td) == dict(recovered=0, aborted=0, gapped=0, deferred=0)
            finally:
                await engine.dispose()
            saved = await pool.fetch("SELECT stream_kind, event_key, seq, (payload_json->>'value')::float8 FROM replication_outbox WHERE tenant_id = $1 ORDER BY stream_kind", tid)
            expected = [('signal_operational', obs.event_uid, 1, 17.25)]
            if commit_before_exit:
                expected.insert(0, ('latest_signal', obs.event_uid, 1, 17.25))
            assert [tuple(r) for r in saved] == expected
            latest = await pool.fetch('SELECT event_uid FROM latest_signal_state WHERE tenant_id = $1', tid)
            assert [row['event_uid'] for row in latest] == ([obs.event_uid] if commit_before_exit else [])
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            await _cleanup_broker(cfg)


@pytest.mark.asyncio
async def test_real_pg_dispatcher_capture_failure_keeps_claim_and_replays_original_ts(monkeypatch) -> None:
    """EDGE-001 recorder half: a model-field capture failure after the TD write must roll the
    CONFIRMED update back; the still-PENDING leased row is retried with the ORIGINAL ts/event_key
    and the idempotent TD write leaves exactly one row."""
    import json

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from factorix.application.replication import capture
    from factorix.modules import storage_model_recorder as REC
    from factorix.platform.tdengine import tenant_database_name

    async with _committed_edge_worker_fixture() as (fixture, pool, td, _dsn):
        tid = fixture["tenant_id"]
        database = tenant_database_name(tid, td.config.db_prefix)
        subtable = "capture_retry"
        ts = datetime.now(timezone.utc).replace(microsecond=0)
        model_id = uuid4()
        await td.execute_sql(f"CREATE DATABASE IF NOT EXISTS `{database}`")
        await td.execute_sql(
            f"CREATE TABLE IF NOT EXISTS `{database}`.`{subtable}` "
            "(`ts` TIMESTAMP, `event_key` VARCHAR(64), `val` DOUBLE)"
        )
        payload = json.dumps(REC.encode_columns(
            {"ts": ts, "event_key": "capture-retry", "val": 17.25, "model_id": str(model_id)}
        ))
        outbox_id = await pool.fetchval(
            """INSERT INTO storage_record_outbox
                   (tenant_id, physical_db, physical_subtable, event_key, ts, data_epoch, payload_json)
               VALUES ($1, $2, $3, 'capture-retry', $4, 1, $5::jsonb) RETURNING id""",
            tid, database, subtable, ts, payload,
        )
        engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        dispatcher = REC.RecordingDispatcher(td_client=td, session_factory=sessions)
        failed_calls: list[list[tuple[object, object]]] = []
        ok_calls: list[list[tuple[object, object]]] = []

        async def failing_capture(_session, tenant, records):
            assert tenant == tid
            failed_calls.append([(r["event_key"], r["ts"]) for r in records])
            raise RuntimeError("injected capture failure")

        async def ok_capture(_session, tenant, records):
            assert tenant == tid
            ok_calls.append([(r["event_key"], r["ts"]) for r in records])

        monkeypatch.setattr(capture, "capture_model_recorded_safely", failing_capture)
        try:
            with pytest.raises(RuntimeError, match="injected capture failure"):
                await dispatcher.run_once()
        finally:
            monkeypatch.setattr(capture, "capture_model_recorded_safely", ok_capture)
        assert failed_calls == [[("capture-retry", ts)]]
        # The TD write happened before the PG failure; PostgreSQL still holds the durable claim.
        row = await pool.fetchrow(
            """SELECT status, confirmed_at, attempts, next_attempt_at > now() AS leased
               FROM storage_record_outbox WHERE id = $1""", outbox_id,
        )
        assert tuple(row) == ("PENDING", None, 0, True)
        rows = await td.query_rows(f"SELECT ts, event_key, val FROM `{database}`.`{subtable}`")
        assert [(r["ts"], r["event_key"], r["val"]) for r in rows] == [(ts.replace(tzinfo=None), "capture-retry", 17.25)] \
            or [(r["ts"], r["event_key"], r["val"]) for r in rows] == [(ts, "capture-retry", 17.25)]
        # Lease expiry: the same record is claimed again and replays the original key/timestamp.
        await pool.execute("UPDATE storage_record_outbox SET next_attempt_at = now() WHERE id = $1", outbox_id)
        assert await dispatcher.run_once() == 1
        assert ok_calls == [[("capture-retry", ts)]]
        row = await pool.fetchrow(
            """SELECT status, confirmed_at IS NOT NULL, attempts FROM storage_record_outbox WHERE id = $1""",
            outbox_id,
        )
        assert tuple(row) == ("CONFIRMED", True, 0)
        rows = await td.query_rows(f"SELECT event_key, val FROM `{database}`.`{subtable}`")
        assert [(r["event_key"], r["val"]) for r in rows] == [("capture-retry", 17.25)]
        assert await dispatcher.run_once() == 0  # nothing left to replay
        await engine.dispose()


@pytest.mark.asyncio
async def test_real_pg_replica_latest_uses_sequence_tie_breaker_r27() -> None:
    """EDGE-027: two live events sharing epoch and timestamp must resolve by stream sequence."""
    tid, origin, edge_tid, signal, mapped, generation = (uuid4() for _ in range(6))
    ts = (datetime.now(timezone.utc) - timedelta(minutes=1)).replace(microsecond=0)
    peer = dict(tenant_id=tid, origin_installation_id=origin, origin_tenant_id=edge_tid)

    def event(seq: int, key: str, value: float) -> dict:
        payload = dict(protocol_version=1, event_time=ts.isoformat(), quality="GOOD", value=value, data_type="float64")
        return dict(stream_kind="signal_operational", stream_generation=str(generation), seq=seq,
                    source_kind="signal", origin_source_id=str(signal), event_key=key, payload=payload,
                    content_hash=canonical_hash(payload))

    async with _pg() as center, _td(tid) as td:
        await _seed_tenant(center, tid, materializer=True)
        await _map_signal(center, tid, origin, edge_tid, signal, mapped)
        await _seed_replica_peer(center, tid=tid, origin=origin, origin_tenant=edge_tid)
        reply = await ingest_replication_batch(center, peer=peer, body={"events": [event(1, "tie-1", 1.0), event(2, "tie-2", 2.0)]})
        assert [row["status"] for row in reply["results"]] == ["RECEIVED", "RECEIVED"]
        assert (await run_center_materializer_cycle(center, td_client=td))["applied"] == 2
        row = (await _sql(center, """SELECT value_json, ordering_key FROM replica_latest
            WHERE tenant_id = :tid AND mapped_source_id = :msid AND representation = 'signal'""",
            tid=tid, msid=mapped)).one()
        assert row.value_json == {"v": 2.0}
        assert row.ordering_key.endswith(":0000000000000002")


@pytest.mark.asyncio
async def test_real_pg_td_recorded_metadata_and_stream_kind_r24_r28(monkeypatch) -> None:
    """EDGE-024/028: quality reason, explicit null and the stream kind survive replication and labelling."""
    from types import SimpleNamespace

    from factorix.application.replication import adapters
    from factorix.modules import history_repository

    tid, origin, edge_tid, signal, mapped, generation = (uuid4() for _ in range(6))
    ts = (datetime.now(timezone.utc) - timedelta(minutes=1)).replace(microsecond=0)
    peer = dict(tenant_id=tid, origin_installation_id=origin, origin_tenant_id=edge_tid)
    payload = dict(
        protocol_version=1, event_time=ts.isoformat(), source_time=(ts - timedelta(seconds=5)).isoformat(),
        quality="BAD", quality_reason="sensor fault", is_null=True, value=None, data_type="float64",
    )
    event = dict(stream_kind="signal_recorded", stream_generation=str(generation), seq=1,
                 source_kind="signal", origin_source_id=str(signal), event_key="recorded-1", payload=payload,
                 content_hash=canonical_hash(payload))
    async with _pg() as center, _td(tid) as td:
        await _seed_tenant(center, tid, materializer=True)
        await _map_signal(center, tid, origin, edge_tid, signal, mapped)
        await _seed_replica_peer(center, tid=tid, origin=origin, origin_tenant=edge_tid)
        assert (await ingest_replication_batch(center, peer=peer, body={"events": [event]}))["results"][0]["status"] == "RECEIVED"
        assert (await run_center_materializer_cycle(center, td_client=td))["applied"] == 1
        stored = (await _sql(center, """SELECT source_quality, quality_reason, is_null, stream_kind
            FROM replica_history_records WHERE tenant_id = :tid AND event_key = 'recorded-1'""", tid=tid)).one()
        assert tuple(stored) == ("BAD", "sensor fault", True, "signal_recorded")
        rows, _ = await TDengineHistoryRepository(td).query_replica_history(
            tid, mapped_source_id=mapped, stream_kinds=("signal_recorded",), value_type="float64",
            active_epoch=1, start_dt=ts - timedelta(minutes=1), end_dt=ts + timedelta(minutes=1), max_points=10,
        )
        assert len(rows) == 1
        assert rows[0]["quality_reason"] == "sensor fault" and rows[0]["is_null"] is True
        assert rows[0]["stream_kind"] == "signal_recorded"

        monkeypatch.setattr(history_repository, "get_history_provider", lambda: TDengineHistoryRepository(td))
        meta = dict(mapped_source_id=mapped, origin_installation_id=origin, kind="signal",
                    provenance={"effective_mode": "FULL_HISTORY"})
        recorded = await adapters.query_replica_history(
            center, tid, SimpleNamespace(value_type="float64"), meta,
            ts - timedelta(minutes=1), ts + timedelta(minutes=1), 50, mode="recorded",
        )
        assert recorded["total"] == 1
        point = recorded["points"][0]
        assert point["record_kind"] == "REPLICATED_RECORDED" and point["stream_kind"] == "signal_recorded"
        assert point["quality"] == "BAD" and point["is_null"] is True and point["quality_reason"] == "sensor fault"
        live = await adapters.query_replica_history(
            center, tid, SimpleNamespace(value_type="float64"), meta,
            ts - timedelta(minutes=1), ts + timedelta(minutes=1), 50, mode="operational",
        )
        assert live["total"] == 0 and live["points"] == []


@pytest.mark.asyncio
async def test_real_pg_catalog_revision_allocator_serialises_writers_r30() -> None:
    """EDGE-030: concurrent writers take revisions from one locked counter, never duplicating a revision."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from factorix.application.replication import catalog_export

    url = os.environ.get("FACTORIX_DATABASE_URL")
    if not url:
        pytest.skip("FACTORIX_DATABASE_URL not set")
    tid = uuid4()
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as setup:
            await _seed_tenant(setup, tid)
            await setup.commit()

        async def allocate(n: int) -> int:
            async with factory() as session:
                rev = await catalog_export.record_catalog_change(
                    session, tenant_id=tid, entity_kind="signal", entity_id=uuid4(),
                    operation="UPSERT", payload={"n": n},
                )
                await session.commit()
                return rev

        revisions = await asyncio.gather(*(allocate(n) for n in range(6)))
        assert sorted(revisions) == [1, 2, 3, 4, 5, 6]
        async with factory() as check:
            rows = (await _sql(check, """SELECT revision FROM replica_catalog_changes
                WHERE tenant_id = :tid ORDER BY revision""", tid=tid)).scalars().all()
            counter = (await _sql(check, """SELECT current_revision FROM replica_catalog_revision
                WHERE tenant_id = :tid""", tid=tid)).scalar_one()
        assert rows == [1, 2, 3, 4, 5, 6] and counter == 6
    finally:
        async with factory() as cleanup:
            await _sql(cleanup, "DELETE FROM replica_catalog_changes WHERE tenant_id = :tid", tid=tid)
            await _sql(cleanup, "DELETE FROM replica_catalog_revision WHERE tenant_id = :tid", tid=tid)
            await _sql(cleanup, "DELETE FROM tenants WHERE id = :tid", tid=tid)
            await cleanup.commit()
        await engine.dispose()


@pytest.mark.asyncio
async def test_real_pg_catalog_revision_zero_and_contiguous_prefix_r30(monkeypatch) -> None:
    """EDGE-030: an empty journal reports revision 0, and a hole holds back the deltas behind it."""
    from factorix.application.replication import catalog_export

    async with _pg_pair() as (edge, center):
        pair = await _seed_edge_center_pair(edge, center)
        tid = pair["edge_tid"]
        empty = await catalog_export.build_catalog_snapshot(
            edge, tenant_id=tid, origin_installation_id=pair["edge_inst_id"])
        assert empty["manifest"]["catalog_revision"] == 0
        entities = [uuid4() for _ in range(3)]
        for index, entity in enumerate(entities, start=1):
            assert await catalog_export.record_catalog_change(
                edge, tenant_id=tid, entity_kind="dashboard", entity_id=entity,
                operation="UPSERT", payload={"n": index}) == index
        await _sql(edge, "DELETE FROM replica_catalog_changes WHERE tenant_id = :tid AND revision = 2", tid=tid)
        sent: list[dict] = []

        async def accept(base, path, *, method, json_body, **_kwargs):
            sent.append(json_body)
            return 200, {"status": "APPLIED", "applied_revision": json_body["to_revision"]}, None

        monkeypatch.setattr(catalog_export, "fetch_peer_json", accept)
        assert await catalog_export.run_edge_catalog_sync_cycle(edge) == 1
        assert (sent[-1]["from_revision"], sent[-1]["to_revision"]) == (1, 1)
        assert await catalog_export.run_edge_catalog_sync_cycle(edge) == 0  # revision 2 is still a hole
        assert len(sent) == 1
        await _sql(edge, """INSERT INTO replica_catalog_changes
            (tenant_id, revision, entity_kind, entity_id, operation, payload_json, payload_hash, created_at)
            VALUES (:tid, 2, 'dashboard', :eid, 'UPSERT', CAST(:payload AS jsonb), :hash, now())""",
            tid=tid, eid=entities[1], payload='{"n": 2}', hash=catalog_export.canonical_hash({"n": 2}))
        assert await catalog_export.run_edge_catalog_sync_cycle(edge) == 2
        assert (sent[-1]["from_revision"], sent[-1]["to_revision"]) == (2, 3)
        last = await _sql(edge, "SELECT last_pushed_catalog_rev FROM peer_trust WHERE tenant_id = :tid", tid=tid)
        assert last.scalar_one() == 3


@pytest.mark.asyncio
async def test_real_pg_signal_bulk_and_model_catalog_emitters_r29() -> None:
    """EDGE-029: signal bulk actions and Data Model state/delete reach the replica catalog journal."""
    from factorix.application.collector import signal_bulk
    from factorix.application.collector.schemas import SignalBulkActionIn
    from factorix.modules import data_models

    async with _pg() as center:
        tid = uuid4()
        await _seed_tenant(center, tid)
        type_id, resource, signal = uuid4(), uuid4(), uuid4()
        await _sql(center, """INSERT INTO resource_types (id, tenant_id, key, name, category)
            VALUES (:id, :tid, 'machine', 'Machine', 'ASSET')""", id=type_id, tid=tid)
        await _sql(center, """INSERT INTO resources (id, tenant_id, type_id, code, name, created_at, updated_at)
            VALUES (:id, :tid, :type, 'M1', 'Machine 1', now(), now())""", id=resource, tid=tid, type=type_id)
        await _sql(center, """INSERT INTO signal_definitions
            (id, tenant_id, resource_id, key, display_name, data_type, category, status, version, created_at, updated_at)
            VALUES (:id, :tid, :rid, 'speed', 'Speed', 'float64', 'COLLECTED', 'ACTIVE', 1, now(), now())""",
            id=signal, tid=tid, rid=resource)
        actor = uuid4()
        disabled = await signal_bulk.bulk_action_signals(
            center, tid, actor, SignalBulkActionIn(action="disable", signal_ids=[str(signal)]), "cid")
        assert disabled["affected"] == 1
        live_version = (await _sql(
            center, "SELECT version FROM signal_definitions WHERE tenant_id = :tid AND id = :id", tid=tid, id=signal
        )).scalar_one()
        deleted = await signal_bulk.bulk_action_signals(
            center, tid, actor,
            SignalBulkActionIn(action="delete", signal_ids=[str(signal)], versions={str(signal): live_version}),
            "cid")
        assert deleted["affected"] == 1
        rows = await _sql(center, """SELECT operation, payload_json->>'status' FROM replica_catalog_changes
            WHERE tenant_id = :tid AND entity_kind = 'signal' ORDER BY revision""", tid=tid)
        assert [tuple(row) for row in rows] == [("UPSERT", "ACTIVE"), ("TOMBSTONE", "DELETED")]

        model = uuid4()
        await _sql(center, """INSERT INTO output_groups (id, tenant_id, key, display_name, status, spec_json, version)
            VALUES (:id, :tid, 'spindle', 'Spindle', 'ACTIVE', CAST(:spec AS jsonb), 1)""",
            id=model, tid=tid, spec='{"version": 2, "root": {"type": "object", "children": []}}')
        await data_models.set_state(center, tid, actor, model, "PAUSED", None, "cid")
        model_version = (await _sql(center, "SELECT version FROM output_groups WHERE tenant_id=:tid AND id=:id",
                                    tid=tid, id=model)).scalar_one()
        deleted_model = await data_models.delete_model(center, tid, actor, model, "cid", version=int(model_version))
        assert deleted_model["deleted"] is True
        rows = await _sql(center, """SELECT operation, payload_json->>'status' FROM replica_catalog_changes
            WHERE tenant_id = :tid AND entity_kind = 'model' ORDER BY revision""", tid=tid)
        assert [tuple(row) for row in rows] == [("UPSERT", "PAUSED"), ("TOMBSTONE", "DELETED")]


@pytest.mark.asyncio
async def test_real_pg_connection_create_pause_archive_catalog_emitters_r29() -> None:
    """EDGE-029: connection create, pause and archive each append one catalog delta."""
    from factorix.application.collector import connections
    from factorix.application.collector.schemas import ConnectionIn
    from factorix.platform.settings import get_settings

    async with _pg() as center:
        tid = uuid4()
        await _seed_tenant(center, tid)
        site, actor = uuid4(), uuid4()
        await _sql(center, """INSERT INTO sites (id, tenant_id, code, name, created_at)
            VALUES (:id, :tid, 'S1', 'Site 1', now())""", id=site, tid=tid)
        created = await connections.create_connection(
            center, tid, actor,
            ConnectionIn(name="Line PLC", site_id=str(site), protocol="http",
                         config={"base_url": "http://127.0.0.1:9", "path": "/", "auth": "none"}),
            data_key=get_settings().data_key, correlation_id="cid")
        connection_id = created["id"]
        await connections.pause_connection(center, tid, actor, connection_id, "cid")
        await connections.archive_connection(center, tid, actor, connection_id, "cid")
        rows = await _sql(center, """SELECT operation, payload_json->>'name', payload_json->>'status'
            FROM replica_catalog_changes WHERE tenant_id = :tid AND entity_kind = 'connection'
            ORDER BY revision""", tid=tid)
        assert [tuple(row) for row in rows] == [
            ("UPSERT", "Line PLC", "ACTIVE"),
            ("UPSERT", "Line PLC", "PAUSED"),
            ("TOMBSTONE", None, "ARCHIVED"),
        ]

@pytest.mark.asyncio
async def test_real_pg_replica_signal_and_model_binding_resolver_r26() -> None:
    """EDGE-026: the binding resolver accepts replicated Edge sources and refuses an unavailable one."""
    from factorix.modules import storage_revisions as SR
    from factorix.modules.storage_objects import ColumnSpec, SubtableSpec

    async with _pg() as center:
        tid, origin, otid, signal_oid, model_oid = (uuid4() for _ in range(5))
        await _seed_tenant(center, tid)
        signal, model = uuid4(), uuid4()
        await _seed_replica_peer(center, tid=tid, origin=origin, origin_tenant=otid)
        for kind, oid, cid in (("signal", signal_oid, signal), ("model", model_oid, model)):
            await _sql(center,"INSERT INTO replica_identity_map (id,tenant_id,origin_installation_id,origin_tenant_id,kind,origin_id,center_id) VALUES (:id,:tid,:origin,:otid,:kind,:oid,:cid)",id=uuid4(),tid=tid,origin=origin,otid=otid,kind=kind,oid=oid,cid=cid)
        await _sql(center, """INSERT INTO replica_signals
            (center_id, tenant_id, origin_installation_id, origin_id, mapped_resource_id, key, display_name, data_type)
            VALUES (:id, :tid, :origin, :oid, :rid, 'speed', 'Speed', 'float64')""",
            id=signal, tid=tid, origin=origin, oid=signal_oid, rid=uuid4())
        await _sql(center, """INSERT INTO replica_models
            (center_id, tenant_id, origin_installation_id, origin_id, name, fields_json)
            VALUES (:id, :tid, :origin, :oid, 'Spindle', CAST(:fields AS jsonb))""",
            id=model, tid=tid, origin=origin, oid=model_oid,
            fields='[{"path": "spindle/speed", "data_type": "float64", "unit": "rpm"}]')
        sub = SubtableSpec(database="db1", stable="st1", name="sub1")
        columns = [
            ColumnSpec(name="ts", td_type="TIMESTAMP", role="time_key"),
            ColumnSpec(name="event_key", td_type="NCHAR", length=64, primary_key=True),
            ColumnSpec(name="value_f64", td_type="DOUBLE"),
        ]
        service = SR.StorageRevisionService()
        accepted = await service.resolve_bindings(
            center, tid, sub, columns,
            {"bindings": [{"target_column": "value_f64", "source_kind": "signal", "signal_id": str(signal)}]},
            owners={})
        assert accepted[0]["source_origin"] == "REPLICA" and accepted[0]["signal_id"] == str(signal)
        field = await service.resolve_bindings(
            center, tid, sub, columns,
            {"bindings": [{"target_column": "value_f64", "source_kind": "model_field",
                           "model_id": str(model), "field_path": "spindle/speed"}]},
            owners={})
        assert field[0]["model_id"] == str(model) and field[0]["source_data_type"] == "float"

        await _sql(center, """UPDATE replica_signals SET accessible = FALSE
            WHERE tenant_id = :tid AND center_id = :id""", tid=tid, id=signal)
        with pytest.raises(SR.StorageObjectError) as raised:
            await service.resolve_bindings(
                center, tid, sub, columns,
                {"bindings": [{"target_column": "value_f64", "source_kind": "signal", "signal_id": str(signal)}]},
                owners={})
        assert raised.value.field_errors[0]["code"] == "REPLICA_SIGNAL_UNAVAILABLE"


@pytest.mark.asyncio
async def test_real_pg_live_latest_batch_and_atomic_rollback() -> None:
    from dataclasses import replace

    from factorix.application.replication.live_apply import persist_live_latest
    from factorix.platform.errors import AppError
    from factorix_core.contracts.replication_live import LiveSample

    async with _pg() as center:
        tenant, origin, origin_tenant, mapped, mapped_other = (uuid4() for _ in range(5))
        await _seed_tenant(center, tenant)
        now = datetime.now(timezone.utc)
        sample = LiveSample(source_kind="signal", source_id=str(uuid4()), source_epoch=3,
                            sample_seq=5, event_uid="sample-5", source_time=now,
                            received_time=now, acquired_at=now - timedelta(milliseconds=20),
                            value=17.25, quality="GOOD")
        args = dict(tenant_id=tenant, origin_id=origin, origin_tenant_id=origin_tenant, received_at=now)
        assert await persist_live_latest(center, authorized=[(mapped, sample, "float64", "t/h")], **args) == (mapped,)
        assert await persist_live_latest(center, authorized=[(mapped, sample, "float64", "t/h")], **args) == ()
        conflicting = replace(sample, value=0)
        with pytest.raises(AppError) as conflict:
            async with center.begin_nested():
                await persist_live_latest(center, authorized=[(mapped, conflicting, "float64", "t/h")], **args)
        assert conflict.value.code == "LIVE_SAMPLE_CONFLICT"
        with pytest.raises(RuntimeError, match="fixture transaction rollback"):
            async with center.begin_nested():
                await persist_live_latest(center, authorized=[(mapped_other, sample, "float64", "t/h")], **args)
                raise RuntimeError("fixture transaction rollback")
        rows = (await _sql(center, """SELECT mapped_source_id, value_json, unit, source_evidence_json,
                 event_time, edge_received_time FROM replica_latest WHERE tenant_id=:tid""", tid=tenant)).mappings().all()
        assert len(rows) == 1 and rows[0]["mapped_source_id"] == mapped
        assert rows[0]["value_json"] == {"v": 17.25} and rows[0]["unit"] == "t/h"
        assert rows[0]["event_time"] == sample.acquired_at and rows[0]["edge_received_time"] == now
        assert rows[0]["source_evidence_json"]["event_uid"] == "sample-5"


@pytest.mark.asyncio
async def test_real_pg_live_peer_fence_is_exclusive_and_session_scoped() -> None:
    from factorix.application.replication.live_fence import live_peer_fence, verify_live_fence
    from factorix.platform.errors import AppError

    tenant, edge_a, edge_b = (uuid4() for _ in range(3))
    async with live_peer_fence(tenant, edge_a) as a:
        assert not a.in_transaction()
        async with a.begin():
            await verify_live_fence(a, tenant, edge_a)
            with pytest.raises(AppError) as lost:
                await verify_live_fence(a, tenant, edge_b)
            assert lost.value.code == "LIVE_FENCE_LOST"
        with pytest.raises(AppError) as busy:
            async with live_peer_fence(tenant, edge_a):
                pytest.fail("Duplicate peer acquired its session fence")
        assert busy.value.code == "LIVE_PEER_BUSY"
        async with live_peer_fence(tenant, edge_b) as b:
            async with b.begin():
                await verify_live_fence(b, tenant, edge_b)
    async with live_peer_fence(tenant, edge_a) as replacement:
        async with replacement.begin():
            await verify_live_fence(replacement, tenant, edge_a)


@pytest.mark.asyncio
async def test_real_pg_live_catalog_authorization_revocation_and_origin() -> None:
    from factorix.application.replication.live_apply import authorize_live_samples
    from factorix.platform.errors import AppError
    from factorix_core.contracts.replication_live import LiveSample

    async with _pg_pair() as (edge, center):
        pair = await _seed_edge_center_pair(edge, center)
        tid, origin, otid = pair['center_tid'], pair['edge_inst_id'], pair['edge_tid']
        source, mapped, resource, origin_resource = (uuid4() for _ in range(4))
        await _map_signal(center, tid, origin, otid, source, mapped, with_catalog=False)
        await _sql(center, """INSERT INTO replica_resources
            (center_id, tenant_id, origin_installation_id, origin_id, type_key, code, name)
            VALUES (:mapped, :tid, :origin, :resource, 'machine', 'M', 'Synthetic source')""",
            mapped=resource, tid=tid, origin=origin, resource=origin_resource)
        await _sql(center, """INSERT INTO replica_signals
            (center_id, tenant_id, origin_installation_id, origin_id, mapped_resource_id, key, display_name, data_type, unit)
            VALUES (:mapped, :tid, :origin, :source, :resource, 'temp', 'Fixture temperature', 'float64', 'C')""",
            mapped=mapped, tid=tid, origin=origin, source=source, resource=resource)
        await _sql(center, """INSERT INTO replica_catalog_state (tenant_id, origin_installation_id, origin_tenant_id, applied_revision)
            VALUES (:tid, :origin, :otid, 7)""", tid=tid, origin=origin, otid=otid)
        await _sql(center, "UPDATE fleet_installations SET applied_policy_revision=1 WHERE id=:fleet", fleet=pair['fleet_id'])
        now = datetime.now(timezone.utc)
        sample = LiveSample('signal', str(source), 1, 1, 'fixture-event', now, now, now, 21.5, 'GOOD')
        peer = {**pair['peer'], 'key_version': 1}
        args = dict(catalog_rev=7, policy_rev=1, samples=[sample], resource_ids=[str(origin_resource)])
        assert await authorize_live_samples(center, peer=peer, **args) == [(mapped, sample, 'float64', 'C')]
        with pytest.raises(AppError) as wrong:
            await authorize_live_samples(center, peer={**peer, 'origin_tenant_id': uuid4()}, **args)
        assert wrong.value.code == 'LIVE_CATALOG_POLICY_CHANGED'
        await _sql(center, "UPDATE replica_signals SET accessible=FALSE WHERE center_id=:mapped", mapped=mapped)
        with pytest.raises(AppError) as denied:
            await authorize_live_samples(center, peer=peer, **args)
        assert denied.value.code == 'LIVE_SOURCE_NOT_AUTHORIZED'
        await _sql(center, "UPDATE fleet_installations SET enrollment_state='REVOKED' WHERE id=:fleet", fleet=pair['fleet_id'])
        with pytest.raises(AppError) as revoked:
            await authorize_live_samples(center, peer=peer, **args)
        assert revoked.value.code == 'LIVE_CATALOG_POLICY_CHANGED'


@pytest.mark.asyncio
async def test_real_pg_revoked_peer_preserves_accepted_history_and_blocks_delayed_rows() -> None:
    from types import SimpleNamespace

    tid, origin, edge_tid, source, mapped, generation = (uuid4() for _ in range(6))
    ts = (datetime.now(timezone.utc) - timedelta(minutes=2)).replace(microsecond=0)
    peer = dict(tenant_id=tid, origin_installation_id=origin, origin_tenant_id=edge_tid)

    def history_event(seq: int, key: str, value: float) -> dict:
        payload = dict(
            protocol_version=1, event_time=(ts + timedelta(seconds=seq)).isoformat(),
            quality="GOOD", value=value, data_type="float64",
        )
        return dict(
            stream_kind="signal_operational", stream_generation=str(generation), seq=seq,
            source_kind="signal", origin_source_id=str(source), event_key=key, payload=payload,
            content_hash=canonical_hash(payload),
        )

    class Writer:
        def __init__(self):
            self.calls = []

        async def write_replica_records(self, tenant_id, items):
            self.calls.append((tenant_id, items))
            return SimpleNamespace(succeeded_ids=[item["inbox_id"] for item in items], failures=[])

    async with _pg() as center:
        await _seed_tenant(center, tid, materializer=True)
        await _map_signal(center, tid, origin, edge_tid, source, mapped)
        await _seed_replica_peer(center, tid=tid, origin=origin, origin_tenant=edge_tid)
        accepted = history_event(1, "accepted-before-revoke", 10.0)
        reply = await ingest_replication_batch(center, peer=peer, body={"events": [accepted]})
        assert reply["results"][0]["status"] == "RECEIVED"
        await center.commit()
        first_writer = Writer()
        assert (await run_center_materializer_cycle(center, td_client=first_writer))["applied"] == 1
        await center.commit()
        assert [item["event_key"] for _, items in first_writer.calls for item in items] == ["accepted-before-revoke"]

        await _sql(center, """
            UPDATE peer_trust SET state='REVOKED', revoked_at=now()
            WHERE tenant_id=:tid AND fleet_installation_id=(
                SELECT id FROM fleet_installations WHERE tenant_id=:tid AND origin_installation_id=:origin
            )
        """, tid=tid, origin=origin)
        await _sql(center, """
            UPDATE fleet_installations SET enrollment_state='REVOKED', link_status='REVOKED', revoked_at=now()
            WHERE tenant_id=:tid AND origin_installation_id=:origin
        """, tid=tid, origin=origin)
        await center.commit()

        delayed_hist = history_event(2, "delayed-after-revoke", 20.0)
        delayed_payload = dict(
            protocol_version=1, event_time=(ts + timedelta(seconds=3)).isoformat(),
            quality="GOOD", value=30.0, data_type="float64",
        )
        delayed_latest = dict(
            stream_kind="latest_signal", stream_generation=str(uuid4()), seq=1,
            source_kind="signal", origin_source_id=str(source), event_key="delayed-latest-after-revoke",
            payload=delayed_payload, content_hash=canonical_hash(delayed_payload),
        )
        delayed_reply = await ingest_replication_batch(center, peer=peer, body={"events": [delayed_hist, delayed_latest]})
        assert [row["status"] for row in delayed_reply["results"]] == ["RECEIVED", "RECEIVED"]
        await center.commit()
        second_writer = Writer()
        assert (await run_center_materializer_cycle(center, td_client=second_writer))["applied"] == 0
        await center.commit()

        assert second_writer.calls == []
        inbox = {
            row.event_key: (row.state, row.reason_code, row.applied_at is None)
            for row in (await _sql(center, """
                SELECT event_key, state, reason_code, applied_at FROM replication_inbox WHERE tenant_id=:tid
            """, tid=tid)).all()
        }
        assert inbox["accepted-before-revoke"] == ("APPLIED", None, False)
        assert inbox["delayed-after-revoke"] == ("POLICY_EXCLUDED", "PEER_TRANSPORT_UNAUTHORIZED", True)
        assert inbox["delayed-latest-after-revoke"] == ("POLICY_EXCLUDED", "PEER_TRANSPORT_UNAUTHORIZED", True)
        history = (await _sql(center, """
            SELECT event_key, (value_json->>'v')::float8 FROM replica_history_records WHERE tenant_id=:tid
        """, tid=tid)).all()
        assert [tuple(row) for row in history] == [("accepted-before-revoke", 10.0)]
        latest = (await _sql(center, """
            SELECT (value_json->>'v')::float8 FROM replica_latest WHERE tenant_id=:tid AND mapped_source_id=:mapped
        """, tid=tid, mapped=mapped)).scalar_one()
        assert latest == 10.0
        applied_checkpoint = (await _sql(center, """
            SELECT contiguous_applied FROM replication_checkpoints
            WHERE tenant_id=:tid AND stream_kind='signal_operational' AND stream_generation=:generation
        """, tid=tid, generation=generation)).scalar_one()
        assert applied_checkpoint == 1


def _committed_engine():
    url = os.environ.get("FACTORIX_DATABASE_URL")
    if not url:
        pytest.skip("FACTORIX_DATABASE_URL not set")
    return create_async_engine(url)


async def _purge_committed_tenant(engine, tid) -> None:
    tables = (
        "audit_events", "replication_inbox", "replication_checkpoints", "replication_outbox",
        "replica_history_records", "replica_latest", "replica_source_capabilities",
        "replica_origin_epochs", "replica_catalog_changes", "replica_catalog_revision", "replica_catalog_state", "replica_identity_map",
        "replica_signals", "replica_models", "replica_resources",
        "sync_policies", "sync_policy_status", "replication_gap_ranges", "replication_backfill_jobs",
        "peer_trust", "fleet_installations",
    )
    async with AsyncSession(engine) as cleanup:
        for table in tables:
            await cleanup.execute(text(f"DELETE FROM {table} WHERE tenant_id = :tid"), {"tid": tid})
        await cleanup.execute(text("DELETE FROM tenants WHERE id = :tid"), {"tid": tid})
        await cleanup.commit()


async def _seed_committed_replica(engine, *, stream_kinds, with_policy=False, with_catalog_state=False):
    tid, origin, origin_tenant, source, mapped = (uuid4() for _ in range(5))
    async with AsyncSession(engine) as setup:
        await _seed_tenant(setup, tid)
        await _map_signal(setup, tid, origin, origin_tenant, source, mapped)
        fleet = await _seed_replica_peer(setup, tid=tid, origin=origin, origin_tenant=origin_tenant)
        if with_policy:
            await _sql(setup, """INSERT INTO sync_policies
                (id, tenant_id, origin_installation_id, default_mode, policy_hash)
                VALUES (:id, :tid, :origin, 'FULL_HISTORY', 'fixture')""",
                id=uuid4(), tid=tid, origin=origin)
        if with_catalog_state:
            await _sql(setup, """INSERT INTO replica_catalog_state
                (tenant_id, origin_installation_id, origin_tenant_id, applied_revision)
                VALUES (:tid, :origin, :otid, 1)""", tid=tid, origin=origin, otid=origin_tenant)
        peer = dict(tenant_id=tid, origin_installation_id=origin, origin_tenant_id=origin_tenant)
        now = datetime.now(timezone.utc).replace(microsecond=0)
        events = []
        for index, stream_kind in enumerate(stream_kinds, 1):
            payload = dict(
                protocol_version=1, event_time=(now - timedelta(seconds=10 - index)).isoformat(),
                quality="GOOD", value=float(10 * index), data_type="float64",
            )
            events.append(dict(
                stream_kind=stream_kind, stream_generation=str(uuid4()), seq=index,
                source_kind="signal", origin_source_id=str(source), event_key=f"race-{stream_kind}-{index}",
                payload=payload, content_hash=canonical_hash(payload),
            ))
        reply = await ingest_replication_batch(setup, peer=peer, body={"events": events})
        assert [row["status"] for row in reply["results"]] == ["RECEIVED"] * len(events)
        await setup.commit()
    return dict(tid=tid, origin=origin, origin_tenant=origin_tenant, source=source, mapped=mapped,
                fleet=fleet, peer=peer, events=events)


class _RecordingWriter:
    def __init__(self, *, entered=None, release=None):
        self.calls = []
        self.entered = entered
        self.release = release

    async def write_replica_records(self, tenant_id, items):
        self.calls.append((tenant_id, items))
        if self.entered is not None:
            self.entered.set()
        if self.release is not None:
            await asyncio.wait_for(self.release.wait(), timeout=10)
        return __import__("types").SimpleNamespace(succeeded_ids=[item["inbox_id"] for item in items], failures=[])


@pytest.mark.asyncio
async def test_real_pg_materializer_peer_lock_blocks_revoke_until_history_commit(monkeypatch) -> None:
    from factorix.application.fleet.service import revoke_fleet_edge
    from factorix.application.replication import delivery as delivery_mod

    engine = _committed_engine()
    fixture = None
    tasks = []
    try:
        async def fake_profile(_session):
            return {"role": "CENTER"}

        monkeypatch.setattr(delivery_mod, "get_profile", fake_profile)
        fixture = await _seed_committed_replica(engine, stream_kinds=["signal_operational"])
        entered, release = asyncio.Event(), asyncio.Event()
        writer = _RecordingWriter(entered=entered, release=release)

        async def run_materializer():
            async with AsyncSession(engine) as session:
                return await run_center_materializer_cycle(session, td_client=writer)

        async def run_revoke():
            async with AsyncSession(engine) as session:
                result = await revoke_fleet_edge(session, tenant_id=fixture["tid"], actor_id=uuid4(), fleet_id=fixture["fleet"])
                await session.commit()
                return result

        materializer = asyncio.create_task(run_materializer())
        tasks.append(materializer)
        await asyncio.wait_for(entered.wait(), timeout=10)
        revoke = asyncio.create_task(run_revoke())
        tasks.append(revoke)
        await asyncio.sleep(0.15)
        assert not revoke.done()
        release.set()
        mat_result = await asyncio.wait_for(materializer, timeout=10)
        await asyncio.wait_for(revoke, timeout=10)
        assert mat_result["applied"] == 1
        assert [item["event_key"] for _, items in writer.calls for item in items] == ["race-signal_operational-1"]
        async with AsyncSession(engine) as verify:
            assert (await _sql(verify, """SELECT state, applied_at IS NOT NULL FROM replication_inbox
                WHERE tenant_id = :tid AND event_key = 'race-signal_operational-1'""", tid=fixture["tid"])).one() == ("APPLIED", True)
            assert (await _sql(verify, """SELECT count(*) FROM replica_history_records WHERE tenant_id = :tid""",
                tid=fixture["tid"])).scalar_one() == 1
            assert (await _sql(verify, """SELECT (value_json->>'v')::float8 FROM replica_latest
                WHERE tenant_id = :tid AND mapped_source_id = :mapped""", tid=fixture["tid"], mapped=fixture["mapped"])).scalar_one() == 10.0
            assert (await _sql(verify, """SELECT enrollment_state FROM fleet_installations WHERE id = :fleet""",
                fleet=fixture["fleet"])).scalar_one() == "REVOKED"
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        if fixture is not None:
            await _purge_committed_tenant(engine, fixture["tid"])
        await engine.dispose()


@pytest.mark.asyncio
async def test_real_pg_policy_wins_peer_lock_denies_late_history_without_td_or_ack(monkeypatch) -> None:
    from factorix.application.replication import delivery as delivery_mod
    from factorix.application.replication.policy import save_desired_policy

    engine = _committed_engine()
    fixture = None
    tasks = []
    try:
        async def fake_profile(_session):
            return {"role": "CENTER"}

        monkeypatch.setattr(delivery_mod, "get_profile", fake_profile)
        fixture = await _seed_committed_replica(engine, stream_kinds=["signal_operational"], with_policy=True)
        writer = _RecordingWriter()

        async def run_materializer():
            async with AsyncSession(engine) as session:
                return await run_center_materializer_cycle(session, td_client=writer)

        async with AsyncSession(engine) as locker:
            await save_desired_policy(
                locker, tenant_id=fixture["tid"], actor_id=uuid4(), fleet_id=fixture["fleet"],
                expected_revision=1, default_mode="LOCAL_ONLY", rules=[],
            )
            materializer = asyncio.create_task(run_materializer())
            tasks.append(materializer)
            await asyncio.sleep(0.2)
            assert not materializer.done()
            assert writer.calls == []
            await locker.commit()
            mat_result = await asyncio.wait_for(materializer, timeout=10)
        assert mat_result["applied"] == 0 and writer.calls == []
        async with AsyncSession(engine) as verify:
            inbox = (await _sql(verify, """SELECT state, reason_code, applied_at IS NULL
                FROM replication_inbox WHERE tenant_id = :tid AND event_key = 'race-signal_operational-1'""",
                tid=fixture["tid"])).one()
            assert tuple(inbox) == ("POLICY_EXCLUDED", "POLICY_DENIED", True)
            assert (await _sql(verify, """SELECT count(*) FROM replica_history_records WHERE tenant_id = :tid""",
                tid=fixture["tid"])).scalar_one() == 0
            assert (await _sql(verify, """SELECT count(*) FROM replica_latest WHERE tenant_id = :tid""",
                tid=fixture["tid"])).scalar_one() == 0
            checkpoint = (await _sql(verify, """
                SELECT contiguous_received, contiguous_applied, applied_ranges_json
                FROM replication_checkpoints
                WHERE tenant_id = :tid AND peer_installation_id = :origin
                  AND stream_kind = 'signal_operational' AND stream_generation = :generation
                """, tid=fixture["tid"], origin=fixture["origin"],
                generation=UUID(fixture["events"][0]["stream_generation"]))).one()
            assert tuple(checkpoint) == (1, 0, [])
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        if fixture is not None:
            await _purge_committed_tenant(engine, fixture["tid"])
        await engine.dispose()


@pytest.mark.asyncio
async def test_real_pg_catalog_retirement_wins_peer_lock_blocks_delayed_rows_without_td(monkeypatch) -> None:
    from factorix.application.replication import catalog_import, delivery as delivery_mod

    engine = _committed_engine()
    fixture = None
    tasks = []
    try:
        async def fake_profile(_session):
            return {"role": "CENTER"}

        monkeypatch.setattr(delivery_mod, "get_profile", fake_profile)
        fixture = await _seed_committed_replica(engine, stream_kinds=["signal_operational"], with_catalog_state=True)
        writer = _RecordingWriter()

        async def run_materializer():
            async with AsyncSession(engine) as session:
                return await run_center_materializer_cycle(session, td_client=writer)

        async with AsyncSession(engine) as locker:
            retired = await catalog_import.ingest_catalog_deltas(
                locker, peer=fixture["peer"],
                body={
                    "from_revision": 2, "to_revision": 2,
                    "changes": [{
                        "revision": 2, "entity_kind": "signal", "entity_id": str(fixture["source"]),
                        "operation": "TOMBSTONE", "payload": {"status": "DELETED", "origin_revision": 2},
                    }],
                },
            )
            assert retired["applied_revision"] == 2
            materializer = asyncio.create_task(run_materializer())
            tasks.append(materializer)
            await asyncio.sleep(0.2)
            assert not materializer.done()
            assert writer.calls == []
            await locker.commit()
            mat_result = await asyncio.wait_for(materializer, timeout=10)
        assert mat_result["applied"] == 0 and writer.calls == []
        async with AsyncSession(engine) as verify:
            inbox = (await _sql(verify, """SELECT state, reason_code, applied_at IS NULL
                FROM replication_inbox WHERE tenant_id = :tid AND event_key = 'race-signal_operational-1'""",
                tid=fixture["tid"])).one()
            assert tuple(inbox) == ("POLICY_EXCLUDED", "SOURCE_RETIRED", True)
            assert (await _sql(verify, """SELECT count(*) FROM replica_history_records WHERE tenant_id = :tid""",
                tid=fixture["tid"])).scalar_one() == 0
            assert (await _sql(verify, """SELECT count(*) FROM replica_latest WHERE tenant_id = :tid""",
                tid=fixture["tid"])).scalar_one() == 0
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        if fixture is not None:
            await _purge_committed_tenant(engine, fixture["tid"])
        await engine.dispose()


@pytest.mark.asyncio
async def test_real_pg_epoch_first_fences_late_history_without_td_or_ack(monkeypatch) -> None:
    from factorix.application.replication import delivery as delivery_mod

    engine = _committed_engine()
    fixture = None
    tasks = []
    try:
        async def fake_profile(_session):
            return {"role": "CENTER"}

        monkeypatch.setattr(delivery_mod, "get_profile", fake_profile)
        fixture = await _seed_committed_replica(engine, stream_kinds=["signal_operational"])
        writer = _RecordingWriter()

        async def run_materializer():
            async with AsyncSession(engine) as session:
                return await run_center_materializer_cycle(session, td_client=writer)

        async with AsyncSession(engine) as locker:
            result = await delivery_mod.handle_epoch_transition(
                locker, peer=fixture["peer"], body={"new_epoch": 2, "reason": "RACE_RESET"},
            )
            assert result["status"] == "FENCED"
            materializer = asyncio.create_task(run_materializer())
            tasks.append(materializer)
            await asyncio.sleep(0.2)
            assert not materializer.done()
            assert writer.calls == []
            await locker.commit()
            mat_result = await asyncio.wait_for(materializer, timeout=10)
        assert mat_result["fenced"] == 1 and mat_result["applied"] == 0 and writer.calls == []
        async with AsyncSession(engine) as verify:
            inbox = (await _sql(verify, """SELECT state, reason_code FROM replication_inbox
                WHERE tenant_id = :tid AND event_key = 'race-signal_operational-1'""", tid=fixture["tid"])).one()
            assert tuple(inbox) == ("FENCED", "EPOCH_FENCED")
            assert (await _sql(verify, """SELECT count(*) FROM replica_history_records WHERE tenant_id = :tid""",
                tid=fixture["tid"])).scalar_one() == 0
            assert (await _sql(verify, """SELECT count(*) FROM replica_latest WHERE tenant_id = :tid""",
                tid=fixture["tid"])).scalar_one() == 0
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        if fixture is not None:
            await _purge_committed_tenant(engine, fixture["tid"])
        await engine.dispose()


@pytest.mark.asyncio
async def test_real_pg_mapping_origin_conflict_is_quarantined_without_canonical_overwrite_or_ack(monkeypatch) -> None:
    from sqlalchemy.exc import IntegrityError

    from factorix.application.replication import delivery as delivery_mod

    engine = _committed_engine()
    fixture = None
    try:
        async def fake_profile(_session):
            return {"role": "CENTER"}

        monkeypatch.setattr(delivery_mod, "get_profile", fake_profile)
        fixture = await _seed_committed_replica(engine, stream_kinds=["latest_signal", "signal_operational"])
        other_origin, other_tenant = uuid4(), uuid4()
        async with AsyncSession(engine) as setup:
            await _sql(setup, """INSERT INTO replica_latest
                (tenant_id, mapped_source_id, representation, origin_installation_id, origin_tenant_id,
                 origin_epoch, value_type, value_json, source_quality, event_time, ordering_key)
                VALUES (:tid, :mapped, 'signal', :oiid, :otid, 1, 'float64', CAST(:fixture_value AS jsonb),
                 'GOOD', now(), 'fixture-origin')""",
                tid=fixture["tid"], mapped=fixture["mapped"], oiid=other_origin, otid=other_tenant, fixture_value='{"v":999}')
            await setup.commit()
        async with AsyncSession(engine) as conflict_session:
            try:
                await _sql(conflict_session, """INSERT INTO replica_identity_map
                    (id, tenant_id, origin_installation_id, origin_tenant_id, kind, origin_id, center_id)
                    VALUES (:id, :tid, :oiid, :otid, 'signal', :oid, :mapped)""",
                    id=uuid4(), tid=fixture["tid"], oiid=other_origin, otid=other_tenant,
                    oid=uuid4(), mapped=fixture["mapped"])
                await conflict_session.commit()
                pytest.fail("UNIQUE(tenant_id, center_id) unexpectedly allowed a second mapping")
            except IntegrityError:
                await conflict_session.rollback()
        writer = _RecordingWriter()
        async with AsyncSession(engine) as session:
            result = await run_center_materializer_cycle(session, td_client=writer)
        assert result["applied"] == 0 and writer.calls == []
        async with AsyncSession(engine) as verify:
            states = (await _sql(verify, """SELECT state, reason_code, applied_at IS NULL
                FROM replication_inbox WHERE tenant_id = :tid ORDER BY seq""", tid=fixture["tid"])).all()
            assert [tuple(row) for row in states] == [
                ("QUARANTINED", "MAPPING_ORIGIN_CONFLICT", True),
                ("QUARANTINED", "MAPPING_ORIGIN_CONFLICT", True),
            ]
            latest = (await _sql(verify, """SELECT origin_installation_id, origin_tenant_id, (value_json->>'v')::float8
                FROM replica_latest WHERE tenant_id = :tid AND mapped_source_id = :mapped""",
                tid=fixture["tid"], mapped=fixture["mapped"])).one()
            assert tuple(latest) == (other_origin, other_tenant, 999.0)
            assert (await _sql(verify, """SELECT count(*) FROM replica_history_records WHERE tenant_id = :tid""",
                tid=fixture["tid"])).scalar_one() == 0
            assert (await _sql(verify, """SELECT count(*) FROM replica_source_capabilities WHERE tenant_id = :tid""",
                tid=fixture["tid"])).scalar_one() == 0
    finally:
        if fixture is not None:
            await _purge_committed_tenant(engine, fixture["tid"])
        await engine.dispose()


@pytest.mark.asyncio
async def test_real_pg_live_delta_locks_fleet_before_rotating_trust() -> None:
    from factorix.application.replication.live_cutover import authorize_transport

    engine = _committed_engine()
    tid, origin, otid = (uuid4() for _ in range(3))
    started = asyncio.Event()
    delta = None
    try:
        async with AsyncSession(engine) as setup, setup.begin():
            await _seed_tenant(setup, tid)
            fleet = await _seed_replica_peer(setup, tid=tid, origin=origin, origin_tenant=otid,
                                             live_transport="WSS_V1")
            trust_id, key_version = (await _sql(setup, """
                UPDATE peer_trust SET state='ROTATING', rotation_state='PENDING_DELIVERY'
                WHERE tenant_id=:tid AND fleet_installation_id=:fleet RETURNING id,key_version
            """, tid=tid, fleet=fleet)).one()
        peer = dict(tenant_id=tid, origin_installation_id=origin, origin_tenant_id=otid,
                    fleet_installation_id=fleet, peer_trust_id=trust_id, key_version=key_version)

        async def apply_delta():
            async with AsyncSession(engine) as live, live.begin():
                started.set()
                await authorize_transport(live, peer, snapshot=False)

        async with AsyncSession(engine) as heartbeat, heartbeat.begin():
            await _sql(heartbeat, "UPDATE fleet_installations SET last_seen_at=now() WHERE id=:fid", fid=fleet)
            delta = asyncio.create_task(apply_delta())
            await asyncio.wait_for(started.wait(), 2)
            await asyncio.sleep(0.2)
            assert not delta.done()
            await asyncio.wait_for(_sql(heartbeat, """
                UPDATE peer_trust SET rotation_state='DELIVERED' WHERE id=:id AND tenant_id=:tid
            """, id=trust_id, tid=tid), 2)
        await asyncio.wait_for(delta, 5)
    finally:
        if delta is not None and not delta.done():
            delta.cancel()
            await asyncio.gather(delta, return_exceptions=True)
        await _purge_committed_tenant(engine, tid)
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("epoch_first", [True, False])
async def test_real_pg_live_epoch_fence_serializes_first_transition(epoch_first) -> None:
    from factorix.application.replication.delivery import handle_epoch_transition
    from factorix.application.replication.live_apply import authorize_live_samples, persist_live_latest
    from factorix.application.replication.live_cutover import authorize_transport
    from factorix.platform.errors import AppError
    from factorix_core.contracts.replication_live import LiveSample

    engine = _committed_engine()
    fixture = None
    pending = None
    try:
        fixture = await _seed_committed_replica(engine, stream_kinds=[], with_catalog_state=True)
        tid, origin, otid = fixture["tid"], fixture["origin"], fixture["origin_tenant"]
        async with AsyncSession(engine) as setup, setup.begin():
            trust_id, version = (await _sql(setup, """
                UPDATE peer_trust SET live_transport='WSS_V1'
                WHERE tenant_id=:tid RETURNING id,key_version
            """, tid=tid)).one()
            await _sql(setup, "UPDATE fleet_installations SET applied_policy_revision=1 WHERE id=:id",
                       id=fixture["fleet"])
        peer = {**fixture["peer"], "fleet_installation_id": fixture["fleet"],
                "peer_trust_id": trust_id, "key_version": version}
        now = datetime.now(timezone.utc)
        sample = LiveSample('signal', str(fixture["source"]), 1, 1, 'prior-epoch', now, now, now, 21.5, 'GOOD')

        async def apply(session):
            await authorize_transport(session, peer, snapshot=False)
            authorized = await authorize_live_samples(session, peer=peer, catalog_rev=1, policy_rev=1, samples=[sample])
            await persist_live_latest(session, tenant_id=tid, origin_id=origin, origin_tenant_id=otid,
                                      authorized=authorized, received_at=now)

        async def transition(session):
            await handle_epoch_transition(session, peer=peer, body={"new_epoch": 2})

        async def commit(operation):
            async with AsyncSession(engine) as session, session.begin():
                await operation(session)

        async with AsyncSession(engine) as first, first.begin():
            await (transition if epoch_first else apply)(first)
            pending = asyncio.create_task(commit(apply if epoch_first else transition))
            await asyncio.sleep(0.2)
            assert not pending.done()
        if epoch_first:
            with pytest.raises(AppError) as denied:
                await asyncio.wait_for(pending, 5)
            assert denied.value.code == 'LIVE_EPOCH_CHANGED'
        else:
            await asyncio.wait_for(pending, 5)
        async with AsyncSession(engine) as verify:
            assert (await _sql(verify, "SELECT current_epoch FROM replica_origin_epochs WHERE tenant_id=:tid",
                               tid=tid)).scalar_one() == 2
            latest = (await _sql(verify, "SELECT origin_epoch,source_quality FROM replica_latest WHERE tenant_id=:tid",
                                 tid=tid)).one_or_none()
            assert latest == (None if epoch_first else (1, 'STALE'))
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        if fixture is not None:
            await _purge_committed_tenant(engine, fixture["tid"])
        await engine.dispose()


@pytest.mark.asyncio
async def test_real_pg_edge_rotation_commits_before_confirm_and_retries_lost_reply(monkeypatch) -> None:
    from factorix.application.fleet import service
    from factorix.platform.security import decrypt_secret

    engine = _committed_engine()
    tid, origin, peer_tid, peer_inst, row_id, old, new = (uuid4() for _ in range(7))
    old_token, new_token_value = new_token(), new_token()
    data_key = service.get_settings().data_key
    fingerprint = "a" * 64
    attempts = []

    async def profile(_session):
        return {"role": "EDGE", "installation_id": origin}

    async def transport(endpoint, path, **kwargs):
        assert endpoint == "https://center.invalid" and kwargs["expected_fingerprint"] == fingerprint
        if path.endswith("/heartbeat"):
            if kwargs["headers"]["Authorization"] == f"Bearer {old_token}":
                return 200, {"pending_rotation": {"credential_id": str(new), "key_version": 2,
                                                   "token": new_token_value}}, fingerprint
            assert kwargs["headers"]["Authorization"] == f"Bearer {new_token_value}"
            return 200, {}, fingerprint
        assert path.endswith("/credential/confirm")
        assert kwargs["json_body"] == {"credential_id": str(new)}
        async with AsyncSession(engine) as observer:
            persisted = (await _sql(observer, """
                SELECT credential_id,key_version,rotation_state,encrypted_token FROM peer_trust WHERE id=:id
            """, id=row_id)).one()
            assert persisted[:3] == (new, 2, 'DELIVERED')
            assert decrypt_secret(data_key, bytes(persisted[3])) == new_token_value
        attempts.append(new)
        if len(attempts) == 1:
            raise TimeoutError("synthetic lost confirmation reply")
        return 200, {"status": "CONFIRMED", "credential_id": str(new)}, fingerprint

    monkeypatch.setattr(service, "get_profile", profile)
    monkeypatch.setattr(service, "fetch_peer_json", transport)
    try:
        async with AsyncSession(engine) as setup, setup.begin():
            assert (await _sql(setup, """SELECT count(*) FROM peer_trust WHERE direction='EDGE_TO_CENTER'
                AND state IN ('ACTIVE','ROTATING')""")).scalar_one() == 0
            await _seed_tenant(setup, tid)
            await _sql(setup, """INSERT INTO peer_trust (id,tenant_id,direction,peer_installation_id,peer_tenant_id,
                peer_role,peer_endpoint,peer_tls_fingerprint,credential_id,key_version,encrypted_token)
                VALUES (:id,:tid,'EDGE_TO_CENTER',:inst,:peer_tid,'CENTER','https://center.invalid',:fp,:cid,1,:enc)
            """, id=row_id, tid=tid, inst=peer_inst, peer_tid=peer_tid, fp=fingerprint, cid=old,
                enc=encrypt_secret(data_key, old_token))
        async with AsyncSession(engine) as edge, edge.begin():
            assert await service.send_edge_heartbeat_once(edge)
            assert not attempts
        with pytest.raises(TimeoutError, match="synthetic lost"):
            async with AsyncSession(engine) as edge, edge.begin():
                await service.send_edge_heartbeat_once(edge)
        async with AsyncSession(engine) as edge, edge.begin():
            assert await service.send_edge_heartbeat_once(edge)
        async with AsyncSession(engine) as verify:
            state = (await _sql(verify, "SELECT credential_id,key_version,rotation_state FROM peer_trust WHERE id=:id",
                                id=row_id)).one()
            assert tuple(state) == (new, 2, 'CONFIRMED')
        assert attempts == [new, new]
    finally:
        await _purge_committed_tenant(engine, tid)
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("same_timestamp", [False, True])
async def test_trip_transitions_survive_one_flush_and_receipt_replay(monkeypatch, same_timestamp) -> None:
    """Three captured samples, one sender flush, lost replies on either side of apply."""
    from factorix.application.replication import capture, delivery

    async with _pg_pair() as (edge, center):
        pair = await _seed_edge_center_pair(edge, center)
        tid, ctid = pair["edge_tid"], pair["center_tid"]
        source, mapped = uuid4(), uuid4()
        await _map_signal(center, ctid, pair["edge_inst_id"], tid, source, mapped)
        start = (datetime.now(timezone.utc) - timedelta(minutes=1)).replace(microsecond=0)
        samples = [dict(signal_id=source, value_type="float64", value=value, raw_quality="GOOD",
                        event_uid=f"trip-{source}-{n}", data_epoch=1,
                        event_time=start + timedelta(milliseconds=100 * (min(n, 1) if same_timestamp else n)))
                   for n, value in enumerate((0.0, 1.0, 0.0))]
        records = capture._build_ingestion_capture_records([], samples)
        result = await capture.capture_records(edge, tenant_id=tid, records=records, confirm_ready=True)
        assert result["captured"] == 3
        await edge.commit()
        route = _route_pair_replication(monkeypatch, center, pair["peer"])
        batches = []

        async def trace(base, path, *, method, json_body=None, **kwargs):
            if path == '/api/v1/replication/ingest/batch':
                batches.append(json_body)
            return await route(base, path, method=method, json_body=json_body, **kwargs)

        monkeypatch.setattr(delivery, "fetch_peer_json", trace)
        async with _td(ctid) as td:
            assert (await delivery.run_edge_sender_cycle(edge))["receipted"] == 3
            assert len(batches) == 1
            events = batches[0]["events"]
            assert [e["seq"] for e in events] == [1, 2, 3]
            assert [e["event_key"] for e in events] == [s["event_uid"] for s in samples]
            for phase in ("RECEIVED", "APPLIED"):
                replay = await ingest_replication_batch(center, peer=pair["peer"], body=batches[0])
                assert [r["status"] for r in replay["results"]] == [f"DUPLICATE_{phase}"] * 3
                await center.commit()
                changed = await run_center_materializer_cycle(center, td_client=td)
                assert changed["applied"] == (3 if phase == "RECEIVED" else 0)
            assert (await delivery.run_edge_sender_cycle(edge))["acked"] == 3
            assert (await _sql(edge, "SELECT pending_outbox_bytes FROM peer_trust WHERE id=:id",
                               id=pair["edge_trust_id"])).scalar_one() == 0
            rows, truncated = await TDengineHistoryRepository(td).query_replica_history(
                ctid, mapped_source_id=mapped, stream_kinds=("signal_operational",), value_type="float64",
                active_epoch=1, start_dt=start - timedelta(seconds=1), end_dt=start + timedelta(seconds=1), max_points=10)
            assert not truncated
            assert [(r["event_key"], r["event_time"], r["value"], r["source_quality"]) for r in rows] == [
                (s["event_uid"], s["event_time"], s["value"], "GOOD") for s in samples]
            latest = (await _sql(center, "SELECT value_json FROM replica_latest WHERE tenant_id=:tid AND mapped_source_id=:id",
                                 tid=ctid, id=mapped)).scalar_one()
            assert latest == {"v": 0.0}


@pytest.mark.asyncio
async def test_real_pg_receiver_two_batches_sparse_and_replay_cost():
    from time import perf_counter
    from sqlalchemy import event as sa_event

    engine = _committed_engine()
    tid, origin, otid, source, generation = (uuid4() for _ in range(5))
    count = 0
    def count_sql(*args):
        nonlocal count
        count += 1
    sa_event.listen(engine.sync_engine, "before_cursor_execute", count_sql)
    peer = dict(tenant_id=tid, origin_installation_id=origin, origin_tenant_id=otid)
    ts = datetime.now(timezone.utc).isoformat()
    def make(seq, gen=generation):
        payload = dict(protocol_version=1, event_time=ts, value=seq, quality="GOOD", data_type="float64")
        return dict(stream_kind="signal_operational", stream_generation=str(gen), seq=seq,
                    source_kind="signal", origin_source_id=str(source), event_key=f"{gen}:{seq}",
                    payload=payload, content_hash=canonical_hash(payload))
    async def ingest(events):
        async with AsyncSession(engine) as session, session.begin():
            return await ingest_replication_batch(session, peer=peer, body={"events": events})
    try:
        async with AsyncSession(engine) as setup, setup.begin():
            await _seed_tenant(setup, tid)
        first = [make(seq) for seq in range(1, 502) if seq != 3]
        second = [make(3)] + [make(seq) for seq in range(502, 1001)]
        count = 0
        started = perf_counter()
        for rows, prefix in ((first, 2), (second, 1000)):
            result = await ingest(rows)
            assert [r['status'] for r in result['results']] == ['RECEIVED'] * 500
            assert result['received_checkpoints'][f'signal_operational:{generation}'] == prefix
        print(f'RECEIVER_COST statements={count} elapsed_s={perf_counter()-started:.6f}')
        replay = await asyncio.gather(ingest(first), ingest(first))
        assert all(r['status'] == 'DUPLICATE_RECEIVED' for response in replay for r in response['results'])
        other = make(1, uuid4())
        result = await ingest([other, other, {**other, 'event_key': 'conflicting-seq'}])
        assert [r['status'] for r in result['results']] == ['RECEIVED','DUPLICATE_RECEIVED','IDENTITY_CONFLICT']
        async with AsyncSession(engine) as verify:
            assert (await _sql(verify, 'SELECT count(*) FROM replication_inbox WHERE tenant_id=:tid', tid=tid)).scalar_one() == 1001
            assert (await _sql(verify, 'SELECT contiguous_received FROM replication_checkpoints WHERE tenant_id=:tid AND stream_generation=:gen', tid=tid, gen=generation)).scalar_one() == 1000
    finally:
        sa_event.remove(engine.sync_engine, "before_cursor_execute", count_sql)
        await _purge_committed_tenant(engine, tid)
        await engine.dispose()


@pytest.mark.asyncio
async def test_real_pg_nested_mount_scope_two_origins():
    from factorix.application.replication import mounts, adapters
    from factorix.application.fleet.service import get_fleet_edge
    from factorix.platform.errors import AppError
    async with _pg() as session:
        tid, parent, typ = uuid4(), uuid4(), uuid4()
        await _seed_tenant(session, tid)
        await _sql(session, "INSERT INTO resource_types (id,tenant_id,key,name,category) VALUES (:id,:tid,'site','Site','ASSET')", id=typ,tid=tid)
        await _sql(session, "INSERT INTO resources (id,tenant_id,type_id,code,name,created_at,updated_at) VALUES (:id,:tid,:typ,'SEG','Operations',now(),now())", id=parent,tid=tid,typ=typ)
        peers=[]
        for _ in range(2):
            origin,otid=uuid4(),uuid4()
            fleet=await _seed_replica_peer(session,tid=tid,origin=origin,origin_tenant=otid)
            nodes=[]
            for code,parent_id in [('origin',None),('FACTORY',0),('EQ-7',1),('sibling',0)]:
                oid,cid=uuid4(),uuid4(); mapped_parent=nodes[parent_id][1] if parent_id is not None else None
                await _sql(session,"INSERT INTO replica_identity_map (id,tenant_id,origin_installation_id,origin_tenant_id,kind,origin_id,center_id) VALUES (:id,:tid,:oi,:ot,'resource',:oid,:cid)",id=uuid4(),tid=tid,oi=origin,ot=otid,oid=oid,cid=cid)
                await _sql(session,"INSERT INTO replica_resources (center_id,tenant_id,origin_installation_id,origin_id,mapped_parent_id,type_key,code,name) VALUES (:cid,:tid,:oi,:oid,:pid,'machine',:code,:code)",cid=cid,tid=tid,oi=origin,oid=oid,pid=mapped_parent,code=code)
                nodes.append((oid,cid))
            await _sql(session,"INSERT INTO replica_catalog_state (tenant_id,origin_installation_id,origin_tenant_id,applied_revision,scope_revision) VALUES (:tid,:oi,:ot,3,2)",tid=tid,oi=origin,ot=otid)
            opts=dict(tenant_id=tid,actor_id=uuid4(),fleet_id=fleet,center_parent_id=parent,origin_root_id=nodes[1][0],expected_catalog_revision=3)
            with pytest.raises(AppError) as stale:
                await mounts.attach_or_move_mount(session,**opts,expected_scope_revision=1)
            assert stale.value.code=='SCOPE_CONFLICT'
            result=await mounts.attach_or_move_mount(session,**opts,expected_scope_revision=2)
            assert result['status']=='ACTIVE'
            peers.append((fleet,nodes))
        rows=await mounts.load_mounted_resource_rows(session,tid)
        assert {r['id'] for r in rows}=={str(n[i][1]) for _,n in peers for i in (1,2)}
        index=await adapters.load_replica_resource_index(session,tid)
        assert all(index[str(n[1][1])]['parent_id']==str(parent) for _,n in peers)
        assert all(not index[str(n[3][1])]['business_mounted'] for _,n in peers)
        fleet,nodes=peers[0]
        await _sql(session,'UPDATE replica_resources SET accessible=false WHERE center_id=:id',id=nodes[1][1])
        assert (await get_fleet_edge(session,tenant_id=tid,fleet_id=fleet))['mount_status']=='SCOPE_CONFLICT'
        assert {r['id'] for r in await mounts.load_mounted_resource_rows(session,tid)}=={str(peers[1][1][i][1]) for i in (1,2)}


@pytest.mark.asyncio
async def test_real_pg_receiver_mixed_invalid_envelopes_preserve_order():
    async with _pg() as session:
        tid,origin,otid,source,generation=(uuid4() for _ in range(5))
        await _seed_tenant(session,tid)
        peer=dict(tenant_id=tid,origin_installation_id=origin,origin_tenant_id=otid)
        payload=dict(protocol_version=1,event_time=datetime.now(timezone.utc).isoformat(),value=1,quality='GOOD',data_type='float64')
        first=dict(stream_kind='signal_operational',stream_generation=str(generation),seq=1,source_kind='signal',origin_source_id=str(source),event_key='one',payload=payload,content_hash=canonical_hash(payload))
        second={**first,'seq':2,'event_key':'two'}
        invalid=[{**second,'content_hash':'\u00e9'}, {**second,'payload':{**payload,'protocol_version':0}}, {**second,'payload':{**payload,'protocol_version':'bad'}}]
        result=await ingest_replication_batch(session,peer=peer,body={'events':[first,*invalid,second,first,{**second,'event_key':'collision'}]})
        assert [r['status'] for r in result['results']]==['RECEIVED','REJECTED','REJECTED','REJECTED','RECEIVED','DUPLICATE_RECEIVED','IDENTITY_CONFLICT']
        assert [r['reason'] for r in result['results'][1:4]]==['HASH_MISMATCH','INVALID_ENVELOPE','INVALID_ENVELOPE']
        assert result['received_checkpoints'][f'signal_operational:{generation}']==2
        assert (await _sql(session,'SELECT count(*) FROM replication_inbox WHERE tenant_id=:tid',tid=tid)).scalar_one()==2


@pytest.mark.asyncio
async def test_real_pg_storage_picker_1029_mirror_signals():
    from factorix.modules.storage_bindings import StorageBindingService
    async with _pg() as session:
        tid,origin,otid,rid,oid = (uuid4() for _ in range(5))
        await _seed_tenant(session,tid)
        await _seed_replica_peer(session,tid=tid,origin=origin,origin_tenant=otid)
        await _sql(session,"INSERT INTO replica_resources (center_id,tenant_id,origin_installation_id,origin_id,type_key,code,name) VALUES (:id,:tid,:oi,:oid,'machine','EQ-7','EQ-7')",id=rid,tid=tid,oi=origin,oid=oid)
        await _sql(session,"INSERT INTO replica_identity_map (id,tenant_id,origin_installation_id,origin_tenant_id,kind,origin_id,center_id) VALUES (:id,:tid,:oi,:ot,'resource',:oid,:cid)",id=uuid4(),tid=tid,oi=origin,ot=otid,oid=oid,cid=rid)
        await _sql(session,"""INSERT INTO replica_signals (center_id,tenant_id,origin_installation_id,origin_id,mapped_resource_id,key,display_name,data_type)
            SELECT gen_random_uuid(),:tid,:oi,gen_random_uuid(),:rid,'S'||lpad(n::text,4,'0'),'Signal '||n,'float64' FROM generate_series(1,1029) n""",tid=tid,oi=origin,rid=rid)
        await _sql(session,"""INSERT INTO replica_identity_map (id,tenant_id,origin_installation_id,origin_tenant_id,kind,origin_id,center_id)
            SELECT gen_random_uuid(),tenant_id,origin_installation_id,:ot,'signal',origin_id,center_id FROM replica_signals WHERE tenant_id=:tid""",ot=otid,tid=tid)
        service=StorageBindingService()
        full=await service.list_sources(session,tid,limit=500)
        assert len(full['sources'])==1029 and not full['truncated']
        assert [full['sources'][i-1]['key'] for i in (999,1000,1001,1029)]==['S0999','S1000','S1001','S1029']
        bounded=await service.list_sources(session,tid,limit=100)
        assert bounded['truncated'] and len(bounded['sources'])==1000
        lookup=await service.list_sources(session,tid,search='S1029',limit=1)
        assert [r['key'] for r in lookup['sources']]==['S1029']
        from factorix.application.replication.adapters import list_unified_signals
        first=await list_unified_signals(session,tid,origin_installation_id=str(origin),limit=1000)
        assert first['total']==1029 and len(first['items'])==1000 and first['next_cursor']=='1000'
        last=await list_unified_signals(session,tid,origin_installation_id=str(origin),limit=1000,cursor=first['next_cursor'])
        assert len(last['items'])==29 and last['total']==1029 and last['next_cursor'] is None
        all_items=first['items']+last['items']
        assert len({r['id'] for r in all_items})==1029
        assert {r['id'] for r in all_items}=={r['signal_id'] for r in full['sources']}
        search_page=await list_unified_signals(session,tid,origin_installation_id=str(origin),resource_id=str(rid),query='S1029',limit=10)
        assert search_page['total']==1 and search_page['items'][0]['key']=='S1029'
        await _sql(session,"UPDATE replica_signals SET accessible=false WHERE tenant_id=:tid AND key='S1029'",tid=tid)
        assert not (await service.list_sources(session,tid,search='S1029',limit=1))['sources']
        assert (await list_unified_signals(session,tid,origin_installation_id=str(origin),limit=1,query='S1029'))['total']==0


@pytest.mark.asyncio
@pytest.mark.parametrize('origin_count', [2, 3, 5])
async def test_real_pg_strict_model_origins_runtime_and_revocation(origin_count):
    from factorix.application.replication.live_apply import persist_live_latest
    from factorix.domain import body as B, strict_model as SM
    from factorix.modules import models_engine as E
    from factorix_core.contracts.replication_live import LiveSample

    tid, model_id = uuid4(), uuid4()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    async with _pg() as center:
        await _seed_tenant(center, tid, materializer=True)
        configs, children, peers, inputs = [], [], [], []
        pairs = ((125., 4500.), (150., 5200.)) + ((50., 100.),) * (origin_count - 2)
        for index, (production, power) in enumerate(pairs, 1):
            origin, otid = uuid4(), uuid4()
            fleet = await _seed_replica_peer(center, tid=tid, origin=origin, origin_tenant=otid, live_transport='WSS_V1')
            await _sql(center,"UPDATE fleet_installations SET link_status='ONLINE',last_seen_at=:now WHERE id=:id",now=now,id=fleet)
            config = {'key':f'source_{index}', 'origin_installation_id':str(origin)}
            samples=[]
            for key,value,unit in (('production_rate',production,'units/h'),('power',power,'kW')):
                source,mapped=uuid4(),uuid4()
                await _map_signal(center,tid,origin,otid,source,mapped)
                await _sql(center,'UPDATE replica_signals SET unit=:unit WHERE center_id=:id',unit=unit,id=mapped)
                at=now-timedelta(milliseconds=500)
                sample=LiveSample('signal',str(source),1,1,str(uuid4()),at,at,at,value,'GOOD')
                samples.append((mapped,sample,'float64',unit))
                config[f'{key}_signal_id']=str(mapped)
                children.append({'type':'field','key':f'{config["key"]}_{key}','mode':'mapping','value_type':'float','ref':{'signal_id':str(mapped)}})
            assert len(await persist_live_latest(center,tenant_id=tid,origin_id=origin,origin_tenant_id=otid,authorized=samples,received_at=now))==2
            configs.append(config);peers.append(fleet);inputs.append((origin,otid,samples))
        spec,issues=B.normalize_spec({'version':2,'root':{'type':'object','children':children},'strict':{'mode':'multi_edge_summary','production_unit':'units/h','power_unit':'kW','specific_energy_unit':'kWh/unit','factories':configs}})
        assert not issues,issues
        compiled=B.compile_spec(spec)
        await _sql(center,"""INSERT INTO output_groups (id,tenant_id,key,display_name,topic_template,projection_policy_json,version,status,kind,emit_policy_json,spec_json,sample_ms,state,created_at,updated_at)
            VALUES (:id,:tid,'strict_summary','Strict summary','', '{}'::jsonb,1,'ACTIVE','STATE','{}'::jsonb,CAST(:spec AS jsonb),1000,'RUNNING',:now,:now)""",id=model_id,tid=tid,spec=canonical_json(spec),now=now)
        model=E.ModelDef(id=str(model_id),tenant_id=str(tid),name='Strict summary',version=1,sample_ms=1000,state='RUNNING',compiled=compiled)
        engine=E.ModelEngine()
        async def body(at):
            assert await engine.process(center,[model],at)==1
            return __import__('json').loads((await _sql(center,'SELECT body_text FROM model_state WHERE tenant_id=:tid AND group_id=:id',tid=tid,id=model_id)).scalar_one())
        good=await body(now)
        preview=await E.evaluate_once(center,tid,compiled,await E.load_catalog(center,tid),now,__import__('factorix.domain.rules',fromlist=['FilterState']).FilterState())
        assert preview.body==good
        total_rate, total_power = (sum(items) for items in zip(*pairs, strict=True))
        assert good['total_production_rate']==total_rate and good['total_power']==total_power
        assert good['specific_energy_rate']==pytest.approx(total_power / total_rate)
        assert good['coverage']==f'{origin_count}/{origin_count}' and good['status']==SM.STRICT_STATUS_VALID
        if origin_count > 2:
            # Revoking the last origin must invalidate the sum, including at Preview.
            await _sql(center,"UPDATE fleet_installations SET enrollment_state='REVOKED' WHERE id=:id",id=peers[-1])
            at=now+timedelta(seconds=1)
            lost=await body(at)
            assert lost['coverage']==f'{origin_count-1}/{origin_count}'
            assert lost[f'source_{origin_count}_power'] is None
            assert lost['total_power'] is None and lost['total_production_rate'] is None
            assert lost['specific_energy_rate'] is None
            preview=await E.evaluate_once(center,tid,compiled,await E.load_catalog(center,tid),at,__import__('factorix.domain.rules',fromlist=['FilterState']).FilterState())
            assert preview.body==lost
            return
        before_boundary=await body(now+timedelta(milliseconds=4499))
        assert before_boundary['coverage']=='2/2' and before_boundary['total_production_rate']==275
        at_boundary=await body(now+timedelta(milliseconds=4500))
        assert at_boundary['coverage']=='2/2' and at_boundary['total_production_rate']==275
        stale=await body(now+timedelta(milliseconds=4501))
        assert stale['total_production_rate'] is None and stale['reason']==SM.REASON_AGE
        assert stale['coverage']=='0/2'

        from dataclasses import replace

        async def refresh(index, at, values, seq, *, acquired=None, quality='GOOD'):
            origin,otid,samples=inputs[index]
            observed=acquired or at
            refreshed=[(mid,replace(sample,source_time=observed,received_time=at,acquired_at=observed,
                                    value=value,quality=quality,sample_seq=seq,event_uid=str(uuid4())),dt,unit)
                       for (mid,sample,dt,unit),value in zip(samples,values,strict=True)]
            assert len(await persist_live_latest(center,tenant_id=tid,origin_id=origin,origin_tenant_id=otid,
                                                 authorized=refreshed,received_at=at))==2

        at=now+timedelta(seconds=6)
        await refresh(0,at,(130.,4600.),2)
        partial=await body(at)
        assert partial['coverage']=='1/2' and partial['total_power'] is None
        at+=timedelta(milliseconds=1999)
        await refresh(1,at,(170.,5400.),2)
        recovered=await body(at)
        assert recovered['coverage']=='2/2' and recovered['total_production_rate']==300
        assert recovered['total_power']==10000 and recovered['specific_energy_rate']==pytest.approx(10000/300)
        at+=timedelta(milliseconds=1)
        await refresh(1,at,(170.,5400.),3)
        assert (await body(at))['status']==SM.STRICT_STATUS_VALID
        at+=timedelta(milliseconds=1)
        await refresh(1,at,(170.,5400.),4)
        skewed=await body(at)
        assert skewed['coverage']=='2/2' and skewed['reason']==SM.REASON_SKEW
        assert skewed['total_power'] is None
        at+=timedelta(seconds=1)
        await refresh(0,at,(-170.,4600.),3)
        zero=await body(at)
        assert zero['total_production_rate']==0 and zero['total_power']==10000
        assert zero['specific_energy_rate'] is None
        at+=timedelta(seconds=1)
        await refresh(0,at,(130.,4600.),4,quality='BAD')
        bad=await body(at)
        assert bad['reason']==SM.REASON_QUALITY and bad['coverage']=='1/2'
        assert bad['total_power'] is None
        at+=timedelta(seconds=1)
        await refresh(0,at,(130.,4600.),5)
        await refresh(1,at,(170.,5400.),5)
        assert (await body(at))['status']==SM.STRICT_STATUS_VALID
        at+=timedelta(seconds=1)
        await refresh(0,at,(130.,4600.),6,acquired=at+timedelta(milliseconds=1))
        future=await body(at)
        assert future['reason']==SM.REASON_CLOCK_FUTURE and future['total_power'] is None
        at+=timedelta(seconds=1)
        await refresh(0,at,(130.,4600.),7)
        await refresh(1,at,(170.,5400.),6)
        assert (await body(at))['status']==SM.STRICT_STATUS_VALID
        at+=timedelta(seconds=1)
        await refresh(0,at,(-180.,4600.),8)
        negative=await body(at)
        assert negative['total_production_rate']==-10 and negative['specific_energy_rate'] is None
        at+=timedelta(seconds=1)
        await refresh(0,at,(None,4600.),9)
        null=await body(at)
        assert null['total_power'] is None and null['coverage']=='1/2'
        at+=timedelta(seconds=1)
        await refresh(0,at,(130.,4600.),10,acquired=at+timedelta(seconds=25))
        future=await body(at)
        assert future['reason']==SM.REASON_CLOCK_FUTURE and future['total_power'] is None
        at+=timedelta(seconds=1)
        await refresh(0,at,(130.,4600.),11)
        await refresh(1,at,(170.,5400.),7)
        assert (await body(at))['status']==SM.STRICT_STATUS_VALID
        await _sql(center,"UPDATE fleet_installations SET enrollment_state='REVOKED' WHERE id=:id",id=peers[1])
        at+=timedelta(seconds=1)
        await refresh(0,at,(130.,4600.),12)
        lost=await body(at)
        assert lost['total_power'] is None and lost['source_2_power'] is None and lost['coverage']=='1/2'


@pytest.mark.asyncio
async def test_terminal_retention_eligibility_fixture_only(monkeypatch):
    """C09 dry run only: retain all rows; explicit synthetic deadlines and dual-ACK evidence."""
    from factorix.application.replication import capture, delivery
    async with _pg_pair() as (edge,center):
        pair=await _seed_edge_center_pair(edge,center)
        tid,ctid=pair['edge_tid'],pair['center_tid']
        source,mapped=uuid4(),uuid4()
        await _map_signal(center,ctid,pair['edge_inst_id'],tid,source,mapped)
        now=datetime.now(timezone.utc)
        records=[dict(stream_kind='signal_operational',source_kind='signal',source_id=source,event_key=f'cleanup-fixture-{i}',value_type='float64',value=float(i),quality='GOOD',event_time=now-timedelta(minutes=1),source_epoch=1) for i in range(1,3)]
        assert (await capture.capture_records(edge,tenant_id=tid,records=records,confirm_ready=True))['captured']==2
        await edge.commit()
        _route_pair_replication(monkeypatch,center,pair['peer'])
        async with _td(ctid) as td:
            assert (await delivery.run_edge_sender_cycle(edge))['receipted']==2
            assert (await delivery.run_center_materializer_cycle(center,td_client=td))['applied']==2
            assert (await delivery.run_edge_sender_cycle(edge))['acked']==2
            applied=(await _sql(center,"SELECT contiguous_applied FROM replication_checkpoints WHERE tenant_id=:tid AND stream_kind='signal_operational'",tid=ctid)).scalar_one()
            assert applied==2
            await _sql(edge,"UPDATE replication_outbox SET applied_at=:old WHERE tenant_id=:tid AND seq=1",old=now-timedelta(days=30),tid=tid)
            pending={**records[0],'event_key':'cleanup-fixture-pending'}
            assert (await capture.capture_records(edge,tenant_id=tid,records=[pending],confirm_ready=True))['captured']==1
            # Synthetic deadlines only: no production retention policy or DELETE.
            async def eligible(*, retention_days=14, rollback_days=7, dedup_days=21):
                return (await _sql(edge,"""SELECT o.seq FROM replication_outbox o JOIN replication_applied_coverage c
                    ON c.tenant_id=o.tenant_id AND c.peer_trust_id=o.peer_trust_id AND c.source_epoch=o.source_epoch
                    AND c.stream_kind=o.stream_kind AND c.stream_generation=o.stream_generation
                    WHERE o.tenant_id=:tid AND o.state='ACKED' AND o.superseded_by_seq IS NULL AND o.seq <= :applied
                      AND c.acked_ranges @> o.seq AND o.receipt_at IS NOT NULL
                      AND o.applied_at < :retention AND o.applied_at < :rollback AND o.applied_at < :dedup
                      AND NOT EXISTS (SELECT 1 FROM replication_gap_ranges g WHERE g.tenant_id=o.tenant_id
                        AND g.peer_trust_id=o.peer_trust_id AND g.source_epoch=o.source_epoch
                        AND g.stream_kind=o.stream_kind AND g.stream_generation=o.stream_generation
                        AND g.resolution='UNRESOLVED' AND o.seq BETWEEN g.from_seq AND g.to_seq)
                    ORDER BY o.seq""",tid=tid,applied=applied,retention=now-timedelta(days=retention_days),
                    rollback=now-timedelta(days=rollback_days),dedup=now-timedelta(days=dedup_days))).scalars().all()
            assert await eligible()==[1]
            assert await eligible(retention_days=31)==[]
            assert await eligible(rollback_days=31)==[]
            assert await eligible(dedup_days=31)==[]
            await _sql(edge,"UPDATE replication_outbox SET applied_at=:old WHERE tenant_id=:tid AND seq=2",old=now-timedelta(days=30),tid=tid)
            assert await eligible()==[1,2]
            generation=(await _sql(edge,"SELECT stream_generation FROM replication_outbox WHERE tenant_id=:tid AND seq=1",tid=tid)).scalar_one()
            await _sql(edge,"UPDATE replication_applied_coverage SET acked_ranges=int8multirange(int8range(2,2,'[]')) WHERE tenant_id=:tid",tid=tid)
            assert await eligible()==[2]
            await _sql(edge,"UPDATE replication_applied_coverage SET stream_generation=:gen WHERE tenant_id=:tid",tid=tid,gen=uuid4())
            assert await eligible()==[]
            await _sql(edge,"UPDATE replication_applied_coverage SET stream_generation=:gen,acked_ranges=int8multirange(int8range(1,2,'[]')) WHERE tenant_id=:tid",tid=tid,gen=generation)
            gap=uuid4()
            await _sql(edge,"""INSERT INTO replication_gap_ranges (id,tenant_id,origin_installation_id,stream_kind,source_epoch,peer_trust_id,stream_generation,from_seq,to_seq,reason)
                VALUES (:id,:tid,:origin,'signal_operational',1,:peer,:gen,1,1,'SYNTHETIC_RETENTION_GAP')""",id=gap,tid=tid,origin=pair['edge_inst_id'],peer=pair['edge_trust_id'],gen=generation)
            assert await eligible()==[2]
            await _sql(edge,"UPDATE replication_outbox SET superseded_by_seq=3 WHERE tenant_id=:tid AND seq=2",tid=tid)
            assert await eligible()==[]
            assert await eligible()==[]
            assert (await _sql(edge,'SELECT count(*) FROM replication_outbox WHERE tenant_id=:tid',tid=tid)).scalar_one()==3


@pytest.mark.asyncio
async def test_real_pg_quota_gap_then_ack_recovers_capacity(monkeypatch):
    from factorix.application.replication import capture,delivery
    async with _pg_pair() as (edge,center):
        pair=await _seed_edge_center_pair(edge,center)
        tid,ctid=pair['edge_tid'],pair['center_tid']
        source,mapped=uuid4(),uuid4()
        await _map_signal(center,ctid,pair['edge_inst_id'],tid,source,mapped)
        now=datetime.now(timezone.utc)
        rec=dict(stream_kind='signal_operational',source_kind='signal',source_id=source,event_key='quota-accepted',value_type='float64',value=1.,quality='GOOD',event_time=now,source_epoch=1)
        assert (await capture.capture_records(edge,tenant_id=tid,records=[rec],confirm_ready=True))['captured']==1
        used=(await _sql(edge,'SELECT pending_outbox_bytes FROM peer_trust WHERE id=:id',id=pair['edge_trust_id'])).scalar_one()
        assert used>0
        monkeypatch.setattr(capture,'sync_quota_bytes',lambda:used)
        overflow={**rec,'event_key':'quota-overflow','event_time':now+timedelta(seconds=1)}
        result=await capture.capture_records(edge,tenant_id=tid,records=[overflow],confirm_ready=True)
        assert result['captured']==0 and result['quota_gaps']==1
        gap=(await _sql(edge,"SELECT reason,estimated_count,resolution FROM replication_gap_ranges WHERE tenant_id=:tid",tid=tid)).one()
        assert tuple(gap)==('SYNC_CAPACITY_EXCEEDED',1,'UNRESOLVED')
        await edge.commit();_route_pair_replication(monkeypatch,center,pair['peer'])
        async with _td(ctid) as td:
            assert (await delivery.run_edge_sender_cycle(edge))['receipted']==1
            assert (await delivery.run_center_materializer_cycle(center,td_client=td))['applied']==1
            assert (await delivery.run_edge_sender_cycle(edge))['acked']==1
            assert (await _sql(edge,'SELECT pending_outbox_bytes FROM peer_trust WHERE id=:id',id=pair['edge_trust_id'])).scalar_one()==0
            recovered={**rec,'event_key':'quota-recovered','event_time':now+timedelta(seconds=2)}
            monkeypatch.setattr(capture,'sync_quota_bytes',lambda:used*2)
            assert (await capture.capture_records(edge,tenant_id=tid,records=[recovered],confirm_ready=True))['captured']==1
            assert (await _sql(edge,"SELECT count(*) FROM replication_outbox WHERE tenant_id=:tid",tid=tid)).scalar_one()==2
            assert (await _sql(edge,"SELECT count(*) FROM replication_gap_ranges WHERE tenant_id=:tid AND resolution='UNRESOLVED'",tid=tid)).scalar_one()==1


@pytest.mark.asyncio
async def test_real_pg_temp_migration_rollback_guards():
    """Exercise real migration SQL on connection-local temporary tables only."""
    from importlib import import_module
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy.exc import IntegrityError

    live = import_module('apps.center.migrations.versions.0028_peer_live_transport')
    raw = import_module('apps.center.migrations.versions.0029_signal_raw_policy')
    async with _pg() as session:
        conn = await session.connection()

        def verify(sync):
            sync.execute(text('CREATE TEMP TABLE peer_trust (id integer PRIMARY KEY) ON COMMIT DROP'))
            sync.execute(text('CREATE TEMP TABLE signal_definitions (id integer PRIMARY KEY) ON COMMIT DROP'))
            namespace = sync.execute(text('SELECT nspname FROM pg_namespace WHERE oid=pg_my_temp_schema()')).scalar_one()
            assert namespace.startswith('pg_temp_') and namespace[8:].isdigit()
            sync.execute(text(f'SET LOCAL search_path TO "{namespace}"'))
            for table in ('peer_trust', 'signal_definitions'):
                assert sync.execute(text('SELECT relnamespace=pg_my_temp_schema() FROM pg_class WHERE oid=to_regclass(:name)'), {'name': table}).scalar_one()
                sync.execute(text(f'INSERT INTO {table} (id) VALUES (1)'))
            with Operations.context(MigrationContext.configure(sync)):
                live.upgrade()
                raw.upgrade()
                sync.execute(text('INSERT INTO peer_trust (id) VALUES (2)'))
                sync.execute(text('INSERT INTO signal_definitions (id) VALUES (2)'))
                assert sync.execute(text('SELECT id,live_transport FROM peer_trust ORDER BY id')).all()==[(1,'LEGACY'),(2,'LEGACY')]
                assert sync.execute(text('SELECT id,raw_inherit,raw_policy_changed_at FROM signal_definitions ORDER BY id')).all()==[(1,True,None),(2,True,None)]
                with pytest.raises(IntegrityError), sync.begin_nested():
                    sync.execute(text("UPDATE peer_trust SET live_transport='INVALID' WHERE id=1"))
                savepoint=sync.begin_nested()
                try:
                    sync.execute(text('UPDATE signal_definitions SET raw_inherit=false WHERE id=1'))
                    with pytest.raises(RuntimeError, match='Refusing downgrade'):
                        raw.downgrade()
                    assert sync.execute(text('SELECT raw_inherit FROM signal_definitions WHERE id=1')).scalar_one() is False
                    sync.execute(text("UPDATE peer_trust SET live_transport='WSS_V1' WHERE id=1"))
                    with pytest.raises(RuntimeError, match='Refusing downgrade'):
                        live.downgrade()
                    assert sync.execute(text('SELECT live_transport FROM peer_trust WHERE id=1')).scalar_one()=='WSS_V1'
                finally:
                    savepoint.rollback()
                raw.downgrade()
                live.downgrade()
                for table in ('peer_trust','signal_definitions'):
                    result=sync.execute(text(f'SELECT * FROM {table} ORDER BY id'))
                    assert list(result.keys())==['id'] and result.scalars().all()==[1,2]
        await conn.run_sync(verify)


@pytest.mark.asyncio
async def test_real_pg_picker_same_name_origins_and_missing_identity():
    from factorix.modules.storage_bindings import StorageBindingService
    from factorix.application.replication.adapters import list_unified_signals
    async with _pg() as session:
        tid=uuid4()
        await _seed_tenant(session,tid)
        origins=[]
        origin_by_mapped = {}
        for _ in range(2):
            origin,otid,rid,roid,source,mapped,empty,eoid=(uuid4() for _ in range(8))
            await _seed_replica_peer(session,tid=tid,origin=origin,origin_tenant=otid)
            for resource,oid,name in ((rid,roid,'EQ-7'),(empty,eoid,'Empty fixture')):
                await _sql(session,"INSERT INTO replica_resources (center_id,tenant_id,origin_installation_id,origin_id,type_key,code,name) VALUES (:id,:tid,:oi,:oid,'machine',:name,:name)",id=resource,tid=tid,oi=origin,oid=oid,name=name)
                await _sql(session,"INSERT INTO replica_identity_map (id,tenant_id,origin_installation_id,origin_tenant_id,kind,origin_id,center_id) VALUES (:id,:tid,:oi,:ot,'resource',:oid,:cid)",id=uuid4(),tid=tid,oi=origin,ot=otid,oid=oid,cid=resource)
            await _map_signal(session,tid,origin,otid,source,mapped,with_catalog=False)
            await _sql(session,"INSERT INTO replica_signals (center_id,tenant_id,origin_installation_id,origin_id,mapped_resource_id,key,display_name,data_type) VALUES (:id,:tid,:oi,:source,:rid,'power','Power','float64')",id=mapped,tid=tid,oi=origin,source=source,rid=rid)
            origins.append((origin,otid,rid,mapped,empty))
            origin_by_mapped[str(mapped)] = (str(origin), str(source))
            obj_id = uuid4()
            subtable = f"power_{len(origins)}"
            await _sql(session, """INSERT INTO storage_objects
                (id, tenant_id, object_type, physical_db, physical_name, parent_name, display_name,
                 description, status, schema_json, tags_json, recording_json, binding_revision, revision, created_at, updated_at)
                VALUES (:id, :tid, 'subtable', 'test_db', :sub, 'power', :sub, '', 'ACTIVE',
                        '{}', '{}', '{}', 1, 1, now(), now())""", id=obj_id, tid=tid, sub=subtable)
            await _sql(session, """INSERT INTO storage_bindings
                (id, tenant_id, subtable_id, physical_db, physical_subtable, canonical_source_id,
                 source_kind, target_column, policy_config_json, status)
                VALUES (:id, :tid, :obj, 'test_db', :sub, :source, 'signal', 'value',
                        jsonb_build_object('source_origin', 'REPLICA', 'origin_installation_id', CAST(:origin AS text)),
                        'ACTIVE')""", id=uuid4(), tid=tid, obj=obj_id, sub=subtable, source=f'sig:{mapped}', origin=str(origin))
        from factorix.transport.http.routers.storage.common import _bindings_of
        service=StorageBindingService()
        expected={str(row[3]) for row in origins}
        async def check(ids):
            result=await service.list_sources(session,tid,search='Power',limit=20)
            assert {r['signal_id'] for r in result['sources']}==ids
            page=await list_unified_signals(session,tid,query='Power',limit=20)
            assert page['total']==len(ids) and {r['id'] for r in page['items']}==ids
            for row in page["items"]:
                assert (row["origin_installation_id"], row["origin_id"]) == origin_by_mapped[row["id"]]
            for index, (peer, _, _, signal, _) in enumerate(origins, 1):
                bindings = await _bindings_of(session, tid, 'test_db', f'power_{index}')
                if str(signal) not in ids:
                    assert bindings == []
                    continue
                binding, = bindings
                assert binding['signal_id'] == str(signal) and binding['signal_key'] == 'power'
                assert binding['origin_installation_id'] == str(peer)
                assert binding['read_only'] and binding['source_origin'] == 'REPLICA'
        await check(expected)
        for origin,otid,rid,mapped,empty in origins:
            page=await list_unified_signals(session,tid,origin_installation_id=str(origin),resource_id=str(rid),query='Power',limit=20)
            assert page['total']==1 and page['items'][0]['id']==str(mapped)
            assert (await list_unified_signals(session,tid,resource_id=str(empty),limit=20))['total']==0
        origin,otid,rid,mapped,_=origins[0]
        other={str(origins[1][3])}
        await _sql(session,"UPDATE replica_resources SET accessible=false WHERE tenant_id=:tid AND center_id=:rid",tid=tid,rid=rid)
        await check(other)
        await _sql(session,"UPDATE replica_resources SET accessible=true WHERE tenant_id=:tid AND center_id=:rid",tid=tid,rid=rid)
        await check(expected)
        await _sql(session,"DELETE FROM replica_identity_map WHERE tenant_id=:tid AND center_id=:rid AND kind='resource'",tid=tid,rid=rid)
        await check(other)
        await _sql(session,"DELETE FROM replica_identity_map WHERE tenant_id=:tid AND center_id=:id AND kind='signal'",tid=tid,id=origins[1][3])
        await check(set())
