"""Ordered owner journal replication. Missing pages are retried; historical transitions never issue deliveries."""

from __future__ import annotations

import json
from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from factorix.application.replication.external_export import _owner_context, _shareable, _sources
from factorix.application.replication.read_access import replica_grants
from factorix.modules.common import execute, fetch_all, fetch_one
from factorix.platform.errors import AppError
from .contracts import Condition, Contract, Scalar, Severity, SourceKind

PATH = "/api/v1/replication/alarm-journal"
PAGE = 64


class Snapshot(Contract):
    id: UUID
    rule_id: UUID
    rule_revision: int = Field(ge=1, strict=True)
    rule_name: str = Field(max_length=160)
    source_kind: SourceKind
    source_id: UUID
    source_label: str = Field(max_length=512)
    severity: Severity
    condition: Condition
    value: Scalar
    quality: Literal["GOOD", "BAD", "UNCERTAIN", "STALE", "UNKNOWN"]
    state: Literal["ACTIVE", "CLEARED", "CLOSED"]
    activated_at: AwareDatetime
    cleared_at: AwareDatetime | None
    acked_at: AwareDatetime | None
    ack_by: UUID | None
    ack_note: str | None = Field(max_length=500)
    revision: int = Field(ge=1, strict=True)
    cause_id: UUID | None
    cause_label: str | None = Field(max_length=512)


class Change(Contract):
    id: UUID
    sequence: int = Field(gt=0, le=2**63 - 1, strict=True)
    transition: Literal["ACTIVATE", "CLEAR", "ACK", "ADMIN_CLOSE"]
    occurred_at: AwareDatetime
    actor: UUID | None
    note: str | None = Field(max_length=500)
    incident: Snapshot
    value: Scalar = None
    quality: Literal["GOOD","BAD","UNCERTAIN","STALE","UNKNOWN"] = "UNKNOWN"
    threshold: Scalar = None
    clear_threshold: float | None = None
    source_event_id: str | None = Field(default=None,max_length=256)
    source_at: AwareDatetime | None = None
    group: str = Field(default="",max_length=100)
    group_mode: Literal["ALL","HIGHEST"] = "ALL"


class Frame(Contract):
    epoch: int = Field(ge=1, le=2**63 - 1, strict=True)
    scope_revision: int = Field(ge=1, le=2**63 - 1, strict=True)
    policy_revision: int = Field(ge=1, le=2**63 - 1, strict=True)
    after: int = Field(ge=0, le=2**63 - 1, strict=True)
    through: int = Field(ge=0, le=2**63 - 1, strict=True)
    head: int = Field(ge=0, le=2**63 - 1, strict=True)
    changes: list[Change] = Field(max_length=PAGE)

    @model_validator(mode="after")
    def ordered(self):
        seq = [c.sequence for c in self.changes]
        if not self.after <= self.through <= self.head or self.through - self.after > PAGE or seq != sorted(set(seq)):
            raise ValueError("Invalid journal bounds")
        if any(not self.after < s <= self.through for s in seq):
            raise ValueError("Transition outside page boundaries")
        return self


def _unrestricted(ctx):
    scope = ctx["scope"]
    return (
        scope.get("mode", "ALL") == "ALL"
        and not any(scope.get(k) for k in ("denied_resource_ids", "denied_signal_ids", "denied_field_paths"))
        and not ctx.get("rules_json")
        and (ctx.get("default_mode") or "FULL_HISTORY") in {"LATEST", "FULL_HISTORY"}
    )


async def _origin_allowed(session, tenant, ctx, pairs):
    result = set()
    for kind in ("signal", "model_field"):
        ids = {sid for k, sid in pairs if k == kind}
        if ids:
            rows = await _sources(
                session, tenant, ctx, kind=kind, q="", after=None, source_id=None, ids=list(ids), limit=len(ids)
            )
            result.update((kind, r["id"]) for r in rows if _shareable(ctx, r, kind))
    if _unrestricted(ctx):
        result.update((k, s) for k, s in pairs if k == "system" and s == ctx["origin"])
        ids = [s for k, s in pairs if k == "connection"]
        if ids:
            rows = await fetch_all(
                session,
                "SELECT id FROM connections WHERE tenant_id=:tenant AND id=ANY(CAST(:ids AS uuid[])) AND status='ACTIVE' AND archived_at IS NULL",
                {"tenant": tenant, "ids": ids},
            )
            result.update(("connection", r["id"]) for r in rows)
    return result


async def center_context(session, peer, *, lock=False):
    row = await fetch_one(
        session,
        """SELECT e.current_epoch AS epoch,t.export_scope_json AS scope,t.id AS trust,
             COALESCE(p.revision,1) AS policy_revision,p.default_mode,p.rules_json,e.origin_installation_id AS origin
        FROM peer_trust t JOIN fleet_installations f ON f.tenant_id=t.tenant_id AND f.id=t.fleet_installation_id
         AND f.origin_installation_id=t.peer_installation_id AND f.origin_tenant_id=t.peer_tenant_id
        JOIN replica_origin_epochs e ON e.tenant_id=t.tenant_id AND e.origin_installation_id=f.origin_installation_id
         AND e.origin_tenant_id=f.origin_tenant_id
        LEFT JOIN sync_policies p ON p.tenant_id=t.tenant_id AND p.origin_installation_id=f.origin_installation_id
       WHERE t.tenant_id=:tenant AND t.id=:trust AND t.peer_installation_id=:origin AND t.peer_tenant_id=:otid
         AND t.key_version=:key AND t.direction='CENTER_TO_EDGE' AND t.state='ACTIVE' AND t.revoked_at IS NULL
         AND NOT t.security_suspended AND NOT t.sync_paused AND (t.expires_at IS NULL OR t.expires_at>now())
         AND f.enrollment_state='CONFIRMED' AND f.revoked_at IS NULL AND NOT f.desired_paused
    """
        + (" FOR SHARE OF t,e" if lock else ""),
        dict(
            tenant=peer["tenant_id"],
            trust=peer["peer_trust_id"],
            origin=peer["origin_installation_id"],
            otid=peer["origin_tenant_id"],
            key=peer["key_version"],
        ),
    )
    if row and isinstance(row["scope"], dict):
        row["scope_revision"] = int(row["scope"].get("scope_revision") or 1)
        return row
    return None


async def _mapped_allowed(session, tenant, origin, otid, ctx, pairs):
    ids = list({sid for _, sid in pairs})
    if not ids:
        return set()
    rows = await fetch_all(
        session,
        """SELECT im.kind,im.origin_id,im.center_id,NULL::text AS field_path
          FROM replica_identity_map im WHERE im.tenant_id=:tenant AND im.origin_installation_id=:origin AND im.origin_tenant_id=:otid
           AND im.kind='signal' AND im.origin_id=ANY(CAST(:ids AS uuid[]))
        UNION ALL SELECT 'model_field',i.field_id,im.center_id,i.field_path FROM integration_model_fields i
          JOIN replica_identity_map im ON im.center_id=i.model_id AND im.tenant_id=i.tenant_id AND im.kind='model'
         WHERE i.tenant_id=:tenant AND i.replica AND i.active AND im.origin_installation_id=:origin AND im.origin_tenant_id=:otid
           AND i.field_id=ANY(CAST(:ids AS uuid[]))""",
        dict(tenant=tenant, origin=origin, otid=otid, ids=ids),
    )
    grants = await replica_grants(session, tenant, [r["center_id"] for r in rows]) if rows else {}
    allowed = {
        (r["kind"], r["origin_id"])
        for r in rows
        if (g := grants.get(r["center_id"])) and g.origin == origin and g.allows(r["field_path"])
    }
    if _unrestricted(ctx):
        allowed.add(("system", origin))
        links = await fetch_all(
            session,
            """SELECT origin_id FROM replica_connections WHERE tenant_id=:tenant
           AND origin_installation_id=:origin AND origin_id=ANY(CAST(:ids AS uuid[])) AND accessible AND status='ACTIVE'""",
            dict(tenant=tenant, origin=origin, ids=ids),
        )
        allowed.update(("connection", r["origin_id"]) for r in links)
    return pairs & allowed


async def checkpoint(session, peer):
    ctx = await center_context(session, peer)
    if not ctx:
        return None
    row = await fetch_one(
        session,
        """SELECT last_sequence FROM alarm_replica_checkpoints WHERE tenant_id=:tenant
         AND trust_id=:trust AND origin_id=:origin AND origin_epoch=:epoch AND scope_revision=:scope_revision
         AND policy_revision=:policy_revision""",
        {**ctx, "tenant": peer["tenant_id"]},
    )
    return {k: ctx[k] for k in ("epoch", "scope_revision", "policy_revision")} | {
        "after": row["last_sequence"] if row else 0
    }


async def outgoing(session, tenant, trust, checkpoint):
    ctx = await _owner_context(session, tenant)
    if not ctx or ctx["trust"] != trust["id"] or ctx["key_version"] != trust["key_version"]:
        return None
    if any(checkpoint.get(k) != ctx[k] for k in ("epoch", "scope_revision", "policy_revision")):
        return None
    after = checkpoint.get("after")
    if type(after) is not int or not 0 <= after < 2**63:
        return None
    head = await fetch_one(
        session,
        "SELECT last_sequence FROM alarm_journal_heads WHERE tenant_id=:tenant AND origin_id=:origin AND origin_epoch=:epoch",
        {**ctx, "tenant": tenant},
    )
    if not head or after >= head["last_sequence"]:
        return None
    high = head["last_sequence"]
    rows = await fetch_all(
        session,
        """SELECT a.*,t.id AS transition_id,t.sequence,t.transition,t.occurred_at,t.actor,t.note,t.payload
        FROM alarm_transitions t JOIN alarm_incidents a ON a.tenant_id=t.tenant_id AND a.id=t.incident_id
        WHERE t.tenant_id=:tenant AND t.origin_id=:origin AND t.origin_epoch=:epoch AND NOT a.replica
          AND t.sequence>:after AND t.sequence<=:head ORDER BY t.sequence LIMIT :limit""",
        {**ctx, "tenant": tenant, "after": after, "head": high, "limit": PAGE},
    )
    if not rows or rows[0]["sequence"] != after + 1 or rows[-1]["sequence"] - after != len(rows):
        raise AppError(409, "ALARM_JOURNAL_GAP", "The owner journal has a gap.")
    allowed = await _origin_allowed(session, tenant, ctx, {(r["source_kind"], r["source_id"]) for r in rows})
    causes = {("connection",r["cause_id"]) for r in rows if r["cause_id"] is not None}
    allowed_causes = await _origin_allowed(session,tenant,ctx,causes) if causes else set()
    changes = []
    for r in rows:
        if (r["source_kind"], r["source_id"]) not in allowed:
            continue
        projection = {k: r[k] for k in Snapshot.model_fields if k not in {"value", "id"}}
        if r["cause_id"]!=r["source_id"] and ("connection",r["cause_id"]) not in allowed_causes:
            projection.update(cause_id=None,cause_label=None)
        evidence = {k:r["payload"][k] for k in ("value","quality","threshold","clear_threshold","source_event_id","source_at","group","group_mode")
                    if k in r["payload"]}
        changes.append(
            Change(
                **evidence,
                id=r["transition_id"],
                sequence=r["sequence"],
                transition=r["transition"],
                occurred_at=r["occurred_at"],
                actor=r["actor"],
                note=r["note"],
                incident=Snapshot(id=r["origin_incident_id"], value=r["value_json"], **projection),
            )
        )
    return Frame(
        epoch=ctx["epoch"],
        scope_revision=ctx["scope_revision"],
        policy_revision=ctx["policy_revision"],
        after=after,
        through=rows[-1]["sequence"],
        head=high,
        changes=changes,
    )


async def receive(session, peer, frame: Frame):
    tenant, origin, otid = peer["tenant_id"], peer["origin_installation_id"], peer["origin_tenant_id"]
    ctx = await center_context(session, peer, lock=True)
    if not ctx or any(getattr(frame, k) != ctx[k] for k in ("epoch", "scope_revision", "policy_revision")):
        raise AppError(409, "ALARM_CONTEXT_CHANGED", "Refresh the origin epoch and policy.")
    params = {
        **ctx,
        "tenant": tenant,
        "after": frame.after,
        "through": frame.through,
        "ready": frame.through == frame.head,
    }
    await execute(
        session,
        """INSERT INTO alarm_replica_checkpoints(tenant_id,trust_id,origin_id,origin_epoch,scope_revision,policy_revision)
        VALUES(:tenant,:trust,:origin,:epoch,:scope_revision,:policy_revision) ON CONFLICT DO NOTHING""",
        params,
    )
    saved = await fetch_one(
        session,
        """SELECT * FROM alarm_replica_checkpoints WHERE tenant_id=:tenant AND trust_id=:trust
        AND origin_id=:origin AND origin_epoch=:epoch FOR UPDATE""",
        params,
    )
    same = saved["scope_revision"] == ctx["scope_revision"] and saved["policy_revision"] == ctx["policy_revision"]
    last = saved["last_sequence"] if same else 0
    if same and frame.through <= last:
        return {"through": last, "ready": saved["ready"]}
    if frame.after != last:
        raise AppError(409, "ALARM_JOURNAL_GAP", "Resume at the confirmed owner sequence.")
    allowed = await _mapped_allowed(
        session, tenant, origin, otid, ctx, {(c.incident.source_kind, c.incident.source_id) for c in frame.changes}
    )
    for change in frame.changes:
        snap = change.incident
        if (snap.source_kind, snap.source_id) not in allowed:
            # Catalog may still be materializing a source. Do not acknowledge a page with
            # missing authorization or silently lose an otherwise permitted transition.
            raise AppError(409, "ALARM_CATALOG_PENDING", "Reconcile the origin catalog and retry.")
        values = {
            **params,
            **snap.model_dump(exclude={"id", "value"}),
            "iid": uuid4(),
            "owner_iid": snap.id,
            "value": json.dumps(snap.value),
        }
        incident = await fetch_one(
            session,
            """INSERT INTO alarm_incidents(id,tenant_id,origin_id,origin_epoch,origin_incident_id,
            rule_id,rule_revision,rule_name,source_kind,source_id,source_label,severity,condition,value_json,quality,state,
            activated_at,cleared_at,acked_at,ack_by,ack_note,revision,replica,cause_id,cause_label)
            VALUES(:iid,:tenant,:origin,:epoch,:owner_iid,:rule_id,:rule_revision,:rule_name,:source_kind,:source_id,
               :source_label,:severity,:condition,CAST(:value AS jsonb),:quality,:state,:activated_at,:cleared_at,
               :acked_at,:ack_by,:ack_note,:revision,true,:cause_id,:cause_label)
            ON CONFLICT(tenant_id,origin_id,origin_epoch,origin_incident_id) DO UPDATE
              SET state=excluded.state,cleared_at=excluded.cleared_at,acked_at=excluded.acked_at,ack_by=excluded.ack_by,
                  ack_note=excluded.ack_note,quality=excluded.quality,value_json=excluded.value_json,revision=excluded.revision
              WHERE alarm_incidents.replica AND alarm_incidents.revision<excluded.revision
                AND alarm_incidents.rule_id=excluded.rule_id AND alarm_incidents.rule_revision=excluded.rule_revision
                AND alarm_incidents.source_id=excluded.source_id AND alarm_incidents.source_kind=excluded.source_kind
            RETURNING id""",
            values,
        )
        if not incident:
            incident = await fetch_one(
                session,
                """SELECT id FROM alarm_incidents WHERE tenant_id=:tenant AND origin_id=:origin
                AND origin_epoch=:epoch AND origin_incident_id=:owner_iid AND replica AND rule_id=:rule_id
                AND rule_revision=:rule_revision AND source_kind=:source_kind AND source_id=:source_id""",
                values,
            )
            if not incident:
                raise AppError(409, "ALARM_IDENTITY_CHANGED", "The incident identity does not match the owner.")
        existing = await fetch_one(
            session,
            """SELECT origin_transition_id,incident_id,transition FROM alarm_transitions
            WHERE tenant_id=:tenant AND origin_id=:origin AND origin_epoch=:epoch AND sequence=:seq""",
            {**params, "seq": change.sequence},
        )
        if existing:
            if (existing["origin_transition_id"], existing["incident_id"], existing["transition"]) != (
                change.id,
                incident["id"],
                change.transition,
            ):
                raise AppError(409, "ALARM_JOURNAL_CONFLICT", "The confirmed transition changed.")
            continue
        await execute(
            session,
            """INSERT INTO alarm_transitions(id,tenant_id,incident_id,origin_id,origin_epoch,sequence,
            origin_transition_id,transition,occurred_at,actor,note,payload)
            VALUES(:id,:tenant,:incident,:origin,:epoch,:sequence,:oid,:transition,:at,:actor,:note,CAST(:payload AS jsonb))""",
            {
                **params,
                "id": uuid4(),
                "incident": incident["id"],
                "sequence": change.sequence,
                "oid": change.id,
                "transition": change.transition,
                "at": change.occurred_at,
                "actor": change.actor,
                "note": change.note,
                "payload": json.dumps(change.model_dump(mode="json", include={
                    "value","quality","threshold","clear_threshold","source_event_id","source_at","group","group_mode"})),
            },
        )
    await execute(
        session,
        """UPDATE alarm_replica_checkpoints SET last_sequence=:through,scope_revision=:scope_revision,
        policy_revision=:policy_revision,ready=:ready,last_seen_at=now() WHERE tenant_id=:tenant AND trust_id=:trust
        AND origin_id=:origin AND origin_epoch=:epoch""",
        params,
    )
    return {"through": frame.through, "ready": params["ready"]}


async def visible_mirrors(session, tenant):
    sources = await fetch_all(
        session,
        """SELECT DISTINCT a.origin_id,a.source_kind,a.source_id,c.origin_epoch,
        t.id AS peer_trust_id,t.key_version,t.peer_tenant_id AS origin_tenant_id
        FROM alarm_incidents a JOIN alarm_replica_checkpoints c ON c.tenant_id=a.tenant_id AND c.origin_id=a.origin_id
         AND c.origin_epoch=a.origin_epoch AND c.ready
        JOIN peer_trust t ON t.id=c.trust_id AND t.tenant_id=c.tenant_id AND t.peer_installation_id=a.origin_id
        LEFT JOIN sync_policies p ON p.tenant_id=c.tenant_id AND p.origin_installation_id=c.origin_id
        WHERE a.tenant_id=:tenant AND a.replica AND c.scope_revision=COALESCE((t.export_scope_json->>'scope_revision')::bigint,1)
         AND c.policy_revision=COALESCE(p.revision,1)""",
        {"tenant": tenant},
    )
    groups = {}
    for r in sources:
        key = (r["origin_id"], r["origin_tenant_id"], r["peer_trust_id"], r["key_version"], r["origin_epoch"])
        groups.setdefault(key, set()).add((r["source_kind"], r["source_id"]))
    result = []
    for (origin, otid, trust, keyver, epoch), pairs in groups.items():
        peer = dict(
            origin_installation_id=origin,
            origin_tenant_id=otid,
            tenant_id=tenant,
            peer_trust_id=trust,
            key_version=keyver,
        )
        ctx = await center_context(session, peer)
        if not ctx or ctx["epoch"] != epoch:
            continue
        visible = await _mapped_allowed(session, tenant, origin, otid, ctx, pairs)
        result.extend(dict(origin=str(origin), kind=k, source=str(sid), epoch=epoch) for k, sid in visible)
    return json.dumps(result)
