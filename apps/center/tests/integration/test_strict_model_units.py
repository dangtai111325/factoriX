"""The 0040 index remains intact while every application reader sees evaluator units."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from apps.center.tests.integration.test_edge_review_integration import _pg, _seed_tenant, _sql
from factorix.application.alarms.sources import catalog
from factorix.application.dashboards.sources import resolve_sources
from factorix.application.data_api.contracts_v1 import LatestBatchRequest
from factorix.application.data_api.model_publication import set_model_publication
from factorix.application.data_api.model_reader import ModelReader
from factorix.application.data_sources import source_page
from factorix.application.integration_access import Application, Grant, Scope
from factorix.application.integration_outputs.service import read_points
from factorix.application.integration_outputs.worker import _payload
from factorix.application.replication.catalog_export import build_catalog_snapshot
from factorix.application.reports import catalog as reports
from factorix.domain import strict_model as sm
from factorix.modules import historian_catalog, historian_recorded, historian_service, historian_sources
from factorix.modules.storage_bindings import StorageBindingService


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit,legacy", [(False, False), (True, False), (False, True)])
async def test_units_across_published_fields_and_local_readers(explicit, legacy):
    tenant, model, node = uuid4(), uuid4(), uuid4()
    units = {"total_production_rate": "units/h", "total_power": "W", "specific_energy_rate": "Wh/unit"}
    strict = {"mode": "multi_edge_summary", "factories": []}
    if legacy:
        units = {"total_production_rate": sm.PRODUCTION_RATE_UNIT, "total_power": sm.POWER_UNIT,
                 "specific_energy_rate": sm.SPECIFIC_ENERGY_UNIT}
    else:
        strict.update(production_unit=units["total_production_rate"], power_unit=units["total_power"],
                      specific_energy_unit=units["specific_energy_rate"])
    leaves = [{"type": "field", "key": key, "id": key, "mode": "calculated", "expr": "0",
               "value_type": "float"} for key in units] if explicit else []
    # Persistence fixture only. The runtime evaluation tests cover actual source mappings separately.
    spec = {"version": 2, "root": {"type": "object", "children": leaves}, "strict": strict}
    async with _pg() as db:
        await _seed_tenant(db, tenant)
        await _sql(db, """INSERT INTO installation_profile(singleton_id,installation_id,role,display_name)
                          VALUES(1,:node,'CENTER','Fixture') ON CONFLICT(singleton_id) DO UPDATE
                          SET installation_id=excluded.installation_id, role=excluded.role""", node=node)
        await _sql(db, """INSERT INTO output_groups(id,tenant_id,key,display_name,topic_template,
                       projection_policy_json,version,status,kind,emit_policy_json,created_at,updated_at,
                       spec_json,sample_ms,state,description)
                       VALUES (:id,:tenant,'summary','Summary','','{}',1,'ACTIVE','STATE','{}',now(),now(),
                               CAST(:spec AS jsonb),1000,'RUNNING','')""",
                   id=model, tenant=tenant, spec=json.dumps(spec))
        raw_sql = """SELECT point_id,field_id,field_path,unit,semantic_signature FROM integration_model_fields
                     WHERE model_id=:id AND tenant_id=:tenant AND active ORDER BY point_id"""
        raw = (await _sql(db, raw_sql, id=model, tenant=tenant)).all()
        assert len(raw) == 3
        if explicit:
            assert all(row.unit is None for row in raw)
        app = Application(uuid4(), tenant, node, "Client", "", True, 1, Scope(
            frozenset({"models.read", "values.read", "history.read"}), frozenset({Grant(node, "model", model)})))
        reader = ModelReader(db, SimpleNamespace(tenant_id=tenant, installation_id=node,
                                                 revalidate=AsyncMock(return_value=app)))
        candidates = await reader.publication_candidates()
        assert {r["field_path"]: r["unit"] for r in candidates} == units
        assert await reader.metadata(object(), str(model)) is None
        for row in raw:
            await set_model_publication(db, tenant_id=tenant, model_id=model, field_id=row.field_id,
                                        expected_revision=1, enabled=True)
        schema = await reader.schema(object(), str(model))
        assert {f.field_path: f.unit for f in schema.fields} == units
        ids = [r.point_id for r in raw]
        targets = await reader.history_targets(object(), ids)
        assert {r["field_path"]: r["unit"] for r in targets.values()} == units
        await _sql(db, """INSERT INTO model_state(group_id,tenant_id,body_text,sampled_at,errors_json,error_count,
                       updated_at,evaluation_id,schema_revision,evaluation_epoch,field_outcomes)
                       VALUES (:model,:tenant,:body,:ts,'[]',0,:ts,:event,1,1,CAST(:quality AS jsonb))""",
                   model=model, tenant=tenant, body=json.dumps(dict.fromkeys(units, 1)),
                   ts=datetime.now(timezone.utc), event=uuid4(),
                   quality=json.dumps({key: {"quality": "GOOD"} for key in units}))
        values = await reader._project_latest(app, LatestBatchRequest(point_ids=[str(x) for x in ids]))
        destination = (await _sql(db, """INSERT INTO integration_outputs
                       (id,tenant_id,installation_id,name,kind,endpoint,scope_json,point_ids,trigger,interval_ms,state,next_read_at)
                       VALUES (gen_random_uuid(),:tenant,:node,'Sample','webhook','https://test.invalid',
                               CAST(:scope AS jsonb),CAST(:ids AS uuid[]),'periodic',1000,'ACTIVE',now())
                       RETURNING id,tenant_id,installation_id,revision,scope_json,point_ids""",
                                  tenant=tenant, node=node, ids=ids, scope=json.dumps(app.scope.to_dict()))).mappings().one()
        current = await read_points(db, dict(destination))
        assert [r.unit for r in current] == [r.unit for r in values.items]
        outbound, _ = _payload(current)
        assert {UUID(x["point_id"]): x["unit"] for x in outbound["items"]} == {
            r.point_id: units[r.field_path] for r in raw}
        alarms = await catalog(db, tenant, node, "CENTER", kind="model_field")
        assert {r["label"]: r["unit"] for r in alarms} == units
        ctx = reports.Access(tenant, uuid4(), node, "CENTER", frozenset())
        rows, _ = await reports.sources(db, ctx, kind="model_field")
        assert {r["field_path"]: r["unit"] for r in rows} == units
        page = await source_page(db, tenant, node, node_label="Local", model=model)
        assert {r["field_path"]: r["unit"] for r in page["items"]} == units
        other = await source_page(db, uuid4(), node, node_label="Other", model=model)
        assert not other["items"]
        refs = [dict(kind="model_field", model_id=str(model), field_path=key) for key in units]
        resolved = await resolve_sources(db, tenant, None, refs)
        assert {r["field_path"]: r["unit"] for r in resolved} == units
        bindable = await StorageBindingService().list_sources(db, tenant, view="models")
        assert {r["field_path"]: r["unit"] for r in bindable["sources"]} == units
        catalog_rows = await historian_catalog.sources_by_machine(db, tenant, kinds={"model_field"})
        assert {f["field_path"]: f["unit"] for g in catalog_rows["items"] for m in g["models"]
                for f in m["fields"]} == units
        series = [historian_sources.SeriesSource("model_field", f"mod:{model}:{key}",
                                                  model_id=model, field_path=key) for key in units]
        await historian_service._enrich_sources(db, tenant, series)
        assert {s.field_path: s.unit for s in series} == units
        obj = uuid4()
        await _sql(db, """INSERT INTO storage_objects(id,tenant_id,object_type,physical_db,physical_name,parent_name,
                       display_name,description,status,schema_json,tags_json,recording_json,binding_revision,
                       revision,created_at,updated_at)
                       VALUES (:obj,:tid,'subtable','test_db','measurements','samples','Recorded','','ACTIVE',
                               '{}','{}','{}',1,1,now(),now())""", obj=obj, tid=tenant)
        path = "specific_energy_rate"
        await _sql(db, """INSERT INTO storage_bindings(id,tenant_id,subtable_id,physical_db,physical_subtable,
                       canonical_source_id,source_kind,target_column,model_id,model_field_path,status)
                       VALUES (gen_random_uuid(),:tid,:obj,'test_db','measurements',:canonical,
                               'model_field','ratio',:model,:path,'ACTIVE')""",
                   tid=tenant, obj=obj, model=model, path=path, canonical=f"mod:{model}:{path}")
        columns = await historian_recorded.subtable_column_units(db, tenant, "test_db", "measurements", None)
        assert columns == {"ratio": units[path]}
        assert [r["unit"] for r in await historian_recorded._rows(db, tenant)] == [units[path]]
        snapshot = await build_catalog_snapshot(db, tenant_id=tenant, origin_installation_id=node,
                                                export_scope={"mode": "ALL", "denied_field_paths": ["total_power"]})
        shared = [m for chunk in snapshot["chunks"] for m in chunk["payload"]["models"]]
        allowed = {key: value for key, value in units.items() if key != "total_power"} if explicit else {}
        assert len(shared) == 1
        assert {f["path"]: f["unit"] for f in shared[0]["fields"]} == allowed
        assert (await _sql(db, raw_sql, id=model, tenant=tenant)).all() == raw
