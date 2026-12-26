"""Verify persisted identity and published evaluations on a migrated disposable PostgreSQL installation."""
import json
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession,create_async_engine

from factorix.application.data_api.model_publication import set_model_publication
from factorix.application.data_api.model_reader import ModelReader
from factorix.application.integration_access import Application,Grant,Scope


@pytest.mark.asyncio
async def test_field_identity_and_evaluation_survive_rename_but_not_replacement():
    tenant,model,instance=uuid4(),uuid4(),uuid4()
    engine=create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    try:
        async with AsyncSession(engine) as session:
            async def sql(stmt,**params):
                return await session.execute(text(stmt),{"tenant":tenant,"model":model,**params})
            await sql("INSERT INTO tenants (id,code,display_name,created_at) VALUES (:tenant,:code,'Test',now())",
                      code=tenant.hex[:12])
            def spec(key,uid="existing",value=0):
                return {"version":2,"root":{"type":"object","children":[
                    {"type":"field","key":key,"id":uid,"value_type":"number","mode":"rule","expr":str(value)}]}}
            await sql("""INSERT INTO output_groups (id,tenant_id,resource_id,key,display_name,topic_template,
                projection_policy_json,version,status,kind,emit_policy_json,created_at,updated_at,spec_json,sample_ms,state,description)
                VALUES (:model,:tenant,NULL,'m','Output','', '{}'::jsonb,1,'ACTIVE','STATE','{}'::jsonb,
                        now(),now(),CAST(:spec AS jsonb),1000,'RUNNING','')""",spec=json.dumps(spec("old")))
            async def fields():
                return (await sql("SELECT point_id,field_path FROM integration_model_fields WHERE tenant_id=:tenant AND active")).all()
            first=(await fields())[0]
            await sql("UPDATE output_groups SET version=2,spec_json=CAST(:spec AS jsonb) WHERE id=:model",spec=json.dumps(spec("new")))
            assert await fields() == [(first.point_id,"new")]
            model_grant=Grant(instance,"model",model)
            app=Application(uuid4(),tenant,instance,"App","",True,1,
                            Scope(frozenset({"models.read","values.read","history.read"}),frozenset({model_grant})))
            reader=ModelReader(session,SimpleNamespace(tenant_id=tenant,installation_id=instance,
                                                       revalidate=AsyncMock(return_value=app)))
            assert await reader.metadata(object(),str(model)) is None
            await set_model_publication(session,tenant_id=tenant,model_id=model,field_id=first.point_id,
                                        expected_revision=2,enabled=True)
            assert (await reader.metadata(object(),str(model))).revision == 2
            assert (await reader.latest(object(),str(model))).status == "NO_DATA"
            epoch=1
            evaluation=uuid4()
            now=datetime.now(timezone.utc)
            await sql("""INSERT INTO model_state(group_id,tenant_id,body_text,sampled_at,errors_json,error_count,
                        updated_at,evaluation_id,schema_revision,evaluation_epoch,field_outcomes)
                       VALUES (:model,:tenant,:body,:ts,'[]'::jsonb,0,:ts,:ev,2,:epoch,CAST(:outcome AS jsonb))""",
                      body=json.dumps({"new":0,"private":"hidden"}),ts=now,ev=evaluation,epoch=epoch,
                      outcome=json.dumps({"new":{"quality":"GOOD"}}))
            result=await reader.latest(object(),str(model))
            assert result.evaluation_id == str(evaluation) and result.data == {"new":0}
            assert result.status == "VALID"
            await sql("UPDATE model_state SET body_text=:body WHERE group_id=:model",body='{"new":1}')
            assert (await reader.latest(object(),str(model))).status == "NO_DATA"
            await sql("UPDATE output_groups SET version=3,spec_json=CAST(:spec AS jsonb) WHERE id=:model",
                      spec=json.dumps(spec("new",value=9)))
            replaced=(await fields())[0]
            assert replaced.point_id != first.point_id
            assert await reader.metadata(object(),str(model)) is None
            await sql("UPDATE output_groups SET version=4,spec_json=CAST(:spec AS jsonb) WHERE id=:model",
                      spec=json.dumps({"root":{"type":"object","children":[]}}))
            await sql("UPDATE output_groups SET version=5,spec_json=CAST(:spec AS jsonb) WHERE id=:model",
                      spec=json.dumps(spec("new",value=9)))
            assert (await fields())[0].point_id not in {first.point_id,replaced.point_id}
            await session.rollback()
    finally:
        await engine.dispose()
