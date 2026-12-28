"""Read-only restructuring preview follows the selected subtree and tenant policy."""

from uuid import uuid4

import pytest

from apps.center.tests.integration.test_edge_review_integration import _pg, _seed_tenant, _sql
from factorix.modules.resources import factory_restructure_impact


@pytest.mark.asyncio
async def test_preview_accepts_nested_branches_and_checks_promotion_against_policy():
    tenant, relation, site = uuid4(), uuid4(), uuid4()
    types = {kind: uuid4() for kind in ("enterprise", "area", "plant", "workshop", "cell", "machine")}
    async with _pg() as db:
        await _seed_tenant(db, tenant)
        await _sql(db, "UPDATE tenants SET hierarchy_mode='strict' WHERE id=:tid", tid=tenant)
        await _sql(db, """INSERT INTO sites (id,tenant_id,code,name,created_at)
                          VALUES (:site,:tid,'scope','Scope',now())""", site=site, tid=tenant)
        await _sql(db, """INSERT INTO relation_types (id,tenant_id,code,inverse_label,
                             from_categories,to_categories,acyclic,temporal)
                          VALUES (:id,:tid,'CONTAINS','Parent','[]','[]',true,false)""", id=relation, tid=tenant)
        for key, type_id in types.items():
            await _sql(db, """INSERT INTO resource_types (id,tenant_id,key,name,category)
                              VALUES (:id,:tid,:key,:key,'ASSET')""", id=type_id, tid=tenant, key=key)
        await _sql(db, """INSERT INTO type_adjacency (tenant_id,relation_code,parent_type_key,child_type_key)
                          VALUES (:tid,'CONTAINS','plant','workshop'), (:tid,'CONTAINS','workshop','cell'),
                                 (:tid,'CONTAINS','cell','machine')""", tid=tenant)
        paths = {}

        async def add(parent, kind):
            rid, code = uuid4(), uuid4().hex[:8]
            paths[rid] = f"{paths[parent]}/{code}" if parent else code
            await _sql(db, """INSERT INTO resources (id,tenant_id,site_id,type_id,parent_id,path_code,
                                   code,name,created_at,updated_at)
                              VALUES (:id,:tid,:site,:type,:parent,:path,:code,:code,now(),now())""",
                       id=rid, tid=tenant, site=site, type=types[kind], parent=parent, path=paths[rid], code=code)
            if parent:
                await _sql(db, """INSERT INTO resource_relations (id,tenant_id,from_id,to_id,relation_type_id,
                                       valid_from,revision,created_at)
                                  VALUES (gen_random_uuid(),:tid,:parent,:id,:rel,now(),1,now())""",
                           tid=tenant, parent=parent, id=rid, rel=relation)
            return rid

        root = await add(None, "enterprise")
        group = await add(root, "area")
        branch = await add(group, "plant")
        owner = await add(branch, "workshop")
        cell = await add(owner, "cell")
        machine = await add(cell, "machine")
        blocked = await factory_restructure_impact(db, tenant, branch)
        assert not blocked["can_apply"] and blocked["cells"][0]["strict_violations"]
        await _sql(db, """INSERT INTO type_adjacency (tenant_id,relation_code,parent_type_key,child_type_key)
                          VALUES (:tid,'CONTAINS','workshop','machine')""", tid=tenant)
        preview = await factory_restructure_impact(db, tenant, branch)
        assert preview["can_apply"] and not preview["blockers"]
        assert blocked["inventory_digest"] != preview["inventory_digest"]
        assert preview["enterprise_id"] == str(root) and preview["target"] == paths[branch]
        assert preview["machine_ids"] == [str(machine)] and preview["cell_ids"] == [str(cell)]
        assert not ({"resources", "signals", "bindings"} & preview.keys())
        for _ in range(3):
            sibling = await add(group, "plant")
            await add(await add(sibling, "workshop"), "cell")
        assert await factory_restructure_impact(db, tenant, branch) == preview
        assert (await _sql(db, "SELECT parent_id FROM resources WHERE id=:id", id=machine)).scalar_one() == cell
