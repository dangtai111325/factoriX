"""External catalog acceptance on isolated PostgreSQL. Authorization starts at a scoped application."""
from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.transport.http import data_api_v1 as api
from factorix.application.data_api.contracts_v1 import LatestBatchRequest
from factorix.application.data_api.signal_reader import SignalReader
from factorix.application.integration_access.contracts import Application, Grant, Principal, Scope


@pytest.mark.asyncio
async def test_large_scoped_catalog_and_identity_after_asset_move(capsys, monkeypatch):
    """A02/A03/B03. Walk >1,000 serving IDs and count provider statements at three batch sizes."""
    tenant, installation, actor, kind, factory, line, machine, outside = [uuid4() for _ in range(8)]
    visible = sorted(uuid4() for _ in range(1007))
    hidden = uuid4()
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    statements = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def count_statements(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.strip().split(None, 1)[0].upper())

    try:
        async with AsyncSession(engine) as session:
            async def execute(sql, **params):
                return await session.execute(text(sql), {"tid": tenant, "kind": kind, **params})

            await execute("INSERT INTO tenants(id,code,display_name,created_at) VALUES (:tid,:code,'ABC',now())", code=tenant.hex)
            await execute("INSERT INTO resource_types(id,tenant_id,key,name,category) VALUES (:kind,:tid,'site','Site','ASSET')")
            for asset, parent, code in [(factory,None,"factory"),(line,factory,"line"),(machine,line,"machine"),(outside,None,"outside")]:
                await execute("""INSERT INTO resources(id,tenant_id,type_id,parent_id,code,name,created_at,updated_at)
                                 VALUES (:id,:tid,:kind,:parent,:code,:code,now(),now())""", id=asset,parent=parent,code=code)

            async def insert_signals(ids, asset):
                await execute("""INSERT INTO signal_definitions
                     (id,tenant_id,resource_id,key,display_name,data_type,unit,category,status,version,created_at,updated_at)
                     SELECT id,:tid,:asset, 's' || n, CASE WHEN n%2=1 THEN 'Nhiệt độ' ELSE 'Áp suất' END,
                            'float64','C','COLLECTED','ACTIVE',1,now(),now()
                       FROM unnest(CAST(:ids AS uuid[])) WITH ORDINALITY AS p(id,n)""", ids=ids,asset=asset)

            await insert_signals(visible, machine)
            await insert_signals([hidden], outside)
            scope = Scope(frozenset({"signals.read","values.read"}), frozenset({Grant(installation,"asset",factory,include_descendants=True)}))
            app = Application(uuid4(), tenant, installation,"API","",True,1,scope)
            principal = Principal(application_id=app.id,key_id=actor,tenant_id=tenant,installation_id=installation,scope_revision=1)
            reader = SignalReader(session,SimpleNamespace(tenant_id=tenant,installation_id=installation,
                                                           revalidate=AsyncMock(return_value=app)))

            ctx = api.Context(session, reader.access, principal)
            monkeypatch.setitem(api.public_api.dependency_overrides, api.authenticated, lambda: ctx)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.public_api), base_url="https://testserver") as client:
                async def walk(q=""):
                    results = []
                    params = {"limit": 117, "q": q}
                    while True:
                        response = await client.get("/points", params=params)
                        assert response.status_code == 200, response.text
                        page = response.json()
                        ids = [UUID(item["id"]) for item in page["items"]]
                        assert ids == sorted(set(ids))
                        if results and ids:
                            assert results[-1] < ids[0]
                        results.extend(ids)
                        if page["next_cursor"] is None:
                            return results
                        assert ids and page["next_cursor"] != params.get("cursor")
                        params["cursor"] = page["next_cursor"]

                assert await walk() == visible
                assert await walk("NHIỆT ĐỘ") == visible[::2]
            chosen = visible[0]
            original = await reader.metadata(principal,str(chosen))
            await execute("UPDATE resources SET parent_id=:factory WHERE id=:id", factory=factory,id=machine)
            await execute("UPDATE signal_definitions SET display_name='Recalibrated' WHERE id=:id", id=chosen)
            replacement_asset = uuid4()
            await execute("""INSERT INTO resources(id,tenant_id,type_id,parent_id,code,name,created_at,updated_at)
                             VALUES (:id,:tid,:kind,:parent,'sub','Sub',now(),now())""",id=replacement_asset,parent=factory)
            replacement = uuid4()
            await insert_signals([replacement],replacement_asset)
            changed = await reader.metadata(principal,str(chosen))
            assert changed.source_id == original.source_id == str(chosen)
            assert changed.name == "Recalibrated"
            assert (await reader.metadata(principal,str(replacement))).name == original.name
            assert await reader.metadata(principal,str(hidden)) is None

            # Count actual emitted PG statements at steady state. No devices/history stores exist on this fixture.
            await execute("""INSERT INTO latest_signal_state
                (tenant_id,signal_id,resource_id,observation_id,value_type,value_json,quality,event_time,
                 received_time,source_time,config_revision,origin,updated_at)
                SELECT :tid,id,:resource,id,'float64','{"v": 0}','GOOD',now(),now(),now(),1,'COLLECTED',now()
                FROM unnest(CAST(:ids AS uuid[])) AS p(id)""", ids=visible[:100],resource=machine)
            await reader.latest(principal, LatestBatchRequest(point_ids=[str(visible[0])]))
            counts = []
            for size in (1,10,100):
                statements.clear()
                reply = await reader.latest(principal,LatestBatchRequest(point_ids=list(map(str,visible[:size]))))
                assert [r.point_id for r in reply.items] == list(map(str,visible[:size]))
                assert all(r.status == "OK" and r.value == 0 for r in reply.items)
                assert set(statements) <= {"SELECT","WITH","SAVEPOINT","RELEASE"}
                counts.append(len(statements))
            assert counts[0] > 0 and max(counts)-min(counts) <= 2, counts
            with capsys.disabled():
                print(f"\nSignalReader PG statement counts (1/10/100): {counts}")
            await session.rollback()
    finally:
        await engine.dispose()
