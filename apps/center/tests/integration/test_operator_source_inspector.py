import os
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.application.data_sources import inspect_source, source_page
from factorix.platform.errors import AppError
from factorix.platform.permissions import ADMINISTRATOR, METADATA_READ, permissions_for_role


@pytest.mark.asyncio
async def test_source_page_search_revalidation_and_inspection():
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    args = {key: uuid4() for key in ("tenant", "type", "asset", "sid", "other", "node")}
    try:
        async with AsyncSession(engine) as session:
            for sql in (
                "INSERT INTO tenants(id,code,display_name,created_at) VALUES(:tenant,CAST(CAST(:tenant AS uuid) AS text),'Demo',now())",
                "INSERT INTO resource_types(id,tenant_id,key,name,category) VALUES(:type,:tenant,'machine','Machine','ASSET')",
                "INSERT INTO resources(id,tenant_id,type_id,code,name,created_at,updated_at) VALUES(:asset,:tenant,:type,'zone','Đông Bắc',now(),now())",
                """INSERT INTO signal_definitions(id,tenant_id,resource_id,key,display_name,data_type,category,status,version,created_at,updated_at)
                   VALUES(:sid,:tenant,:asset,'temp','Nhiệt độ','float64','COLLECTED','ACTIVE',1,now(),now()),
                         (:other,:tenant,:asset,'pow','Power','float64','COLLECTED','ACTIVE',1,now(),now())""",
            ):
                await session.execute(text(sql), args)

            async def page(**kw):
                return await source_page(session, args["tenant"], args["node"], node_label="Edge 01", **kw)

            matches = await page(q="dong nhiet do Edge 01")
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
                node_label="Edge 01",
                permissions=permissions_for_role(ADMINISTRATOR),
            )
            assert evidence["source"]["asset_path"] == ["Đông Bắc"]
            assert evidence["dependencies"] == []
            from fastapi import FastAPI
            from httpx import ASGITransport, AsyncClient
            from factorix.transport.http.routers import graph

            app = FastAPI()
            graph.router.register(app)
            app.dependency_overrides[graph.source_context] = lambda: (
                session,
                args["tenant"],
                args["node"],
                "Edge 01",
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
                    node_label="Edge 01",
                    permissions={METADATA_READ},
                )
    finally:
        await engine.dispose()
