"""Public binary reports with real PostgreSQL grants and revocation. Synthetic rows roll back."""

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.application.integration_access import Grant, Scope
from factorix.application.integration_access.postgres import access_for_admin
from factorix.application.reports import catalog
from factorix.application.reports.contracts import Template
from factorix.transport.http.data_api_v1 import public_api
from factorix.transport.http.deps import db_session


@pytest.mark.asyncio
async def test_public_report_download_rechecks_current_inputs_and_key(monkeypatch):
    # Only the history-provider capability is simulated. Catalog, policy, credentials,
    # artifacts and HTTP authentication all use the isolated PostgreSQL transaction.
    from factorix.application.data_api import signal_reader

    monkeypatch.setattr(signal_reader, "history_state", lambda: {"history": True})
    p = {key: uuid4() for key in ("tenant", "installation", "actor", "type", "asset", "signal", "template", "run")}
    db = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    try:
        async with AsyncSession(db) as session:

            async def sql(statement, **extra):
                return await session.execute(text(statement), {**p, **extra})

            await sql(
                "INSERT INTO tenants(id,code,display_name,created_at) VALUES(:tenant,:code,'Synthetic',now())",
                code=p["tenant"].hex[:12],
            )
            await sql("""INSERT INTO installation_profile(singleton_id,installation_id,role,display_name)
                VALUES(1,:installation,'EDGE','Synthetic') ON CONFLICT(singleton_id) DO UPDATE
                SET installation_id=excluded.installation_id,role='EDGE'""")
            await sql("""INSERT INTO resource_types(id,tenant_id,key,name,category)
                VALUES(:type,:tenant,'machine','Machine','ASSET')""")
            await sql("""INSERT INTO resources(id,tenant_id,type_id,code,name,created_at,updated_at)
                VALUES(:asset,:tenant,:type,'machine','Machine',now(),now())""")
            await sql("""INSERT INTO signal_definitions
                (id,tenant_id,resource_id,key,display_name,data_type,category,status,version,created_at,updated_at)
                VALUES(:signal,:tenant,:asset,'temp','Temperature','float64','COLLECTED','ACTIVE',1,now(),now())""")
            draft = Template.model_validate(
                dict(
                    name="Synthetic report",
                    template_kind="production",
                    timezone="UTC",
                    scope={},
                    blocks=[
                        dict(
                            id=str(uuid4()),
                            title="Temperature",
                            kind="kpi",
                            calculation="value",
                            decimals=1,
                            bindings=[
                                dict(
                                    source_id=str(p["signal"]),
                                    origin_id=str(p["installation"]),
                                    kind="signal",
                                    schema_revision=1,
                                    mode="operational",
                                    method="sample_mean",
                                )
                            ],
                        )
                    ],
                )
            )
            ctx = catalog.Access(p["tenant"], p["actor"], p["installation"], "EDGE", frozenset())
            sources = await catalog.resolve(session, ctx, draft)
            snapshot = dict(
                template=draft.payload(),
                proof=catalog.fingerprint(sources),
                range={"from": "2026-01-01T00:00:00Z", "to": "2026-01-01T01:00:00Z", "timezone": "UTC"},
            )
            await sql(
                """INSERT INTO report_templates(id,tenant_id,owner_id,name,revision,spec)
                VALUES(:template,:tenant,:actor,'Synthetic report',1,CAST(:spec AS jsonb))""",
                spec=json.dumps(draft.payload()),
            )
            await sql(
                """INSERT INTO report_runs(id,tenant_id,actor_id,template_id,template_name,template_revision,
                version,window_start,window_end,snapshot,dedup_key,status,finished_at)
                VALUES(:run,:tenant,:actor,:template,'Synthetic report',1,1,'2026-01-01T00:00:00Z',
                '2026-01-01T01:00:00Z',CAST(:snapshot AS jsonb),'synthetic','COMPLETED',now())""",
                snapshot=json.dumps(snapshot),
            )
            content = b"%PDF-1.4\nsynthetic fixture\n%%EOF"
            await sql(
                """INSERT INTO report_artifacts(tenant_id,run_id,format,sha256,content,expires_at)
                VALUES(:tenant,:run,'pdf',:sha,:content,now()+interval '1 day')""",
                sha=hashlib.sha256(content).hexdigest(),
                content=content,
            )

            access = await access_for_admin(session, p["tenant"])
            report_grant = Grant(p["installation"], "report", p["run"])
            signal_grant = Grant(p["installation"], "signal", p["signal"])
            permissions = frozenset({"reports.read", "reports.download", "history.read"})
            full = Scope(permissions, frozenset({report_grant, signal_grant}))
            key = await access.create("Synthetic client", full, datetime.now(UTC) + timedelta(hours=1))

            async def session_override():
                yield session

            public_api.dependency_overrides[db_session] = session_override
            try:
                transport = httpx.ASGITransport(app=public_api, client=("127.0.0.1", 12345))
                async with httpx.AsyncClient(transport=transport, base_url="https://fixture.invalid") as client:
                    headers = {"Authorization": "Bearer " + key.token}
                    path = f"/reports/{p['run']}/download?format=pdf"
                    response = await client.get(path, headers=headers)
                    assert response.status_code == 200
                    assert response.content == content
                    assert response.headers["content-type"] == "application/pdf"
                    assert response.headers["cache-control"] == "private, no-store"
                    assert "attachment" in response.headers["content-disposition"]
                    assert (await client.get("/reports", headers=headers)).json()["items"][0]["id"] == str(p["run"])
                    assert (await client.get(path)).status_code == 401
                    assert (await client.get(path.replace("pdf", "exe"), headers=headers)).status_code == 422

                    await access.change_scope(key.application_id, Scope(permissions, frozenset({report_grant})))
                    assert (await client.get(path, headers=headers)).status_code == 404
                    assert (await client.get("/reports", headers=headers)).json()["items"] == []
                    await access.change_scope(key.application_id, full)
                    await sql("UPDATE signal_definitions SET version=version+1 WHERE id=:signal")
                    assert (await client.get(path, headers=headers)).status_code == 404
                    await sql("UPDATE signal_definitions SET version=version-1 WHERE id=:signal")
                    await sql("UPDATE report_artifacts SET sha256=:bad WHERE run_id=:run", bad="0" * 64)
                    assert (await client.get(path, headers=headers)).status_code == 503
                    await sql(
                        "UPDATE report_artifacts SET sha256=:sha,expires_at=now()-interval '1 second' WHERE run_id=:run",
                        sha=hashlib.sha256(content).hexdigest(),
                    )
                    assert (await client.get(path, headers=headers)).status_code == 404
                    await access.revoke(key.application_id, key.key_id)
                    assert (await client.get(path, headers=headers)).status_code == 401
            finally:
                public_api.dependency_overrides.pop(db_session, None)
                await session.rollback()
    finally:
        await db.dispose()
