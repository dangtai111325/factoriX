"""Edge administrator approval of one input for one exact downstream result."""
from typing import Literal
from uuid import UUID

from fastapi import Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from factorix.application.replication.export_withdrawal import Withdrawal, recipient
from factorix.application.replication.model_result_consent import list_consents, set_consent
from factorix.transport.http.deps import _commit_now
from factorix.transport.http.integration_transport import require_protected_transport
from factorix.transport.http.routers.integrations import Management
from factorix.transport.http.routing import RouteTable

router=RouteTable()
PATH="/api/v1/integrations/model-result-consents"


class ConsentInput(BaseModel):
    model_config=ConfigDict(extra="forbid")
    source_kind: Literal["signal","asset"]
    source_id: UUID
    model_id: UUID
    field_id: UUID
    schema_revision: int=Field(ge=0,le=2**31-1,strict=True)
    enabled: StrictBool
    expected_peer_installation_id: UUID
    expected_origin_epoch: int=Field(ge=1,le=2**63-1,strict=True)
    expected_policy_revision: int=Field(ge=1,le=2**63-1,strict=True)


@router.get(PATH)
async def decisions(ctx: Management, after: UUID | None=None, limit: int=Query(50,ge=1,le=200)):
    require_protected_transport(ctx.request)
    rows,cursor=await list_consents(ctx.session,ctx.access.tenant_id,after=after,limit=limit)
    return {"items":rows,"next_cursor":cursor}


@router.put(PATH)
async def change_decision(body: ConsentInput,ctx: Management):
    notify=None
    async with ctx.mutation("INTEGRATION_EXPORT_CHANGED",body.source_id,entity_type="model_result") as event:
        require_protected_transport(ctx.request)
        result=await set_consent(ctx.session,ctx.access.tenant_id,**body.model_dump())
        event.update(enabled=body.enabled,source_kind=body.source_kind,model_id=str(body.model_id),
                     field_id=str(body.field_id),schema_revision=body.schema_revision)
        if not body.enabled and result["catalog_revision"] is not None:
            notify=await recipient(ctx.session,ctx.access.tenant_id,body.expected_peer_installation_id)
    if not body.enabled and result["catalog_revision"] is not None:
        await _commit_now(ctx.session)
        result["center_confirmed"]=bool(notify and await notify.notify(Withdrawal(
            source_kind="model_result",source_id=result["id"],catalog_revision=result["catalog_revision"],
            origin_epoch=result["origin_epoch"])))
    return result
