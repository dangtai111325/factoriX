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


@pytest.mark.asyncio
async def test_published_standalone_model_transfers_only_exact_field_and_current_generation():
    from factorix.application.data_api.model_history import model_snapshot_points
    from factorix.application.replication.external_export import install_export_snapshot, list_owner_grants, set_owner_grant
    from factorix.application.replication.model_export import mark_model_fields
    from factorix.application.replication.model_evaluations import outgoing, receive
    from factorix.modules.models_engine import write_samples
    from factorix.platform.errors import AppError
    from datetime import timedelta

    p={k:uuid4() for k in ("edge","center","edge_tenant","tenant","outbound","inbound","fleet","model","mapped","evaluation")}
    engine=create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    try:
        async with AsyncSession(engine) as session:
            async def sql(statement,**keys):
                return await session.execute(text(statement),{**p,**keys})

            for tid in (p["tenant"],p["edge_tenant"]):
                await sql("INSERT INTO tenants(id,code,display_name,created_at) VALUES (:id,:code,'Synthetic',now())",
                          id=tid,code=tid.hex[:12])
            await sql("""INSERT INTO installation_profile(singleton_id,installation_id,role,display_name)
                       VALUES(1,:edge,'EDGE','Synthetic') ON CONFLICT(singleton_id) DO UPDATE
                       SET installation_id=excluded.installation_id,role=excluded.role""")
            await sql("""INSERT INTO peer_trust(id,tenant_id,direction,peer_installation_id,peer_tenant_id,peer_role,
                peer_label,peer_endpoint,peer_tls_fingerprint,credential_id,state)
                VALUES(:outbound,:edge_tenant,'EDGE_TO_CENTER',:center,:tenant,'CENTER','Center','https://fixture.invalid',
                       'fixture',:credential,'ACTIVE')""",credential=uuid4())
            spec={"version":2,"root":{"type":"object","children":[{"key":key,"type":"field","id":key,
                  "value_type":"number","mode":"rule","expr":"1","unit":"Wh/unit"} for key in ("public","private")]}}
            await sql("""INSERT INTO output_groups(id,tenant_id,key,display_name,topic_template,projection_policy_json,
                version,status,kind,emit_policy_json,created_at,updated_at,spec_json,sample_ms,state,description)
                VALUES(:model,:edge_tenant,'m','Shared Model','','{}',1,'ACTIVE','STATE','{}',now(),now(),
                       CAST(:spec AS jsonb),1000,'RUNNING','')""",spec=json.dumps(spec))
            fid=(await sql("SELECT field_id FROM integration_model_fields WHERE model_id=:model AND field_path='public'")).scalar_one()
            await set_model_publication(session,tenant_id=p["edge_tenant"],model_id=p["model"],field_id=fid,
                                        expected_revision=1,enabled=True)
            candidates=await list_owner_grants(session,tenant_id=p["edge_tenant"],kind="model_field",q="shared")
            assert len(candidates)==1 and candidates[0]["model_field_id"]==str(fid) and not candidates[0]["enabled"]
            decision=await set_owner_grant(session,tenant_id=p["edge_tenant"],model_field_id=fid,enabled=True,
                expected_peer_installation_id=p["center"],expected_origin_epoch=1,expected_policy_revision=1,
                expected_schema_revision=1)
            rev=decision["catalog_revision"]
            source={"origin_id":str(p["model"]),"status":"ACTIVE","revision":1,"fields":[{"path":"public"},{"path":"private"}]}
            await mark_model_fields(session,p["edge_tenant"],p["edge"],p["outbound"],rev,[source],[],[])
            assert str(fid)==source["fields"][0]["field_id"] and "external_export" not in source["fields"][1]
            assert source["fields"][0]["unit"] == "Wh/unit"
            private_id=(await sql("SELECT field_id FROM integration_model_fields WHERE model_id=:model AND field_path='private'")).scalar_one()
            assert source["fields"][1]["field_id"] == str(private_id)
            from factorix.application.replication.model_export import declarations
            assert [entry["origin_id"] for entry in declarations([source])] == [str(fid)]
            ts=datetime.now(timezone.utc)-timedelta(milliseconds=10)
            body='{"public":0,"private":12345}'
            await write_samples(session,[dict(tenant_id=p["edge_tenant"],group_id=p["model"],sampled_at=ts,
                body=body,errors_json="[]",error_count=0,evaluation_id=p["evaluation"],model_revision=1,
                evaluation_epoch=1,field_outcomes={"public":{"quality":"GOOD"},"private":{"quality":"GOOD"}})])
            provider=SimpleNamespace(snapshots_at=AsyncMock(return_value=[SimpleNamespace(
                group_id=p["model"],data_epoch=1,sampled_at=ts,body=body)]))
            start=ts-timedelta(seconds=2)
            target={"model_id":p["model"],"replica":False,"schema_revision":1,"field_path":"public","epoch":1,"valid_from":start,"unit":None}
            history=await model_snapshot_points(provider,p["edge_tenant"],target,start,ts+timedelta(seconds=1),2,session=session)
            assert len(history)==1 and history[0].value==0 and history[0].id==str(p["evaluation"])
            provider.snapshots_at.return_value[0].body="{}"
            with pytest.raises(AppError):
                await model_snapshot_points(provider,p["edge_tenant"],target,start,ts+timedelta(seconds=1),2,session=session)
            proof={"epoch":1,"scope_revision":1,"policy_revision":1,"revision":rev}
            frame,_=await outgoing(session,p["edge_tenant"],{"id":p["outbound"],"key_version":1},proof,None)
            assert len(frame.fields)==1 and frame.fields[0].value==0 and "12345" not in frame.model_dump_json()
            # An Edge may approve use of a private input for one Center aggregate, independently
            # of whether any external app is allowed to read that input itself.
            from factorix.application.replication.model_result_consent import annotate,list_consents,set_consent
            p.update({k:uuid4() for k in ("raw","map_raw","resource","map_resource","rt","target")})
            await sql("INSERT INTO resource_types(id,tenant_id,key,name,category) VALUES(:rt,:edge_tenant,'m','Machine','ASSET')")
            await sql("INSERT INTO resources(id,tenant_id,type_id,code,name,created_at,updated_at) VALUES(:resource,:edge_tenant,:rt,'s','Machine',now(),now())")
            await sql("""INSERT INTO signal_definitions(id,tenant_id,resource_id,key,display_name,data_type,category,status,version,created_at,updated_at)
                VALUES(:raw,:edge_tenant,:resource,'p','Power','float64','COLLECTED','ACTIVE',1,now(),now())""")
            strict_spec={"version":2,"root":{"type":"object","children":[]},"strict":{"mode":"multi_edge_summary",
                         "power_unit":"kW","factories":[{"power_signal_id":str(p["map_raw"])}]}}
            await sql("""INSERT INTO output_groups(id,tenant_id,key,display_name,topic_template,projection_policy_json,version,status,kind,
                emit_policy_json,created_at,updated_at,spec_json,sample_ms,state,description)
                VALUES(:target,:tenant,'kpi','Group KPI','','{}',1,'ACTIVE','STATE','{}',now(),now(),
                       CAST(:spec AS jsonb),1000,'RUNNING','')""",spec=json.dumps(strict_spec))
            await sql("""INSERT INTO model_refs(tenant_id,model_id,ref_kind,ref_id) VALUES(:tenant,:target,'signal',:map_raw)""")
            result_field=(await sql("SELECT field_id FROM integration_model_fields WHERE model_id=:target AND field_path='total_power'")).scalar_one()
            binding=dict(source_kind="signal",source_id=p["raw"],model_id=p["target"],field_id=result_field,schema_revision=1,
                         expected_peer_installation_id=p["center"],expected_origin_epoch=1,expected_policy_revision=1)
            saved=await set_consent(session,p["edge_tenant"],enabled=True,**binding)
            assert (await set_consent(session,p["edge_tenant"],enabled=True,**binding))["catalog_revision"] is None
            assert (await list_consents(session,p["edge_tenant"]))[0][0]["id"]==saved["id"]
            rev=saved["catalog_revision"]
            raw={"origin_id":str(p["raw"]),"status":"ACTIVE"}
            await annotate(session,p["edge_tenant"],p["edge"],p["outbound"],rev,[raw],[])
            assert raw.get("external_export") is None and raw["model_result_consents"][0]["id"]==str(saved["id"])
            proof["revision"]=rev
            frame=frame.model_copy(update={"catalog_revision":rev})
            await sql("UPDATE installation_profile SET installation_id=:center,role='CENTER' WHERE singleton_id=1")
            await sql("""INSERT INTO fleet_installations(id,tenant_id,origin_installation_id,origin_tenant_id,label,
                peer_endpoint,tls_fingerprint,enrollment_state,link_status,last_seen_at)
                VALUES(:fleet,:tenant,:edge,:edge_tenant,'Edge','https://fixture.invalid','fixture','CONFIRMED','ONLINE',now())""")
            await sql("""INSERT INTO peer_trust(id,tenant_id,fleet_installation_id,direction,peer_installation_id,peer_tenant_id,peer_role,
                peer_label,peer_endpoint,peer_tls_fingerprint,credential_id,state) VALUES(:inbound,:tenant,:fleet,'CENTER_TO_EDGE',
                :edge,:edge_tenant,'EDGE','Edge','https://fixture.invalid','fixture',:credential,'ACTIVE')""",credential=uuid4())
            await sql("""INSERT INTO replica_origin_epochs(tenant_id,origin_installation_id,origin_tenant_id,current_epoch)
                       VALUES(:tenant,:edge,:edge_tenant,1)""")
            await sql("""INSERT INTO replica_catalog_state(tenant_id,origin_installation_id,origin_tenant_id,scope_revision,applied_revision)
                       VALUES(:tenant,:edge,:edge_tenant,1,:rev)""",rev=rev)
            await sql("""INSERT INTO replica_identity_map(id,tenant_id,origin_installation_id,origin_tenant_id,kind,origin_id,center_id)
                       VALUES (:id,:tenant,:edge,:edge_tenant,'model',:model,:mapped)""",id=uuid4())
            await sql("""INSERT INTO replica_models(center_id,tenant_id,origin_installation_id,origin_id,name,revision,fields_json)
                       VALUES(:mapped,:tenant,:edge,:model,'Shared Model',1,CAST(:fields AS jsonb))""",fields=json.dumps(source["fields"]))
            peer={"tenant_id":p["tenant"],"origin_installation_id":p["edge"],"origin_tenant_id":p["edge_tenant"],
                  "peer_trust_id":p["inbound"],"key_version":1}
            for kind,source_id,mapped_id in (("signal",p["raw"],p["map_raw"]),("resource",p["resource"],p["map_resource"])):
                await sql("""INSERT INTO replica_identity_map(id,tenant_id,origin_installation_id,origin_tenant_id,kind,origin_id,center_id)
                    VALUES (:id,:tenant,:edge,:edge_tenant,:kind,:source,:mapped_id)""",id=uuid4(),kind=kind,source=source_id,mapped_id=mapped_id)
            await sql("""INSERT INTO replica_resources(center_id,tenant_id,origin_installation_id,origin_id,code,name,type_key)
                VALUES(:map_resource,:tenant,:edge,:resource,'s','Machine','m')""")
            await sql("""INSERT INTO replica_signals(center_id,tenant_id,origin_installation_id,origin_id,mapped_resource_id,
                key,display_name,data_type) VALUES(:map_raw,:tenant,:edge,:raw,:map_resource,'p','Power','float64')""")
            await install_export_snapshot(session,peer=peer,tenant=p["tenant"],origin=p["edge"],otid=p["edge_tenant"],
                                          revision=rev,scope_revision=1,signals=[raw],models=[source])
            status={"clock_bound":{"error_ms":10,"server":ts.isoformat()},"external_export":{
                **proof,"version":1,"trust_id":str(p["inbound"]),"key_version":1}}
            await sql("UPDATE fleet_installations SET health_summary_json=CAST(:health AS jsonb) WHERE id=:fleet",health=json.dumps(status))
            await receive(session,peer,frame)
            from factorix.application.data_sources import source_page, preview_readings
            operator_rows=(await source_page(session,p["tenant"],p["center"],node_label="Center",model=p["mapped"]))["items"]
            assert {r["field_path"] for r in operator_rows}=={"public","private"}
            assert {r["unit"] for r in operator_rows} == {"Wh/unit"}
            from factorix.application.replication.adapters import _extract_model_leaves
            assert {leaf["unit"] for leaf in _extract_model_leaves({"fields_json": source["fields"]})} == {"Wh/unit"}
            readings=await preview_readings(session,p["tenant"],operator_rows,installation=p["center"])
            by_path={r["field_path"]:readings[r["point_id"]] for r in operator_rows}
            assert by_path["public"]["value"]==0 and by_path["public"]["evaluation_id"]==p["evaluation"]
            assert by_path["private"]["value"] is None and by_path["private"]["reason"]=="EVALUATION_REVISION_UNVERIFIED"
            grant=Grant(p["edge"],"model",p["model"],origin_tenant_id=p["edge_tenant"],origin_epoch=1)
            app=Application(uuid4(),p["tenant"],p["center"],"Synthetic","",True,1,
                            Scope(frozenset({"models.read","values.read"}),frozenset({grant})))
            reader=ModelReader(session,SimpleNamespace(tenant_id=p["tenant"],installation_id=p["center"],
                                                       revalidate=AsyncMock(return_value=app)))
            candidates=await reader.grant_candidates(kind="model_field")
            assert len(candidates)==1 and candidates[0]["point_id"]!=str(fid)
            shared = await reader.schema(object(), str(p["mapped"]))
            assert [(f.field_path, f.unit) for f in shared.fields] == [("public", "Wh/unit")]
            result=await reader.latest(object(),str(p["mapped"]))
            assert result and result.status=="VALID" and result.data=={"public":0}
            assert result.evaluation_id==str(p["evaluation"])
            await sql("UPDATE fleet_installations SET health_summary_json=health_summary_json-'clock_bound' WHERE id=:fleet")
            assert (await reader.latest(object(),str(p["mapped"]))).status=="STALE"
            await set_model_publication(session,tenant_id=p["tenant"],model_id=p["target"],field_id=result_field,
                                        expected_revision=1,enabled=True,allow_aggregate_only=True)
            await write_samples(session,[dict(tenant_id=p["tenant"],group_id=p["target"],sampled_at=ts,
                body='{"total_power":9700,"inputs":["hidden"],"coverage":"2/2"}',errors_json="[]",error_count=0,
                evaluation_id=uuid4(),model_revision=1,evaluation_epoch=1,field_outcomes={"total_power":{"quality":"GOOD"}})])
            result_grant=Grant(p["center"],"model_field",p["target"],field_id=str(result_field),field_path="total_power")
            from dataclasses import replace
            consumer=replace(app,scope=Scope(frozenset({"values.read"}),frozenset({result_grant})))
            reader.access.revalidate.return_value=consumer
            public=await reader.latest(object(),str(p["target"]))
            assert public is not None and public.data=={"total_power":9700} and public.coverage is None and "hidden" not in public.model_dump_json()
            # Raw owner consent was never given. Removing only this exact derived approval must deny C immediately.
            await sql("DELETE FROM replica_external_export_grants WHERE tenant_id=:tenant AND source_kind='model_result'")
            assert await reader.latest(object(),str(p["target"])) is None
            reader.access.revalidate.return_value=app
            await sql("DELETE FROM replica_external_export_grants WHERE tenant_id=:tenant")
            assert await reader.latest(object(),str(p["mapped"])) is None
            await receive(session,peer,frame)
            assert await reader.latest(object(),str(p["mapped"])) is None
            await session.rollback()
    finally:
        await engine.dispose()
