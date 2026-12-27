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

# Map original source identities to the serving installation's identities.
_POINT_LINKS = """
    LEFT JOIN LATERAL (
      SELECT s.id AS point_id,s.resource_id AS asset_id,r.name AS asset_label,
             r.site_id AS factory_id,s.id::text AS historian_token
        FROM signal_definitions s JOIN resources r ON r.tenant_id=s.tenant_id AND r.id=s.resource_id
       WHERE NOT a.replica AND a.source_kind='signal' AND s.tenant_id=a.tenant_id AND s.id=a.source_id
      UNION ALL
      SELECT i.point_id,g.resource_id,r.name,r.site_id,'mod:' || CAST(g.id AS text) || ':' || i.field_path
        FROM integration_model_fields i JOIN output_groups g ON g.tenant_id=i.tenant_id AND g.id=i.model_id
        LEFT JOIN resources r ON r.tenant_id=g.tenant_id AND r.id=g.resource_id
       WHERE NOT a.replica AND a.source_kind='model_field' AND i.tenant_id=a.tenant_id
         AND i.point_id=a.source_id AND NOT i.replica
      UNION ALL
      SELECT s.center_id,s.mapped_resource_id,r.name,NULL::uuid,s.center_id::text
        FROM replica_signals s LEFT JOIN replica_resources r ON r.tenant_id=s.tenant_id
          AND r.origin_installation_id=s.origin_installation_id AND r.center_id=s.mapped_resource_id
       WHERE a.replica AND a.source_kind='signal' AND s.tenant_id=a.tenant_id
         AND s.origin_installation_id=a.origin_id AND s.origin_id=a.source_id
      UNION ALL
      SELECT i.point_id,m.mapped_resource_id,r.name,NULL::uuid,
             'mod:' || CAST(m.center_id AS text) || ':' || i.field_path
        FROM integration_model_fields i JOIN replica_models m ON m.tenant_id=i.tenant_id AND m.center_id=i.model_id
        LEFT JOIN replica_resources r ON r.tenant_id=m.tenant_id
          AND r.origin_installation_id=m.origin_installation_id AND r.center_id=m.mapped_resource_id
       WHERE a.replica AND a.source_kind='model_field' AND i.tenant_id=a.tenant_id AND i.replica
         AND m.origin_installation_id=a.origin_id AND i.field_id=a.source_id AND i.active
       LIMIT 1
    ) link ON true
"""
_LINKS = _POINT_LINKS + """
    LEFT JOIN LATERAL (
      WITH RECURSIVE ancestry AS (
        SELECT r.center_id,r.mapped_parent_id,r.type_key,r.name,ARRAY[r.center_id] AS path
          FROM replica_resources r WHERE a.replica AND r.tenant_id=a.tenant_id
           AND r.origin_installation_id=a.origin_id AND r.center_id=link.asset_id
        UNION ALL
        SELECT r.center_id,r.mapped_parent_id,r.type_key,r.name,x.path || r.center_id
          FROM replica_resources r JOIN ancestry x ON r.center_id=x.mapped_parent_id
         WHERE r.tenant_id=a.tenant_id AND r.origin_installation_id=a.origin_id
           AND cardinality(x.path)<64 AND NOT r.center_id=ANY(x.path)
      ), local_ancestry AS (
        SELECT r.id,r.parent_id,t.key AS type_key,r.name,ARRAY[r.id] AS path
          FROM resources r JOIN resource_types t ON t.id=r.type_id AND t.tenant_id=r.tenant_id
         WHERE NOT a.replica AND r.tenant_id=a.tenant_id AND r.id=link.asset_id
        UNION ALL
        SELECT r.id,r.parent_id,t.key,r.name,x.path || r.id
          FROM resources r JOIN local_ancestry x ON r.id=x.parent_id
          JOIN resource_types t ON t.id=r.type_id AND t.tenant_id=r.tenant_id
         WHERE r.tenant_id=a.tenant_id AND cardinality(x.path)<64 AND NOT r.id=ANY(x.path)
      ) SELECT id,name FROM (
          SELECT center_id AS id,name,cardinality(path) AS depth FROM ancestry
           WHERE lower(type_key) IN ('site','plant','factory')
          UNION ALL
          SELECT id,name,cardinality(path) AS depth FROM local_ancestry
           WHERE lower(type_key) IN ('site','plant','factory')
        ) candidates ORDER BY depth LIMIT 1
    ) factory ON true
"""


def linked_scope():
    return _SCOPE.replace("    WHERE a.tenant_id", _LINKS + "    WHERE a.tenant_id", 1)

_FILTER = """
    AND (CAST(:factory AS uuid) IS NULL OR COALESCE(factory.id,link.factory_id)=:factory)
    AND (CAST(:asset AS uuid) IS NULL OR link.asset_id=:asset)
    AND (CAST(:orig AS uuid) IS NULL OR a.origin_id=:orig)
    AND (CAST(:cause AS uuid) IS NULL OR (a.cause_id=:cause AND a.severity<>'CRITICAL'))
    AND (CAST(:rule AS uuid) IS NULL OR a.rule_id=:rule)
    AND (CAST(:source AS uuid) IS NULL OR a.source_id=:source)
    AND (CAST(:incident AS uuid) IS NULL OR a.id=:incident)
    AND (:severity='' OR a.severity=:severity)
    AND (:q='' OR strpos(lower(a.rule_name || ' ' || a.source_label),lower(:q))>0)
    AND (:phase='all' OR (:phase='active' AND a.state='ACTIVE') OR
         (:phase='needs_action' AND a.acked_at IS NULL AND a.state IN ('ACTIVE','CLEARED')))
"""


def args(tenant, *, origin_id=None, factory_id=None, asset_id=None, cause_id=None, rule_id=None, source_id=None, incident_id=None, severity="", q="", state="all"):
    return dict(
        tenant=tenant,
        orig=origin_id, factory=factory_id, asset=asset_id, cause=cause_id,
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
        "origin_label": r.get("origin_label"),
        "ack_by_label": r.get("ack_by_label"),
        "serving_point_id": r.get("serving_point_id"), "asset_id": r.get("asset_id"),
        "asset_label": r.get("asset_label"), "factory_id": r.get("factory_id"),
        "historian_token": r.get("historian_token"),
        "group_size": r.get("group_size", 1),
        "link_state": r.get("link_state", "LOCAL"),
    }


async def incidents(session, params, *, after=None, limit=50, can_ack=False, show_all_levels=False, actor_labels=False):
    rows = await fetch_all(
        session,
        """WITH scoped AS (
        SELECT a.*,COALESCE(f.label,(SELECT display_name FROM installation_profile
          WHERE installation_id=a.origin_id AND singleton_id=1),a.origin_id::text) AS origin_label,
          link.point_id AS serving_point_id,link.asset_id,link.asset_label,
          COALESCE(factory.id,link.factory_id) AS factory_id,link.historian_token,
          COALESCE((SELECT t.payload->>'group' FROM alarm_transitions t WHERE t.tenant_id=a.tenant_id
            AND t.incident_id=a.id ORDER BY t.sequence LIMIT 1),'') AS configured_group,
          COALESCE((SELECT t.payload->>'group_mode' FROM alarm_transitions t WHERE t.tenant_id=a.tenant_id
            AND t.incident_id=a.id ORDER BY t.sequence LIMIT 1),'ALL') AS group_mode,CASE WHEN NOT a.replica THEN 'LOCAL' WHEN f.link_status='ONLINE'
          AND f.last_seen_at>now()-interval '20 seconds' THEN 'ONLINE' ELSE 'LAST_KNOWN' END AS link_state,
          count(*) OVER (PARTITION BY a.origin_id,
            CASE WHEN a.severity='CRITICAL' THEN a.id ELSE COALESCE(a.cause_id,a.id) END) AS group_size
        """
        + linked_scope()
        + _FILTER
        + """)
        , ranked AS (
            SELECT scoped.*,row_number() OVER (PARTITION BY origin_id,source_id,configured_group,state
              ORDER BY CASE severity WHEN 'CRITICAL' THEN 5 WHEN 'HIGH' THEN 4 WHEN 'MEDIUM' THEN 3
                    WHEN 'LOW' THEN 2 ELSE 1 END DESC,
              CASE WHEN condition IN ('HIGH_HIGH','LOW_LOW') THEN 2 ELSE 1 END DESC,activated_at,id) AS group_rank
            FROM scoped
        ), displayed AS (SELECT * FROM ranked WHERE :show_all OR :phase<>'active' OR group_mode<>'HIGHEST'
                          OR configured_group='' OR group_rank=1)
        SELECT displayed.*,
               CASE WHEN :actor_labels AND NOT replica AND ack_by IS NOT NULL THEN
                   (SELECT concat_ws(' · ', NULLIF(trim(ac.full_name), ''), ac.login)
                      FROM admin_accounts ac WHERE ac.tenant_id=displayed.tenant_id AND ac.id=displayed.ack_by)
               END AS ack_by_label
          FROM displayed WHERE CAST(:after AS uuid) IS NULL OR (activated_at,id)<
           (SELECT activated_at,id FROM displayed WHERE id=:after)
         ORDER BY activated_at DESC,id DESC LIMIT :limit""",
        {**params, "visible": await visible_mirrors(session, params["tenant"]), "after": after, "limit": limit + 1, "show_all": show_all_levels,
         "actor_labels": actor_labels},
    )
    return {
        "items": [incident_view(r, ack=can_ack) for r in rows[:limit]],
        "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None,
    }


async def filter_options(session, tenant, kind, *, origin_id=None, factory_id=None, q="", after=None, limit=50):
    # Only options attached to incidents currently visible under the same
    # permission and replication predicates as the incident list.
    expressions = {
        "origin": ("a.origin_id", "COALESCE(f.label,(SELECT display_name FROM installation_profile WHERE singleton_id=1),a.origin_id::text)"),
        "factory": ("COALESCE(factory.id,link.factory_id)",
                    "COALESCE(factory.name,(SELECT name FROM sites WHERE tenant_id=a.tenant_id AND id=link.factory_id))"),
        "asset": ("link.asset_id", "link.asset_label"),
    }
    identity, label = expressions[kind]
    rows = await fetch_all(session, f"""
        WITH options AS (
          SELECT DISTINCT {identity} AS id,{label} AS label
          """ + linked_scope() + """
            AND (CAST(:orig AS uuid) IS NULL OR a.origin_id=:orig)
            AND (CAST(:factory AS uuid) IS NULL OR COALESCE(factory.id,link.factory_id)=:factory)
        ) SELECT id,COALESCE(label,id::text) AS label FROM options
          WHERE id IS NOT NULL AND (CAST(:after AS uuid) IS NULL OR id>:after)
            AND (:q='' OR strpos(lower(COALESCE(label,id::text)),lower(:q))>0)
          ORDER BY id LIMIT :limit
    """, dict(tenant=tenant, visible=await visible_mirrors(session, tenant), orig=origin_id,
              factory=factory_id, q=q.strip(), after=after, limit=limit+1))
    return {"items": rows[:limit], "next_cursor": rows[limit-1]["id"] if len(rows)>limit else None}


async def counts(session, tenant):
    return await fetch_one(
        session,
        """SELECT count(*) FILTER (WHERE a.state='ACTIVE') AS active,
        count(*) FILTER (WHERE a.acked_at IS NULL AND a.state IN ('ACTIVE','CLEARED')) AS needs_action,
        count(DISTINCT (a.origin_id,CASE WHEN a.severity='CRITICAL' THEN a.id ELSE COALESCE(a.cause_id,a.id) END)) FILTER (WHERE a.state='ACTIVE') AS groups
        """
        + _SCOPE,
        {"tenant": tenant, "visible": await visible_mirrors(session, tenant)},
    )


async def timeline(session, tenant, *, incident_id=None, after=None, limit=50, actor_labels=False):
    # Resolve current labels and serving tokens only for the authorized page.
    # A mirrored actor belongs to the originating installation, never the local directory.
    rows = await fetch_all(
        session,
        """WITH allowed AS (SELECT a.id,f.label AS origin_label """
        + _SCOPE
        + """), events AS (
            SELECT t.id,t.occurred_at,v.origin_label
              FROM alarm_transitions t JOIN allowed v ON v.id=t.incident_id
             WHERE t.tenant_id=:tenant AND (CAST(:iid AS uuid) IS NULL OR t.incident_id=:iid)
        ), page AS (
            SELECT * FROM events WHERE CAST(:after AS uuid) IS NULL OR (occurred_at,id)<
                (SELECT occurred_at,id FROM events WHERE id=:after)
             ORDER BY occurred_at DESC,id DESC LIMIT :limit
        )
        SELECT t.id,t.origin_transition_id,t.incident_id,t.transition,t.origin_id,t.origin_epoch,t.sequence,
               t.occurred_at,t.received_at,t.actor,t.note,a.source_id,a.source_kind,a.rule_name,a.severity,
               a.activated_at,a.source_label,a.replica,link.asset_id,link.asset_label,link.historian_token,
               COALESCE(p.origin_label,(SELECT display_name FROM installation_profile
                 WHERE installation_id=a.origin_id AND singleton_id=1),a.origin_id::text) AS origin_label,
               CASE WHEN :actor_labels AND NOT a.replica AND t.actor IS NOT NULL THEN
                   (SELECT concat_ws(' · ', NULLIF(trim(ac.full_name), ''), ac.login)
                      FROM admin_accounts ac WHERE ac.tenant_id=t.tenant_id AND ac.id=t.actor)
               END AS actor_label,
               t.payload->'value' AS value,t.payload->>'quality' AS quality,
               t.payload->'threshold' AS threshold,t.payload->'clear_threshold' AS clear_threshold,
               t.payload->>'source_event_id' AS source_event_id,t.payload->>'source_at' AS source_at
          FROM page p JOIN alarm_transitions t ON t.id=p.id AND t.tenant_id=:tenant
          JOIN alarm_incidents a ON a.id=t.incident_id AND a.tenant_id=t.tenant_id
        """
        + _POINT_LINKS
        + " ORDER BY t.occurred_at DESC,t.id DESC",
        dict(
            tenant=tenant, visible=await visible_mirrors(session, tenant), iid=incident_id, after=after,
            limit=limit + 1, actor_labels=actor_labels,
        ),
    )
    return {"items": rows[:limit], "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None}
