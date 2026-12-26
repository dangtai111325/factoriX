"""Alarm lists, counts and history use the same visibility and action predicates."""

from .replication import visible_mirrors

from factorix.modules.common import fetch_all, fetch_one


_SCOPE = """
    FROM alarm_incidents a
    LEFT JOIN fleet_installations f ON a.replica AND f.tenant_id=a.tenant_id AND f.origin_installation_id=a.origin_id
       AND f.enrollment_state='CONFIRMED' AND f.revoked_at IS NULL
    WHERE a.tenant_id=:tenant AND (NOT a.replica OR (f.id IS NOT NULL AND EXISTS (
       SELECT FROM jsonb_to_recordset(CAST(:visible AS jsonb)) v(origin uuid,kind text,source uuid,epoch bigint)
       WHERE v.origin=a.origin_id AND v.kind=a.source_kind AND v.source=a.source_id AND v.epoch=a.origin_epoch)))
"""
_FILTER = """
    AND (CAST(:orig AS uuid) IS NULL OR a.origin_id=:orig)
    AND (CAST(:rule AS uuid) IS NULL OR a.rule_id=:rule)
    AND (CAST(:source AS uuid) IS NULL OR a.source_id=:source)
    AND (CAST(:incident AS uuid) IS NULL OR a.id=:incident)
    AND (:severity='' OR a.severity=:severity)
    AND (:q='' OR strpos(lower(a.rule_name || ' ' || a.source_label),lower(:q))>0)
    AND (:phase='all' OR (:phase='active' AND a.state='ACTIVE') OR
         (:phase='needs_action' AND a.acked_at IS NULL AND a.state IN ('ACTIVE','CLEARED')))
"""


def args(tenant, *, origin_id=None, rule_id=None, source_id=None, incident_id=None, severity="", q="", state="all"):
    return dict(
        tenant=tenant,
        orig=origin_id,
        rule=rule_id,
        source=source_id,
        incident=incident_id,
        severity=severity,
        q=q.strip(),
        phase=state,
    )


def incident_view(r, *, ack):
    return {
        k: r[k]
        for k in (
            "id",
            "rule_id",
            "rule_name",
            "rule_revision",
            "source_kind",
            "source_id",
            "source_label",
            "origin_id",
            "origin_epoch",
            "origin_incident_id",
            "severity",
            "condition",
            "quality",
            "state",
            "activated_at",
            "cleared_at",
            "acked_at",
            "ack_by",
            "ack_note",
            "revision",
            "cause_id",
            "cause_label",
        )
    } | {
        "value": r["value_json"],
        "can_ack": ack and not r["replica"] and r["state"] in {"ACTIVE", "CLEARED"} and r["acked_at"] is None,
        "group_size": r.get("group_size", 1),
        "link_state": r.get("link_state", "LOCAL"),
    }


async def incidents(session, params, *, after=None, limit=50, can_ack=False):
    rows = await fetch_all(
        session,
        """WITH scoped AS (
        SELECT a.*,COALESCE((SELECT t.payload->>'group' FROM alarm_transitions t WHERE t.tenant_id=a.tenant_id
            AND t.incident_id=a.id ORDER BY t.sequence LIMIT 1),'') AS configured_group,
          COALESCE((SELECT t.payload->>'group_mode' FROM alarm_transitions t WHERE t.tenant_id=a.tenant_id
            AND t.incident_id=a.id ORDER BY t.sequence LIMIT 1),'ALL') AS group_mode,CASE WHEN NOT a.replica THEN 'LOCAL' WHEN f.link_status='ONLINE'
          AND f.last_seen_at>now()-interval '20 seconds' THEN 'ONLINE' ELSE 'LAST_KNOWN' END AS link_state,
          count(*) OVER (PARTITION BY a.origin_id,COALESCE(a.cause_id,a.id)) AS group_size
        """
        + _SCOPE
        + _FILTER
        + """)
        , ranked AS (
            SELECT scoped.*,row_number() OVER (PARTITION BY origin_id,source_id,configured_group,state
              ORDER BY CASE severity WHEN 'CRITICAL' THEN 5 WHEN 'HIGH' THEN 4 WHEN 'MEDIUM' THEN 3
                    WHEN 'LOW' THEN 2 ELSE 1 END DESC,
              CASE WHEN condition IN ('HIGH_HIGH','LOW_LOW') THEN 2 ELSE 1 END DESC,activated_at,id) AS group_rank
            FROM scoped
        ), displayed AS (SELECT * FROM ranked WHERE :phase<>'active' OR group_mode<>'HIGHEST'
                          OR configured_group='' OR group_rank=1)
        SELECT * FROM displayed WHERE CAST(:after AS uuid) IS NULL OR (activated_at,id)<
           (SELECT activated_at,id FROM displayed WHERE id=:after)
         ORDER BY activated_at DESC,id DESC LIMIT :limit""",
        {**params, "visible": await visible_mirrors(session, params["tenant"]), "after": after, "limit": limit + 1},
    )
    return {
        "items": [incident_view(r, ack=can_ack) for r in rows[:limit]],
        "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None,
    }


async def counts(session, tenant):
    return await fetch_one(
        session,
        """SELECT count(*) FILTER (WHERE a.state='ACTIVE') AS active,
        count(*) FILTER (WHERE a.acked_at IS NULL AND a.state IN ('ACTIVE','CLEARED')) AS needs_action,
        count(DISTINCT (a.origin_id,COALESCE(a.cause_id,a.id))) FILTER (WHERE a.state='ACTIVE') AS groups
        """
        + _SCOPE,
        {"tenant": tenant, "visible": await visible_mirrors(session, tenant)},
    )


async def timeline(session, tenant, *, incident_id=None, after=None, limit=50):
    rows = await fetch_all(
        session,
        """WITH allowed AS (SELECT a.id """
        + _SCOPE
        + """), events AS (
        SELECT t.id,t.origin_transition_id,t.incident_id,t.transition,t.origin_id,t.origin_epoch,t.sequence,t.occurred_at,t.received_at,t.actor,t.note,
               a.source_id,a.source_kind,a.rule_name,a.severity,t.payload->'value' AS value,t.payload->>'quality' AS quality,
               t.payload->'threshold' AS threshold,t.payload->'clear_threshold' AS clear_threshold,
               t.payload->>'source_event_id' AS source_event_id,t.payload->>'source_at' AS source_at
          FROM alarm_transitions t JOIN allowed v ON v.id=t.incident_id JOIN alarm_incidents a ON a.id=v.id
         WHERE t.tenant_id=:tenant AND (CAST(:iid AS uuid) IS NULL OR t.incident_id=:iid)
    ) SELECT * FROM events WHERE CAST(:after AS uuid) IS NULL OR (occurred_at,id)<
         (SELECT occurred_at,id FROM events WHERE id=:after)
      ORDER BY occurred_at DESC,id DESC LIMIT :limit""",
        dict(
            tenant=tenant, visible=await visible_mirrors(session, tenant), iid=incident_id, after=after, limit=limit + 1
        ),
    )
    return {"items": rows[:limit], "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None}
