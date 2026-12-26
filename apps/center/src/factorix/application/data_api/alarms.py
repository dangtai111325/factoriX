"""External alarm projections intersect the application grant with the live source authorization."""
from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from factorix.application.alarms.replication import visible_mirrors
from factorix.application.data_api.contracts_v1 import Contract,Value
from factorix.application.data_api.model_reader import ModelReader
from factorix.application.data_api.signal_reader import SignalReader
from factorix.modules.common import fetch_all
from factorix.platform.errors import AppError


class AlarmItem(Contract):
    id: UUID
    incident_id: UUID
    origin_id: UUID
    source_kind: Literal["signal","model_field"]
    point_id: UUID
    name: str
    condition: str
    severity: str
    state: str
    acknowledged: bool
    activated_at: datetime
    quality: str


class AlarmHistoryItem(AlarmItem):
    event_id: UUID
    sequence: int
    transition: str
    occurred_at: datetime
    received_at: datetime


class AlarmReader:
    def __init__(self,session,access):
        self.session=session
        self.access=access

    async def _allowed(self,app,rows):
        signals={r["point_id"] for r in rows if r["source_kind"]=="signal"}
        fields={r["point_id"] for r in rows if r["source_kind"]=="model_field"}
        allowed=set()
        if signals:
            items=await SignalReader(self.session,self.access)._rows(app,"alarms.read",ids=list(signals),count=len(signals))
            allowed.update((r["id"],r["origin_id"]) for r in items)
        if fields:
            items=await ModelReader(self.session,self.access)._read(app,"alarms.read",points=list(fields),count=len(fields))
            allowed.update((r["point_id"],r["origin_id"]) for r in items)
        return [r for r in rows if (r["point_id"],r["origin_id"]) in allowed]

    async def _list(self,principal,*,history,after=None,limit=50):
        app=await self.access.revalidate(principal)
        if "alarms.read" not in app.scope.permissions:
            raise AppError(403,"INTEGRATION_FORBIDDEN","Application access denied.")
        if not 1<=limit<=200:
            raise AppError(422,"INVALID_LIMIT","Invalid alarm page size.")
        select=("t.id AS id,t.origin_transition_id AS event_id,t.sequence,t.transition,t.occurred_at,t.received_at,"
                if history else "a.id AS id,")
        join=("JOIN alarm_transitions t ON t.tenant_id=a.tenant_id AND t.incident_id=a.id" if history else "")
        visible=await visible_mirrors(self.session,principal.tenant_id)
        query="""WITH items AS (SELECT """+select+"""
            a.origin_incident_id AS incident_id,a.origin_id,a.source_kind,a.rule_name AS name,a.condition,
            a.severity,a.state,a.acked_at IS NOT NULL AS acknowledged,a.activated_at,a.quality,
            CASE WHEN NOT a.replica THEN a.source_id
                 WHEN a.source_kind='signal' THEN mapped.center_id ELSE remote_field.point_id END AS point_id
            FROM alarm_incidents a """+join+"""
            LEFT JOIN replica_identity_map mapped ON a.replica AND a.source_kind='signal' AND mapped.tenant_id=a.tenant_id
             AND mapped.kind='signal' AND mapped.origin_installation_id=a.origin_id AND mapped.origin_id=a.source_id
            LEFT JOIN LATERAL (
                SELECT (array_agg(i.point_id))[1] AS point_id FROM integration_model_fields i
                JOIN replica_identity_map m ON m.tenant_id=i.tenant_id AND m.center_id=i.model_id AND m.kind='model'
                WHERE a.replica AND a.source_kind='model_field' AND i.tenant_id=a.tenant_id AND i.active AND i.replica
                  AND m.origin_installation_id=a.origin_id AND i.field_id=a.source_id HAVING count(*)=1
            ) remote_field ON true
            WHERE a.tenant_id=:tenant AND a.source_kind IN ('signal','model_field') AND (:history OR a.state='ACTIVE')
              AND ((NOT a.replica AND a.origin_id=:installation) OR (a.replica AND EXISTS (
                SELECT FROM jsonb_to_recordset(CAST(:visible AS jsonb)) v(origin uuid,kind text,source uuid,epoch bigint)
                 WHERE v.origin=a.origin_id AND v.kind=a.source_kind AND v.source=a.source_id AND v.epoch=a.origin_epoch)))
        ) SELECT * FROM items WHERE point_id IS NOT NULL AND (CAST(:after AS uuid) IS NULL OR id>:after)
          ORDER BY id LIMIT :size"""
        found=[]
        chunk=max(32,min(200,limit+1))
        while len(found)<=limit:
            rows=await fetch_all(self.session,query,dict(tenant=principal.tenant_id,installation=principal.installation_id,
                history=history,visible=visible,after=after,size=chunk))
            found.extend(await self._allowed(app,rows))
            if len(rows)<chunk:
                break
            after=rows[-1]["id"]
        current=await self.access.revalidate(principal)
        final=await self._allowed(current,found[:limit+1])
        if len(final)!=len(found[:limit+1]):
            raise AppError(409,"ALARM_SCOPE_CHANGED","The source permissions changed. Restart the query.")
        model=AlarmHistoryItem if history else AlarmItem
        return [model.model_validate(r) for r in final[:limit]], final[limit-1]["id"] if len(final)>limit else None

    async def active(self,principal,*,after=None,limit=50):
        return await self._list(principal,history=False,after=after,limit=limit)

    async def history(self,principal,*,after=None,limit=50):
        return await self._list(principal,history=True,after=after,limit=limit)
