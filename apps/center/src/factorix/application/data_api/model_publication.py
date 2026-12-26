"""Owner-controlled publication of an exact saved Model field and revision."""
from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.domain.body import spec_refs
from factorix.modules.common import execute, fetch_all, fetch_one
from factorix.platform.errors import AppError


async def set_model_publication(
    session: AsyncSession, *, tenant_id: UUID, model_id: UUID, field_id: UUID, expected_revision: int,
    enabled: bool, allow_aggregate_only: bool = False,
) -> dict:
    """The HTTP caller authorizes and audits this change in the same transaction."""
    if type(enabled) is not bool or type(allow_aggregate_only) is not bool or (allow_aggregate_only and not enabled):
        raise AppError(422,"INVALID_PUBLICATION","Choose an explicit publication policy.")
    params={"tenant":tenant_id,"model":model_id,"field":field_id,"rev":expected_revision,"aggregate":allow_aggregate_only}
    row=await fetch_one(session,"""
        SELECT g.version,g.spec_json,i.field_path,i.data_type FROM output_groups g JOIN integration_model_fields i
            ON i.tenant_id=g.tenant_id AND i.model_id=g.id AND NOT i.replica AND i.point_id=i.field_id
           AND i.field_id=:field AND i.active AND i.schema_revision=g.version
         WHERE g.tenant_id=:tenant AND g.id=:model AND g.status='ACTIVE' FOR UPDATE OF g
    """,params)
    if not row:
        raise AppError(404,"NOT_AVAILABLE","The requested Model field is unavailable.")
    if row["version"] != expected_revision:
        raise AppError(409,"MODEL_REVISION_CHANGED","The Model changed. Reload before changing publication.")
    existing=await fetch_one(session,"""SELECT schema_revision,allow_aggregate_only FROM integration_model_publications
                     WHERE tenant_id=:tenant AND model_id=:model AND field_id=:field""",params)
    if enabled:
        spec=row["spec_json"]
        if not isinstance(spec,dict) or not isinstance(spec.get("root"),dict):
            raise AppError(409,"UNVERIFIED_MODEL_INPUTS","Save a validated Model before publishing its fields.")
        signals,resources=spec_refs(spec)
        refs=await fetch_all(session,"""SELECT ref_kind,ref_id FROM model_refs WHERE tenant_id=:tenant AND model_id=:model""",params)
        actual={(r["ref_kind"],str(r["ref_id"])) for r in refs}
        expected={("signal",sid) for sid in signals}|{("resource",rid) for rid in resources}
        if actual != expected:
            raise AppError(409,"UNVERIFIED_MODEL_INPUTS","Model input ownership has not been verified.")
        if allow_aggregate_only:
            strict=spec.get("strict") or {}
            if strict.get("mode")!="multi_edge_summary" or row["field_path"] not in {
                    "total_power","total_production_rate","specific_energy_rate"}:
                raise AppError(422,"AGGREGATE_REQUIRED","Choose a computed strict aggregate output.")
            if row["data_type"] not in {"float64","float32","int64","int32","number","integer","bool"}:
                raise AppError(422,"AGGREGATE_TYPE","Publish only an explicitly typed numeric or boolean aggregate.")
            from factorix.application.replication.model_result_consent import approved_outputs

            installation=await fetch_one(session,"SELECT installation_id FROM installation_profile WHERE singleton_id=1",{})
            if not installation or field_id not in await approved_outputs(session,tenant_id,installation["installation_id"],{field_id}):
                raise AppError(409,"OWNER_CONSENT_REQUIRED","Input owners must authorize this exact aggregate output.")
        await execute(session,"""
            INSERT INTO integration_model_publications(tenant_id,model_id,field_id,allow_aggregate_only,schema_revision)
            VALUES (:tenant,:model,:field,:aggregate,:rev)
            ON CONFLICT(tenant_id,model_id,field_id) DO UPDATE SET allow_aggregate_only=excluded.allow_aggregate_only,
                schema_revision=excluded.schema_revision
        """,params)
    else:
        await execute(session,"""DELETE FROM integration_model_publications
                    WHERE tenant_id=:tenant AND model_id=:model AND field_id=:field""",params)
    # Revoke the previous peer-specific decision whenever publication changes. Re-approval
    # must be explicit, even if the same path is published again at the same revision.
    changed=not existing or not enabled or existing["schema_revision"]!=expected_revision or existing["allow_aggregate_only"]!=allow_aggregate_only
    deleted=await fetch_all(session,"""DELETE FROM edge_external_export_grants
         WHERE tenant_id=:tenant AND source_kind='model_field' AND source_id=:field RETURNING peer_trust_id""",params) if changed else []
    if deleted:
        from factorix.application.replication.catalog_export import record_catalog_change

        for record in deleted:
            await record_catalog_change(session,tenant_id=tenant_id,entity_kind="catalog_snapshot",
                                        entity_id=record["peer_trust_id"],operation="UPSERT",payload={"refresh":True})
    return {"model_id":str(model_id),"field_id":str(field_id),"field_path":row["field_path"],
            "schema_revision":expected_revision,"enabled":enabled,"allow_aggregate_only":allow_aggregate_only}
