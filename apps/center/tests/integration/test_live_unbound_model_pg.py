"""Real PostgreSQL regression for catalog-bound Live scope and model unassignment."""

from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import text

from factorix.application.replication.catalog_export import canonical_hash
from factorix.application.replication.catalog_import import ingest_catalog_deltas
from factorix.application.replication.live_apply import authorize_live_samples, persist_live_latest
from factorix.platform.db import session_factory
from factorix.platform.errors import AppError
from factorix_core.contracts.replication_live import LiveSample


def checkpoint(revision, policy, present, missing):
    result = {
        "schema": "factorix.live.snapshot.checkpoint.v1",
        "coverage": "FULL_AUTHORIZED_SCOPE",
        "active_epoch": 1,
        "catalog_rev": revision,
        "policy_rev": policy,
        "present_source_ids": {k: sorted(map(str, v)) for k, v in present.items()},
        "missing_source_ids": {k: sorted(map(str, v)) for k, v in missing.items()},
    }
    result["source_id_metadata"] = {
        side: {kind: {"count": len(ids), "sha256": canonical_hash(ids), "truncated": False}
               for kind, ids in result[side + "_source_ids"].items()}
        for side in ("present", "missing")
    }
    return result


@pytest.mark.asyncio
async def test_pg_live_unbound_model_snapshot_and_catalog_reassignment():
    tid, origin, otid, fleet, trust, credential = (uuid4() for _ in range(6))
    resource, signal, absent_signal, bound, unbound = (uuid4() for _ in range(5))
    peer = dict(tenant_id=tid, origin_installation_id=origin, origin_tenant_id=otid,
                peer_trust_id=trust, key_version=1)
    factory = session_factory()
    async with factory() as session:
        async def sql(statement, **params):
            return await session.execute(text(statement), params)

        try:
            await sql("INSERT INTO tenants (id,code,display_name,created_at) VALUES (:id,:code,'Live regression',now())",
                      id=tid, code=tid.hex[:12])
            await sql("""INSERT INTO fleet_installations
                (id,tenant_id,origin_installation_id,origin_tenant_id,label,peer_endpoint,
                 tls_fingerprint,enrollment_state,desired_policy_revision,applied_policy_revision)
                VALUES (:id,:tid,:origin,:otid,'Fixture','https://edge.invalid',:fp,'CONFIRMED',1,1)""",
                      id=fleet, tid=tid, origin=origin, otid=otid, fp="a"*64)
            await sql("""INSERT INTO peer_trust
                (id,tenant_id,fleet_installation_id,direction,peer_installation_id,peer_tenant_id,
                 peer_role,peer_endpoint,peer_tls_fingerprint,credential_id,export_scope_json)
                VALUES (:id,:tid,:fleet,'CENTER_TO_EDGE',:origin,:otid,'EDGE',
                        'https://edge.invalid',:fp,:cred,'{"mode":"ALL"}'::jsonb)""",
                      id=trust, tid=tid, fleet=fleet, origin=origin, otid=otid, fp="a"*64, cred=credential)
            await sql("""INSERT INTO replica_catalog_state
                (tenant_id,origin_installation_id,origin_tenant_id,applied_revision)
                VALUES (:tid,:origin,:otid,6)""", tid=tid, origin=origin, otid=otid)

            def change(kind, id, payload, revision=7):
                return dict(entity_kind=kind, entity_id=str(id), operation="UPSERT",
                            revision=revision, payload=payload)

            def model(resource_id):
                return {"name": "Model", "status": "ACTIVE",
                        "origin_resource_id": str(resource_id) if resource_id else None}

            initial = [
                change("resource", resource, dict(code="M", name="Machine", type_key="machine")),
                change("signal", signal, dict(origin_resource_id=str(resource), key="s1",
                                              display_name="Signal", data_type="float64", unit="C")),
                change("signal", absent_signal, dict(origin_resource_id=str(resource), key="s2",
                                                     display_name="Absent", data_type="float64")),
                change("model", bound, model(resource)),
                change("model", unbound, model(None)),
            ]
            async def delta(rev, changes):
                return await ingest_catalog_deltas(session, peer=peer, body={
                    "from_revision": rev, "to_revision": rev, "changes": changes,
                })

            assert (await delta(7, initial))["status"] == "APPLIED"
            assert (await delta(7, initial))["status"] == "DUPLICATE_APPLIED"
            mapped = dict((await sql("""SELECT origin_id,center_id FROM replica_identity_map
                WHERE tenant_id=:tid AND origin_installation_id=:origin""",
                                     tid=tid, origin=origin)).all())
            now = datetime.now(timezone.utc)
            def sample(kind, id, value):
                return LiveSample(kind, str(id), 1, 1, "event-" + id.hex, now, now, now, value, "GOOD")

            s = sample("signal", signal, 12.5)
            m = sample("model", bound, {"value": 1})
            u = sample("model", unbound, {"value": 2})
            async def authorize(rev, policy, samples, cp=None):
                return await authorize_live_samples(session, peer=peer, catalog_rev=rev,
                                                     policy_rev=policy, samples=samples, checkpoint=cp)

            async def persist(authorized):
                return await persist_live_latest(session, tenant_id=tid, origin_id=origin,
                                                 origin_tenant_id=otid, authorized=authorized,
                                                 received_at=now)

            def cp(rev, policy, models, samples):
                return checkpoint(rev, policy, {"signal": [signal], "model": models},
                                  {"signal": [absent_signal], "model": []})

            snap = cp(7, 1, [bound], [s, m])
            authorized = await authorize(7, 1, [s, m], snap)
            assert [entry[0] for entry in authorized] == [mapped[signal], mapped[bound]]
            assert set(await persist(authorized)) == {mapped[signal], mapped[bound]}
            assert await persist(await authorize(7, 1, [s, m], snap)) == ()
            stored = dict((await sql("""SELECT mapped_source_id,representation FROM replica_latest
                WHERE tenant_id=:tid""", tid=tid)).all())
            assert stored == {mapped[signal]: "signal", mapped[bound]: "model"}
            caps = dict((await sql("""SELECT mapped_source_id,effective_mode FROM replica_source_capabilities
                WHERE tenant_id=:tid""", tid=tid)).all())
            assert caps[mapped[unbound]] == "LOCAL_ONLY"
            assert caps[mapped[bound]] == "LATEST"
            with pytest.raises(AppError) as denied:
                await authorize(7, 1, [u])
            assert denied.value.code == "LIVE_SOURCE_NOT_AUTHORIZED"
            with pytest.raises(AppError) as invalid:
                await authorize(7, 1, [s, m, u], snap)
            assert invalid.value.code == "LIVE_SNAPSHOT_COVERAGE"

            assert (await delta(8, [change("model", unbound, model(resource), 8)]))["status"] == "APPLIED"
            with pytest.raises(AppError) as stale:
                await authorize(7, 1, [s, m], snap)
            assert stale.value.code == "LIVE_CATALOG_POLICY_CHANGED"
            attached = cp(8, 1, [bound, unbound], [s, m, u])
            assert set(await persist(await authorize(8, 1, [s, m, u], attached))) == {mapped[unbound]}
            assert (await delta(9, [change("model", unbound, model(None), 9)]))["status"] == "APPLIED"
            assert (await sql("SELECT mapped_resource_id FROM replica_models WHERE center_id=:id",
                              id=mapped[unbound])).scalar_one() is None
            with pytest.raises(AppError) as denied:
                await authorize(9, 1, [u])
            assert denied.value.code == "LIVE_SOURCE_NOT_AUTHORIZED"
            assert await persist(await authorize(9, 1, [s, m], cp(9, 1, [bound], [s, m]))) == ()
            assert (await sql("""SELECT effective_mode FROM replica_source_capabilities
                WHERE tenant_id=:tid AND mapped_source_id=:id""", tid=tid,
                id=mapped[unbound])).scalar_one() == "LOCAL_ONLY"

            await sql("UPDATE fleet_installations SET desired_policy_revision=2 WHERE id=:id", id=fleet)
            with pytest.raises(AppError) as stale:
                await authorize(9, 1, [s, m])
            assert stale.value.code == "LIVE_CATALOG_POLICY_CHANGED"
            await sql("""INSERT INTO sync_policies
                (id,tenant_id,origin_installation_id,revision,default_mode,rules_json,policy_hash)
                VALUES (:id,:tid,:origin,2,'LOCAL_ONLY','[]'::jsonb,'fixture')""",
                      id=uuid4(), tid=tid, origin=origin)
            await sql("UPDATE fleet_installations SET applied_policy_revision=2 WHERE id=:id", id=fleet)
            with pytest.raises(AppError) as stale:
                await authorize(9, 1, [s, m])
            assert stale.value.code == "LIVE_CATALOG_POLICY_CHANGED"
            with pytest.raises(AppError) as denied:
                await authorize(9, 2, [s])
            assert denied.value.code == "LIVE_SOURCE_NOT_AUTHORIZED"
            empty = checkpoint(9, 2, {"signal": [], "model": []}, {"signal": [], "model": []})
            assert await authorize(9, 2, [], empty) == []
        finally:
            await session.rollback()
