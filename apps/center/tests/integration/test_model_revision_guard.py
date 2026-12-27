"""Model edit, resume, and sampler concurrency against an isolated migrated PostgreSQL database."""
from __future__ import annotations

import json
import os
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.modules import data_models as models
from factorix.modules.models_engine import _lock_current_evaluations
from factorix.platform.errors import AppError
from factorix.platform.permissions import MODELS_OPERATE

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _seed(session, tenant, ids):
    spec = json.dumps({"version": 2, "root": {"type": "object", "children": [
        {"type": "field", "key": "speed", "id": "constant", "mode": "calculated", "expr": "14", "value_type": "int"}
    ]}})
    await session.execute(text("INSERT INTO tenants(id,code,display_name,created_at) VALUES (:t,:c,'Fixture',now())"),
                          {"t": tenant, "c": tenant.hex})
    await session.execute(text("""
        INSERT INTO output_groups(id,tenant_id,key,display_name,topic_template,projection_policy_json,
            version,status,kind,emit_policy_json,created_at,updated_at,spec_json,sample_ms,state,description)
        SELECT id,:tenant,'guard_' || n,'Fixture ' || n,'','{}',1,'ACTIVE','STATE','{}',
               now(),now(),CAST(:spec AS jsonb),1000,'RUNNING',''
        FROM unnest(CAST(:ids AS uuid[])) WITH ORDINALITY AS i(id,n)
    """), {"tenant": tenant, "ids": ids, "spec": spec})


async def test_concurrent_edit_skips_only_locked_or_obsolete_model():
    tenant, first, second = uuid4(), uuid4(), uuid4()
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    rows = [{"tenant_id": tenant, "group_id": model, "model_revision": 1} for model in [first, second]]
    try:
        async with AsyncSession(engine) as seed:
            await _seed(seed, tenant, [first, second])
            await seed.commit()
        async with AsyncSession(engine) as editor, AsyncSession(engine) as worker:
            await editor.execute(text("UPDATE output_groups SET version=2 WHERE id=:mid"), {"mid": first})
            await worker.execute(text("SET LOCAL lock_timeout='1s'"))
            assert await _lock_current_evaluations(worker, rows) == {str(second)}
            await editor.commit()
            await worker.rollback()
            assert await _lock_current_evaluations(worker, rows) == {str(second)}
            rows[0]["model_revision"] = 2
            assert await _lock_current_evaluations(worker, rows) == {str(first), str(second)}
            await worker.rollback()
            await editor.execute(text("UPDATE output_groups SET state='PAUSED' WHERE id=:mid"), {"mid": first})
            await editor.commit()
            assert await _lock_current_evaluations(worker, rows) == {str(second)}
            await worker.rollback()
            rows[1]["tenant_id"] = uuid4()
            assert await _lock_current_evaluations(worker, rows) == set()
    finally:
        async with AsyncSession(engine) as cleanup:
            await cleanup.execute(text("DELETE FROM output_groups WHERE tenant_id=:tenant"), {"tenant": tenant})
            await cleanup.execute(text("DELETE FROM tenants WHERE id=:tenant"), {"tenant": tenant})
            await cleanup.commit()
        await engine.dispose()


async def test_resume_patch_is_one_transaction_and_conflicts_after_a_lost_reply(monkeypatch):
    tenant, model, actor = uuid4(), uuid4(), uuid4()
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    try:
        async with AsyncSession(engine) as session:
            await _seed(session, tenant, [model])
            await session.execute(text("""
                INSERT INTO admin_accounts(id,tenant_id,login,email,password_hash,created_at)
                VALUES (:actor,:tenant,'fixture','fixture@example.invalid','unused',now())
            """), {"tenant": tenant, "actor": actor})
            await session.execute(text("UPDATE output_groups SET state='PAUSED' WHERE id=:mid"), {"mid": model})
            patch = models.DataModelPatch(version=1, name="New name", resume_on_save=True)
            async def submit():
                return await models.patch_model(session, tenant, actor, model, patch, "fixture",
                                                permissions=frozenset({MODELS_OPERATE}))

            async def fail_after_write(*args, **kwargs):
                raise RuntimeError("simulated post-write failure")

            with monkeypatch.context() as patcher:
                patcher.setattr(models, "_emit_model_catalog", fail_after_write)
                with pytest.raises(RuntimeError, match="simulated post-write failure"):
                    async with session.begin_nested():
                        await submit()
            sql = text("SELECT display_name, state, version FROM output_groups WHERE id=:mid")
            assert (await session.execute(sql, {"mid": model})).one() == ("Fixture 1", "PAUSED", 1)
            await submit()
            with pytest.raises(AppError) as stale:
                await submit()
            assert stale.value.code == "VERSION_CONFLICT"
            assert (await session.execute(sql, {"mid": model})).one() == ("New name", "RUNNING", 2)
    finally:
        await engine.dispose()


async def test_confirmed_copy_uses_exact_resources_and_rejects_changes_or_repeated_commit():
    tenant, model, actor, site, kind = [uuid4() for _ in range(5)]
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    try:
        async with AsyncSession(engine) as session:
            await _seed(session, tenant, [model])
            base = {"tenant": tenant, "site": site, "kind": kind, "actor": actor, "model": model}
            await session.execute(text("""
                INSERT INTO admin_accounts(id,tenant_id,login,email,password_hash,created_at)
                VALUES (:actor,:tenant,'fixture','fixture@example.invalid','unused',now())
            """), base)
            await session.execute(text("""
                INSERT INTO sites(id,tenant_id,code,name,timezone,created_at)
                VALUES (:site,:tenant,'fixture','Site','UTC',now())
            """), base)
            await session.execute(text("""
                INSERT INTO resource_types(id,tenant_id,key,name,category,schema_json,is_system,revision)
                VALUES (:kind,:tenant,'machine','Machine','ASSET','{}',true,1)
            """), base)
            source, other = uuid4(), uuid4()
            a, b = uuid4(), uuid4()
            for rid, sid, label in [(source, a, 'A'), (other, b, 'B')]:
                args = dict(base, rid=rid, sid=sid, label=label)
                await session.execute(text("""
                    INSERT INTO resources(id,tenant_id,site_id,type_id,code,name,status,version,created_at,updated_at)
                    VALUES (:rid,:tenant,:site,:kind,:label,:label,'ACTIVE',1,now(),now())
                """), args)
                await session.execute(text("""
                    INSERT INTO signal_definitions(id,tenant_id,resource_id,key,display_name,data_type,category,
                            unit,status,created_at,updated_at)
                    VALUES (:sid,:tenant,:rid,'rpm','Speed','float64','COLLECTED','rpm','ACTIVE',now(),now())
                """), args)
            spec = {"version": 2, "root": {"type": "object", "children": [
                {"type": "field", "key": "rpm", "mode": "mapping", "ref": {"signal_id": str(a)}}]}}
            await session.execute(text("UPDATE output_groups SET spec_json=CAST(:spec AS jsonb) WHERE id=:model"),
                                  dict(base, spec=json.dumps(spec)))
            options = {"source_version": 1, "source_resource_id": str(source), "state": "PAUSED", "targets": [str(other)]}

            async def copy(**params):
                command = models.DuplicateIn(**options, **params)
                return (await models.duplicate(session, tenant, actor, model, command, "copy"))["created"][0]

            preview = await copy(dry_run=True)
            assert not preview["id"] and not preview["unmatched"] and preview["replaced"] == 1
            plans = {str(other): {"name": preview["name"], "fingerprint": preview["plan_fingerprint"]}}
            await session.execute(text("UPDATE signal_definitions SET unit='bar' WHERE id=:sid"), {"sid": b})
            with pytest.raises(AppError) as mismatch:
                await copy(expected_plans=plans)
            assert mismatch.value.code == "COPY_PLAN_CHANGED"
            await session.execute(text("UPDATE signal_definitions SET unit='rpm' WHERE id=:sid"), {"sid": b})
            created = await copy(expected_plans=plans)
            assert created["state"] == "PAUSED" and created["id"]
            with pytest.raises(AppError) as replay:
                await copy(expected_plans=plans)
            assert replay.value.code == "DUPLICATE_NAME"
            refs = (await session.execute(text("""
                SELECT m.state, r.ref_id FROM output_groups m JOIN model_refs r ON r.model_id=m.id
                WHERE m.tenant_id=:tenant AND m.id<>:model
            """), base)).all()
            assert len(refs) == 1 and refs[0][0] == "PAUSED" and str(refs[0][1]) == str(b)
    finally:
        await engine.dispose()
