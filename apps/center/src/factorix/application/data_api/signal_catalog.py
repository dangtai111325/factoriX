"""Parameter-bound catalog lookup for externally exportable signals. No sample values are read here."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.modules.common import fetch_all


# Trees use the original hierarchy, even when Center mounts a replica below a different business asset.
# An incomplete, archived or cyclic branch has no path from an active root and fails closed.
CATALOG_TREE = """
WITH RECURSIVE
assets AS (
    SELECT r.id, CAST(:installation AS uuid) AS origin_id, CAST(:tenant AS uuid) AS otid,
           r.id AS original_id, r.parent_id, r.name, r.code, t.key AS type_key, r.version
      FROM resources r JOIN resource_types t ON t.id=r.type_id AND t.tenant_id=r.tenant_id
     WHERE r.tenant_id=:tenant AND r.status='ACTIVE' AND r.archived_at IS NULL
    UNION ALL
    SELECT r.center_id, r.origin_installation_id, m.origin_tenant_id, r.origin_id, r.mapped_parent_id, r.name, r.code, r.type_key, r.revision
      FROM replica_resources r
      JOIN replica_identity_map m ON m.tenant_id=r.tenant_id AND m.center_id=r.center_id AND m.kind='resource'
          AND m.origin_installation_id=r.origin_installation_id AND m.origin_id=r.origin_id
     WHERE r.tenant_id=:tenant AND r.status='ACTIVE' AND r.accessible AND r.origin_installation_id<>:installation
),
tree AS (
    SELECT a.*, ARRAY[a.original_id] AS ancestors, ARRAY[a.name::text] AS labels
      FROM assets a WHERE parent_id IS NULL
    UNION ALL
    SELECT a.*, t.ancestors || a.original_id, t.labels || a.name::text
      FROM tree t JOIN assets a ON a.parent_id=t.id AND a.origin_id=t.origin_id AND a.otid=t.otid
     WHERE NOT a.original_id=ANY(t.ancestors)
),
-- Evaluate current peer/epoch/export proof once per statement. Inlining this CTE
-- can execute the lateral trust lookup once per candidate signal (and per join
-- iteration), making even a bounded 100-point batch scan it tens of thousands
-- of times. MATERIALIZED is statement-local and retains all revocation checks.
external AS MATERIALIZED (
    SELECT x.source_kind, x.source_id, x.origin_installation_id AS origin_id, x.origin_tenant_id AS otid,
           e.current_epoch AS epoch, x.policy_revision, f.label AS origin_name,
           trust.export_scope_json, p.default_mode, p.rules_json,trust.id AS trust_id,
           x.model_schema_revision,x.model_consent_revision,x.field_policy
      FROM fleet_installations f
      JOIN replica_origin_epochs e ON e.tenant_id=f.tenant_id AND e.origin_installation_id=f.origin_installation_id
          AND e.origin_tenant_id=f.origin_tenant_id
      JOIN LATERAL (
          SELECT pt.id,pt.key_version,pt.export_scope_json FROM peer_trust pt
           WHERE pt.tenant_id=f.tenant_id AND pt.fleet_installation_id=f.id
             AND pt.peer_installation_id=f.origin_installation_id AND pt.peer_tenant_id=f.origin_tenant_id
             AND pt.direction='CENTER_TO_EDGE' AND pt.peer_role='EDGE' AND pt.state='ACTIVE'
             AND NOT pt.security_suspended AND NOT pt.sync_paused
             AND pt.revoked_at IS NULL AND (pt.expires_at IS NULL OR pt.expires_at>now())
           ORDER BY pt.key_version DESC LIMIT 1
      ) trust ON true
      LEFT JOIN sync_policies p ON p.tenant_id=f.tenant_id AND p.origin_installation_id=f.origin_installation_id
      JOIN replica_catalog_state state ON state.tenant_id=f.tenant_id AND state.origin_installation_id=f.origin_installation_id
          AND state.origin_tenant_id=f.origin_tenant_id
          AND state.external_export_snapshot_revision<=state.applied_revision
      JOIN replica_external_export_grants x ON x.tenant_id=f.tenant_id AND x.peer_trust_id=trust.id
          AND x.origin_installation_id=f.origin_installation_id AND x.origin_tenant_id=f.origin_tenant_id
          AND x.origin_epoch=e.current_epoch AND x.policy_revision=COALESCE(p.revision,1)
          AND x.allow_external_export AND x.peer_key_version=trust.key_version
          AND f.health_summary_json->'external_export' @> jsonb_build_object(
              'version',1,'revision',state.applied_revision,'scope_revision',state.scope_revision,
              'epoch',e.current_epoch,'policy_revision',x.policy_revision,'key_version',trust.key_version,
              'trust_id',trust.id::text)
     WHERE f.tenant_id=:tenant AND f.enrollment_state='CONFIRMED' AND f.revoked_at IS NULL
       AND f.link_status='ONLINE' AND f.last_seen_at>now()-interval '20 seconds' AND NOT f.desired_paused
)
"""

_CATALOG = CATALOG_TREE + """,
signals AS (
    SELECT s.id, CAST(:installation AS uuid) AS origin_id, CAST(:tenant AS uuid) AS otid,
           s.id AS original_id, s.resource_id, s.key, s.display_name, s.data_type, s.unit, s.expected_interval_ms,
           s.version, COALESCE(g.active_epoch,1) AS epoch, false AS replica, NULL::text AS origin_name,
           '[]'::jsonb AS history_modes
      FROM signal_definitions s
      LEFT JOIN telemetry_generations g ON g.tenant_id=s.tenant_id
     WHERE s.tenant_id=:tenant AND s.status='ACTIVE'
       AND NOT EXISTS (SELECT 1 FROM replica_identity_map m WHERE m.tenant_id=s.tenant_id AND m.center_id=s.id)
    UNION ALL
    SELECT s.center_id, s.origin_installation_id, m.origin_tenant_id, s.origin_id, s.mapped_resource_id,
           s.key, s.display_name, s.data_type, s.unit, s.expected_interval_ms, s.version,
           x.epoch, true, x.origin_name,
           CASE WHEN c.effective_mode='FULL_HISTORY' THEN c.history_modes_json ELSE '[]'::jsonb END
      FROM replica_signals s
      JOIN replica_identity_map m ON m.tenant_id=s.tenant_id AND m.center_id=s.center_id AND m.kind='signal'
          AND m.origin_installation_id=s.origin_installation_id AND m.origin_id=s.origin_id
      JOIN replica_source_capabilities c ON c.tenant_id=s.tenant_id AND c.mapped_source_id=s.center_id
          AND NOT c.policy_excluded AND c.effective_mode IN ('LATEST','FULL_HISTORY')
      JOIN external x ON x.origin_id=m.origin_installation_id AND x.otid=m.origin_tenant_id
          AND x.source_kind='signal' AND x.source_id=m.origin_id AND x.policy_revision=c.policy_revision
     WHERE s.tenant_id=:tenant AND s.status='ACTIVE' AND s.accessible AND s.origin_installation_id<>:installation
       AND NOT EXISTS (SELECT 1 FROM signal_definitions local WHERE local.tenant_id=s.tenant_id AND local.id=s.center_id)
)
SELECT s.*, t.ancestors, t.labels FROM signals s
JOIN tree t ON t.id=s.resource_id AND t.origin_id=s.origin_id AND t.otid=s.otid
WHERE (CAST(:ids AS uuid[]) IS NULL OR s.id=ANY(CAST(:ids AS uuid[])))
  AND (CAST(:originals AS uuid[]) IS NULL OR s.original_id=ANY(CAST(:originals AS uuid[])))
  AND (CAST(:after AS uuid) IS NULL OR s.id>CAST(:after AS uuid))
  AND (CAST(:origin AS uuid) IS NULL OR s.origin_id=CAST(:origin AS uuid))
  AND (CAST(:asset AS uuid) IS NULL OR s.resource_id=CAST(:asset AS uuid))
  AND (CAST(:admin AS boolean) OR s.original_id=ANY(CAST(:signals AS uuid[])) OR t.ancestors && CAST(:assets AS uuid[]))
  AND (:q='' OR strpos(lower(s.display_name),lower(:q))>0 OR strpos(lower(s.key),lower(:q))>0
       OR (CAST(:admin AS boolean) AND NOT s.replica AND
           strpos(translate(lower(array_to_string(t.labels,' / ')), '-_', '  '),
                  translate(lower(:q), '-_', '  '))>0))
ORDER BY s.id LIMIT :limit
"""


# An offline status may be acknowledged only to an app that retains every durable
# source grant. This query returns identifiers exclusively to the strict Model redactor.
_ONLINE = "f.link_status='ONLINE' AND f.last_seen_at>now()-interval '20 seconds'"
_OFFLINE_CATALOG = _CATALOG.replace(_ONLINE,
    "(f.link_status<>'ONLINE' OR f.last_seen_at IS NULL OR f.last_seen_at<=now()-interval '20 seconds')")
assert _OFFLINE_CATALOG != _CATALOG


async def offline_signal_ids(session, tenant, installation, ids, app):
    from .signal_reader import _target
    from factorix.application.replication.read_access import replica_grants

    if not ids or "values.read" not in app.scope.permissions:
        return set()
    signals=[g.source_id for g in app.scope.grants if g.source_kind=="signal"]
    assets=[g.source_id for g in app.scope.grants if g.source_kind=="asset" and g.include_descendants]
    rows=await fetch_all(session,_OFFLINE_CATALOG,dict(tenant=tenant,installation=installation,ids=list(ids),
        after=None,origin=None,asset=None,q="",limit=len(ids),signals=signals,assets=assets,originals=None,admin=False))
    remotes=[r for r in rows if r["replica"]]
    policy=await replica_grants(session,tenant,[r["id"] for r in remotes]) if remotes else {}
    return {r["id"] for r in remotes if (g:=policy.get(r["id"])) and g.kind=="signal" and g.origin==r["origin_id"]
            and _target(app,r).allowed_by(app,"values.read")}


async def candidates(
    session: AsyncSession, tenant: UUID, installation: UUID, *, ids: list[UUID] | None,
    after: UUID | None, origin: UUID | None, asset: UUID | None, q: str, limit: int,
    signals: list[UUID], assets: list[UUID], originals: list[UUID] | None = None, admin: bool = False,
) -> list[dict]:
    """Prefilter grants by original IDs. Caller checks full origin, epoch and fresh replication policy."""
    return await fetch_all(session, _CATALOG, {
        "tenant": tenant, "installation": installation, "ids": ids, "after": after, "origin": origin,
        "asset": asset, "q": q, "limit": limit, "signals": signals, "assets": assets, "originals": originals, "admin": admin,
    })
