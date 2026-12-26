"""Protect existing consumers when a Model edit retires an immutable field generation."""
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.modules.common import fetch_all, jsonb
from factorix.platform.errors import AppError
from factorix.platform.permissions import ADMIN_SYSTEM


async def require_compatible_consumers(session: AsyncSession, tenant_id: UUID, model_id: UUID,
                                       spec: dict, permissions: frozenset[str]) -> None:
    # Match exactly the immutable-node and semantic-signature checks of fx_index_model_fields.
    consumers = await fetch_all(session, """
        WITH proposed AS MATERIALIZED (
            SELECT n.*,count(*) OVER (PARTITION BY node_key) AS nodes,
                   count(*) OVER (PARTITION BY field_path) AS paths
            FROM fx_model_leaves(CAST(:spec AS jsonb)) n
        ), retired AS MATERIALIZED (
            SELECT f.point_id,f.field_id,f.field_path
            FROM integration_model_fields f WHERE f.tenant_id=:tenant AND f.model_id=:model
              AND NOT f.replica AND f.active AND NOT EXISTS (
                  SELECT FROM proposed p WHERE p.nodes=1 AND p.paths=1 AND p.node_key=f.node_key
                    AND p.semantic_signature=f.semantic_signature)
        ), links AS (
            SELECT 'alarm' AS kind,a.id,a.name AS label,f.field_path
              FROM retired f JOIN alarm_rules a ON a.tenant_id=:tenant
               AND a.source_kind='model_field' AND a.source_id=f.point_id
            UNION ALL
            SELECT 'output',o.id,o.name,f.field_path
              FROM retired f JOIN integration_outputs o ON o.tenant_id=:tenant
               AND o.state<>'REVOKED' AND f.point_id=ANY(o.point_ids)
            UNION ALL
            SELECT 'application',a.id,a.name,f.field_path
              FROM retired f JOIN integration_applications a ON a.tenant_id=:tenant AND a.enabled
              JOIN installation_profile ip ON ip.singleton_id=1 AND ip.installation_id=a.installation_id
             WHERE EXISTS(SELECT FROM jsonb_array_elements(a.scope_json->'grants') g
                          WHERE g->>'origin_id'=ip.installation_id::text AND g->>'source_id'=CAST(CAST(:model AS uuid) AS text)
                            AND ((g->>'source_kind'='model_field' AND g->>'field_id'=f.field_id::text)
                               OR (g->>'source_kind'='model' AND EXISTS(
                                   SELECT FROM integration_model_publications p WHERE p.tenant_id=:tenant AND p.field_id=f.point_id))))
            UNION ALL
            SELECT 'report',t.id,t.name,f.field_path
              FROM retired f JOIN report_templates t ON t.tenant_id=:tenant
             WHERE EXISTS(SELECT FROM jsonb_array_elements(t.spec->'blocks') b,
                               jsonb_array_elements(b->'bindings') r
                          WHERE r->>'kind'='model_field' AND r->>'source_id'=f.point_id::text)
            UNION ALL
            SELECT 'dashboard',d.id,d.name,f.field_path
              FROM retired f JOIN dashboards d ON d.tenant_id=:tenant AND d.archived_at IS NULL
              LEFT JOIN dashboard_revisions rev ON rev.dashboard_id=d.id AND rev.revision=d.published_revision
             WHERE EXISTS(
                SELECT FROM (VALUES (d.draft_json),(rev.document_json)) doc(value)
                CROSS JOIN LATERAL jsonb_path_query(doc.value,'$.**.source') src
                WHERE src->>'kind'='model_field' AND src->>'model_id'=CAST(CAST(:model AS uuid) AS text)
                  AND ((src ? 'point_id' AND src->>'point_id'=f.point_id::text)
                       OR (NOT src ? 'point_id' AND src->>'field_path'=f.field_path)))
            UNION ALL
            SELECT 'recording',b.id,concat_ws('.',b.physical_db,b.physical_subtable,b.target_column),f.field_path
              FROM retired f JOIN storage_bindings b ON b.tenant_id=:tenant AND b.model_id=:model
                   AND b.model_field_path=f.field_path AND b.status='ACTIVE'
        )
        SELECT DISTINCT kind,id,label,field_path FROM links ORDER BY kind,label,id,field_path LIMIT 21
    """, {"tenant":tenant_id,"model":model_id,"spec":jsonb(spec)})
    if not consumers:
        return
    message = "This change would replace a model field still used by a consumer. Rebind the consumer before saving."
    details = {}
    if ADMIN_SYSTEM in permissions:
        safe = [{**row,"id":str(row["id"])} for row in consumers[:20]]
        details = {"consumers":safe,"more_consumers":len(consumers)>20}
        message += " " + ", ".join(f"{r['kind']} {r['label']}" for r in safe[:5]) + "."
    raise AppError(409,"MODEL_FIELD_IN_USE",message,extra=details)
