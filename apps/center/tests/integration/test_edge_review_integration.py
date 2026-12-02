"""Isolated PostgreSQL and TDengine coverage for selected Edge review scenarios."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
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
async def _pg():
    url = os.environ.get("FACTORIX_DATABASE_URL")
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


async def _map_signal(session, tid, origin, origin_tenant, source, mapped):
    await _sql(session, """
        INSERT INTO replica_identity_map (id, tenant_id, origin_installation_id, origin_tenant_id, kind, origin_id, center_id)
        VALUES (:id, :tid, :origin, :otid, 'signal', :source, :mapped)
    """, id=uuid4(), tid=tid, origin=origin, otid=origin_tenant, source=source, mapped=mapped)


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
    tid, fleet, origin, otid, credential = (uuid4() for _ in range(5))
    axes = {
        "link_health": "ONLINE", "runtime_health": {"acquisition_ok": True},
        "ot_connection_health": {"total": 1}, "storage_health": {"postgres_ok": True},
        "sync_health": {"pending_outbox": 1}, "metadata_health": {"pushed_catalog_rev": 2},
        "data_freshness": {"good_signals": 1},
    }
    heartbeat = {"local_paused": True, "effective_paused": True, "axes": axes}
    peer = {"tenant_id": tid, "fleet_installation_id": fleet, "credential_id": credential}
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
        """, **params, id=uuid4(), credential=credential, digest=hash_token(new_token()))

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
        rotation = await rotate_fleet_credential(session, tenant_id=tid, actor_id=uuid4(), fleet_id=fleet)
        next_credential = UUID(rotation["credential_id"])
        assert rotation["rotation_state"] == "PENDING_DELIVERY"
        assert (await trust(credential))[:2] == ("ROTATING", "PENDING_DELIVERY")
        delivered = (await handle_heartbeat(session, peer, heartbeat))["pending_rotation"]
        assert delivered["credential_id"] == str(next_credential)
        assert delivered["key_version"] == rotation["key_version"]
        assert (await trust(credential))[:2] == ("ROTATING", "DELIVERED")
        reply = await confirm_credential_rotation(session, peer={**peer, "credential_id": next_credential}, body={})
        assert reply["status"] == "CONFIRMED"
        assert (await trust(next_credential))[:2] == ("ACTIVE", "CONFIRMED")
        assert await trust(credential) == ("REVOKED", "CONFIRMED", True, True, True)


@pytest.mark.asyncio
async def test_real_pg_fair_inbox_selection_no_starvation_r24() -> None:
    tid, blocked_origin, ready_origin, otid, blocked_source, ready_source, mapped, generation = (uuid4() for _ in range(8))
    payload = {"event_time": datetime.now(timezone.utc).isoformat(), "protocol_version": 1, "data_type": "float64", "quality": "GOOD", "value": 42.5}
    async with _pg() as session, _td(tid) as td:
        await _seed_tenant(session, tid, materializer=True)
        await _map_signal(session, tid, ready_origin, otid, ready_source, mapped)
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
