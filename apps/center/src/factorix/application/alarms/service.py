"""Owner-scoped alarm configuration and serializable incident/journal mutations."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from factorix.modules.common import audit, execute, fetch_all, fetch_one
from factorix.platform.errors import AppError

from .contracts import RuleDraft, Sample
from .evaluator import advance, clear_threshold
from .sources import catalog, readings, valid_source


def unavailable():
    return AppError(404, "ALARM_NOT_FOUND", "The requested alarm is unavailable.")


def changed():
    return AppError(409, "ALARM_REVISION_CHANGED", "Reload the current alarm before applying this change.")


async def profile(session, tenant):
    result = await fetch_one(
        session,
        """SELECT i.installation_id,i.role,COALESCE(g.active_epoch,1) AS epoch
        FROM installation_profile i LEFT JOIN telemetry_generations g ON g.tenant_id=:tenant WHERE i.singleton_id=1""",
        {"tenant": tenant},
    )
    if not result:
        raise AppError(409, "INSTALLATION_REQUIRED", "Complete installation setup to use alarms.")
    return result


def rule_view(row):
    return {
        **row["spec"],
        "id": row["id"],
        "revision": row["revision"],
        "origin_id": row["origin_id"],
        "source_label": row["source_label"],
        "read_only": False,
        "updated_at": row["updated_at"],
    }


async def rule_record(session, tenant, rule_id, *, lock=False):
    row = await fetch_one(
        session,
        "SELECT * FROM alarm_rules WHERE tenant_id=:tenant AND id=:id" + (" FOR UPDATE" if lock else ""),
        {"tenant": tenant, "id": rule_id},
    )
    if row is None:
        raise unavailable()
    return row


async def save_rule(
    session, tenant, actor, rule: RuleDraft, *, rule_id=None, expected_revision=None, reason=None, correlation=None
):
    owner = await profile(session, tenant)
    prev = await rule_record(session, tenant, rule_id, lock=True) if rule_id else None
    if prev and (prev["origin_id"] != owner["installation_id"] or prev["revision"] != expected_revision):
        raise changed()
    sources = await catalog(
        session,
        tenant,
        owner["installation_id"],
        owner["role"],
        kind=rule.source_kind,
        source_id=rule.source_id,
        limit=1,
    )
    if not sources or not valid_source(rule, sources[0]):
        raise AppError(
            422, "ALARM_SOURCE_UNAVAILABLE", "The source is unavailable or incompatible with this condition."
        )
    rid = rule_id or uuid4()
    config = rule.model_dump(mode="json")
    if prev and config == prev["spec"]:
        return rule_view(prev)
    revision = prev["revision"] + 1 if prev else 1
    if prev and prev["active_incident"]:
        if not reason or not reason.strip():
            raise AppError(
                409, "ACTIVE_ALARM_IMPACT", "Provide the administrative closure reason for the active incident."
            )
        await close_incident(session, tenant, prev, actor, reason, datetime.now(timezone.utc))
    if rule.destination_ids:
        outputs = await fetch_all(
            session,
            """SELECT id FROM integration_outputs WHERE tenant_id=:tenant
            AND installation_id=:installation AND id=ANY(CAST(:ids AS uuid[])) AND trigger='alarm'
            AND state IN ('ACTIVE','PAUSED') AND (scope_json->'rule_ids') ? :rule""",
            {"tenant": tenant, "installation": owner["installation_id"], "rule": str(rid), "ids": rule.destination_ids},
        )
        if {o["id"] for o in outputs} != set(rule.destination_ids):
            raise AppError(422, "ALARM_DESTINATION_UNAVAILABLE", "Select alarm-enabled outputs from this installation.")
    params = {
        "id": rid,
        "tenant": tenant,
        "origin": owner["installation_id"],
        "source": rule.source_id,
        "kind": rule.source_kind,
        "name": rule.name.strip(),
        "label": sources[0]["path"],
        "enabled": rule.enabled,
        "rev": revision,
        "spec": json.dumps(config),
        "actor": actor,
        "reason": reason,
    }
    await execute(
        session,
        """INSERT INTO alarm_rules(id,tenant_id,origin_id,name,source_kind,source_id,source_label,enabled,revision,spec)
            VALUES(:id,:tenant,:origin,:name,:kind,:source,:label,:enabled,:rev,CAST(:spec AS jsonb))
            ON CONFLICT(id) DO UPDATE SET name=excluded.name,source_kind=excluded.source_kind,source_id=excluded.source_id,
            source_label=excluded.source_label,enabled=excluded.enabled,revision=excluded.revision,spec=excluded.spec,
            runtime='{}',active_incident=NULL,owner_generation=NULL,next_due=now(),updated_at=now()""",
        params,
    )
    await execute(
        session,
        """INSERT INTO alarm_rule_revisions(tenant_id,rule_id,revision,spec,actor,reason)
                    VALUES(:tenant,:id,:rev,CAST(:spec AS jsonb),:actor,:reason)""",
        params,
    )
    await audit(
        session,
        tenant_id=tenant,
        actor_id=actor,
        entity_type="alarm_rule",
        entity_id=rid,
        event_type="ALARM_RULE_UPDATED" if prev else "ALARM_RULE_CREATED",
        correlation_id=correlation or uuid4().hex,
        before={"revision": prev["revision"]} if prev else None,
        after={"revision": revision, "enabled": rule.enabled},
    )
    if prev:
        await execute(
            session,
            "DELETE FROM alarm_pending_samples WHERE tenant_id=:tenant AND rule_id=:id AND rule_revision<:rev",
            params,
        )
    return rule_view(await rule_record(session, tenant, rid))


async def incident_record(session, tenant, iid, *, lock=False):
    row = await fetch_one(
        session,
        "SELECT * FROM alarm_incidents WHERE tenant_id=:tenant AND id=:id" + (" FOR UPDATE" if lock else ""),
        {"tenant": tenant, "id": iid},
    )
    if not row:
        raise unavailable()
    return row


async def journal(session, incident, transition, at, *, actor=None, note=None, destinations=(), sample=None):
    params = {"tenant": incident["tenant_id"], "origin": incident["origin_id"], "epoch": incident["origin_epoch"]}
    head = await fetch_one(
        session,
        """INSERT INTO alarm_journal_heads(tenant_id,origin_id,origin_epoch,last_sequence)
        VALUES(:tenant,:origin,:epoch,1) ON CONFLICT(tenant_id,origin_id,origin_epoch) DO UPDATE
        SET last_sequence=alarm_journal_heads.last_sequence+1 RETURNING last_sequence""",
        params,
    )
    eid = uuid4()
    seq = head["last_sequence"]
    envelope = {
        "type": "alarm.transition",
        "event_id": str(eid),
        "rule_id": str(incident["rule_id"]),
        "incident_id": str(incident["origin_incident_id"]),
        "origin_id": str(incident["origin_id"]),
        "origin_epoch": incident["origin_epoch"],
        "rule_revision": incident["rule_revision"],
        "sequence": seq,
        "transition": transition,
        "occurred_at": at.isoformat(),
        "severity": incident["severity"],
        "source_kind": incident["source_kind"],
        "source_id": str(incident["source_id"]),
        "value": incident["value_json"],
        "quality": incident["quality"],
    }
    saved = await fetch_one(session, """SELECT spec FROM alarm_rule_revisions WHERE tenant_id=:tenant AND rule_id=:rule
        AND revision=:revision""", {**params, "rule":incident["rule_id"], "revision":incident["rule_revision"]})
    config = saved["spec"] if saved else {}
    evidence = {**envelope, "threshold":config.get("threshold"), "clear_threshold":clear_threshold(RuleDraft.model_validate(config)) if config else None,
                "group":config.get("group",""), "group_mode":config.get("group_mode","ALL"),
                "source_event_id":sample.source_event_id if sample else None,
                "source_at":sample.source_at.isoformat() if sample and sample.source_at else None}
    await execute(
        session,
        """INSERT INTO alarm_transitions(id,tenant_id,incident_id,origin_id,origin_epoch,sequence,
        origin_transition_id,transition,occurred_at,actor,note,payload)
        VALUES(:eid,:tenant,:incident,:origin,:epoch,:seq,:eid,:kind,:at,:actor,:note,CAST(:payload AS jsonb))""",
        {
            **params,
            "eid": eid,
            "incident": incident["id"],
            "seq": seq,
            "kind": transition,
            "at": at,
            "actor": actor,
            "note": note,
            "payload": json.dumps(evidence),
        },
    )
    if destinations:
        await execute(
            session,
            """INSERT INTO alarm_delivery_intents(tenant_id,transition_id,output_id)
            SELECT :tenant,:eid,id FROM unnest(CAST(:ids AS uuid[])) d(id) ON CONFLICT DO NOTHING""",
            {**params, "eid": eid, "ids": list(destinations)},
        )
        from factorix.application.integration_outputs.events import enqueue_event

        await enqueue_event(session, incident["tenant_id"], list(destinations), envelope)


async def close_incident(session, tenant, rule, actor, reason, at):
    row = await fetch_one(
        session,
        """UPDATE alarm_incidents SET state='CLOSED',cleared_at=:at,revision=revision+1
         WHERE tenant_id=:tenant AND id=:iid AND state='ACTIVE' AND NOT replica RETURNING *""",
        {"at": at, "tenant": tenant, "iid": rule["active_incident"]},
    )
    if row:
        await journal(
            session, row, "ADMIN_CLOSE", at, actor=actor, note=reason, destinations=rule["spec"]["destination_ids"]
        )


async def ack(session, tenant, actor, iid, note, expected_revision):
    incident = await incident_record(session, tenant, iid, lock=True)
    if incident["replica"]:
        raise AppError(403, "ALARM_NOT_OWNER", "Acknowledge this incident on its owning installation.")
    if incident["acked_at"] is not None:
        return incident
    if incident["state"] not in {"ACTIVE", "CLEARED"} or incident["revision"] != expected_revision:
        raise changed()
    at = datetime.now(timezone.utc)
    row = await fetch_one(
        session,
        """UPDATE alarm_incidents SET acked_at=:at,ack_by=:actor,ack_note=:note,revision=revision+1
        WHERE id=:id AND tenant_id=:tenant RETURNING *""",
        {"at": at, "actor": actor, "note": note, "id": iid, "tenant": tenant},
    )
    rule = await rule_record(session, tenant, row["rule_id"])
    await journal(session, row, "ACK", at, actor=actor, note=note, destinations=rule["spec"]["destination_ids"])
    await audit(
        session,
        tenant_id=tenant,
        actor_id=actor,
        entity_type="alarm_incident",
        entity_id=iid,
        event_type="ALARM_ACKNOWLEDGED",
        correlation_id=uuid4().hex,
        before={"revision": expected_revision},
        after={"revision": row["revision"]},
    )
    return row


async def process_rule(session, row, sample, epoch, worker, *, sequence=-1):
    config = RuleDraft.model_validate(row["spec"])
    runtime = row["runtime"] or {}
    active = row["active_incident"]
    at = sample.at
    previous_epoch = runtime.get("epoch")
    if active and previous_epoch is None:
        # Pre-fence active incidents already carry their immutable origin epoch.
        previous = await incident_record(session, row["tenant_id"], active)
        previous_epoch = previous["origin_epoch"]
    if previous_epoch != epoch:
        if active:
            await close_incident(session, row["tenant_id"], row, None, "Telemetry epoch changed", at)
            active = None
        runtime = {}
    if sample.source_event_id and runtime.get("last_event"):
        last_at, last_id = runtime["last_event"]
        previous = (datetime.fromisoformat(last_at), runtime.get("last_event_sequence", -1), last_id)
        if (at, sequence, sample.source_event_id) <= previous:
            return
    state, edge = advance(
        config, runtime, sample, active=bool(active), continuous=row["owner_generation"] == worker
    )
    state["epoch"] = epoch
    if sample.source_event_id:
        state["last_event"] = [at.isoformat(), sample.source_event_id]
        state["last_event_sequence"] = sequence
    elif runtime.get("last_event"):
        state["last_event"] = runtime["last_event"]
        state["last_event_sequence"] = runtime.get("last_event_sequence", -1)
    if edge == "ACTIVATE":
        active = uuid4()
        opened = await fetch_one(
            session,
            """INSERT INTO alarm_incidents(id,tenant_id,origin_id,origin_epoch,origin_incident_id,
            rule_id,rule_revision,rule_name,source_kind,source_id,source_label,severity,condition,value_json,quality,state,
            activated_at,revision,replica,cause_id,cause_label,source_event_id)
            VALUES(:iid,:tenant,:origin,:epoch,:iid,:rule,:rev,:name,:kind,:source,:label,:severity,:condition,
                   CAST(:value AS jsonb),:quality,'ACTIVE',:at,1,false,:cause,:cause_label,:event) RETURNING *""",
            {
                "iid": active,
                "tenant": row["tenant_id"],
                "origin": row["origin_id"],
                "epoch": epoch,
                "rule": row["id"],
                "rev": row["revision"],
                "name": row["name"],
                "kind": row["source_kind"],
                "source": row["source_id"],
                "label": row["source_label"],
                "severity": config.severity,
                "condition": config.condition,
                "value": json.dumps(sample.value),
                "quality": sample.quality,
                "at": at,
                "event": sample.source_event_id,
                "cause": row["source_id"] if config.condition in {"CONNECTION_LOST", "EDGE_OFFLINE"} else sample.cause_id,
                "cause_label": row["source_label"] if config.condition in {"CONNECTION_LOST", "EDGE_OFFLINE"} else sample.cause_label,
            },
        )
        await journal(session, opened, edge, at, destinations=config.destination_ids, sample=sample)
    elif edge == "CLEAR":
        closed = await fetch_one(
            session,
            """UPDATE alarm_incidents SET state='CLEARED',cleared_at=:at,revision=revision+1,
            value_json=CAST(:value AS jsonb),quality=:quality WHERE id=:id AND tenant_id=:tenant AND state='ACTIVE' RETURNING *""",
            {
                "at": at,
                "value": json.dumps(sample.value),
                "quality": sample.quality,
                "id": active,
                "tenant": row["tenant_id"],
            },
        )
        if closed:
            await journal(session, closed, edge, at, destinations=config.destination_ids, sample=sample)
        active = None
    await execute(
        session,
        """UPDATE alarm_rules SET runtime=CAST(:runtime AS jsonb),active_incident=:iid,
        next_due=:next,owner_generation=:worker WHERE id=:id AND tenant_id=:tenant""",
        {
            "runtime": json.dumps(state),
            "iid": active,
            "next": at + timedelta(milliseconds=500),
            "worker": worker,
            "id": row["id"],
            "tenant": row["tenant_id"],
        },
    )
    row.update(runtime=state, active_incident=active, owner_generation=worker)


async def tick(session, worker, limit=100):
    now = datetime.now(timezone.utc)
    rows = await fetch_all(
        session,
        """SELECT r.*,COALESCE(e.active_epoch,1) AS epoch FROM alarm_rules r
        JOIN installation_profile i ON i.singleton_id=1 AND i.installation_id=r.origin_id
        LEFT JOIN telemetry_generations e ON e.tenant_id=r.tenant_id WHERE r.enabled AND r.next_due<=:now
        ORDER BY r.next_due,r.id LIMIT :limit FOR UPDATE OF r SKIP LOCKED""",
        {"now": now, "limit": limit},
    )
    if not rows:
        return 0
    queued = await fetch_all(
        session,
        """
        SELECT r.id,p.event_id,p.received_at,p.source_at,p.value_json,p.quality,p.epoch,p.source_seq
          FROM unnest(CAST(:ids AS uuid[]), CAST(:epochs AS bigint[])) AS due(rule_id, epoch)
          JOIN alarm_rules r ON r.id=due.rule_id
          JOIN LATERAL (
              SELECT s.*, COALESCE((s.value_json->>'sequence')::bigint, -1) AS source_seq
              FROM alarm_pending_samples s WHERE s.tenant_id=r.tenant_id AND s.rule_id=r.id
                AND s.rule_revision=r.revision AND s.received_at <= :now AND s.epoch <= due.epoch
              ORDER BY s.received_at,source_seq,s.event_id COLLATE "C",s.epoch LIMIT 65
          ) p ON true ORDER BY r.id,p.received_at,p.source_seq,p.event_id COLLATE "C",p.epoch
    """,
        {"ids": [r["id"] for r in rows], "epochs": [r["epoch"] for r in rows], "now": now},
    )
    by_rule = {}
    for item in queued:
        by_rule.setdefault(item["id"], []).append(item)
    by_tenant = {}
    for row in rows:
        by_tenant.setdefault(row["tenant_id"], []).append(row)
    for tenant, rules in by_tenant.items():
        samples = await readings(session, tenant, rules, now)
        for rule in rules:
            events = by_rule.get(rule["id"], [])
            consumed = []
            for item in events[:64]:
                if item["received_at"] > now or item["epoch"] > rule["epoch"]:
                    continue
                if item["epoch"] < rule["epoch"]:
                    # A reset fenced out this older epoch. It can never drive the active rule.
                    consumed.append(item)
                    continue
                # Scheduler delay does not invalidate evidence that was fresh when received.
                valid = timedelta(0) <= item["received_at"] - item["source_at"] <= timedelta(seconds=3)
                qual = item["quality"] if item["quality"] in {"GOOD", "BAD", "UNCERTAIN"} else "UNKNOWN"
                value = item["value_json"]
                if isinstance(value, dict):
                    if value.get("version") != 1 or type(value.get("sequence")) is not int:
                        raise ValueError("Unsupported pending alarm sample")
                    value = value["value"]
                await process_rule(
                    session,
                    rule,
                    Sample(
                        at=item["received_at"],
                        value=value,
                        quality=qual,
                        freshness="FRESH" if valid else "STALE",
                        source_event_id=item["event_id"],
                        source_at=item["source_at"],
                    ),
                    rule["epoch"],
                    worker,
                    sequence=item.get("source_seq", -1),
                )
                consumed.append(item)
            if consumed:
                # Never acknowledge a range. A writer may commit an older timestamp
                # between the queue read and this statement under READ COMMITTED.
                await execute(
                    session,
                    """DELETE FROM alarm_pending_samples p
                    USING unnest(CAST(:epochs AS bigint[]), CAST(:events AS text[])) AS done(epoch, event_id)
                    WHERE p.tenant_id=:tenant AND p.rule_id=:rule AND p.rule_revision=:rev
                      AND p.epoch=done.epoch AND p.event_id=done.event_id""",
                    {
                        "tenant": tenant,
                        "rule": rule["id"],
                        "rev": rule["revision"],
                        "epochs": [item["epoch"] for item in consumed],
                        "events": [item["event_id"] for item in consumed],
                    },
                )
            if len(events) > 64:
                await execute(session, "UPDATE alarm_rules SET next_due=now() WHERE id=:id", {"id": rule["id"]})
                continue
            sample = samples.get((rule["source_kind"], rule["source_id"]), Sample(at=now))
            await process_rule(session, rule, sample, rule["epoch"], worker)
    return len(rows)
