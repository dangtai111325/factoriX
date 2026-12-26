"""Exercise the mounted API, Explorer and key lifecycle against isolated PostgreSQL."""

from datetime import datetime, timedelta, timezone
import os
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.transport.app import app
from factorix.transport.http.deps import admin, db_session


@pytest.mark.asyncio
async def test_mes_discovery_read_rotation_revocation_and_audit(monkeypatch):
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    tenant, actor, resource, kind = (uuid4() for _ in range(4))
    private = "/api/v1/integrations"
    public = "/api/integration/v1"
    try:
        async with AsyncSession(engine) as session:
            async def query(sql, **params):
                return await session.execute(text(sql), {
                    "tenant": tenant, "actor": actor, "resource": resource, "kind": kind, **params,
                })

            await query("""INSERT INTO installation_profile (singleton_id, installation_id, role, display_name)
                           VALUES (1, :installation, 'EDGE', 'Synthetic') ON CONFLICT (singleton_id) DO NOTHING""",
                        installation=uuid4())
            await query("""INSERT INTO tenants (id,code,display_name,created_at)
                           VALUES (:tenant,:code,'MES test',now())""", code=tenant.hex)
            await query("""INSERT INTO resource_types (id,tenant_id,key,name,category)
                           VALUES (:kind,:tenant,'machine','Machine','ASSET')""")
            await query("""INSERT INTO resources (id,tenant_id,type_id,code,name,created_at,updated_at)
                           VALUES (:resource,:tenant,:kind,'test','KF-301',now(),now())""")
            signals = sorted([uuid4() for _ in range(3)])
            for index, signal in enumerate(signals):
                await query("""INSERT INTO signal_definitions
                           (id,tenant_id,resource_id,key,display_name,data_type,category,status,version,created_at,updated_at)
                           VALUES (:sid,:tenant,:resource,:code,:name,'float64','COLLECTED','ACTIVE',1,now(),now())""",
                            sid=signal, code=f"probe_{index}", name=f"Probe {index}")
                await query("""INSERT INTO latest_signal_state
                           (tenant_id,signal_id,resource_id,observation_id,value_type,value_json,quality,
                            event_time,received_time,source_time,config_revision,origin,updated_at)
                           VALUES (:tenant,:sid,:resource,:oid,'float64',jsonb_build_object('v',CAST(:value AS integer)),
                                   'GOOD',now(),now(),now(),1,'COLLECTED',now())""",
                            sid=signal, oid=uuid4(), value=index)

            async def testing_session():
                yield session

            async def authenticated_admin():
                return {"tenant_id": tenant, "admin_id": actor, "is_admin": True, "role": "ADMINISTRATOR"}

            # Only the console login and transaction owner are substituted. Bearer verification is real.
            monkeypatch.setitem(app.dependency_overrides, db_session, testing_session)
            monkeypatch.setitem(app.dependency_overrides, admin, authenticated_admin)
            from factorix.transport.http.data_api_v1 import public_api

            monkeypatch.setitem(public_api.dependency_overrides, db_session, testing_session)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver") as client:
                choices = (await client.get(private + "/grants")).json()["items"]
                assert len(choices) == 3
                exact = {"kind": "signal", "point_id": choices[-1]["point_id"]}
                selected = await client.get(private + "/grants", params=exact)
                assert selected.json() == {"items": choices[-1:], "next_cursor": None}
                for invalid in ({"q": "other"}, {"cursor": "other"}, {"kind": "asset"}):
                    assert (await client.get(private + "/grants", params={**exact, **invalid})).status_code == 422
                for missing in ({"kind": "model_field"}, {"point_id": str(uuid4())}):
                    empty = await client.get(private + "/grants", params={**exact, **missing})
                    assert empty.json() == {"items": [], "next_cursor": None}
                assets = (await client.get(private + "/grants", params={"kind": "asset"})).json()["items"]
                assert len(assets) == 1
                scope = {"permissions": ["signals.read", "values.read", "assets.read"],
                         "grants": [c["grant"] for c in choices[:2]] + [assets[0]["grant"]]}
                expires = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
                created = await client.post(private + "/applications", json={
                    "name": "MES", "scope": scope, "expires_at": expires,
                })
                assert created.status_code == 200
                assert "no-store" in created.headers["cache-control"]
                summary = created.json()["application"]
                auth = {"Authorization": "Bearer " + created.json()["token"]}
                assert (await client.get(public + "/info")).status_code == 401
                assert (await client.get(public + "/info", headers=auth)).status_code == 200
                listed = await client.get(private + "/applications")
                assert "verifier" not in listed.text and created.json()["token"] not in listed.text
                page = await client.get(public + "/points", headers=auth, params={"limit": 1})
                assert page.status_code == 200
                roots = await client.get(public + "/assets", headers=auth)
                assert [r["id"] for r in roots.json()["items"]] == [str(resource)]
                children = await client.get(public + f"/assets/{resource}/children", headers=auth)
                assert children.json()["items"] == []
                linked = await client.get(public + f"/assets/{resource}/points", headers=auth)
                assert [r["id"] for r in linked.json()["items"]] == list(map(str, signals[:2]))
                assert len((await client.get(public + "/origins", headers=auth)).json()["items"]) == 1
                cursor = page.json()["next_cursor"]
                assert cursor and page.json()["items"][0]["id"] == str(signals[0])
                following = await client.get(public + "/points", headers=auth, params={"limit": 1, "cursor": cursor})
                assert following.json()["items"][0]["id"] == str(signals[1])
                tampered = await client.get(public + "/points", headers=auth, params={"limit": 2, "cursor": cursor})
                assert tampered.status_code == 409
                body = {"point_ids": [str(s) for s in [signals[0], signals[2], uuid4(), signals[0]]]}
                values = (await client.post(public + "/points/latest", headers=auth, json=body)).json()["items"]
                assert [item["status"] for item in values] == ["OK", "NOT_AVAILABLE", "NOT_AVAILABLE", "OK"]
                assert values[0]["value"] == 0 and values[0] == values[-1]
                preview = await client.post(private + "/explorer/query", json={
                    "application_id": summary["id"], "method": "POST", "path": "/points/latest", "body": body,
                })
                assert [r["status"] for r in preview.json()["items"]] == [r["status"] for r in values]
                keys = private + "/applications/" + summary["id"] + "/keys/"
                rotated = await client.post(keys + summary["credentials"][0]["id"] + "/rotate", json={"expires_at": expires})
                assert rotated.status_code == 200
                assert (await client.get(public + "/points", headers=auth)).status_code == 401
                fresh = {"Authorization": "Bearer " + rotated.json()["token"]}
                assert (await client.get(public + "/points", headers=fresh)).status_code == 200
                current = next(k for k in rotated.json()["application"]["credentials"] if not k["revoked_at"])
                revoked = await client.post(keys + current["id"] + "/revoke", json={})
                assert revoked.status_code == 200
                assert (await client.get(public + "/points", headers=fresh)).status_code == 401
                audit = (await query("SELECT after_json FROM audit_events WHERE tenant_id=:tenant")).scalars().all()
                assert len(audit) >= 3 and created.json()["token"] not in str(audit) and rotated.json()["token"] not in str(audit)
            await session.rollback()
    finally:
        await engine.dispose()
