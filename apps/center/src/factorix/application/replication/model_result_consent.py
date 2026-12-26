"""The Edge owns a downstream result-only consent. It carries no permission to read a raw input."""
from __future__ import annotations

import json
from uuid import UUID, uuid4

from factorix.modules.common import execute, fetch_all, fetch_one
from factorix.platform.errors import AppError

from .external_export import _BINDINGS, _owner_context, _shareable, _sources


async def list_consents(session,tenant,*,after=None,limit=50):
    if not 1<=limit<=200:
        raise AppError(422,"INVALID_LIMIT","Choose a page size between 1 and 200.")
    ctx=await _owner_context(session,tenant)
    if not ctx:
        return [],None
    items=[]
    while len(items)<=limit:
        rows=await fetch_all(session,"""SELECT g.id,g.input_kind AS source_kind,g.input_id AS source_id,
                 g.model_id,g.field_id,g.schema_revision,g.peer_installation_id,g.origin_epoch,g.policy_revision
            FROM edge_model_result_consents g WHERE """+_BINDINGS+"""
             AND (CAST(:after AS uuid) IS NULL OR g.id>:after) ORDER BY g.id LIMIT 201""",
             {**ctx,"tenant":tenant,"after":after})
        permitted={}
        for kind in ("signal","asset"):
            ids={r["source_id"] for r in rows if r["source_kind"]==kind}
            which=await _sources(session,tenant,ctx,kind=kind,q="",after=None,source_id=None,limit=len(ids),ids=list(ids)) if ids else []
            permitted[kind]={r["id"] for r in which if _shareable(ctx,r,kind)}
        items.extend(r for r in rows if r["source_id"] in permitted[r["source_kind"]])
        if len(rows)<201:
            break
        after=rows[-1]["id"]
    return items[:limit],items[limit-1]["id"] if len(items)>limit else None


async def set_consent(session,tenant,*,source_kind,source_id,model_id,field_id,schema_revision,enabled,
                      expected_peer_installation_id,expected_origin_epoch,expected_policy_revision):
    from .catalog_export import record_catalog_change

    ctx=await _owner_context(session,tenant,lock=True)
    if (not ctx or ctx["recipient"]!=expected_peer_installation_id or ctx["epoch"]!=expected_origin_epoch
            or ctx["policy_revision"]!=expected_policy_revision):
        raise AppError(409,"EXPORT_CONTEXT_CHANGED","The recipient, epoch or policy changed.")
    if source_kind not in {"signal","asset"} or type(enabled) is not bool or type(schema_revision) is not int or schema_revision<0:
        raise AppError(422,"INVALID_CONSENT","Choose a specific result and a valid input.")
    params={**ctx,"tenant":tenant,"kind":source_kind,"source":source_id,"model":model_id,"field":field_id,"revision":schema_revision}
    key="""tenant_id=:tenant AND peer_trust_id=:trust AND input_kind=:kind AND input_id=:source
           AND model_id=:model AND field_id=:field AND schema_revision=:revision"""
    old=await fetch_one(session,"SELECT id,("+_BINDINGS+") AS current FROM edge_model_result_consents g WHERE "+key,params)
    if enabled and not old:
        count=await fetch_one(session,"SELECT count(*) AS n FROM edge_model_result_consents WHERE tenant_id=:tenant AND peer_trust_id=:trust AND input_kind=:kind AND input_id=:source",params)
        if count["n"]>=128:
            raise AppError(422,"CONSENT_LIMIT","One input supports up to 128 specific outputs.")
    if enabled:
        rows=await _sources(session,tenant,ctx,kind=source_kind,q="",after=None,source_id=source_id,limit=1)
        if not rows or not _shareable(ctx,rows[0],source_kind):
            raise AppError(404,"NOT_AVAILABLE","The input is unavailable for this recipient.")
    consent_id=old["id"] if old else uuid4()
    result=dict(id=consent_id,source_kind=source_kind,source_id=source_id,model_id=model_id,field_id=field_id,
                schema_revision=schema_revision,peer_installation_id=ctx["recipient"],origin_epoch=ctx["epoch"],
                policy_revision=ctx["policy_revision"],enabled=enabled,catalog_revision=None)
    if (enabled and old and old["current"]) or (not enabled and not old):
        return result
    rev=await record_catalog_change(session,tenant_id=tenant,entity_kind="catalog_snapshot",entity_id=ctx["trust"],
                                    operation="UPSERT",payload={"refresh":True})
    await execute(session,"DELETE FROM edge_model_result_consents WHERE "+key,params)
    if enabled:
        consent_id=uuid4()
        await execute(session,"""INSERT INTO edge_model_result_consents(id,tenant_id,peer_trust_id,peer_installation_id,
            origin_installation_id,peer_key_version,origin_epoch,policy_revision,scope_revision,catalog_revision,
            input_kind,input_id,model_id,field_id,schema_revision)
            VALUES(:id,:tenant,:trust,:recipient,:origin,:key_version,:epoch,:policy_revision,:scope_revision,:catalog,
                   :kind,:source,:model,:field,:revision)""",{**params,"id":consent_id,"catalog":rev})
    return {**result,"id":consent_id,"catalog_revision":rev}


async def annotate(session,tenant,origin,trust,revision,signals,assets):
    ctx=await _owner_context(session,tenant)
    if not ctx or ctx["trust"]!=trust or ctx["origin"]!=origin:
        return
    rows=await fetch_all(session,"""SELECT g.id,g.input_kind,g.input_id,g.model_id,g.field_id,g.schema_revision
        FROM edge_model_result_consents g WHERE """+_BINDINGS+" AND g.catalog_revision<=:revision ORDER BY g.id",
        {**ctx,"tenant":tenant,"revision":revision})
    visible={(kind,s["origin_id"]):s for kind,group in (("signal",signals),("asset",assets)) for s in group}
    for kind in ("signal","asset"):
        ids={r["input_id"] for r in rows if r["input_kind"]==kind and (kind,str(r["input_id"])) in visible}
        if not ids:
            continue
        eligible=await _sources(session,tenant,ctx,kind=kind,q="",after=None,source_id=None,limit=len(ids),ids=list(ids))
        good={r["id"] for r in eligible if _shareable(ctx,r,kind)}
        for row in rows:
            if row["input_kind"]!=kind or row["input_id"] not in good:
                continue
            source=visible[kind,str(row["input_id"])]
            source.setdefault("model_result_consents",[]).append({
                "id":str(row["id"]),"model_id":str(row["model_id"]),"field_id":str(row["field_id"]),
                "schema_revision":row["schema_revision"],"recipient":str(ctx["recipient"]),"version":1,
                "epoch":ctx["epoch"],"key_version":ctx["key_version"],"scope_revision":ctx["scope_revision"],
                "policy_revision":ctx["policy_revision"]})


def declarations(signals,assets):
    items=[]
    for kind,group in (("signal",signals),("asset",assets)):
        for source in group:
            entries=source.get("model_result_consents",[])
            if not isinstance(entries,list) or len(entries)>128:
                return []
            for entry in entries:
                try:
                    ids=[str(UUID(entry[k])) for k in ("id","model_id","field_id")]
                    if type(entry["schema_revision"]) is not int or not 0<=entry["schema_revision"]<2**31:
                        return []
                    marker={k:entry[k] for k in ("version","recipient","epoch","key_version","scope_revision","policy_revision")}
                except (TypeError,ValueError,KeyError,AttributeError):
                    return []
                items.append(dict(origin_id=ids[0],model_id=ids[1],field_id=ids[2],revision=entry["schema_revision"],
                                  status=source["status"],input_kind=kind,input_id=source["origin_id"],external_export=marker))
    return items if len({item["origin_id"] for item in items})==len(items) else []


async def install(session,params,items):
    if not items:
        return
    await execute(session,"""
        WITH decisions AS (
            INSERT INTO replica_model_result_consents(tenant_id,peer_trust_id,id,input_kind,input_id,model_id,field_id,schema_revision)
            SELECT im.tenant_id,:trust,d.origin_id,d.input_kind,d.input_id,d.model_id,d.field_id,d.revision
              FROM jsonb_to_recordset(CAST(:items AS jsonb)) d(origin_id uuid,input_kind text,input_id uuid,model_id uuid,field_id uuid,revision integer)
              JOIN replica_identity_map im ON im.tenant_id=:tenant AND im.origin_installation_id=:origin AND im.origin_tenant_id=:otid
               AND im.kind=CASE WHEN d.input_kind='asset' THEN 'resource' ELSE 'signal' END AND im.origin_id=d.input_id
            RETURNING tenant_id,id
        ) INSERT INTO replica_external_export_grants(tenant_id,peer_trust_id,origin_installation_id,origin_tenant_id,
            origin_epoch,source_kind,source_id,policy_revision,allow_external_export,peer_key_version)
          SELECT tenant_id,:trust,:origin,:otid,:epoch,'model_result',id,:policy,true,:kv FROM decisions
    """,{**params,"items":json.dumps(items)})


async def approved_outputs(session,tenant,installation,fields):
    """All input owners must authorize this exact destination, including its current saved revision."""
    from factorix.application.data_api.signal_catalog import CATALOG_TREE

    if not fields:
        return set()
    rows=await fetch_all(session,CATALOG_TREE+"""
        SELECT i.point_id,r.ref_kind,r.ref_id,im.origin_id AS original,im.origin_installation_id AS origin,
               EXISTS(SELECT FROM signal_definitions s WHERE r.ref_kind='signal' AND s.tenant_id=i.tenant_id
                       AND s.id=r.ref_id AND s.status='ACTIVE') OR
               EXISTS(SELECT FROM tree t WHERE r.ref_kind='resource' AND t.id=r.ref_id AND t.origin_id=:installation)
                   AS local_source,
               x.source_id AS consent,x.export_scope_json,x.rules_json,x.default_mode,t.ancestors,
               CASE WHEN r.ref_kind='resource' THEN a.accessible AND a.status='ACTIVE'
                    ELSE s.accessible AND s.status='ACTIVE' END AS source_active
          FROM integration_model_fields i LEFT JOIN model_refs r ON r.tenant_id=i.tenant_id AND r.model_id=i.model_id
          LEFT JOIN replica_identity_map im ON im.tenant_id=i.tenant_id AND im.center_id=r.ref_id AND im.kind=r.ref_kind
          LEFT JOIN replica_model_result_consents c ON c.tenant_id=i.tenant_id AND c.input_id=im.origin_id
           AND c.input_kind=CASE r.ref_kind WHEN 'resource' THEN 'asset' ELSE 'signal' END
           AND c.model_id=i.model_id AND c.field_id=i.field_id AND c.schema_revision=i.schema_revision
          LEFT JOIN external x ON x.source_kind='model_result' AND x.source_id=c.id AND x.trust_id=c.peer_trust_id
           AND x.origin_id=im.origin_installation_id AND x.otid=im.origin_tenant_id
          LEFT JOIN replica_signals s ON r.ref_kind='signal' AND s.tenant_id=i.tenant_id AND s.center_id=im.center_id
           AND s.origin_installation_id=im.origin_installation_id AND s.origin_id=im.origin_id
          LEFT JOIN replica_resources a ON r.ref_kind='resource' AND a.tenant_id=i.tenant_id AND a.center_id=im.center_id
           AND a.origin_installation_id=im.origin_installation_id AND a.origin_id=im.origin_id
          LEFT JOIN tree t ON t.id=COALESCE(s.mapped_resource_id,a.center_id) AND t.origin_id=im.origin_installation_id
           AND t.otid=im.origin_tenant_id
         WHERE i.tenant_id=:tenant AND NOT i.replica AND i.active AND i.point_id=ANY(CAST(:fields AS uuid[]))
    """,{"tenant":tenant,"installation":installation,"fields":list(fields)})
    inputs={}
    for row in rows:
        required=inputs.setdefault(row["point_id"],{})
        if row["ref_id"] is None:
            continue
        key=(row["ref_kind"],row["ref_id"])
        allowed=not row["original"] and row["local_source"]
        if row["original"] and row["consent"] and row["source_active"] and row["ancestors"]:
            ctx={"origin":row["origin"],"scope":row["export_scope_json"],"rules_json":row["rules_json"],"default_mode":row["default_mode"]}
            allowed=_shareable(ctx,{"id":row["original"],"ancestry":row["ancestors"]},
                               "asset" if row["ref_kind"]=="resource" else "signal")
        required[key]=required.get(key,False) or bool(allowed)
    return {field for field,required in inputs.items() if all(required.values())}
