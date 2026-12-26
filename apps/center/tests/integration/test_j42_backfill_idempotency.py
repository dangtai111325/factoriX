"""J42: isolated PostgreSQL, ASGI and genuine console sessions.

Each case uses a separate synthetic installation. The selected signals have no history.
Edge runs the empty local page, while Center queues work for its enrolled Edge.
"""

import asyncio
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from apps.center.tests.integration.test_edge_review_integration import _map_signal, _seed_replica_peer
from factorix.modules import history_repository
from factorix.platform.security import encrypt_secret, hash_password, new_token
from factorix.platform.settings import get_settings
from factorix.transport.app import app
from factorix.transport.http import deps
from factorix.transport.http.routers import sync


async def seed(session, fixture, signals):
    # Other tests in the shared integration suite may have initialized their own profile.
    previous = (await session.execute(text("""
        SELECT installation_id, role FROM installation_profile WHERE singleton_id=1 FOR UPDATE
    """))).one_or_none()
    fixture["previous_role"] = previous.role if previous else None
    if previous:
        fixture["node"] = previous.installation_id
        await session.execute(text("UPDATE installation_profile SET role=:role WHERE installation_id=:node"), fixture)
    else:
        await session.execute(text("""
            INSERT INTO installation_profile(singleton_id,installation_id,role,display_name)
            VALUES (1,:node,:role,:label)
        """), fixture)
    fixture["origin"] = fixture["remote"] if fixture["role"] == "CENTER" else fixture["node"]
    statements = (
        "INSERT INTO tenants(id,code,display_name,created_at) VALUES (:tenant,:login,'Fixture',now())",
        """INSERT INTO admin_accounts(id,tenant_id,login,email,password_hash,full_name,role,created_at)
           VALUES (:actor,:tenant,:login,:email,:password_hash,'Fixture','ADMINISTRATOR',now())""",
    )
    for statement in statements:
        await session.execute(text(statement), fixture)
    if fixture["role"] == "CENTER":
        args = (fixture["tenant"], fixture["origin"], fixture["remote_tenant"])
        await _seed_replica_peer(session, tid=args[0], origin=args[1], origin_tenant=args[2])
        for source in signals:
            await _map_signal(session, *args, source, uuid4())
        return

    # The Edge intentionally defers local production when it has no active peer.
    await session.execute(text("""
        INSERT INTO peer_trust(id, tenant_id, direction, peer_installation_id, peer_tenant_id,
                               peer_role, peer_endpoint, peer_tls_fingerprint, credential_id, encrypted_token)
        VALUES (:trust, :tenant, 'EDGE_TO_CENTER', :remote, :remote_tenant, 'CENTER',
                'https://center.invalid', :pin, :credential, :encrypted)
    """), {**fixture, "trust": uuid4(), "credential": uuid4(), "pin": "a"*64,
           "encrypted": encrypt_secret(get_settings().data_key, new_token())})
    await session.execute(text("""
        INSERT INTO resource_types(id,tenant_id,key,name,category)
        VALUES(:kind,:tenant,'machine','Machine','ASSET')
    """), fixture)
    await session.execute(text("""
        INSERT INTO resources(id,tenant_id,type_id,code,name,created_at,updated_at)
        VALUES(:asset,:tenant,:kind,'machine','Machine',now(),now())
    """), fixture)
    for source in signals:
        await session.execute(text("""
            INSERT INTO signal_definitions(id,tenant_id,resource_id,key,display_name,data_type,category,
                                           status,version,created_at,updated_at)
            VALUES(:source,:tenant,:asset,:code,'Fixture signal','float64','COLLECTED','ACTIVE',1,now(),now())
        """), {**fixture, "source": source, "code": source.hex})


async def cleanup(session, fixture):
    for table in (
        "replication_backfill_jobs", "replica_signals", "replica_resources", "replica_identity_map",
        "peer_trust", "fleet_installations", "signal_definitions", "resources", "resource_types", "audit_events",
    ):
        await session.execute(text(f"DELETE FROM {table} WHERE tenant_id=:tenant"), fixture)
    await session.execute(text("DELETE FROM sessions WHERE admin_id=:actor"), fixture)
    await session.execute(text("DELETE FROM admin_accounts WHERE id=:actor AND tenant_id=:tenant"), fixture)
    if fixture["previous_role"] is None:
        await session.execute(text("DELETE FROM installation_profile WHERE installation_id=:node"), fixture)
    else:
        await session.execute(text("""
            UPDATE installation_profile SET role=:previous_role WHERE installation_id=:node AND role=:role
        """), fixture)
    await session.execute(text("DELETE FROM tenants WHERE id=:tenant"), fixture)


@pytest.mark.asyncio
@pytest.mark.parametrize(("label", "role"), [("e1", "EDGE"), ("e2", "EDGE"), ("center", "CENTER")])
async def test_j42_concurrent_backfill_intent_and_conflicting_selector(monkeypatch, label, role):
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(deps, "session_factory", lambda: factory)
    monkeypatch.setattr(history_repository, "_HISTORY_PROVIDER", None)
    password = new_token()
    login = "j42_" + uuid4().hex[:12]
    fixture = {key: uuid4() for key in ("tenant", "actor", "node", "remote", "remote_tenant", "kind", "asset")}
    fixture.update(label=label, role=role, login=login, email=f"{login}@example.invalid",
                   password_hash=hash_password(password))
    signals = [uuid4(), uuid4()]
    start = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)
    intent = {
        "client_request_id": uuid4().hex,
        "history_mode": "signal_operational",
        "from_ts": start.isoformat(),
        "to_ts": (start + timedelta(minutes=1)).isoformat(),
        "selector": {"signal_ids": [str(source) for source in signals]},
    }

    # Synchronize both requests at the real insert. Assert actual PostgreSQL lock contention.
    create = sync.create_backfill_job
    barrier = asyncio.Barrier(2)
    connections = set()
    contention = asyncio.Event()

    async def concurrent_create(session, **kwargs):
        pid = await session.scalar(text("SELECT pg_backend_pid()"))
        connections.add(pid)
        await asyncio.wait_for(barrier.wait(), timeout=5)
        result = await create(session, **kwargs)
        if result["_created"]:
            other, = connections - {pid}
            for _ in range(100):
                blockers = await session.scalar(text("SELECT pg_blocking_pids(:pid)"), {"pid": other})
                if pid in blockers:
                    contention.set()
                    break
                await asyncio.sleep(0.01)
        return result

    work = AsyncMock(wraps=sync.run_backfill_job_on_edge)
    monkeypatch.setattr(sync, "run_backfill_job_on_edge", work)
    initialized = False
    try:
        async with factory.begin() as session:
            await seed(session, fixture, signals)
        initialized = True
        if label != "e1":
            intent["origin_installation_id"] = str(fixture["origin"])
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="https://fixture.invalid/api/v1/") as client:
            response = await client.post("auth/login", json={"login": login, "password": password})
            assert response.status_code == 200
            client.headers["X-CSRF-Token"] = client.cookies["fx_csrf"]
            profile = await client.get("installation")
            assert profile.status_code == 200 and profile.json()["role"] == role
            assert profile.json()["installation_id"] == str(fixture["node"])

            preview = await client.post("sync/backfill/preview", json=intent)
            assert preview.status_code == 200
            assert preview.json()["history_mode"] == intent["history_mode"]
            for key in ("from_ts", "to_ts"):
                assert datetime.fromisoformat(preview.json()[key]) == datetime.fromisoformat(intent[key])
            assert preview.json()["estimated_missing_records"] is None
            assert (await client.get("sync/backfill")).json()["items"] == []

            with monkeypatch.context() as race:
                race.setattr(sync, "create_backfill_job", concurrent_create)
                async with asyncio.timeout(15), asyncio.TaskGroup() as group:
                    tasks = [group.create_task(client.post("sync/backfill", json=intent)) for _ in range(2)]
                pair = [task.result() for task in tasks]
            assert len(connections) == 2 and contention.is_set()
            assert [item.status_code for item in pair] == [201, 201]
            job = pair[0].json()
            assert pair[1].json() == job
            assert job["origin_installation_id"] == str(fixture["origin"])
            assert job["status"] == ("COMPLETE" if role == "EDGE" else "QUEUED")
            assert job["produced_count"] == job["applied_count"] == 0
            assert "_created" not in job and "_edge_local" not in job["coverage_json"]
            assert job["selector_json"] == {"signal_ids": sorted(map(str, signals))}

            a, b = map(str, signals)
            for selector in (intent["selector"], {"signal_ids": [b, a, b]}):
                retry = await client.post("sync/backfill", json={**intent, "selector": selector})
                assert retry.status_code == 201 and retry.json() == job
            conflict = await client.post("sync/backfill", json={**intent, "selector": {"signal_ids": [a]}})
            assert conflict.status_code == 409
            assert conflict.json()["error"]["code"] == "BACKFILL_REQUEST_CONFLICT"
            listing = await client.get("sync/backfill")
            assert listing.status_code == 200 and listing.json()["items"] == [job]
            assert work.await_count == int(role == "EDGE")

        async with factory() as session:
            jobs = (await session.execute(text("""
                SELECT id,client_request_id,selector_json,coverage_json FROM replication_backfill_jobs
                 WHERE tenant_id=:tenant
            """), fixture)).mappings().all()
            assert len(jobs) == 1
            assert str(jobs[0]["id"]) == job["id"]
            assert jobs[0]["client_request_id"] == intent["client_request_id"]
            assert jobs[0]["selector_json"] == job["selector_json"]
            assert bool(jobs[0]["coverage_json"].get("_edge_local")) == (role == "EDGE")
            events = (await session.execute(text("""
                SELECT actor_id,entity_id FROM audit_events
                 WHERE tenant_id=:tenant AND event_type='BACKFILL_CREATED'
            """), fixture)).all()
            assert events == [(fixture["actor"], jobs[0]["id"])]
    finally:
        try:
            if initialized:
                async with factory.begin() as session:
                    await cleanup(session, fixture)
        finally:
            await engine.dispose()
