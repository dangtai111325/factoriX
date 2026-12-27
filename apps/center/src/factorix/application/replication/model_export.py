"""Authenticated, revision-bound declarations for onward sharing of model results."""
from __future__ import annotations

import json
from uuid import UUID

from factorix.modules.common import execute, fetch_all
from factorix.modules.model_field_units import EXPORT_FIELD_UNIT, LOCAL_FIELD_UNIT

from .external_export import _BINDINGS, _owner_context, _shareable


async def mark_model_fields(session, tenant, origin, trust, revision, models, signals, assets):
    if not models:
        return
    ctx = await _owner_context(session, tenant)
    if not ctx or ctx["trust"] != trust or ctx["origin"] != origin:
        return
    # Identity metadata follows the already policy-filtered Edge→Center field catalog.
    # Separate external_export declarations below control any onward disclosure.
    identity_rows = await fetch_all(session, """
        SELECT i.model_id,i.schema_revision,i.field_path,i.field_id,""" + LOCAL_FIELD_UNIT + """ AS unit,i.data_type
          FROM integration_model_fields i JOIN output_groups g ON g.id=i.model_id AND g.tenant_id=i.tenant_id
         WHERE i.tenant_id=:tenant AND i.model_id=ANY(CAST(:models AS uuid[])) AND g.status='ACTIVE'
           AND i.active AND NOT i.replica AND i.schema_revision=g.version
    """, {"tenant":tenant,"models":[UUID(m["origin_id"]) for m in models]})
    identities = {(str(r["model_id"]),r["schema_revision"],r["field_path"]):r for r in identity_rows}
    for model in models:
        for field in model["fields"]:
            identity = identities.get((model["origin_id"],model["revision"],field["path"].lstrip("/")))
            if identity is not None:
                field.update(field_id=str(identity["field_id"]),unit=identity["unit"],data_type=identity["data_type"])
    rows = await fetch_all(session, """
        WITH RECURSIVE tree(id,ancestry) AS (
            SELECT id,ARRAY[id] FROM resources WHERE tenant_id=:tenant AND parent_id IS NULL AND status='ACTIVE' AND archived_at IS NULL
            UNION ALL SELECT r.id,t.ancestry || r.id FROM resources r JOIN tree t ON t.id=r.parent_id
             WHERE r.tenant_id=:tenant AND r.status='ACTIVE' AND r.archived_at IS NULL AND NOT r.id=ANY(t.ancestry)
        )
        SELECT i.model_id,i.field_id,i.field_path,i.data_type,""" + EXPORT_FIELD_UNIT + """ AS unit,o.version,p.allow_aggregate_only,
               COALESCE(t.ancestry,ARRAY[]::uuid[]) AS ancestry, o.sample_ms,o.state,
               ARRAY(SELECT r.ref_id FROM model_refs r WHERE r.model_id=i.model_id AND r.tenant_id=i.tenant_id AND ref_kind='signal') AS deps,
               ARRAY(SELECT r.ref_id FROM model_refs r WHERE r.model_id=i.model_id AND r.tenant_id=i.tenant_id AND ref_kind='resource') AS assets
          FROM edge_external_export_grants g JOIN integration_model_fields i ON i.tenant_id=g.tenant_id
           AND i.point_id=g.source_id AND i.active AND NOT i.replica AND i.schema_revision=g.model_schema_revision
          JOIN output_groups o ON o.id=i.model_id AND o.tenant_id=i.tenant_id AND o.status='ACTIVE' AND o.version=i.schema_revision
          JOIN integration_model_publications p ON p.tenant_id=i.tenant_id AND p.model_id=i.model_id
           AND p.field_id=i.field_id AND p.schema_revision=i.schema_revision
          LEFT JOIN tree t ON t.id=o.resource_id
         WHERE g.source_kind='model_field' AND g.catalog_revision<=:revision AND (o.resource_id IS NULL OR t.id IS NOT NULL)
           AND """ + _BINDINGS, {**ctx,"tenant":tenant,"revision":revision})
    by_path = {(str(r["model_id"]),r["field_path"]): r for r in rows}
    visible_inputs = {s["origin_id"] for s in signals if s.get("external_export")}
    visible_assets = {a["origin_id"] for a in assets if a.get("external_export")}
    for model in models:
        for f in model["fields"]:
            row = by_path.get((model["origin_id"],f["path"]))
            if not row or not _shareable(ctx,row,"model_field"):
                continue
            signals_needed = sorted(str(x) for x in row["deps"])
            assets_needed = sorted(str(x) for x in row["assets"])
            complete = (len(signals_needed)+len(assets_needed)<=256
                        and visible_inputs.issuperset(signals_needed) and visible_assets.issuperset(assets_needed))
            if not complete and not row["allow_aggregate_only"]:
                continue
            f.update(field_id=str(row["field_id"]), data_type=row["data_type"], unit=row["unit"],
                     external_export={"version":1,"recipient":str(ctx["recipient"]),"key_version":ctx["key_version"],
                                      "epoch":ctx["epoch"],"policy_revision":ctx["policy_revision"],
                                      "scope_revision":ctx["scope_revision"]},
                     field_policy={"complete":complete,"aggregate_only":row["allow_aggregate_only"],
                                   "signals":signals_needed if complete else [],"assets":assets_needed if complete else [],
                                   "sample_ms":row["sample_ms"],"state":row["state"]})


def declarations(models):
    """Only positively marked fields take part in the snapshot's authenticated declaration."""
    result = []
    for model in models:
        for f in model.get("fields", []):
            if isinstance(f,dict) and f.get("external_export") is not None:
                result.append({"origin_id":f.get("field_id"),"model_id":model["origin_id"],"revision":model["revision"],
                               "external_export":f["external_export"],"status":model["status"],"policy":f.get("field_policy")})
    return result


def valid_policy(policy):
    if not isinstance(policy,dict) or type(policy.get("complete")) is not bool or type(policy.get("aggregate_only")) is not bool:
        return False
    if not (policy["complete"] or policy["aggregate_only"]) or policy.get("state") not in {"RUNNING","PAUSED","STOPPED"}:
        return False
    if type(policy.get("sample_ms")) is not int or not 1 <= policy["sample_ms"] <= 86_400_000:
        return False
    for attr in ("signals","assets"):
        ids=policy.get(attr)
        if not isinstance(ids,list) or len(ids)>256 or (not policy["complete"] and ids):
            return False
        try:
            if any(str(UUID(s))!=s for s in ids) or len(set(ids))!=len(ids):
                return False
        except (TypeError,AttributeError,ValueError):
            return False
    return True


async def install_fields(session, params, entries):
    rows = [{"id":entry["origin_id"],"model":entry["model_id"],"revision":entry["revision"],"policy":entry["policy"]}
            for entry in entries if valid_policy(entry["policy"])]
    if not rows:
        return
    await execute(session, """
        INSERT INTO replica_external_export_grants(tenant_id,peer_trust_id,origin_installation_id,origin_tenant_id,
               origin_epoch,source_kind,source_id,policy_revision,allow_external_export,peer_key_version,
               model_schema_revision,model_consent_revision,field_policy)
        SELECT i.tenant_id,:trust,:origin,:otid,:epoch,'model_field',i.field_id,:policy,true,:kv,
               i.schema_revision,:snapshot,f.policy
          FROM jsonb_to_recordset(CAST(:fields AS jsonb)) f(id uuid,model uuid,revision integer,policy jsonb)
          JOIN replica_identity_map im ON im.tenant_id=:tenant AND im.origin_installation_id=:origin AND im.origin_tenant_id=:otid
           AND im.origin_id=f.model AND im.kind='model'
          JOIN replica_models m ON m.center_id=im.center_id AND m.tenant_id=im.tenant_id AND m.origin_id=im.origin_id
           AND m.origin_installation_id=im.origin_installation_id AND m.accessible AND m.status='ACTIVE' AND m.revision=f.revision
          JOIN integration_model_fields i ON i.model_id=m.center_id AND i.tenant_id=m.tenant_id AND i.active AND i.replica
           AND i.field_id=f.id AND i.schema_revision=m.revision
    """, {**params,"fields":json.dumps(rows)})
