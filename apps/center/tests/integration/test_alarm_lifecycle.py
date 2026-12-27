"""Real guarded PostgreSQL lifecycle, including clear-before-ack, reactivation and restart."""

import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from factorix.application.alarms import service, views
from factorix.application.alarms.contracts import RuleDraft, Sample
from factorix.platform.errors import AppError


@pytest.mark.asyncio
async def test_owner_transaction_keeps_alarm_and_journal_consistent():
    engine = create_async_engine(os.environ["FACTORIX_DATABASE_URL"])
    p = {k: uuid4() for k in ("tenant", "node", "type", "asset", "signal", "actor", "worker")}
    try:
        async with AsyncSession(engine) as s:

            async def sql(query, **kw):
                return await s.execute(text(query), {**p, **kw})

            await sql(
                "INSERT INTO tenants(id,code,display_name,created_at) VALUES(:tenant,:code,'Synthetic',now())",
                code=p["tenant"].hex[:10],
            )
            await sql("""INSERT INTO installation_profile(singleton_id,installation_id,role,display_name)
                VALUES(1,:node,'EDGE','Test') ON CONFLICT(singleton_id) DO UPDATE SET installation_id=excluded.installation_id,role='EDGE'""")
            await sql(
                "INSERT INTO resource_types(id,tenant_id,key,name,category) VALUES(:type,:tenant,'machine','Machine','ASSET')"
            )
            await sql(
                "INSERT INTO resources(id,tenant_id,type_id,code,name,created_at,updated_at) VALUES(:asset,:tenant,:type,'K','Equipment',now(),now())"
            )
            await sql("""INSERT INTO signal_definitions(id,tenant_id,resource_id,key,display_name,data_type,category,status,version,created_at,updated_at)
                VALUES(:signal,:tenant,:asset,'t','Temperature','float64','COLLECTED','ACTIVE',1,now(),now())""")
            await sql("""INSERT INTO admin_accounts(id,tenant_id,login,email,password_hash,full_name,role,created_at)
                VALUES(:actor,:tenant,'alarm-lab','alarm-lab@example.invalid','synthetic-unused',
                       'Fixture Operator','ADMINISTRATOR',now())""")
            draft = RuleDraft(
                name="High",
                source_kind="signal",
                source_id=p["signal"],
                condition="HIGH",
                threshold=1500,
                clear_threshold=1480,
                enabled=True,
                activation_delay_ms=1000,
                clear_delay_ms=1000,
            )
            rule = await service.save_rule(s, p["tenant"], p["actor"], draft)
            t = datetime.now(timezone.utc)

            async def evaluate(seconds, value, worker=None, quality="GOOD"):
                r = await service.rule_record(s, p["tenant"], rule["id"], lock=True)
                await service.process_rule(
                    s,
                    r,
                    Sample(at=t + timedelta(seconds=seconds), value=value, quality=quality, freshness="FRESH"),
                    1,
                    worker or p["worker"],
                )

            await evaluate(0, 1501)
            await evaluate(1, 1501, worker=uuid4())  # new scheduler cannot inherit previous delay
            await evaluate(2, 1501)
            assert (await views.counts(s, p["tenant"]))["active"] == 0
            await evaluate(3, 1501)
            await evaluate(4, None, quality="BAD")
            page = await views.incidents(s, views.args(p["tenant"], state="active"), can_ack=True)
            assert len(page["items"]) == 1 and page["items"][0]["can_ack"]
            old = page["items"][0]
            await evaluate(5, 1479)
            await evaluate(6, 1479)
            await evaluate(7, 1502)
            await evaluate(8, 1502)
            assert await views.counts(s, p["tenant"]) == {"active": 1, "needs_action": 2, "groups": 1}
            with pytest.raises(AppError):
                await service.ack(s, p["tenant"], p["actor"], old["id"], "Acknowledged", 1)
            acknowledged = await service.ack(s, p["tenant"], p["actor"], old["id"], "Checked", 2)
            assert acknowledged["state"] == "CLEARED"
            assert (await service.ack(s, p["tenant"], p["actor"], old["id"], "Again", 2))["ack_note"] == "Checked"
            with pytest.raises(AppError):
                await service.save_rule(
                    s,
                    p["tenant"],
                    p["actor"],
                    draft.model_copy(update={"enabled": False}),
                    rule_id=rule["id"],
                    expected_revision=1,
                )
            await service.save_rule(
                s,
                p["tenant"],
                p["actor"],
                draft.model_copy(update={"enabled": False}),
                rule_id=rule["id"],
                expected_revision=1,
                reason="Maintenance",
            )
            journal = (await views.timeline(s, p["tenant"]))["items"]
            assert sorted(j["sequence"] for j in journal) == [1, 2, 3, 4, 5]
            assert all(item["actor_label"] is None for item in journal)
            assert all(item["asset_label"] == "Equipment" and item["source_label"] for item in journal)
            assert all(item["historian_token"] == str(p["signal"]) for item in journal)
            privileged = (await views.timeline(s, p["tenant"], incident_id=old["id"], actor_labels=True))["items"]
            receipt = next(item for item in privileged if item["transition"] == "ACK")
            assert receipt["actor_label"] == "Fixture Operator · alarm-lab"
            # PG now() is the transaction start. ACK time comes from a later application clock read.
            assert receipt["received_at"] == (await sql("SELECT transaction_timestamp()")).scalar_one()
            assert receipt["received_at"] < receipt["occurred_at"]
            detail = await views.incidents(s, views.args(p["tenant"], incident_id=old["id"]), actor_labels=True)
            assert detail["items"][0]["ack_by_label"] == receipt["actor_label"]
            page1 = await views.timeline(s, p["tenant"], limit=2)
            page2 = await views.timeline(s, p["tenant"], limit=3, after=page1["next_cursor"])
            assert page1["items"] + page2["items"] == journal
            assert [j["transition"] for j in sorted(journal, key=lambda j: j["sequence"])] == [
                "ACTIVATE",
                "CLEAR",
                "ACTIVATE",
                "ACK",
                "ADMIN_CLOSE",
            ]
            assert (await views.counts(s, p["tenant"]))["active"] == 0
            closed_row = next(row for row in (await views.incidents(s, views.args(p["tenant"]), can_ack=True))["items"]
                              if row["state"] == "CLOSED")
            assert not closed_row["can_ack"]
            with pytest.raises(AppError) as denied:
                await service.ack(s, p["tenant"], p["actor"], closed_row["id"], "After closure", closed_row["revision"])
            assert denied.value.status == 409
            # Both short edges were actually sampled in one ingestion commit. The current
            # value alone is normal; retaining only that final row would lose the incident.
            from factorix.application.alarms.capture import capture

            zero = draft.model_copy(update={"activation_delay_ms": 0, "clear_delay_ms": 0})
            await service.save_rule(s, p["tenant"], p["actor"], zero, rule_id=rule["id"], expected_revision=2)
            connection = await s.connection()
            driver = (await connection.get_raw_connection()).driver_connection
            now = datetime.now(timezone.utc) - timedelta(seconds=10)  # owner evaluator backlog

            def event(name, offset, value):
                at = now - timedelta(milliseconds=offset)
                return {
                    "signal_id": p["signal"],
                    "event_uid": name,
                    "event_time": at,
                    "received_time": at,
                    "value": value,
                    "quality": "GOOD",
                    "origin": "LIVE",
                    "data_epoch": 1,
                }

            high, clear = event("captured-high", 220, 1600), event("captured-clear", 20, 1400)
            await sql(
                "UPDATE alarm_rules SET updated_at=clock_timestamp()-interval '11 seconds' WHERE id=:id", id=rule["id"]
            )
            await capture(driver, p["tenant"], [clear], {p["signal"]: [high]}, {p["signal"]: {}})
            await service.tick(s, p["worker"])
            short = (await views.timeline(s, p["tenant"]))["items"]
            assert [x["transition"] for x in sorted(short, key=lambda e: e["sequence"])][-2:] == ["ACTIVATE", "CLEAR"]
            from types import SimpleNamespace
            from unittest.mock import AsyncMock
            from factorix.application.integration_access import Application,Grant,Scope
            from factorix.application.data_api.alarms import AlarmReader

            app=Application(uuid4(),p["tenant"],p["node"],"Test","",True,1,
                            Scope(frozenset({"alarms.read"}),frozenset({Grant(p["node"],"signal",p["signal"])})))
            access=SimpleNamespace(tenant_id=p["tenant"],installation_id=p["node"],revalidate=AsyncMock(return_value=app))
            who=SimpleNamespace(tenant_id=p["tenant"],installation_id=p["node"])
            external=AlarmReader(s,access)
            events,tail=await external.history(who,limit=2)
            assert len(events)==2 and tail and events[0].point_id==p["signal"]
            assert "ack_note" not in events[0].model_dump() and "actor" not in events[0].model_dump()
            from dataclasses import replace
            access.revalidate.return_value=replace(app,scope=Scope(frozenset({"alarms.read"}),
                                                    frozenset({Grant(p["node"],"signal",uuid4())})))
            assert await external.history(who)==([],None)
            from factorix.application.alarms.replication import checkpoint, outgoing, receive

            p.update({k: uuid4() for k in ("center", "ct", "fleet", "recv", "send", "remote_signal", "remote_asset")})
            await sql(
                "INSERT INTO tenants(id,code,display_name,created_at) VALUES(:ct,:code,'Synthetic Center',now())",
                code=p["ct"].hex[:10],
            )
            await sql(
                """INSERT INTO peer_trust(id,tenant_id,direction,peer_installation_id,peer_tenant_id,peer_role,
                peer_label,peer_endpoint,peer_tls_fingerprint,credential_id,state)
                VALUES(:send,:tenant,'EDGE_TO_CENTER',:center,:ct,'CENTER','Center','https://fixture.invalid',
                       'fixture',:cred,'ACTIVE')""",
                cred=uuid4(),
            )
            cursor = {"after": 0, "epoch": 1, "policy_revision": 1, "scope_revision": 1}
            packet = await outgoing(s, p["tenant"], {"id": p["send"], "key_version": 1}, cursor)
            assert packet and len(packet.changes) == 7 and packet.through == packet.head
            await sql("UPDATE installation_profile SET installation_id=:center,role='CENTER' WHERE singleton_id=1")
            await sql("""INSERT INTO fleet_installations(id,tenant_id,origin_installation_id,origin_tenant_id,label,peer_endpoint,
                tls_fingerprint,enrollment_state,link_status,last_seen_at) VALUES(:fleet,:ct,:node,:tenant,'Node Alpha','https://fixture.invalid',
                'fixture','CONFIRMED','ONLINE',now())""")
            await sql(
                """INSERT INTO peer_trust(id,tenant_id,fleet_installation_id,direction,peer_installation_id,peer_tenant_id,peer_role,
                peer_label,peer_endpoint,peer_tls_fingerprint,credential_id,state) VALUES(:recv,:ct,:fleet,'CENTER_TO_EDGE',:node,:tenant,
                'EDGE','Edge','https://fixture.invalid','fixture',:cred,'ACTIVE')""",
                cred=uuid4(),
            )
            await sql(
                "INSERT INTO replica_origin_epochs(tenant_id,origin_installation_id,origin_tenant_id,current_epoch) VALUES(:ct,:node,:tenant,1)"
            )
            for kind, original, mapped in (
                ("signal", p["signal"], p["remote_signal"]),
                ("resource", p["asset"], p["remote_asset"]),
            ):
                await sql(
                    """INSERT INTO replica_identity_map(id,tenant_id,origin_installation_id,origin_tenant_id,kind,origin_id,center_id)
                    VALUES (:id,:ct,:node,:tenant,:kind,:original,:mapped)""",
                    id=uuid4(),
                    kind=kind,
                    original=original,
                    mapped=mapped,
                )
            await sql("""INSERT INTO replica_resources(center_id,tenant_id,origin_installation_id,origin_id,type_key,code,name)
                VALUES(:remote_asset,:ct,:node,:asset,'machine','K','Equipment')""")
            await sql("""INSERT INTO replica_signals(center_id,tenant_id,origin_installation_id,origin_id,mapped_resource_id,key,display_name,data_type)
                VALUES(:remote_signal,:ct,:node,:signal,:remote_asset,'t','Temperature','float64')""")
            peer = dict(
                tenant_id=p["ct"],
                origin_installation_id=p["node"],
                origin_tenant_id=p["tenant"],
                peer_trust_id=p["recv"],
                key_version=1,
            )
            assert (await checkpoint(s, peer))["after"] == 0
            with pytest.raises(AppError):
                await receive(s, peer, packet.model_copy(update={"after": 1, "changes": packet.changes[1:]}))
            part = packet.model_copy(update={"through": 3, "changes": packet.changes[:3]})
            assert not (await receive(s, peer, part))["ready"]
            assert (await views.counts(s, p["ct"]))["active"] == 0
            rest = packet.model_copy(update={"after": 3, "changes": packet.changes[3:]})
            assert (await receive(s, peer, rest))["ready"]
            assert (await receive(s, peer, rest))["through"] == 7
            mirrored = (await views.timeline(s, p["ct"], actor_labels=True))["items"]
            assert len(mirrored) == 7
            assert all(row["replica"] and row["actor_label"] is None for row in mirrored)
            assert (await sql("SELECT count(*) FROM alarm_delivery_intents WHERE tenant_id=:ct")).scalar_one() == 0
            copied = (await views.incidents(s, views.args(p["ct"]), can_ack=True))["items"]
            assert len(copied) == 3 and all(not i["can_ack"] for i in copied)
            assert all(i["serving_point_id"] == p["remote_signal"] and
                       i["asset_id"] == p["remote_asset"] and
                       i["historian_token"] == str(p["remote_signal"]) for i in copied)
            replica_site, original_site = uuid4(), uuid4()
            await sql("""INSERT INTO replica_resources(center_id,tenant_id,origin_installation_id,origin_id,type_key,code,name)
                VALUES(:site,:ct,:node,:original,'plant','S','Factory')""", site=replica_site, original=original_site)
            await sql("""INSERT INTO replica_identity_map(id,tenant_id,origin_installation_id,origin_tenant_id,kind,origin_id,center_id)
                VALUES(:id,:ct,:node,:tenant,'resource',:original,:site)""", id=uuid4(), original=original_site, site=replica_site)
            await sql("UPDATE replica_resources SET mapped_parent_id=:site WHERE center_id=:remote_asset", site=replica_site)
            linked = (await views.incidents(s, views.args(p["ct"])))["items"]
            assert all(x["factory_id"] == replica_site for x in linked), [(x["factory_id"],x["asset_id"]) for x in linked]
            assert len(linked) == 3, linked
            assert all(x["origin_label"] == "Node Alpha" for x in linked)
            assert len((await views.incidents(s, views.args(p["ct"], origin_id=p["node"])))["items"]) == 3, [(x["origin_id"], p["node"]) for x in linked]
            assert len((await views.incidents(s, views.args(p["ct"], factory_id=replica_site)))["items"]) == 3
            assert len((await views.incidents(s, views.args(p["ct"], asset_id=p["remote_asset"])))["items"]) == 3
            filtered = await views.incidents(s, views.args(p["ct"], origin_id=p["node"],
                factory_id=replica_site, asset_id=p["remote_asset"]))
            assert len(filtered["items"]) == 3
            assert (await views.filter_options(s, p["ct"], "asset", origin_id=p["node"],
                factory_id=replica_site))["items"] == [{"id":p["remote_asset"],"label":"Equipment"}]
            assert (await views.filter_options(s, p["ct"], "factory"))["items"] == [
                {"id":replica_site,"label":"Factory"}]
            assert not (await views.incidents(s, views.args(p["ct"], asset_id=uuid4())))["items"]
            with pytest.raises(AppError):
                await service.ack(s, p["ct"], p["actor"], copied[0]["id"], "", copied[0]["revision"])
            # Center must infer a lost Edge even before the periodic fleet sweep updates its row.
            from factorix.application.alarms.sources import readings
            await sql("UPDATE fleet_installations SET last_seen_at=clock_timestamp()-interval '21 seconds' WHERE id=:fleet")
            targets = [{"source_kind": "edge", "source_id": p["fleet"]},
                       {"source_kind": "connection", "source_id": uuid4()},
                       {"source_kind": "system", "source_id": p["center"]}]
            samples = await readings(s, p["ct"], targets, datetime.now(timezone.utc))
            assert samples["edge", p["fleet"]].value == "OFFLINE"
            assert samples["system", p["center"]].freshness == "NO_DATA"
            await sql("UPDATE fleet_installations SET link_status='OFFLINE' WHERE id=:fleet")
            assert (await views.incidents(s, views.args(p["ct"])))["items"][0]["link_state"] == "LAST_KNOWN"
            await sql("UPDATE peer_trust SET state='REVOKED',revoked_at=now() WHERE id=:recv")
            assert (await views.timeline(s, p["ct"]))["items"] == []
            await sql("UPDATE installation_profile SET installation_id=:node,role='EDGE'")
            for name,bound,kind in (("H",1500,"HIGH"),("HH",1600,"HIGH_HIGH")):
                group=draft.model_copy(update={"name":name,"condition":kind,"threshold":bound,"clear_threshold":bound-10,
                    "activation_delay_ms":0,"clear_delay_ms":0,"group":"equipment-group","group_mode":"HIGHEST"})
                rr=await service.save_rule(s,p["tenant"],p["actor"],group)
                record=await service.rule_record(s,p["tenant"],rr["id"],lock=True)
                await service.process_rule(s,record,Sample(at=t,value=1650,quality="GOOD",freshness="FRESH"),1,p["worker"])
            shown=(await views.incidents(s,views.args(p["tenant"],state="active")))["items"]
            assert [x["condition"] for x in shown]==["HIGH_HIGH"]
            await service.process_rule(s,record,Sample(at=t+timedelta(seconds=1),value=1550,quality="GOOD",freshness="FRESH"),1,p["worker"])
            shown=(await views.incidents(s,views.args(p["tenant"],state="active")))["items"]
            assert [x["condition"] for x in shown]==["HIGH"]
            # Old measurements cannot naturally clear an incident from a different epoch.
            old_active = shown[0]["id"]
            high_rule = await service.rule_record(s, p["tenant"], shown[0]["rule_id"], lock=True)
            # Existing deployments may have an active incident but no epoch in runtime.
            high_rule["runtime"].pop("epoch", None)
            await service.process_rule(s, high_rule, Sample(at=t+timedelta(seconds=3), value=1400,
                quality="GOOD", freshness="FRESH"), 2, p["worker"])
            old_events = (await views.timeline(s, p["tenant"], incident_id=old_active))["items"]
            assert old_events[0]["transition"] == "ADMIN_CLOSE" and old_events[0]["origin_epoch"] == 1
            assert old_events[0]["note"] == "Telemetry epoch changed"
            await service.process_rule(s, high_rule, Sample(at=t+timedelta(seconds=4), value=1700,
                quality="GOOD", freshness="FRESH"), 2, p["worker"])
            new_active = (await views.incidents(s, views.args(p["tenant"], state="active")))["items"]
            assert len(new_active) == 1 and new_active[0]["origin_epoch"] == 2 and new_active[0]["id"] != old_active
            # A stale incident survives delayed/bad evidence and clears only on recovery.
            stale_draft = RuleDraft(name="Stale", source_kind="signal", source_id=p["signal"],
                                    condition="STALE", enabled=True)
            stale_rule = await service.save_rule(s, p["tenant"], p["actor"], stale_draft)
            async def stale_sample(offset, quality, freshness):
                row = await service.rule_record(s, p["tenant"], stale_rule["id"], lock=True)
                await service.process_rule(s, row, Sample(at=t+timedelta(seconds=offset), value=1,
                    quality=quality, freshness=freshness), 1, p["worker"])
                return row
            opened = await stale_sample(10, "GOOD", "STALE")
            incident = opened["active_incident"]
            assert incident
            await stale_sample(11, "GOOD", "DELAYED")
            await stale_sample(12, "BAD", "FRESH")
            await stale_sample(13, "UNKNOWN", "NO_DATA")
            assert (await service.rule_record(s, p["tenant"], stale_rule["id"]))["active_incident"] == incident
            await stale_sample(14, "GOOD", "FRESH")
            assert (await service.rule_record(s, p["tenant"], stale_rule["id"]))["active_incident"] is None
            events = (await views.timeline(s, p["tenant"], incident_id=incident))["items"]
            assert [x["transition"] for x in sorted(events, key=lambda x: x["sequence"])] == ["ACTIVATE", "CLEAR"]
            await s.rollback()
    finally:
        await engine.dispose()
