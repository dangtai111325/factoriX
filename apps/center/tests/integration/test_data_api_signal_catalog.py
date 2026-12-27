"""Real PostgreSQL catalog / permission intersection. All synthetic rows roll back in one transaction."""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.application.data_api.assets import AssetReader
from factorix.application.health.system import _replica_freshness
from factorix.application.data_api.signal_reader import SignalReader
from factorix.application.data_api.signal_catalog import _CATALOG
from factorix.application.integration_access.contracts import Application, Grant, Scope
from factorix.application.replication.external_export import install_export_snapshot


@pytest.mark.asyncio
async def test_grants_require_both_current_peer_policy_and_external_export():
    keys = ("tenant", "inst", "type", "asset", "sid", "origin", "otid", "fleet", "trust",
            "credential", "remote_asset", "mapped_asset", "mapped_signal")
    p = {key: uuid4() for key in keys}
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    try:
        async with AsyncSession(engine) as session:
            async def run(sql, **params):
                return await session.execute(text(sql), {**p, **params})

            await run("INSERT INTO tenants (id, code, display_name, created_at) VALUES (:tenant,:code,'Synthetic',now())",
                      code=p["tenant"].hex[:12])
            await run("""INSERT INTO resource_types (id,tenant_id,key,name,category)
                         VALUES (:type,:tenant,'machine','Machine','ASSET')""")
            await run("""INSERT INTO resources (id,tenant_id,type_id,code,name,created_at,updated_at)
                         VALUES (:asset,:tenant,:type,'eq','EQ-7',now(),now())""")
            await run("""INSERT INTO signal_definitions
                         (id,tenant_id,resource_id,key,display_name,data_type,category,status,version,created_at,updated_at)
                         VALUES (:sid,:tenant,:asset,'temp','Temperature','float64','COLLECTED','ACTIVE',1,now(),now())""")
            await run("""INSERT INTO fleet_installations
                         (id,tenant_id,origin_installation_id,origin_tenant_id,label,peer_endpoint,tls_fingerprint,enrollment_state)
                         VALUES (:fleet,:tenant,:origin,:otid,'Synthetic Node Beta','https://fixture.invalid','fixture','CONFIRMED')""")
            await run("""INSERT INTO peer_trust (id,tenant_id,fleet_installation_id,direction,peer_installation_id,
                         peer_tenant_id,peer_role,peer_label,peer_endpoint,peer_tls_fingerprint,credential_id,state)
                         VALUES (:trust,:tenant,:fleet,'CENTER_TO_EDGE',:origin,:otid,'EDGE','Node Beta',
                                 'https://fixture.invalid','fixture',:credential,'ACTIVE')""")
            await run("""INSERT INTO replica_origin_epochs (tenant_id,origin_installation_id,origin_tenant_id,current_epoch)
                         VALUES (:tenant,:origin,:otid,2)""")
            for kind, original, mapped in (("resource", "remote_asset", "mapped_asset"), ("signal", "sid", "mapped_signal")):
                await run("""INSERT INTO replica_identity_map
                             (id,tenant_id,origin_installation_id,origin_tenant_id,kind,origin_id,center_id)
                             VALUES (:id,:tenant,:origin,:otid,:kind,:original,:mapped)""",
                          id=uuid4(), kind=kind, original=p[original], mapped=p[mapped])
            await run("""INSERT INTO replica_resources (center_id,tenant_id,origin_installation_id,origin_id,type_key,code,name)
                         VALUES (:mapped_asset,:tenant,:origin,:remote_asset,'machine','eq','EQ-7')""")
            await run("""INSERT INTO replica_signals (center_id,tenant_id,origin_installation_id,origin_id,
                         mapped_resource_id,key,display_name,data_type)
                         VALUES (:mapped_signal,:tenant,:origin,:sid,:mapped_asset,'temp','Temperature','float64')""")
            await run("""INSERT INTO replica_source_capabilities (tenant_id,mapped_source_id,effective_mode)
                         VALUES (:tenant,:mapped_signal,'LATEST')""")

            local = Grant(p["inst"], "signal", p["sid"])
            remote = Grant(p["origin"], "signal", p["sid"], origin_tenant_id=p["otid"], origin_epoch=2)
            scope = Scope(frozenset({"signals.read", "values.read"}), frozenset({local, remote}))
            app = Application(uuid4(), p["tenant"], p["inst"], "MES", "", True, 1, scope)
            reader = SignalReader(session, SimpleNamespace(tenant_id=p["tenant"], installation_id=p["inst"],
                                                           revalidate=AsyncMock(return_value=app)))
            assert await reader.grants_available(frozenset({local}))
            assert not await reader.grants_available(scope.grants)
            await run("""INSERT INTO installation_profile (singleton_id,installation_id,role,display_name)
                         VALUES (1,:inst,'CENTER','Synthetic')
                         ON CONFLICT (singleton_id) DO UPDATE SET installation_id=excluded.installation_id,role='CENTER'""")
            await run("""INSERT INTO replica_catalog_state (tenant_id,origin_installation_id,origin_tenant_id,
                         scope_revision,applied_revision) VALUES (:tenant,:origin,:otid,1,7)""")
            peer = {"peer_trust_id": p["trust"], "key_version": 1}
            marker = {"version": 1, "recipient": str(p["inst"]), "key_version": 1, "epoch": 2,
                      "policy_revision": 1, "scope_revision": 1}
            signal = {"origin_id": str(p["sid"]), "status": "ACTIVE", "external_export": marker}
            async def apply(signals, rev, sender=peer, assets=()):
                await install_export_snapshot(session, peer=sender, tenant=p["tenant"], origin=p["origin"],
                                              otid=p["otid"], revision=rev, scope_revision=1, signals=signals, assets=assets)
            await apply([signal], 7)
            assert not await reader.grants_available(scope.grants)
            await run("""UPDATE fleet_installations SET link_status='ONLINE',last_seen_at=now(),health_summary_json=
                       jsonb_build_object('external_export',jsonb_build_object('version',1,'revision',7,'scope_revision',1,
                       'epoch',2,'policy_revision',1,'key_version',1,'trust_id',CAST(CAST(:trust AS uuid) AS text))) WHERE id=:fleet""")
            assert await reader.grants_available(scope.grants)
            assert await _replica_freshness(session, p["tenant"]) == {
                "sampled": 1, "truncated": False, "states": {"NO_DATA": 1},
            }
            async with session.begin_nested() as tx:
                await run("UPDATE replica_signals SET accessible=false WHERE center_id=:mapped_signal")
                assert (await _replica_freshness(session, p["tenant"]))["sampled"] == 0
                await tx.rollback()
            # Peer proof must be evaluated once per statement, not once per signal/join iteration.
            plan = (await run("EXPLAIN (FORMAT JSON) " + _CATALOG, installation=p["inst"], ids=[p["mapped_signal"]],
                              after=None, origin=None, asset=None, q="", limit=1,
                              signals=[p["sid"]], assets=[], originals=None, admin=False)).scalar_one()[0]
            def subplans(node):
                return [node.get("Subplan Name")] + [name for child in node.get("Plans", []) for name in subplans(child)]
            assert "CTE external" in subplans(plan["Plan"])
            first, cursor = await reader.search(object(), q="temp", limit=1)
            assert len(first) == 1 and cursor
            second, end = await reader.search(object(), q="temp", after=cursor, limit=1)
            assert len(second) == 1 and end is None
            assert first[0].source_id == second[0].source_id == str(p["sid"])
            assert first[0].origin_id != second[0].origin_id
            candidates = await reader.grant_candidates(q="temp")
            assert {item["point_id"] for item in candidates} == {str(p["sid"]), str(p["mapped_signal"])}
            # Same original Signal UUID on two installations must still yield distinct output points.
            assert all(item["grant"]["source_id"] == str(p["sid"]) for item in candidates)
            local_only, = await reader.grant_candidates(q="eq 7")
            assert local_only["point_id"] == str(p["sid"])
            assert not (await reader.search(object(), q="eq 7", limit=10))[0]

            await run("""UPDATE peer_trust SET export_scope_json=jsonb_build_object('mode','ALL',
                      'denied_signal_ids',jsonb_build_array(CAST(CAST(:sid AS uuid) AS text))) WHERE id=:trust""")
            assert not await reader.grants_available(scope.grants)
            assert await reader.metadata(object(), str(p["mapped_signal"])) is None
            await run("""UPDATE peer_trust SET export_scope_json='{"mode":"ALL"}'::jsonb WHERE id=:trust""")
            assert await reader.grants_available(scope.grants)
            await apply([], 7)  # legacy snapshot withdraws consent even at the same catalog revision
            assert not await reader.grants_available(scope.grants)
            await apply([signal], 7)
            assert not await reader.grants_available(scope.grants)
            await apply([signal], 8)
            await run("UPDATE replica_catalog_state SET applied_revision=8 WHERE tenant_id=:tenant")
            assert not await reader.grants_available(scope.grants)  # heartbeat has only vouched for 7
            await run("""UPDATE fleet_installations SET health_summary_json=jsonb_set(health_summary_json,
                       '{external_export,revision}','8') WHERE id=:fleet""")
            assert await reader.grants_available(scope.grants)
            remote_asset = {"origin_id": str(p["remote_asset"]), "status": "ACTIVE", "external_export": marker}
            await apply([], 9, assets=[remote_asset])
            rows = await run("SELECT source_kind,source_id FROM replica_external_export_grants WHERE tenant_id=:tenant")
            assert rows.all() == [("asset", p["remote_asset"])]
            assert not await reader.grants_available(scope.grants)
            asset_grant = Grant(p["origin"], "asset", p["remote_asset"], origin_tenant_id=p["otid"], origin_epoch=2)
            assets_reader = AssetReader(session, reader.access)
            assert not await assets_reader.grants_available(frozenset({asset_grant}))
            await run("UPDATE replica_catalog_state SET applied_revision=9 WHERE tenant_id=:tenant")
            await run("""UPDATE fleet_installations SET health_summary_json=jsonb_set(health_summary_json,
                       '{external_export,revision}','9') WHERE id=:fleet""")
            assert await assets_reader.grants_available(frozenset({asset_grant}))
            local_asset = Grant(p["inst"], "asset", p["asset"])
            asset_scope = Scope(frozenset({"assets.read", "signals.read"}), frozenset({local_asset, asset_grant}))
            reader.access.revalidate.return_value = Application(
                app.id, app.tenant_id, app.installation_id, app.name, app.description, app.enabled, 1, asset_scope)
            projected, tail = await assets_reader.search(object())
            assert tail is None
            assert {item.id for item in projected} == {str(p["asset"]), str(p["mapped_asset"])}
            assert not (await reader.search(object()))[0]  # Exact assets do not grant signals.
            reader.access.revalidate.return_value = app
            await apply([signal], 10, assets=[remote_asset])
            rows = await run("SELECT source_kind,source_id FROM replica_external_export_grants WHERE tenant_id=:tenant")
            assert set(rows.all()) == {("asset", p["remote_asset"]), ("signal", p["sid"])}
            from factorix.application.replication.export_withdrawal import Withdrawal, block_on_center

            machine = {**peer, "tenant_id": p["tenant"], "origin_installation_id": p["origin"],
                       "origin_tenant_id": p["otid"]}
            withdrawal = Withdrawal(source_id=p["sid"], source_kind="signal", catalog_revision=11, origin_epoch=2)
            for _ in range(2):
                assert await block_on_center(session, machine, withdrawal) == {"blocked": True, "revision": 11}
            remaining = await run("SELECT source_kind FROM replica_external_export_grants WHERE tenant_id=:tenant")
            assert remaining.scalars().all() == ["asset"]
            await apply([signal], 10)
            assert not await reader.grants_available(scope.grants)
            await apply([signal], 12)
            assert (await block_on_center(session, machine, withdrawal))["blocked"] is False
            await run("UPDATE fleet_installations SET last_seen_at=now()-interval '2 minutes' WHERE id=:fleet")
            assert not await reader.grants_available(scope.grants)
            await session.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_edge_owner_grant_is_bound_to_peer_epoch_and_policy():
    from factorix.application.replication.external_export import list_owner_grants, mark_exportable_sources, set_owner_grant
    from factorix.platform.errors import AppError

    keys = ("tenant", "edge", "center", "center_tenant", "trust", "credential", "replacement", "type", "asset", "signal")
    p = {key: uuid4() for key in keys}
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    try:
        async with AsyncSession(engine) as session:
            async def run(sql, **params):
                return await session.execute(text(sql), {**p, **params})

            await run("INSERT INTO tenants (id,code,display_name,created_at) VALUES (:tenant,:code,'Edge',now())",
                      code=p["tenant"].hex[:12])
            await run("""INSERT INTO installation_profile (singleton_id,installation_id,role,display_name)
                         VALUES (1,:edge,'EDGE','Synthetic Edge') ON CONFLICT(singleton_id) DO UPDATE
                         SET installation_id=excluded.installation_id,role='EDGE'""")
            await run("""INSERT INTO peer_trust (id,tenant_id,direction,peer_installation_id,peer_tenant_id,peer_role,
                         peer_label,peer_endpoint,peer_tls_fingerprint,credential_id,state)
                         VALUES (:trust,:tenant,'EDGE_TO_CENTER',:center,:center_tenant,'CENTER','Center',
                                 'https://fixture.invalid','fixture',:credential,'ACTIVE')""")
            await run("""INSERT INTO resource_types (id,tenant_id,key,name,category)
                         VALUES (:type,:tenant,'machine','Machine','ASSET')""")
            await run("""INSERT INTO resources (id,tenant_id,type_id,code,name,created_at,updated_at)
                         VALUES (:asset,:tenant,:type,'eq','EQ-7',now(),now())""")
            await run("""INSERT INTO signal_definitions
                         (id,tenant_id,resource_id,key,display_name,data_type,category,status,version,created_at,updated_at)
                         VALUES (:signal,:tenant,:asset,'temp','Temperature','float64','COLLECTED','ACTIVE',1,now(),now())""")
            kwargs = dict(tenant_id=p["tenant"], signal_id=p["signal"], expected_peer_installation_id=p["center"],
                          expected_origin_epoch=1, expected_policy_revision=1)
            assert (await list_owner_grants(session, tenant_id=p["tenant"], q="temp"))[0]["enabled"] is False
            saved = await set_owner_grant(session, enabled=True, **kwargs)
            assert saved["catalog_revision"] >= 1 and saved["enabled"]
            assert (await set_owner_grant(session, enabled=True, **kwargs))["catalog_revision"] is None
            async def marked(revision):
                rows = [{"origin_id": str(p["signal"]), "status": "ACTIVE"}]
                await mark_exportable_sources(session, p["tenant"], p["edge"], p["trust"], revision, rows, [])
                return rows[0].get("external_export")
            assert (await marked(saved["catalog_revision"]))["recipient"] == str(p["center"])
            assert await marked(saved["catalog_revision"] - 1) is None
            asset_args = {k: v for k, v in kwargs.items() if k != "signal_id"}
            asset_args["asset_id"] = p["asset"]
            assets = await list_owner_grants(session, tenant_id=p["tenant"], kind="asset", q="eq")
            assert len(assets) == 1 and assets[0]["asset_id"] == str(p["asset"]) and not assets[0]["enabled"]
            saved_asset = await set_owner_grant(session, enabled=True, **asset_args)
            assert saved_asset["asset_id"] == str(p["asset"])
            asset_rows = [{"origin_id": str(p["asset"]), "status": "ACTIVE"}]
            await mark_exportable_sources(session, p["tenant"], p["edge"], p["trust"],
                                          saved_asset["catalog_revision"], [], asset_rows)
            assert asset_rows[0]["external_export"]["recipient"] == str(p["center"])
            await set_owner_grant(session, enabled=False, **asset_args)
            assert (await list_owner_grants(session, tenant_id=p["tenant"], kind="asset"))[0]["enabled"] is False
            assert (await list_owner_grants(session, tenant_id=p["tenant"]))[0]["enabled"] is True
            revoked = await set_owner_grant(session, enabled=False, **kwargs)
            assert revoked["catalog_revision"] > saved["catalog_revision"]
            assert await marked(revoked["catalog_revision"]) is None
            saved = await set_owner_grant(session, enabled=True, **kwargs)
            from factorix.application.replication.external_export import set_signal_grants

            second = uuid4()
            await run("""INSERT INTO signal_definitions
                (id,tenant_id,resource_id,key,display_name,data_type,category,status,version,created_at,updated_at)
                VALUES (:other,:tenant,:asset,'temp2','Temperature 2','float64','COLLECTED','ACTIVE',1,now(),now())""", other=second)
            batch = dict(tenant_id=p["tenant"],peer_installation_id=p["center"],origin_epoch=1,policy_revision=1)
            signals = [second,p["signal"]]
            for ids, status in (([second,second],422), ([second,uuid4()],404), (signals,409)):
                with pytest.raises(AppError) as problem:
                    await set_signal_grants(session,signal_ids=ids,enabled=True,**batch)
                assert problem.value.status == status
            assert not (await list_owner_grants(session, tenant_id=p["tenant"],q="temp2"))[0]["enabled"]
            await set_owner_grant(session,enabled=False,**kwargs)
            started = await set_signal_grants(session,signal_ids=signals,enabled=True,**batch)
            assert all(r["enabled"] for r in await list_owner_grants(session,tenant_id=p["tenant"]))
            stopped = await set_signal_grants(session,signal_ids=signals,enabled=False,**batch)
            assert stopped["catalog_revision"] == started["catalog_revision"] + 1
            assert not any(r["enabled"] for r in await list_owner_grants(session,tenant_id=p["tenant"]))
            saved = await set_owner_grant(session,enabled=True,**kwargs)
            await run("UPDATE peer_trust SET credential_id=:replacement,key_version=2 WHERE id=:trust")
            assert await marked(saved["catalog_revision"]) is None
            assert not (await list_owner_grants(session, tenant_id=p["tenant"]))[0]["enabled"]
            with pytest.raises(AppError):
                await set_owner_grant(session, enabled=True, **{**kwargs, "expected_origin_epoch": 2})
            await session.rollback()
    finally:
        await engine.dispose()
