"""Published external Dashboard metadata must be independent of draft document changes (B09)."""
import json
import os
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.application.dashboards.field_identity import pin_published_fields
from factorix.application.dashboards.service import duplicate_dashboard, patch_dashboard, publish_dashboard
from factorix.application.dashboards.requests import DashboardPatch, DuplicateIn, PublishIn
from factorix.application.dashboards.sources import resolve_sources
from factorix.application.dashboards.store import insert_revision
from factorix.application.data_api.model_publication import set_model_publication
from factorix.application.data_api.dashboards import DashboardReader
from factorix.platform.errors import AppError
from factorix.application.integration_access import Application, Grant, Principal, Scope


@pytest.mark.asyncio
@pytest.mark.parametrize("has_signal", [True, False], ids=["allowed-signal", "no-signal-dependencies"])
async def test_draft_edits_leave_external_published_dashboard_unchanged(has_signal):
    tenant, installation, owner, dashboard, signal = [uuid4() for _ in range(5)]
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    published_signal = uuid4()
    shared = {"schema_version":1,"widgets":[{"type":"text","id":"w_text","bindings":[],
              "layout":{"lg":{"x":0,"y":0,"w":4,"h":3}},"options":{"content":"Site information"}}]}
    draft = {"schema_version":1,"widgets":[{"type":"kpi","id":"draft_only","options":{},
             "layout":{"lg":{"x":0,"y":0,"w":4,"h":3}},
             "bindings":[{"id":"b_private","source":{"kind":"signal","signal_id":str(signal)}}]}]}
    if has_signal:
        shared = json.loads(json.dumps(draft).replace(str(signal),str(published_signal)))
    try:
        async with AsyncSession(engine) as session:
            async def execute(command, **args):
                return await session.execute(text(command), dict(tenant=tenant, id=dashboard, admin=owner, **args))
            await execute("INSERT INTO tenants(id,code,display_name,created_at) VALUES (:tenant,:code,'Fixture',now())",code=tenant.hex)
            await execute("""INSERT INTO admin_accounts(id,tenant_id,login,email,password_hash,created_at)
                VALUES (:admin,:tenant,'fixture','fixture@example.invalid','unused',now())""")
            await execute("""INSERT INTO dashboards(id,tenant_id,name,owner_admin_id,draft_revision,published_revision,
                        draft_json,created_at,updated_at)
                        VALUES (:id,:tenant,'Published view',:admin,1,1,CAST(:doc AS jsonb),now(),now())""",doc=json.dumps(shared))
            await execute("""INSERT INTO dashboard_revisions(id,dashboard_id,revision,breakpoints_json,widget_configs_json,
                        created_at,published_at,document_json)
                        VALUES (:rid,:id,1,'{}','[]',now(),now(),CAST(:doc AS jsonb))""",rid=uuid4(),doc=json.dumps(shared))
            permissions = {"dashboards.read"}
            grants = {Grant(installation,"dashboard",dashboard)}
            if has_signal:
                resource, kind = uuid4(), uuid4()
                await execute("""INSERT INTO resource_types(id,tenant_id,key,name,category)
                                  VALUES (:kind,:tenant,'type','Type','ASSET')""",kind=kind)
                await execute("""INSERT INTO resources(id,tenant_id,type_id,code,name,created_at,updated_at)
                                  VALUES (:resource,:tenant,:kind,'kf','KF',now(),now())""",resource=resource,kind=kind)
                await execute("""INSERT INTO signal_definitions
                        (id,tenant_id,resource_id,key,display_name,data_type,category,status,version,created_at,updated_at)
                        VALUES (:signal,:tenant,:resource,'val','Value','float64','COLLECTED','ACTIVE',1,now(),now())""",
                              signal=published_signal,resource=resource)
                permissions.add("signals.read")
                grants.add(Grant(installation,"signal",published_signal))
            scope = Scope(frozenset(permissions),frozenset(grants))
            app = Application(uuid4(),tenant,installation,"app","",True,1,scope)
            principal = Principal(app.id,uuid4(),tenant,installation,1)
            reader = DashboardReader(session,SimpleNamespace(tenant_id=tenant,installation_id=installation,
                                                             revalidate=AsyncMock(return_value=app)))
            before = await reader.metadata(principal,str(dashboard))
            assert before and before.revision == 1 and before.requires_login
            await execute("""UPDATE dashboards SET draft_revision=2,draft_json=CAST(:draft AS jsonb)
                             WHERE id=:id""",draft=json.dumps(draft))
            assert await reader.metadata(principal,str(dashboard)) == before
            assert (await reader.search(principal))[0] == [before]
            published_sources = await reader.sources(principal,str(dashboard))
            assert [s.point_id for s in published_sources] == ([str(published_signal)] if has_signal else [])
            assert str(signal) not in before.model_dump_json()
            if has_signal:
                restricted = replace(app, scope=Scope(frozenset(permissions),frozenset({Grant(installation,"dashboard",dashboard)})))
                reader.access.revalidate.return_value = restricted
                assert await reader.metadata(principal,str(dashboard)) is None
                assert (await reader.search(principal))[0] == []
                reader.access.revalidate.return_value = app
            await execute("""UPDATE dashboards SET published_revision=NULL WHERE id=:id""")
            assert await reader.metadata(principal,str(dashboard)) is None
            if not has_signal:
                # A legacy publication has no immutable field evidence. Re-publishing binds it to
                # the current generation; replacing the field must invalidate that binding.
                model = uuid4()
                spec = {"version":2,"root":{"type":"object","children":[{"type":"field","key":"total","id":"node",
                        "value_type":"float","mode":"rule","expr":"5"}]}}
                await execute("""INSERT INTO output_groups(id,tenant_id,key,display_name,topic_template,projection_policy_json,
                      version,status,kind,emit_policy_json,created_at,updated_at,spec_json,sample_ms,state,description)
                      VALUES (:model,:tenant,'m','M','','{}',1,'ACTIVE','STATE','{}',now(),now(),CAST(:spec AS jsonb),1000,'RUNNING','')""",
                    model=model,spec=json.dumps(spec))

                async def current_field():
                    return (await execute("""SELECT point_id,field_id FROM integration_model_fields
                        WHERE tenant_id=:tenant AND model_id=:model AND active""",model=model)).one()

                first = await current_field()
                await set_model_publication(session,tenant_id=tenant,model_id=model,field_id=first.field_id,
                                            expected_revision=1,enabled=True)
                doc = deepcopy(draft)
                binding = doc["widgets"][0]["bindings"][0]
                binding["source"] = {"kind":"model_field","model_id":str(model),"field_path":"total"}
                async def publish(revision):
                    await insert_revision(session,revision_id=uuid4(),dashboard_id=dashboard,revision=revision,
                                          document=doc,actor=owner,note="",now=datetime.now(timezone.utc))
                    await execute("UPDATE dashboards SET published_revision=:revision WHERE id=:id",revision=revision)
                await publish(2)
                exact = Grant(installation,"model_field",model,field_path="total",field_id=str(first.field_id))
                model_scope = Scope(frozenset({"dashboards.read","models.read"}),
                                    frozenset({Grant(installation,"dashboard",dashboard),exact}))
                reader.access.revalidate.return_value = replace(app,scope=model_scope)
                assert await reader.metadata(principal,str(dashboard)) is None
                await execute("UPDATE dashboards SET draft_json=CAST(:doc AS jsonb) WHERE id=:id",doc=json.dumps(doc))
                created = await publish_dashboard(session,tenant,owner,dashboard,PublishIn(version=1),"abc-publish")
                stored_doc = (await execute("SELECT draft_json FROM dashboards WHERE id=:id")).scalar_one()
                binding = stored_doc["widgets"][0]["bindings"][0]
                doc = stored_doc
                assert created["published_revision"] == 3
                duplicate = await duplicate_dashboard(session,tenant,owner,dashboard,DuplicateIn(name="Working copy"),"abc-copy")
                edited = await patch_dashboard(session,tenant,owner,UUID(str(duplicate["id"])),
                                                DashboardPatch(version=duplicate["version"],name="Edited copy",document=stored_doc),
                                                "abc-edit")
                copied = await publish_dashboard(session,tenant,owner,UUID(str(duplicate["id"])),
                                                 PublishIn(version=edited["version"]),"abc-republish")
                assert copied["published_revision"] == 1
                assert binding["source"]["point_id"] == str(first.point_id)
                assert binding["source"]["field_id"] == str(first.field_id)
                resolved = await resolve_sources(session, tenant, {}, [binding["source"]], resources={})
                assert resolved[0]["ok"]
                assert (await reader.metadata(principal,str(dashboard))).revision == 3
                assert [item.point_id for item in await reader.sources(principal,str(dashboard))] == [str(first.point_id)]
                reader.access.revalidate.return_value = app
                assert await reader.metadata(principal,str(dashboard)) is None
                spec["root"]["children"][0]["key"] = "renamed"
                await execute("""UPDATE output_groups SET version=2,spec_json=CAST(:spec AS jsonb) WHERE id=:model""",
                              spec=json.dumps(spec),model=model)
                assert (await current_field()).point_id == first.point_id
                await set_model_publication(session,tenant_id=tenant,model_id=model,field_id=first.field_id,
                                            expected_revision=2,enabled=True)
                broad = Scope(model_scope.permissions, frozenset({Grant(installation,"dashboard",dashboard),
                                                                  Grant(installation,"model",model)}))
                reader.access.revalidate.return_value = replace(app,scope=broad)
                assert (await reader.sources(principal,str(dashboard)))[0].point_id == str(first.point_id)
                resolved = await resolve_sources(session,tenant,{},[binding["source"]],resources={})
                assert resolved[0]["ok"] and resolved[0]["field_path"] == "renamed"
                spec["root"]["children"][0]["expr"] = "7"
                await execute("""UPDATE output_groups SET version=3,spec_json=CAST(:spec AS jsonb) WHERE id=:model""",
                              spec=json.dumps(spec),model=model)
                second = await current_field()
                assert second.point_id != first.point_id
                await set_model_publication(session,tenant_id=tenant,model_id=model,field_id=second.field_id,
                                            expected_revision=3,enabled=True)
                broad = Scope(model_scope.permissions,frozenset({Grant(installation,"dashboard",dashboard),
                                                                  Grant(installation,"model",model)}))
                reader.access.revalidate.return_value = replace(app,scope=broad)
                assert await reader.metadata(principal,str(dashboard)) is None
                resolved = await resolve_sources(session, tenant, {}, [binding["source"]], resources={})
                assert not resolved[0]["ok"] and resolved[0]["error"]["code"] == "SOURCE_IDENTITY_CHANGED"
                with pytest.raises(AppError) as changed:
                    await pin_published_fields(session,tenant,doc)
                assert changed.value.status == 409
            await session.rollback()
    finally:
        await engine.dispose()
