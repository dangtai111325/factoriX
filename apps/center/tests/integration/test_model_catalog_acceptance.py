"""Data Model pages, field consumers and archive lifecycle on migrated PostgreSQL."""
import json
import os
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.modules.data_models import model_page


@pytest.mark.asyncio
async def test_thousand_large_models_are_paged_and_filtered_without_emitting_specs_or_bodies():
    tenant = uuid4()
    ids = [uuid4() for _ in range(1000)]
    spec = json.dumps({"version":2,"root":{"type":"object","children":[
        {"type":"field","key":"val","id":"val","mode":"rule","expr":"7","value_type":"float"}]},
        "notes":"private-spec-marker" * 512})
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    try:
        async with AsyncSession(engine) as session:
            await session.execute(text("INSERT INTO tenants(id,code,display_name,created_at) VALUES (:t,:c,'Test',now())"),
                                  {"t":tenant,"c":tenant.hex})
            await session.execute(text("""INSERT INTO output_groups(id,tenant_id,key,display_name,topic_template,projection_policy_json,
                  version,status,kind,emit_policy_json,created_at,updated_at,spec_json,sample_ms,state,description)
                SELECT id,:t,'group_'||n,(CASE WHEN n%2=0 THEN 'Áp suất' ELSE 'Nhiệt độ' END) || ' ' || lpad(n::text,4,'0'),'','{}',1,'ACTIVE',
                       'STATE','{}',now(),now(),CAST(:spec AS jsonb),1000,
                       CASE WHEN n%2=0 THEN 'RUNNING' ELSE 'PAUSED' END,'Test'
                FROM unnest(CAST(:ids AS uuid[])) WITH ORDINALITY AS i(id,n)"""), {"t":tenant,"spec":spec,"ids":ids})
            await session.execute(text("""INSERT INTO model_state(group_id,tenant_id,body_text,sampled_at,error_count,updated_at)
                VALUES (:gid,:tenant,'private-body-marker',now(),0,now())"""), {"gid":ids[0],"tenant":tenant})
            walked = []
            for offset in range(0,1000,50):
                page = await model_page(session,tenant,offset=offset,limit=50)
                assert page["total"] == page["matched"] == 1000 and page["running"] == 500
                assert len(page["items"]) == 50
                assert len(json.dumps(page)) < 35000
                assert "private-" not in json.dumps(page)
                for row in page["items"]:
                    assert "body" not in row and "spec" not in row
                    assert row["field_count"] == 1 and row["ref_count"] == 0
                walked.extend(row["id"] for row in page["items"])
            assert len(set(walked)) == 1000 and set(walked) == set(map(str,ids))
            warm = await model_page(session,tenant,q="Nhiệt",state="PAUSED",offset=1000,limit=50)
            assert warm["matched"] == 500 and warm["offset"] == 450
            assert [item["id"] for item in warm["items"]] == list(map(str,ids[::2][-50:]))
            assert not (await model_page(session,tenant,q="absent"))["items"]
    finally:
        await engine.dispose()

@pytest.mark.asyncio
async def test_field_change_identifies_each_current_consumer_and_rename_preserves_binding():
    from copy import deepcopy
    from factorix.modules.data_model_impact import require_compatible_consumers
    from factorix.platform.errors import AppError
    from factorix.platform.permissions import ADMIN_SYSTEM

    tenant, inst, actor, model, dash = [uuid4() for _ in range(5)]
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    try:
        async with AsyncSession(engine) as session:
            async def run(sql, **params):
                return await session.execute(text(sql),dict(t=tenant,m=model,i=inst,d=dash,actor=actor,**params))
            await run("INSERT INTO tenants(id,code,display_name,created_at) VALUES (:t,:code,'Test',now())",code=tenant.hex)
            inst = (await run("""INSERT INTO installation_profile(singleton_id,installation_id,role,display_name)
                    VALUES (1,:i,'EDGE','test') ON CONFLICT(singleton_id) DO UPDATE SET role=installation_profile.role
                    RETURNING installation_id""")).scalar_one()
            spec = {"version":2,"root":{"type":"object","children":[{"type":"field","id":"stable","key":"speed",
                    "value_type":"float","mode":"rule","expr":"7"}]}}
            await run("""INSERT INTO output_groups(id,tenant_id,key,display_name,topic_template,projection_policy_json,
                        version,status,kind,emit_policy_json,created_at,updated_at,spec_json,sample_ms,state,description)
                        VALUES (:m,:t,'m','Model','','{}',1,'ACTIVE','STATE','{}',now(),now(),CAST(:spec AS jsonb),1000,'RUNNING','')""",
                      spec=json.dumps(spec))
            point = (await run("SELECT point_id FROM integration_model_fields WHERE tenant_id=:t AND model_id=:m AND active")).scalar_one()
            await run("""INSERT INTO alarm_rules(id,tenant_id,origin_id,name,source_kind,source_id,source_label,enabled,revision,spec)
                         VALUES (:id,:t,:i,'Alarm Speed','model_field',:p,'Speed',true,1,'{}')""",id=uuid4(),p=point)
            await run("""INSERT INTO integration_outputs(id,tenant_id,installation_id,name,kind,endpoint,topic,scope_json,point_ids,trigger,interval_ms,state,qos)
                         VALUES (:id,:t,:i,'Op speed','mqtt','mqtts://fixture.invalid','test/output','{}',ARRAY[CAST(:p AS uuid)],'change',1000,'DRAFT',1)""",id=uuid4(),p=point)
            grant = dict(source_kind="model_field",origin_id=str(inst),source_id=str(model),field_id=str(point),field_path="speed")
            await run("""INSERT INTO integration_applications(id,tenant_id,installation_id,name,enabled,scope_revision,scope_json)
                         VALUES (:id,:t,:i,'MES speed',true,1,CAST(:scope AS jsonb))""",id=uuid4(),scope=json.dumps({"grants":[grant]}))
            await run("""INSERT INTO report_templates(id,tenant_id,owner_id,name,revision,spec) VALUES (:id,:t,:actor,'Report speed',1,CAST(:spec AS jsonb))""",
                      id=uuid4(),spec=json.dumps({"blocks":[{"bindings":[{"kind":"model_field","source_id":str(point)}]}]}))
            await run("""INSERT INTO admin_accounts(id,tenant_id,login,email,password_hash,created_at)
                         VALUES (:actor,:t,'fixture','test@example.invalid','unused',now())""")
            doc={"widgets":[{"bindings":[{"source":{"kind":"model_field","model_id":str(model),"field_path":"speed"}}]}]}
            await run("""INSERT INTO dashboards(id,tenant_id,name,owner_admin_id,draft_json,created_at,updated_at)
                         VALUES (:d,:t,'Dashboard speed',:actor,CAST(:doc AS jsonb),now(),now())""",doc=json.dumps(doc))
            renamed = deepcopy(spec)
            renamed["root"]["children"][0]["key"] = "new_name"
            await require_compatible_consumers(session,tenant,model,renamed,frozenset())
            changed = deepcopy(renamed)
            changed["root"]["children"][0]["value_type"] = "string"
            with pytest.raises(AppError) as admin_error:
                await require_compatible_consumers(session,tenant,model,changed,frozenset({ADMIN_SYSTEM}))
            assert admin_error.value.code == "MODEL_FIELD_IN_USE"
            assert {c["kind"] for c in admin_error.value.extra["consumers"]} == {"alarm","report","dashboard","output","application"}
            with pytest.raises(AppError) as limited:
                await require_compatible_consumers(session,tenant,model,changed,frozenset())
            assert limited.value.status == 409 and limited.value.extra == {}
            assert "MES speed" not in limited.value.message
            assert (await run("SELECT version FROM output_groups WHERE id=:m")).scalar_one() == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_model_archive_preserves_history_and_blocks_live_consumers():
    from factorix.modules.data_models import ArchiveIn, archive_model, delete_model
    from factorix.platform.errors import AppError

    tenant, actor, model, output = [uuid4() for _ in range(4)]
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    try:
        async with AsyncSession(engine) as session:
            async def run(sql, **params):
                return await session.execute(text(sql), dict(t=tenant, actor=actor, m=model, o=output, **params))

            await run("INSERT INTO tenants(id,code,display_name,created_at) VALUES (:t,:code,'Test',now())", code=tenant.hex)
            await run("""INSERT INTO admin_accounts(id,tenant_id,login,email,password_hash,created_at)
                         VALUES (:actor,:t,:code,:email,'unused',now())""",
                      code=tenant.hex, email=f"{tenant.hex}@example.invalid")
            inst = (await run("""INSERT INTO installation_profile(singleton_id,installation_id,role,display_name)
                VALUES (1,:i,'EDGE','test') ON CONFLICT(singleton_id) DO UPDATE SET role=installation_profile.role
                RETURNING installation_id""", i=uuid4())).scalar_one()
            spec = {"version": 2, "root": {"type": "object", "children": [
                {"type": "field", "id": "stable", "key": "speed", "value_type": "float", "mode": "rule", "expr": "7"}
            ]}}
            await run("""INSERT INTO output_groups(id,tenant_id,key,display_name,topic_template,projection_policy_json,
                         version,status,kind,emit_policy_json,created_at,updated_at,spec_json,sample_ms,state,description)
                         VALUES (:m,:t,'m','Model','','{}',1,'ACTIVE','STATE','{}',now(),now(),CAST(:spec AS jsonb),
                                 1000,'RUNNING','')""", spec=json.dumps(spec))
            point = (await run("SELECT point_id FROM integration_model_fields WHERE model_id=:m AND active")).scalar_one()

            async def archive(version=1):
                return await archive_model(session, tenant, actor, model, ArchiveIn(version=version), "archive-test")

            with pytest.raises(AppError) as running:
                await archive()
            assert running.value.code == "MODEL_NOT_PAUSED"
            await run("UPDATE output_groups SET state='PAUSED',version=2 WHERE id=:m")
            with pytest.raises(AppError) as stale:
                await archive()
            assert stale.value.code == "VERSION_CONFLICT"
            await run("INSERT INTO model_snapshots(group_id,tenant_id,sampled_at,body_text) VALUES (:m,:t,now(),'{}')")
            await run("""INSERT INTO output_deliveries(id,tenant_id,group_id,event_uid,payload_json,status,created_at)
                         VALUES (:id,:t,:m,'example','{}','QUEUED',now())""", id=uuid4())
            await run("""INSERT INTO integration_outputs(id,tenant_id,installation_id,name,kind,endpoint,topic,
                         scope_json,point_ids,trigger,interval_ms,state,qos)
                         VALUES (:o,:t,:i,'Speed','mqtt','mqtts://fixture.invalid','test/output','{}',
                                 ARRAY[CAST(:p AS uuid)],'change',1000,'PAUSED',1)""", i=inst, p=point)
            await run("""INSERT INTO integration_model_publications(tenant_id,model_id,field_id,schema_revision)
                         VALUES (:t,:m,:p,2)""", p=point)
            with pytest.raises(AppError) as blocked:
                await archive(2)
            assert blocked.value.code == "ARCHIVE_BLOCKED"
            for label in ("Unfinished output deliveries", "Field publications", "Integration outputs"):
                assert label in blocked.value.message
            await run("UPDATE output_deliveries SET status='SENT' WHERE group_id=:m")
            await run("UPDATE integration_outputs SET state='REVOKED' WHERE id=:o")
            await run("DELETE FROM integration_model_publications WHERE model_id=:m")
            with pytest.raises(AppError) as permanent:
                await delete_model(session, tenant, actor, model, "delete-test", version=2)
            assert permanent.value.code == "DELETE_BLOCKED"
            assert await archive(2) == {"id": str(model), "status": "ARCHIVED"}
            stored = await run("SELECT status,version,archived_at IS NOT NULL FROM output_groups WHERE id=:m")
            assert stored.one() == ("ARCHIVED", 3, True)
            assert (await run("SELECT body_text FROM model_snapshots WHERE group_id=:m")).scalar_one() == "{}"
            assert (await run("SELECT status FROM output_deliveries WHERE group_id=:m")).scalar_one() == "SENT"
            assert not (await run("SELECT active FROM integration_model_fields WHERE point_id=:p", p=point)).scalar_one()
            assert (await run("SELECT operation FROM replica_catalog_changes WHERE entity_id=:m")).scalar_one() == "TOMBSTONE"
            await session.rollback()
    finally:
        await engine.dispose()
