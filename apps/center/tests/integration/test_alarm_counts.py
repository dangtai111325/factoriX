"""K02/K03/K08: count incidents independently of grouped presentation and pages."""
import os
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.application.alarms import service, views
from factorix.application.alarms.contracts import RuleDraft, Sample


@pytest.mark.asyncio
async def test_grouped_levels_and_counts_preserve_individual_incidents():
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    tenant, node, asset, typ, signal, actor, worker, cause = [uuid4() for _ in range(8)]
    try:
        async with AsyncSession(engine) as session:
            async def sql(query, **params):
                return await session.execute(text(query), params)

            await sql("INSERT INTO tenants(id,code,display_name,created_at) VALUES(:id,:code,'Synthetic',now())",
                      id=tenant, code=tenant.hex[:10])
            await sql("""INSERT INTO installation_profile(singleton_id,installation_id,role,display_name)
                VALUES(1,:node,'EDGE','Test') ON CONFLICT(singleton_id) DO UPDATE SET installation_id=excluded.installation_id,role='EDGE'""", node=node)
            await sql("INSERT INTO resource_types(id,tenant_id,key,name,category) VALUES(:id,:tenant,'machine','Machine','ASSET')", id=typ, tenant=tenant)
            await sql("INSERT INTO resources(id,tenant_id,type_id,code,name,created_at,updated_at) VALUES(:id,:tenant,:typ,'K','Equipment',now(),now())", id=asset, tenant=tenant, typ=typ)
            await sql("""INSERT INTO signal_definitions(id,tenant_id,resource_id,key,display_name,data_type,category,status,version,created_at,updated_at)
                VALUES(:id,:tenant,:asset,'t','Temperature','float64','COLLECTED','ACTIVE',1,now(),now())""", id=signal, tenant=tenant, asset=asset)
            for name, condition, threshold, severity, group, shared in [
                ("High", "HIGH", 1500, "HIGH", "temperature", cause),
                ("High high", "HIGH_HIGH", 1600, "HIGH", "temperature", cause),
                ("Independent", "HIGH", 1500, "LOW", "", None),
                ("Critical independent", "HIGH", 1500, "CRITICAL", "", cause),
            ]:
                draft = RuleDraft(name=name, source_kind="signal", source_id=signal, condition=condition,
                                  threshold=threshold, severity=severity, group=group, group_mode="HIGHEST", enabled=True)
                rule = await service.save_rule(session, tenant, actor, draft)
                row = await service.rule_record(session, tenant, rule["id"], lock=True)
                await service.process_rule(session, row, Sample(at=datetime.now(timezone.utc), value=1610,
                    quality="GOOD", freshness="FRESH", cause_id=shared), 1, worker)
            counts = await views.counts(session, tenant)
            assert counts == {"active": 4, "needs_action": 4, "groups": 3}
            active = await views.incidents(session, views.args(tenant, state="active"))
            assert len(active["items"]) == 3
            all_levels = await views.incidents(session, views.args(tenant, state="active"), show_all_levels=True)
            assert len(all_levels["items"]) == 4
            assert len((await views.timeline(session, tenant))["items"]) == 4
            assert all(row["group_size"] == 1 for row in all_levels["items"] if row["severity"] == "CRITICAL")
            related = await views.incidents(session, views.args(tenant, origin_id=node, cause_id=cause),
                                            show_all_levels=True)
            assert len(related["items"]) == 2
            assert all(row["severity"] != "CRITICAL" for row in related["items"])
            first_page = await views.incidents(session, views.args(tenant, state="needs_action"), limit=1)
            assert len(first_page["items"]) == 1 and first_page["next_cursor"]
            assert (await views.counts(session, tenant))["needs_action"] == 4
            item = first_page["items"][0]
            await service.ack(session, tenant, actor, item["id"], "Checked", item["revision"])
            assert (await views.counts(session, tenant)) == {"active": 4, "needs_action": 3, "groups": 3}
    finally:
        await engine.dispose()
