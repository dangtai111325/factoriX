"""Atomic Add Data transaction on migrated PostgreSQL. Only uses isolated test IDs."""

import asyncio
import os
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from factorix.application.collector.collection_start import CollectionStart, collection_receipt, start_collection_group
from factorix.platform.errors import AppError


@pytest.mark.asyncio
async def test_group_rollback_new_and_existing_jobs_and_duplicate_submit_after_lost_reply():
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    session = async_sessionmaker(engine)
    tenant, actor, site, machine_type, connection, job = (uuid4() for _ in range(6))
    resources = [uuid4() for _ in range(3)]
    ids = {"tenant": tenant, "site": site, "machine_type": machine_type,
           "connection": connection, "job": job, "code": "s" + tenant.hex[:12]}

    async def submit(body):
        async with session.begin() as db:
            return await start_collection_group(db, tenant, actor, CollectionStart.model_validate(body), "fixture")

    async def state():
        async with session.begin() as db:
            row = await db.execute(text("""
                SELECT j.interval_ms, j.version,
                  (SELECT count(*) FROM acquisition_jobs WHERE connection_id=:connection),
                  (SELECT count(*) FROM signal_definitions WHERE tenant_id=:tenant),
                  (SELECT count(*) FROM source_fields WHERE acquisition_job_id=:job),
                  (SELECT count(*) FROM replica_catalog_changes WHERE tenant_id=:tenant),
                  (SELECT count(*) FROM audit_events WHERE tenant_id=:tenant AND event_type='COLLECTION_STARTED')
                FROM acquisition_jobs j WHERE j.id=:job
            """), ids)
            return tuple(row.one())

    try:
        async with session.begin() as db:
            for statement in [
                """INSERT INTO tenants(id,code,display_name,status,created_at)
                   VALUES (:tenant,:code,'Test','ACTIVE',now())""",
                """INSERT INTO sites(id,tenant_id,code,name,timezone,created_at)
                   VALUES (:site,:tenant,'site','Test','UTC',now())""",
                """INSERT INTO resource_types(id,tenant_id,key,name,category,schema_json,is_system,revision)
                   VALUES (:machine_type,:tenant,'machine','Machine','ASSET','{}',true,1)""",
                """INSERT INTO connections(id,tenant_id,site_id,edge_id,protocol,name,endpoint_redacted,config_json,status,created_at,updated_at)
                   VALUES (:connection,:tenant,:site,NULL,'opcua','fixture','fixture','{}','ACTIVE',now(),now())""",
                """INSERT INTO acquisition_jobs(id,connection_id,mode,interval_ms,timeout_ms,enabled)
                   VALUES (:job,:connection,'POLL',3000,3000,true)""",
            ]:
                await db.execute(text(statement), ids)
            for i, resource in enumerate(resources):
                await db.execute(text("""
                    INSERT INTO resources(id,tenant_id,site_id,type_id,code,name,status,version,created_at,updated_at)
                    VALUES (:resource,:tenant,:site,:machine_type,:machine,:machine,'ACTIVE',1,now(),now())
                """), {**ids, "resource": resource, "machine": f"M{i}"})

        body = {
            "request_id": str(uuid4()), "connection_id": connection, "connection_version": 1,
            "job_id": job, "job_version": 1, "mode": "POLL", "name": "Default Job",
            "interval_ms": 5000, "timeout_ms": 3000,
            "targets": [{
                "resource_id": str(resource),
                "items": [{"key": "rpm", "name": "RPM", "data_type": "float64", "unit": "rpm", "expected_interval_ms": 5000,
                           "source_field": {"address_kind": "opcua_node", "address": {"node_id": f"i={100 + i}"}}}],
            } for i, resource in enumerate(resources)],
        }
        # Last machine fails after the first two have already been written inside the transaction.
        body["targets"][-1]["items"] *= 2
        for broken in (body, {**body, "job_id": None, "job_version": None, "name": "New Job"}):
            with pytest.raises(AppError) as failed:
                await submit(broken)
            assert failed.value.code == "BULK_REJECTED"
            assert failed.value.field_errors[0]["path"] == "targets[2].items[1].key"
            assert await state() == (3000, 1, 1, 0, 0, 0, 0)
        body["targets"][-1]["items"].pop()
        first, second = await asyncio.gather(submit(body), submit(body))
        assert {first["replayed"], second["replayed"]} == {False, True}
        assert first["job_id"] == second["job_id"] == str(job)
        assert first["counts"] == [1, 1, 1]
        # Retry after commit when the HTTP response was lost. The caller still has job version 1.
        async with session.begin() as db:
            receipt = await collection_receipt(db, tenant, actor, UUID(body["request_id"]))
            assert receipt["job_id"] == str(job) and receipt["counts"] == [1, 1, 1]
            assert "digest" not in receipt
            for wrong_tenant, wrong_actor in [(uuid4(), actor), (tenant, uuid4())]:
                with pytest.raises(AppError) as missing:
                    await collection_receipt(db, wrong_tenant, wrong_actor, UUID(body["request_id"]))
                assert missing.value.status == 404
        assert (await submit(body))["replayed"] is True
        with pytest.raises(AppError) as changed:
            await submit({**body, "interval_ms": 7000})
        assert changed.value.code == "COLLECTION_ALREADY_COMMITTED"
        with pytest.raises(AppError) as stale:
            await submit({**body, "request_id": str(uuid4())})
        assert stale.value.code == "VERSION_CONFLICT"
        assert await state() == (5000, 2, 1, 3, 3, 3, 1)

        new = {**body, "request_id": str(uuid4()), "job_id": None, "job_version": None, "name": "Another Job"}
        for target in new["targets"]:
            target["items"][0]["key"] = "rpm_again"
        result = await submit(new)
        assert result["job_id"] != str(job) and not result["replayed"]
        assert (await submit(new))["job_id"] == result["job_id"]
        assert await state() == (5000, 2, 2, 6, 3, 6, 2)
        await _verify_binding_view(session, ids, resources[0], actor)
    finally:
        await engine.dispose()


async def _verify_binding_view(session, ids, resource_id, actor):
    """The first Job already owns three active fields. Bring the fixture to 225 of 423."""
    from factorix.transport.http.routers.connections import connection_jobs

    tenant, job, connection = ids["tenant"], ids["job"], ids["connection"]
    principal = {"tenant_id": tenant, "admin_id": actor}
    async with session.begin() as db:
        await db.execute(text("""
            WITH fields AS (
                INSERT INTO source_fields (id, acquisition_job_id, address_kind, address_json, native_datatype, ordinal)
                SELECT gen_random_uuid(), :job, 'opcua_node', jsonb_build_object('node_id', 'i=' || i), 'float64', i
                FROM generate_series(1, 420) numbers(i) RETURNING id, ordinal
            ), signals AS (
                INSERT INTO signal_definitions (
                    id, tenant_id, resource_id, key, display_name, data_type, category, status, created_at, updated_at
                )
                SELECT gen_random_uuid(), :tenant, :resource, 'speed_' || i, 'speed', 'float64', 'COLLECTED',
                       CASE WHEN i > 288 THEN 'ARCHIVED' ELSE 'ACTIVE' END, now(), now()
                FROM generate_series(1, 321) numbers(i) RETURNING id, key
            )
            INSERT INTO signal_bindings (id, signal_id, source_field_id, enabled, valid_from, valid_to)
            SELECT gen_random_uuid(), s.id, f.id, f.ordinal NOT BETWEEN 256 AND 288, now() - interval '1h',
                   CASE WHEN f.ordinal BETWEEN 223 AND 255 THEN now() END
            FROM fields f JOIN signals s ON s.key = 'speed_' || f.ordinal
        """), {**ids, "resource": resource_id})
        response = await connection_jobs(str(connection), principal=principal, session=db)
        default = next(item for item in response["items"] if item["id"] == job)
        assert default["field_count"] == 423 and default["active_field_count"] == 225
        assert default["inactive_field_count"] == 99 and default["unbound_field_count"] == 99
        for state, count in (("ACTIVE", 225), ("INACTIVE", 99), ("UNBOUND", 99), ("ALL", 423)):
            seen = set()
            offset = 0
            while True:
                page = (await connection_jobs(
                    str(connection), principal=principal, session=db,
                    field_job_id=str(job), binding_state=state, offset=offset,
                ))["fields"]
                assert len(page["items"]) <= 50
                for item in page["items"]:
                    assert item["id"] not in seen and "address_json" not in item
                    assert state == "ALL" or item["binding_state"] == state
                    seen.add(item["id"])
                if not page["has_more"]:
                    break
                offset += page["limit"]
            assert len(seen) == count
        with pytest.raises(AppError) as wrong:
            await connection_jobs(str(connection), principal=principal, session=db, field_job_id=str(uuid4()))
        assert wrong.value.status == 404
        with pytest.raises(AppError) as invalid:
            await connection_jobs(str(connection), principal=principal, session=db, field_job_id=str(job), binding_state="BAD")
        assert invalid.value.status == 422
