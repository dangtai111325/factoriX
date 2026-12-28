"""Exercise HTTP snapshots on migrated PostgreSQL with session-local scratch tables."""

import asyncio
import os
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from factorix.application.replication import ledger_batches
from factorix.transport.http.routers import sync


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["CENTER", "EDGE"])
async def test_ledger_read_only_repeatable_batch_and_reconciliation(monkeypatch, role):
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    tenant, origin, installation, peer, generation = (uuid4() for _ in range(5))
    params = dict(tid=tenant, pid=peer, oid=origin, inst=installation, gen=generation, role=role)
    table = "replication_inbox" if role == "CENTER" else "replication_outbox"
    pending, terminal = ("RECEIVED", "APPLIED") if role == "CENTER" else ("RECEIPTED", "ACKED")
    key = "origin_installation_id" if role == "CENTER" else "peer_trust_id"
    reference = origin if role == "CENTER" else peer
    now, calls = 0, []
    original = ledger_batches.list_sync_progress

    async def inspect(session, **kwargs):
        assert await session.scalar(text("SHOW transaction_isolation")) == "repeatable read"
        assert await session.scalar(text("SHOW transaction_read_only")) == "on"
        calls.append(kwargs["tenant_id"])
        return await original(session, **kwargs)

    monkeypatch.setattr(ledger_batches, "list_sync_progress", inspect)
    # All temporary tables live on a single connection. Wait for ASGI to
    # release that connection before a background task can use it again.
    available = asyncio.Event()
    available.set()

    async def read(scope):
        await available.wait()
        return await ledger_batches.read_ledger(scope)

    batches = ledger_batches.LedgerBatches(clock=lambda: now, reader=read)
    try:
        async with engine.connect() as conn:
            factory = async_sessionmaker(conn)
            monkeypatch.setattr(ledger_batches, "session_factory", lambda: factory)
            for name in (table, "peer_trust", "installation_profile", "replication_checkpoints"):
                await conn.execute(text(f"CREATE TEMP TABLE {name} AS SELECT * FROM public.{name} WITH NO DATA"))
            await conn.execute(text("""
                INSERT INTO installation_profile(singleton_id, installation_id, role, version)
                VALUES(1, :inst, :role, 1)
            """), params)
            await conn.execute(text("""
                INSERT INTO peer_trust(id, tenant_id, peer_installation_id, state, live_transport)
                VALUES(:pid,:tid,:oid,'ACTIVE','LEGACY')
            """), params)
            await conn.execute(text(f"""
                INSERT INTO {table} (tenant_id, {key}, stream_kind, stream_generation, source_epoch, seq,
                                     state, {('received_at' if role == 'CENTER' else 'created_at')})
                SELECT :tid,:ref,'signal_operational',:gen,1,n,
                       CASE WHEN n<=12 THEN CAST(:waiting AS text) ELSE CAST(:done AS text) END,now()
                FROM generate_series(1,16402) n
            """), {**params, "ref": reference, "waiting": pending, "done": terminal})
            await conn.execute(text("""
                INSERT INTO replication_checkpoints (tenant_id,peer_installation_id,stream_kind,stream_generation,
                    contiguous_received,contiguous_applied,next_send_seq,updated_at,received_ranges_json,applied_ranges_json)
                VALUES (:tid,:oid,'signal_operational',:gen,2,1,3,now(),'[[4,5]]','[[5,5]]')
            """), params)
            await conn.commit()
            app = FastAPI()
            app.state.ledger_batches = batches
            sync.router.register(app)

            async def session():
                async with factory() as db:
                    yield db

            app.dependency_overrides[sync.db_session] = session
            app.dependency_overrides[sync.admin] = lambda: {"tenant_id": tenant, "admin_id": uuid4()}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver") as client:
                async def request(view):
                    reply = await client.get("/api/v1/sync/progress", params={"view": view})
                    assert reply.status_code == 200, reply.text
                    return reply.json()

                assert (await request("active"))["stream_counts"][0]["cnt"] == 12 and not calls
                first = await request("ledger")
                assert first["checkpoints"][0]["applied_after_break"] == 1
                assert {row["state"]: row["cnt"] for row in first["stream_counts"]} == {terminal: 16390, pending: 12}
                assert await request("ledger") == first and calls == [tenant]
                await conn.execute(text(f"UPDATE pg_temp.{table} SET state=:done"), {"done": terminal})
                await conn.execute(text("UPDATE pg_temp.replication_checkpoints SET contiguous_applied=2"))
                await conn.commit()
                now = ledger_batches.RECONCILE_SECONDS
                available.clear()
                assert not (await request("active"))["stream_counts"]
                available.set()
                # Complete the independent refresh before reusing the one temporary connection.
                task = next(iter(batches._entries.values())).running
                assert task is not None
                await task
                latest = await request("ledger")
                assert calls == [tenant, tenant]
                assert latest["sampled_at"] > first["sampled_at"]
                assert latest["checkpoints"][0]["contiguous_applied"] == 2
                assert [row["cnt"] for row in latest["stream_counts"]] == [16402]
    finally:
        await batches.close()
        await engine.dispose()
