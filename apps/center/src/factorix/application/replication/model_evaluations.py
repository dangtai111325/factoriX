"""Send committed projections to an authenticated Center that understands field-level consent."""
from __future__ import annotations

import json
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue, model_validator

from factorix.application.data_api.model_contracts import _body, scalar_result
from factorix.application.data_api.signal_catalog import CATALOG_TREE
from factorix.domain.quality import Quality
from factorix.modules.common import execute, fetch_all
from factorix.modules.storage_bindings import extract_field, split_field_path

from .external_export import _owner_context, _shareable, _sources

PATH = "/api/v1/replication/model-evaluations"
PAGE = 64
MAX_VALUE = 4096
# A cursor is only a scheduling hint. Every item is checked against durable consent on each send.
_progress: tuple[tuple,UUID | None] | None = None


class FieldSample(BaseModel):
    model_config = ConfigDict(extra="forbid",allow_inf_nan=False)
    model_id: UUID
    field_id: UUID
    schema_revision: int = Field(ge=0,le=2**31-1,strict=True)
    evaluation_id: UUID
    sampled_at: AwareDatetime
    value: JsonValue
    quality: Quality
    array_levels: list[bool] = Field(default_factory=list,max_length=64)


class ModelFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")
    epoch: int = Field(ge=1,le=2**63-1,strict=True)
    policy_revision: int = Field(ge=1,le=2**63-1,strict=True)
    catalog_revision: int = Field(ge=1,le=2**63-1,strict=True)
    fields: list[FieldSample] = Field(min_length=1,max_length=PAGE)

    @model_validator(mode="after")
    def unique_fields(self):
        if len({f.field_id for f in self.fields}) != len(self.fields):
            raise ValueError("Duplicate field in frame")
        if any(len(json.dumps(f.value,ensure_ascii=False).encode()) > MAX_VALUE for f in self.fields):
            raise ValueError("Published field exceeds transport limit")
        return self


async def _granted_inputs(session,tenant,ctx,kind,ids):
    if not ids:
        return set()
    rows=await _sources(session,tenant,ctx,kind=kind,q="",after=None,source_id=None,limit=len(ids),
                        ids=list(ids),enabled_only=True)
    return {r["id"] for r in rows if _shareable(ctx,r,kind)}


async def outgoing(session,tenant,trust,proof,after):
    ctx=await _owner_context(session,tenant)
    if not ctx or ctx["trust"]!=trust["id"] or ctx["key_version"]!=trust["key_version"] or any(
            ctx[k]!=proof[k] for k in ("epoch","scope_revision","policy_revision")):
        return None,None
    rows=await _sources(session,tenant,ctx,kind="model_field",q="",after=after,source_id=None,limit=PAGE,
                        enabled_only=True)
    cursor=rows[-1]["id"] if len(rows)==PAGE else None
    rows=[r for r in rows if _shareable(ctx,r,"model_field")]
    if not rows:
        return None,cursor
    required_signals={x for r in rows for x in r["deps"] if len(r["deps"])+len(r["assets"])<=256}
    required_assets={x for r in rows for x in r["assets"] if len(r["deps"])+len(r["assets"])<=256}
    signals=await _granted_inputs(session,tenant,ctx,"signal",required_signals)
    assets=await _granted_inputs(session,tenant,ctx,"asset",required_assets)
    states=await fetch_all(session,"""SELECT group_id,evaluation_id,evaluation_epoch,schema_revision,sampled_at,
        body_text,field_outcomes FROM model_state WHERE tenant_id=:tenant AND group_id=ANY(CAST(:ids AS uuid[]))
        AND evaluation_id IS NOT NULL AND evaluation_epoch=:epoch""",
        {"tenant":tenant,"ids":list({r["model_id"] for r in rows}),"epoch":ctx["epoch"]})
    by_model={s["group_id"]:(s,_body(s["body_text"])) for s in states}
    fields=[]
    for r in rows:
        state,body=by_model.get(r["model_id"],({},{}))
        if state.get("schema_revision")!=r["schema_revision"]:
            continue
        complete=len(r["deps"])+len(r["assets"])<=256 and signals.issuperset(r["deps"]) and assets.issuperset(r["assets"])
        if not complete and not r["allow_aggregate_only"]:
            continue
        found,value=extract_field(body,r["field_path"])
        outcome=(state["field_outcomes"] or {}).get(r["field_path"],{})
        if not found or outcome.get("quality")!="GOOD" or (not complete and not scalar_result(r["data_type"],value)):
            value,quality=None,Quality.BAD
        else:
            quality=Quality.GOOD
        if len(json.dumps(value,ensure_ascii=False).encode())>MAX_VALUE:
            value,quality=None,Quality.BAD
        levels=[]
        node=body
        for part in split_field_path(r["field_path"]):
            levels.append(isinstance(node,list))
            if isinstance(node,dict):
                node=node.get(part)
            elif isinstance(node,list) and part.isascii() and part.isdigit() and int(part)<min(len(node),4096):
                node=node[int(part)]
            else:
                break
        if len(levels)>64:
            continue
        fields.append(FieldSample(model_id=r["model_id"],field_id=r["id"],schema_revision=r["schema_revision"],
                                  evaluation_id=state["evaluation_id"],sampled_at=state["sampled_at"],value=value,quality=quality,array_levels=levels))
    return (ModelFrame(epoch=ctx["epoch"],policy_revision=ctx["policy_revision"],catalog_revision=proof["revision"],
                       fields=fields) if fields else None),cursor


async def send_page(session,tenant,trust,proof,send):
    global _progress
    if not proof or not proof.get("revision"):
        return
    binding=(tenant,trust["id"],trust["key_version"],proof["epoch"],proof["policy_revision"],proof["scope_revision"],proof["revision"])
    after=_progress[1] if _progress and _progress[0]==binding else None
    frame,cursor=await outgoing(session,tenant,trust,proof,after)
    if frame:
        status=await send(frame.model_dump(mode="json"))
        if status!=200:
            return
    _progress=(binding,cursor)


async def receive(session,peer,frame: ModelFrame):
    # The shared external predicate requires current peer, fresh authenticated heartbeat,
    # a matching owner catalog and an enabled grant. Bind every entry to that same generation.
    params={"tenant":peer["tenant_id"],"installation":peer["origin_installation_id"],"origin":peer["origin_installation_id"],
            "otid":peer["origin_tenant_id"],"trust":peer["peer_trust_id"],"rev":frame.catalog_revision,
            "epoch":frame.epoch,"policy":frame.policy_revision,
            "fields":json.dumps([s.model_dump(mode="json") for s in frame.fields])}
    await execute(session,CATALOG_TREE+"""
        INSERT INTO replica_external_model_latest(tenant_id,point_id,trust_id,consent_revision,epoch,schema_revision,
            sampled_at,evaluation_id,value_json,quality)
        SELECT im.tenant_id,i.point_id,x.trust_id,x.model_consent_revision,x.epoch,i.schema_revision,
               incoming.sampled_at,incoming.evaluation_id,
               jsonb_build_object('value',CASE WHEN incoming.quality='GOOD' THEN incoming.value END,'array_levels',incoming.array_levels),incoming.quality
          FROM jsonb_to_recordset(CAST(:fields AS jsonb)) incoming(model_id uuid,field_id uuid,schema_revision integer,
                 sampled_at timestamptz,evaluation_id uuid,value jsonb,quality text,array_levels jsonb)
          JOIN replica_identity_map im ON im.tenant_id=:tenant AND im.origin_installation_id=:origin
           AND im.origin_tenant_id=:otid AND im.kind='model' AND im.origin_id=incoming.model_id
          JOIN replica_models m ON m.tenant_id=im.tenant_id AND m.center_id=im.center_id AND m.accessible
           AND m.revision=incoming.schema_revision AND m.status='ACTIVE'
          JOIN integration_model_fields i ON i.tenant_id=im.tenant_id AND i.model_id=im.center_id AND i.replica AND i.active
           AND i.field_id=incoming.field_id AND i.schema_revision=m.revision
          JOIN external x ON x.source_kind='model_field' AND x.source_id=i.field_id AND x.origin_id=:origin AND x.otid=:otid
           AND x.trust_id=:trust AND x.epoch=:epoch AND x.policy_revision=:policy AND x.model_schema_revision=m.revision
          JOIN replica_catalog_state state ON state.tenant_id=im.tenant_id AND state.origin_installation_id=:origin
           AND state.origin_tenant_id=:otid AND state.applied_revision=:rev AND :rev>=x.model_consent_revision
        WHERE incoming.sampled_at<=now()+interval '250 milliseconds'
        ON CONFLICT(tenant_id,point_id) DO UPDATE SET trust_id=excluded.trust_id,consent_revision=excluded.consent_revision,
            epoch=excluded.epoch,schema_revision=excluded.schema_revision,sampled_at=excluded.sampled_at,
            evaluation_id=excluded.evaluation_id,value_json=excluded.value_json,quality=excluded.quality
        WHERE (replica_external_model_latest.trust_id,replica_external_model_latest.consent_revision)
               IS DISTINCT FROM (excluded.trust_id,excluded.consent_revision)
           OR excluded.sampled_at>replica_external_model_latest.sampled_at
    """,params)
    return {"status":"RECEIVED"}
