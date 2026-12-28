"""Scoped projections of published Model fields. Neither discovery nor Latest executes formulas."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.data_api.assets import AssetReader
from factorix.application.data_api.contracts_v1 import LatestBatch, LatestBatchRequest, LatestValue, PointCapabilities, PointMetadata
from factorix.application.data_api.model_contracts import ModelEvaluation, ModelField, ModelSchema, ModelSummary, project_evaluation, replica_evaluation
from factorix.application.data_api.signal_catalog import CATALOG_TREE, offline_signal_ids
from factorix.application.data_api.signal_reader import SignalReader, _uuid
from factorix.application.fleet.clock import current_error
from factorix.application.integration_access import Application, Grant, IntegrationAccess, Principal
from factorix.application.replication.read_access import replica_grants
from factorix.domain.signal_state import canonical_stale_after_ms
from factorix.modules.common import fetch_all
from factorix.modules.model_field_units import LOCAL_FIELD_UNIT
from factorix.modules.storage_bindings import extract_field
from factorix.platform.errors import AppError


# Remote field rows require an owner grant, active replica map, current policy/epoch and field-specific sharing.
_FIELDS = CATALOG_TREE + """,
models AS (
    SELECT g.id AS model_id,g.id AS original_id,CAST(:installation AS uuid) AS origin_id,CAST(:tenant AS uuid) AS otid,
           COALESCE(e.active_epoch,1) AS epoch,false AS replica,g.display_name AS name,g.version,g.state,g.sample_ms,
           i.point_id,i.field_id,i.field_path,i.data_type,""" + LOCAL_FIELD_UNIT + """ AS unit,i.valid_from,g.resource_id,
           p.field_id IS NOT NULL AS published,COALESCE(p.allow_aggregate_only,false) AS aggregate_only,
           ARRAY(SELECT ref_id FROM model_refs r WHERE r.tenant_id=g.tenant_id AND r.model_id=g.id AND ref_kind='signal') AS deps,
           ARRAY(SELECT ref_id FROM model_refs r WHERE r.tenant_id=g.tenant_id AND r.model_id=g.id AND ref_kind='resource') AS assets,
           g.spec_json->'strict'->>'mode'='multi_edge_summary' AS strict_aggregate,true AS dependencies_complete,NULL::uuid AS trust_id,NULL::bigint AS consent_revision
      FROM output_groups g JOIN integration_model_fields i ON i.tenant_id=g.tenant_id AND i.model_id=g.id
           AND NOT i.replica AND i.active AND i.schema_revision=g.version
      LEFT JOIN telemetry_generations e ON e.tenant_id=g.tenant_id
      LEFT JOIN integration_model_publications p ON p.tenant_id=g.tenant_id AND p.model_id=g.id
           AND p.field_id=i.field_id AND p.schema_revision=g.version
     WHERE g.tenant_id=:tenant AND g.status='ACTIVE'
       AND NOT EXISTS (SELECT FROM replica_identity_map m WHERE m.tenant_id=g.tenant_id AND m.center_id=g.id)
    UNION ALL
    SELECT m.center_id,im.origin_id,im.origin_installation_id,im.origin_tenant_id,x.epoch,true,m.name,m.revision,
           x.field_policy->>'state',CAST(x.field_policy->>'sample_ms' AS integer),
           i.point_id,i.field_id,i.field_path,i.data_type,i.unit,i.valid_from,m.mapped_resource_id,true,
           x.field_policy->'aggregate_only'='true'::jsonb,
           deps.signals,deps.assets,false,(x.field_policy->'complete'='true'::jsonb AND
           cardinality(deps.signals)=jsonb_array_length(x.field_policy->'signals') AND
           cardinality(deps.assets)=jsonb_array_length(x.field_policy->'assets')),
           x.trust_id,x.model_consent_revision
      FROM replica_models m JOIN replica_identity_map im ON im.tenant_id=m.tenant_id AND im.center_id=m.center_id
           AND im.kind='model' AND im.origin_id=m.origin_id AND im.origin_installation_id=m.origin_installation_id
      JOIN integration_model_fields i ON i.tenant_id=m.tenant_id AND i.model_id=m.center_id AND i.replica
           AND i.active AND i.schema_revision=m.revision
      JOIN external x ON x.origin_id=im.origin_installation_id AND x.otid=im.origin_tenant_id
           AND x.source_kind='model_field' AND x.source_id=i.field_id AND x.model_schema_revision=m.revision
      CROSS JOIN LATERAL (
          SELECT ARRAY(SELECT center_id FROM replica_identity_map d WHERE d.tenant_id=im.tenant_id
                    AND d.origin_installation_id=im.origin_installation_id AND d.origin_tenant_id=im.origin_tenant_id
                    AND d.kind='signal' AND x.field_policy->'signals' ? d.origin_id::text) AS signals,
                 ARRAY(SELECT center_id FROM replica_identity_map d WHERE d.tenant_id=im.tenant_id
                    AND d.origin_installation_id=im.origin_installation_id AND d.origin_tenant_id=im.origin_tenant_id
                    AND d.kind='resource' AND x.field_policy->'assets' ? d.origin_id::text) AS assets
      ) deps
     WHERE m.tenant_id=:tenant AND m.accessible AND m.status IN ('RUNNING','PAUSED','ACTIVE')
       AND NOT EXISTS (SELECT FROM output_groups g WHERE g.tenant_id=m.tenant_id AND g.id=m.center_id)
)
SELECT * FROM models m WHERE (m.published OR :unpublished)
  AND (CAST(:origin AS uuid) IS NULL OR m.origin_id=:origin)
  AND (CAST(:models AS uuid[]) IS NULL OR m.model_id=ANY(CAST(:models AS uuid[])))
  AND (CAST(:points AS uuid[]) IS NULL OR m.point_id=ANY(CAST(:points AS uuid[])))
  AND (CAST(:originals AS uuid[]) IS NULL OR m.original_id=ANY(CAST(:originals AS uuid[])))
  AND (CAST(:after_model AS uuid) IS NULL OR m.model_id>:after_model)
  AND (CAST(:after_point AS uuid) IS NULL OR m.point_id>:after_point)
  AND (:q='' OR strpos(lower(m.name),lower(:q))>0 OR strpos(lower(m.field_path),lower(:q))>0)
"""


def _scope(row, kind):
    return Grant(row["origin_id"], kind, row["original_id"],
                 field_path=row["field_path"] if kind == "model_field" else None,
                 field_id=str(row["field_id"]) if kind == "model_field" else None,
                 origin_tenant_id=row["otid"] if row["replica"] else None,
                 origin_epoch=row["epoch"] if row["replica"] else None)


def _summary(r):
    return ModelSummary(id=str(r["model_id"]), source_id=str(r["original_id"]),origin_id=str(r["origin_id"]),
                        name=r["name"],revision=r["version"],state=r["state"])


def _field(r):
    return ModelField(point_id=str(r["point_id"]),field_id=str(r["field_id"]),field_path=r["field_path"],
                      data_type=r["data_type"],unit=r["unit"],schema_revision=r["version"])


def _check_limit(limit, maximum=200):
    if type(limit) is not int or not 1 <= limit <= maximum:
        raise AppError(422,"INVALID_LIMIT",f"Page size must be between 1 and {maximum}.")


class ModelReader:
    def __init__(self, session: AsyncSession, access: IntegrationAccess):
        self.session, self.access = session, access

    async def _batch(self, app: Application | None, permission, rows):
        if not rows:
            return []
        mirrors = list({r["model_id"] for r in rows if r["replica"]})
        shared = await replica_grants(self.session,self.access.tenant_id,mirrors) if mirrors else {}
        eligible = [r for r in rows if not r["replica"] or (
            (g := shared.get(r["model_id"])) and g.origin == r["origin_id"] and g.allows(r["field_path"]))]
        if app is None:
            return eligible
        signal_ids = {sid for r in eligible for sid in r["deps"]}
        asset_ids = {rid for r in eligible for rid in r["assets"]}
        inputs, resources = set(), set()
        if signal_ids and "values.read" in app.scope.permissions:
            inputs = {r["id"] for r in await SignalReader(self.session,self.access)._rows(
                app,"values.read",ids=list(signal_ids),count=len(signal_ids))}
        if asset_ids and "assets.read" in app.scope.permissions:
            resources = {r["id"] for r in await AssetReader(self.session,self.access)._rows(
                app,ids=list(asset_ids),count=len(asset_ids))}
        from factorix.application.replication.model_result_consent import approved_outputs

        potential={r["point_id"] for r in eligible if not r["replica"] and r["aggregate_only"]
                   and permission=="values.read" and _scope(r,"model_field") in app.scope.grants}
        approved=await approved_outputs(self.session,self.access.tenant_id,self.access.installation_id,potential)
        strict_missing={sid for r in eligible if r["strict_aggregate"] for sid in r["deps"] if sid not in inputs}
        offline=await offline_signal_ids(self.session,self.access.tenant_id,self.access.installation_id,strict_missing,app) if (
            permission in {"values.read","models.read"} and strict_missing) else set()
        visible = []
        for row in eligible:
            direct = _scope(row,"model_field") in app.scope.grants
            if not direct and _scope(row,"model") not in app.scope.grants:
                continue
            dependencies = row["dependencies_complete"] and inputs.issuperset(row["deps"]) and resources.issuperset(row["assets"])
            # Explicit aggregate exception only for an individually published field whose owner
            # approved this revision. Refuse diagnostics, container values and unverified remote input consent.
            redacted=(not dependencies and row["strict_aggregate"] and row["dependencies_complete"]
                      and resources.issuperset(row["assets"]) and (inputs|offline).issuperset(row["deps"]))
            if not dependencies and not redacted and not (direct and permission == "values.read" and row["aggregate_only"] and (row["replica"] or row["point_id"] in approved)):
                continue
            visible.append({**row,"offline_redacted":bool(redacted),"aggregate_projection": not dependencies and not redacted})
        return visible

    async def _read(self, app, permission, *, models=None, points=None, originals=None, q="", origin_id=None,
                    after_model=None, after_point=None, count=1, group_models=False, unpublished=False):
        if app and permission not in app.scope.permissions:
            raise AppError(403,"INTEGRATION_FORBIDDEN","Application access denied.")
        if app:
            originals = list({g.source_id for g in app.scope.grants if g.source_kind in {"model","model_field"}})
        if originals == [] or models == [] or points == []:
            return []
        params = dict(tenant=self.access.tenant_id,installation=self.access.installation_id,
                      unpublished=unpublished, models=models, points=points, originals=originals,
                      q=q.strip(),origin=origin_id,after_model=after_model,after_point=after_point)
        seen = set()
        found = []
        size = min(200,max(32,count))
        cursor_model = cursor_point = None
        while len(found) < count:
            sql = _FIELDS + """
                AND (CAST(:cm AS uuid) IS NULL OR (m.model_id,m.point_id)>(CAST(:cm AS uuid),CAST(:cp AS uuid)))
                ORDER BY m.model_id,m.point_id LIMIT :limit
            """ if group_models else _FIELDS + """
                AND (CAST(:cp AS uuid) IS NULL OR m.point_id>:cp) ORDER BY m.point_id LIMIT :limit
            """
            page = await fetch_all(self.session,sql,{**params,"cm":cursor_model,"cp":cursor_point,"limit":size})
            for row in await self._batch(app,permission,page):
                if group_models and row["model_id"] in seen:
                    continue
                seen.add(row["model_id"])
                found.append(row)
                if len(found) == count:
                    return found
            if len(page) < size:
                break
            cursor_model,cursor_point = page[-1]["model_id"],page[-1]["point_id"]
        return found

    async def search(self, principal: Principal, *, q="",origin_id=None,after=None,limit=50):
        _check_limit(limit)
        app = await self.access.revalidate(principal)
        rows = await self._read(app,"models.read",q=q,origin_id=origin_id,after_model=after,count=limit+1,group_models=True)
        await self.access.revalidate(principal)
        return [_summary(r) for r in rows[:limit]], rows[limit-1]["model_id"] if len(rows)>limit else None

    async def metadata(self,principal,model_id: str):
        app = await self.access.revalidate(principal)
        mid = _uuid(model_id)
        rows = await self._read(app,"models.read",models=[mid] if mid else [])
        await self.access.revalidate(principal)
        return _summary(rows[0]) if rows else None

    async def fields(self,principal,model_id: str,*,after=None,limit=50):
        _check_limit(limit)
        app = await self.access.revalidate(principal)
        mid = _uuid(model_id)
        rows = await self._read(app,"models.read",models=[mid] if mid else [],after_point=after,count=limit+1)
        if not rows and await self.metadata(principal,model_id) is None:
            raise AppError(404,"NOT_AVAILABLE","The requested model is unavailable.")
        await self.access.revalidate(principal)
        return [_field(r) for r in rows[:limit]], rows[limit-1]["point_id"] if len(rows)>limit else None

    async def schema(self,principal,model_id: str):
        app = await self.access.revalidate(principal)
        mid = _uuid(model_id)
        rows = await self._read(app,"models.read",models=[mid] if mid else [],count=4097)
        if not rows:
            raise AppError(404,"NOT_AVAILABLE","The requested model is unavailable.")
        if len(rows)>4096:
            raise AppError(422,"FIELD_LIMIT","Use the paginated fields endpoint.")
        await self.access.revalidate(principal)
        return ModelSchema(model_id=model_id, revision=rows[0]["version"], fields=[_field(r) for r in rows])

    async def _states(self,rows):
        ids = list({r["model_id"] for r in rows if not r["replica"]})
        states={}
        if ids:
            values = await fetch_all(self.session,"""SELECT group_id,evaluation_id,schema_revision,evaluation_epoch,
                        sampled_at,body_text,field_outcomes FROM model_state WHERE tenant_id=:tenant
                        AND group_id=ANY(CAST(:ids AS uuid[]))""",{"tenant":self.access.tenant_id,"ids":ids})
            states.update({r["group_id"]: r for r in values})
        remote=[r["point_id"] for r in rows if r["replica"]]
        if remote:
            samples=await fetch_all(self.session,"""
                SELECT l.*,i.model_id,f.health_summary_json->'clock_bound' AS clock_bound
                  FROM replica_external_model_latest l JOIN integration_model_fields i ON i.point_id=l.point_id
                   AND i.tenant_id=l.tenant_id AND i.replica AND i.active
                  JOIN replica_identity_map im ON im.tenant_id=i.tenant_id AND im.center_id=i.model_id AND im.kind='model'
                  JOIN fleet_installations f ON f.tenant_id=im.tenant_id AND f.origin_installation_id=im.origin_installation_id
                   AND f.origin_tenant_id=im.origin_tenant_id AND f.enrollment_state='CONFIRMED' AND f.revoked_at IS NULL
                 WHERE l.tenant_id=:tenant AND l.point_id=ANY(CAST(:ids AS uuid[]))
            """,{"tenant":self.access.tenant_id,"ids":remote})
            for sample in samples:
                states.setdefault(sample["model_id"],[]).append(sample)
        return states

    async def latest(self,principal,model_id: str):
        app = await self.access.revalidate(principal)
        mid = _uuid(model_id)
        rows = await self._read(app,"values.read",models=[mid] if mid else [],count=4097)
        if not rows:
            return None
        if len(rows)>4096:
            raise AppError(422,"FIELD_LIMIT","Read individual published fields.")
        states = await self._states(rows)
        final = await self._read(app,"values.read",points=[r["point_id"] for r in rows],count=len(rows))
        await self.access.revalidate(principal)
        if not final:
            return None
        return self._evaluation(final,states)

    @staticmethod
    def _evaluation(rows,states):
        row = rows[0]
        state=states.get(row["model_id"])
        if row["replica"]:
            state=replica_evaluation(rows,state or [])
        result=project_evaluation(_summary(row),[_field(r) for r in rows],state,
            epoch=row["epoch"],now=datetime.now(timezone.utc),stale_after_ms=canonical_stale_after_ms(row["sample_ms"]),
            expose_coverage=not any(r["aggregate_projection"] for r in rows),
            aggregate_paths=frozenset(r["field_path"] for r in rows if r["aggregate_projection"]))
        if any(r["offline_redacted"] for r in rows):
            # No retained good value may cross an unavailable origin. Coverage is
            # meaningful only if the current evaluator already observed the incomplete generation.
            status={f["field_path"]:"INCOMPLETE" for f in rows}
            data={}
            from .model_contracts import _body, _place
            stored=_body(state.get("body_text")) if state else {}
            for path in status:
                if extract_field(stored,path)[0]:
                    _place(data,stored,path,None)
            return result.model_copy(update={"data":data,"status":"INCOMPLETE","field_status":status,
                "reason":"SOURCE_UNAVAILABLE","coverage":result.coverage if stored.get("status")=="INCOMPLETE" else None})
        if row["replica"] and state:
            now=datetime.now(timezone.utc)
            err=current_error(state["clock_bound"],now)
            age=(now-state["sampled_at"]).total_seconds()*1000
            if err is None or age<0 or age+err>canonical_stale_after_ms(row["sample_ms"]):
                statuses={k:"STALE" if v=="VALID" else v for k,v in result.field_status.items()}
                result=result.model_copy(update={"status":"INCOMPLETE" if "INCOMPLETE" in statuses.values() else "STALE",
                                                 "field_status":statuses,"reason":"CLOCK_UNCERTAINTY" if err is None or age<0
                                                 else "EVALUATION_STALE"})
        return result

    async def history_targets(self,principal,point_ids):
        app = await self.access.revalidate(principal)
        rows = await self._read(app,"history.read",points=point_ids,count=max(1,len(point_ids)))
        await self.access.revalidate(principal)
        return {r["point_id"]:{**r,"id":r["point_id"],"expected_interval_ms":r["sample_ms"],
                               "schema_revision":r["version"]} for r in rows}

    async def point_metadata(self,principal,point_id: str):
        app = await self.access.revalidate(principal)
        sid = _uuid(point_id)
        rows = await self._read(app,"models.read",points=[sid] if sid else [])
        await self.access.revalidate(principal)
        if not rows:
            return None
        return self._point(rows[0], app)

    async def points(self, principal, *, q="", origin_id=None, after=None, limit=50):
        _check_limit(limit)
        app = await self.access.revalidate(principal)
        rows = await self._read(app, "models.read", q=q, origin_id=origin_id, after_point=after, count=limit+1)
        await self.access.revalidate(principal)
        return [self._point(row, app) for row in rows[:limit]], rows[limit-1]["point_id"] if len(rows)>limit else None

    @staticmethod
    def _point(r, app):
        history = "history.read" in app.scope.permissions and not r["replica"]
        return PointMetadata(id=str(r["point_id"]),origin_id=str(r["origin_id"]),source_type="model_field",
            source_id=str(r["original_id"]),field_id=str(r["field_id"]),code=r["field_path"],name=r["field_path"],
            data_type=r["data_type"],unit=r["unit"],expected_interval_ms=r["sample_ms"],schema_revision=r["version"],
            capabilities=PointCapabilities(latest="values.read" in app.scope.permissions,history=history,history_modes=["snapshot"] if history else []))

    async def _project_latest(self, app: Application, request: LatestBatchRequest) -> LatestBatch:
        ids = list({sid for raw in request.point_ids if (sid:=_uuid(raw))})
        rows = await self._read(app,"values.read",points=ids,count=max(1,len(ids)))
        states = await self._states(rows)
        rows = await self._read(app,"values.read",points=[r["point_id"] for r in rows],count=max(1,len(rows)))
        grouped=defaultdict(list)
        for row in rows:
            grouped[row["model_id"]].append(row)
        values={}
        for group in grouped.values():
            evaluation=self._evaluation(group,states)
            now=datetime.now(timezone.utc)
            for row in group:
                path=row["field_path"]
                status=evaluation.field_status[path]
                _,value=extract_field(evaluation.data,path)
                moment=evaluation.evaluated_at
                age=(now-moment).total_seconds()*1000 if moment and now>=moment and evaluation.reason!="CLOCK_UNCERTAINTY" else None
                values[str(row["point_id"])]=LatestValue(
                    point_id=str(row["point_id"]),origin_id=str(row["origin_id"]),unit=row["unit"],value=value,
                    sample_id=evaluation.evaluation_id,evaluation_id=evaluation.evaluation_id,epoch=row["epoch"],
                    quality="GOOD" if status in {"VALID","STALE"} else "BAD",
                    freshness="UNKNOWN" if evaluation.reason=="CLOCK_UNCERTAINTY" else {"VALID":"FRESH","STALE":"STALE","NO_DATA":"NO_DATA","INCOMPLETE":"UNKNOWN"}[status],
                    acquired_at=moment,served_at=now,age_basis="acquired_at" if age is not None else None,
                    age_ms=int(age) if age is not None else None,usable=status=="VALID" and value is not None,
                    reason=evaluation.reason if status!="VALID" else None)
        return LatestBatch.from_visible(request,values)

    async def grant_candidates(self, *, kind="model_field", q="", after=None, limit=50, point_id: UUID | None = None):
        _check_limit(limit, 201)
        if kind not in {"model","model_field"}:
            raise AppError(422,"INVALID_GRANT_KIND","Invalid Model grant kind.")
        rows=await self._read(None, "models.read", q=q, points=[point_id] if point_id else None,
                              after_model=after if kind=="model" else None,
                              after_point=after if kind=="model_field" else None,count=limit,group_models=kind=="model")
        return [{**({"point_id":str(r["point_id"])} if kind=="model_field" else {}),"cursor_id":str(r["model_id"] if kind=="model" else r["point_id"]), "grant":_scope(r,kind).to_dict(),"label":r["name"] if kind=="model" else r["field_path"],
                 "path":r["name"] if kind=="model" else r["name"]+" / "+r["field_path"],
                 "origin_name":str(r["origin_id"]),"permissions":["models.read","values.read","history.read","alarms.read"]} for r in rows]

    async def grants_available(self,grants: frozenset[Grant]) -> bool:
        if not grants or any(g.source_kind not in {"model","model_field"} for g in grants):
            return False
        wanted={g.source_id for g in grants}
        found=set()
        after=None
        while True:
            rows=await self._read(None,"models.read",originals=list(wanted),after_point=after,count=200)
            for r in rows:
                found.update((_scope(r,"model"),_scope(r,"model_field")))
            if grants<=found:
                return True
            if len(rows)<200:
                return False
            after=rows[-1]["point_id"]

    async def publication_candidates(self,*,q="",limit=50):
        _check_limit(limit)
        rows=await self._read(None,"models.read",q=q,origin_id=self.access.installation_id,count=limit,unpublished=True)
        return [{"model_id":str(r["model_id"]),"name":r["name"],**_field(r).model_dump(),
                 "enabled":r["published"],"allow_aggregate_only":r["aggregate_only"]} for r in rows]
