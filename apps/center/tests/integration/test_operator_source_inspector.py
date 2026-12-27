import os
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.application.data_sources import inspect_source, source_page
from factorix.platform.errors import AppError
from factorix.platform.permissions import METADATA_READ


@pytest.mark.asyncio
async def test_source_page_search_revalidation_and_inspection():
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    args = {key: uuid4() for key in ("tenant", "type", "asset", "sid", "other", "node")}
    try:
        async with AsyncSession(engine) as session:
            for sql in (
                "INSERT INTO tenants(id,code,display_name,created_at) VALUES(:tenant,CAST(CAST(:tenant AS uuid) AS text),'Demo',now())",
                "INSERT INTO resource_types(id,tenant_id,key,name,category) VALUES(:type,:tenant,'machine','Machine','ASSET')",
                "INSERT INTO resources(id,tenant_id,type_id,code,name,created_at,updated_at) VALUES(:asset,:tenant,:type,'zone','Đầu vào',now(),now())",
                """INSERT INTO signal_definitions(id,tenant_id,resource_id,key,display_name,data_type,category,status,version,created_at,updated_at)
                   VALUES(:sid,:tenant,:asset,'temp','Nhiệt độ','float64','COLLECTED','ACTIVE',1,now(),now()),
                         (:other,:tenant,:asset,'pow','Power','float64','COLLECTED','ACTIVE',1,now(),now())""",
            ):
                await session.execute(text(sql), args)

            async def page(**kw):
                return await source_page(session, args["tenant"], args["node"], node_label="Node Alpha", **kw)

            matches = await page(q="dau nhiet do Node Alpha")
            assert [row["point_id"] for row in matches["items"]] == [args["sid"]]
            first = await page(limit=1)
            second = await page(after=first["next_cursor"], limit=1)
            assert first["items"][0]["point_id"] != second["items"][0]["point_id"]
            assert second["next_cursor"] is None
            evidence = await inspect_source(
                session,
                args["tenant"],
                args["node"],
                args["sid"],
                node_label="Node Alpha",
                permissions={METADATA_READ},
            )
            assert evidence["source"]["asset_path"] == ["Đầu vào"]
            assert set(evidence) == {"source", "latest", "calculation"}

            from fastapi import FastAPI
            from httpx import ASGITransport, AsyncClient
            from factorix.transport.http.routers import graph

            app = FastAPI()
            graph.router.register(app)
            app.dependency_overrides[graph.source_context] = lambda: (
                session,
                args["tenant"],
                args["node"],
                "Node Alpha",
                {METADATA_READ},
            )
            async with AsyncClient(transport=ASGITransport(app=app), base_url="https://testserver") as client:
                listed = await client.get(
                    "/api/v1/data-sources", params={"q": "nhiet", "quality": "NO_DATA", "limit": 1}
                )
                assert listed.status_code == 200, listed.text
                item = listed.json()["items"][0]
                binding = {k: item[k] for k in ("point_id", "origin_id", "kind", "data_type", "unit", "revision")}
                current = await client.post("/api/v1/data-sources/resolve", json={"bindings": [binding]})
                assert current.json()["items"][0]["status"] == "CURRENT"
                changed = await client.post(
                    "/api/v1/data-sources/resolve", json={"bindings": [dict(binding, revision=2)]}
                )
                assert changed.json()["items"][0]["status"] == "CHANGED"

            await session.execute(text("UPDATE signal_definitions SET status='ARCHIVED' WHERE id=:sid"), args)
            with pytest.raises(AppError, match="unavailable"):
                await inspect_source(
                    session,
                    args["tenant"],
                    args["node"],
                    args["sid"],
                    node_label="Node Alpha",
                    permissions={METADATA_READ},
                )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("origins, source_count", [(2, 450), (3, 37)])
async def test_independent_origins_with_colliding_source_ids(origins, source_count):
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    tenant, center = uuid4(), uuid4()
    original = [uuid4() for _ in range(source_count)]
    try:
        async with AsyncSession(engine) as session:
            await session.execute(
                text("INSERT INTO tenants(id,code,display_name,created_at) VALUES(:id,:code,'Catalog test',now())"),
                {"id": tenant, "code": tenant.hex[:12]},
            )
            edge_ids = []
            for number in range(origins):
                data = {k: uuid4() for k in ("origin", "otid", "fleet", "trust", "credential", "asset", "mapped", "im")}
                data.update(
                    tenant=tenant,
                    label=f"Node group{number}",
                    ids=original,
                    points=[uuid4() for _ in original],
                    machine="Thiết bị EQ-7" if number % 2 else "Thiết bị EQ 7",
                )
                edge_ids.append(data["origin"])
                for sql in (
                    """INSERT INTO fleet_installations(id,tenant_id,origin_installation_id,origin_tenant_id,label,peer_endpoint,
                       tls_fingerprint,enrollment_state,link_status,last_seen_at) VALUES(:fleet,:tenant,:origin,:otid,
                       :label,'https://fixture.invalid','fixture','CONFIRMED','ONLINE',now())""",
                    """INSERT INTO peer_trust(id,tenant_id,fleet_installation_id,direction,peer_installation_id,peer_tenant_id,
                       peer_role,peer_label,peer_endpoint,peer_tls_fingerprint,credential_id,state) VALUES(:trust,:tenant,
                       :fleet,'CENTER_TO_EDGE',:origin,:otid,'EDGE',:label,'https://fixture.invalid','fixture',:credential,'ACTIVE')""",
                    """INSERT INTO replica_origin_epochs(tenant_id,origin_installation_id,origin_tenant_id,current_epoch)
                       VALUES(:tenant,:origin,:otid,1)""",
                    """INSERT INTO replica_identity_map(id,tenant_id,origin_installation_id,origin_tenant_id,kind,origin_id,center_id)
                       VALUES(:im,:tenant,:origin,:otid,'resource',:asset,:mapped)""",
                    """INSERT INTO replica_resources(center_id,tenant_id,origin_installation_id,origin_id,type_key,code,name)
                       VALUES(:mapped,:tenant,:origin,:asset,'machine','EQ-7',:machine)""",
                    """INSERT INTO replica_identity_map(id,tenant_id,origin_installation_id,origin_tenant_id,kind,origin_id,center_id)
                       SELECT gen_random_uuid(),:tenant,:origin,:otid,'signal',source,point
                       FROM unnest(CAST(:ids AS uuid[]),CAST(:points AS uuid[])) x(source,point)""",
                    """INSERT INTO replica_signals(center_id,tenant_id,origin_installation_id,origin_id,mapped_resource_id,
                       key,display_name,data_type) SELECT point,:tenant,:origin,source,:mapped,'S-'||n,'Nhiệt độ '||n,'float64'
                       FROM unnest(CAST(:ids AS uuid[]),CAST(:points AS uuid[])) WITH ORDINALITY x(source,point,n)""",
                    """INSERT INTO replica_source_capabilities(tenant_id,mapped_source_id,effective_mode)
                       SELECT :tenant,point,'LATEST' FROM unnest(CAST(:points AS uuid[])) point""",
                ):
                    await session.execute(text(sql), data)

            async def scan(**filters):
                points = []
                after = None
                while True:
                    page = await source_page(
                        session, tenant, center, node_label="Center", after=after, limit=100, **filters
                    )
                    points.extend(page["items"])
                    after = page["next_cursor"]
                    if not after:
                        return points
                    assert len(points) <= origins * source_count

            rows = await scan(q="thiet bi nhiet do")
            assert len(rows) == len({r["point_id"] for r in rows}) == origins * source_count
            assert len({r["source_id"] for r in rows}) == source_count
            for origin in edge_ids:
                assert len(await scan(origin=origin, q="EQ-7")) == source_count
            for name in ("EQ-7", "EQ 7", "EQ_7"):
                assert len(await scan(q=name)) == origins * source_count
                scoped = await scan(q="Node group1 " + name)
                assert len(scoped) == source_count
                assert {row["origin_id"] for row in scoped} == {edge_ids[1]}
            await session.execute(
                text(
                    "UPDATE peer_trust SET state='REVOKED',revoked_at=now() WHERE tenant_id=:tenant AND peer_installation_id=:origin"
                ),
                {"tenant": tenant, "origin": edge_ids[1]},
            )
            assert not await scan(origin=edge_ids[1])
            assert len(await scan()) == (origins - 1) * source_count
    finally:
        await engine.dispose()
