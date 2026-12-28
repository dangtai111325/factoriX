"""Administrator-only outbound integrations. Credentials never appear in list or audit responses."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import Query
from pydantic import BaseModel, ConfigDict

from factorix.application.integration_outputs.events import available_triggers
from factorix.application.integration_outputs.contracts import Delivery, Output, OutputInput, OutputState, RotateSecret
from factorix.application.integration_outputs.service import OutputService
from factorix.transport.http.data_api_v1 import paging
from factorix.transport.http.integration_transport import require_protected_transport
from factorix.transport.http.routers.integrations import Management
from factorix.transport.http.routing import RouteTable

router = RouteTable()
_BASE = "/api/v1/integrations/outputs"
_OUTPUT = _BASE + "/{output_id}"


class _Empty(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _service(ctx: Management) -> OutputService:
    return OutputService(ctx.session, ctx.access.tenant_id, ctx.access.installation_id)


@router.get(_BASE)
async def list_outputs(ctx: Management) -> dict:
    return {"items": await _service(ctx).list_outputs(), "triggers": await available_triggers(ctx.session)}


@router.post(_BASE)
async def create_output(body: OutputInput, ctx: Management) -> dict:
    async with ctx.mutation("INTEGRATION_OUTPUT_CREATED", entity_type="integration_output") as event:
        require_protected_transport(ctx.request)
        output, secret = await _service(ctx).create(body)
        event.update(application_id=output.id, revision=output.revision, kind=output.kind)
        return {"output": output, "webhook_secret": secret}


@router.post(_OUTPUT + "/rotate-secret")
async def rotate_secret(output_id: UUID, body: RotateSecret, ctx: Management) -> dict:
    async with ctx.mutation("INTEGRATION_OUTPUT_SECRET_ROTATED", output_id, entity_type="integration_output") as event:
        require_protected_transport(ctx.request)
        output, secret = await _service(ctx).rotate_secret(output_id, body.revision)
        event.update(revision=output.revision, state=output.state)
        return {"output": output, "webhook_secret": secret}


@router.put(_OUTPUT + "/state")
async def set_output_state(output_id: UUID, body: OutputState, ctx: Management) -> Output:
    async with ctx.mutation("INTEGRATION_OUTPUT_STATE", output_id, entity_type="integration_output") as event:
        require_protected_transport(ctx.request)
        output = await _service(ctx).set_state(output_id, body)
        event.update(state=output.state, revision=output.revision)
        return output


@router.post(_OUTPUT + "/test")
async def test_output(output_id: UUID, body: _Empty, ctx: Management) -> Delivery:
    async with ctx.mutation("INTEGRATION_OUTPUT_TEST", output_id, entity_type="integration_output") as event:
        require_protected_transport(ctx.request)
        delivery = await _service(ctx).test(output_id)
        event.update(delivery_id=delivery.id, event_id=delivery.event_id)
        return delivery


@router.post(_OUTPUT + "/duplicate")
async def duplicate_output(output_id: UUID, body: _Empty, ctx: Management) -> dict:
    async with ctx.mutation("INTEGRATION_OUTPUT_DUPLICATED", entity_type="integration_output") as event:
        require_protected_transport(ctx.request)
        output, secret = await _service(ctx).duplicate(output_id)
        event.update(application_id=output.id, source_id=output_id, revision=output.revision)
        return {"output": output, "webhook_secret": secret}


@router.post(_OUTPUT + "/deliveries/{delivery_id}/replay")
async def replay_delivery(output_id: UUID, delivery_id: UUID, body: _Empty, ctx: Management) -> Delivery:
    async with ctx.mutation("INTEGRATION_DELIVERY_REPLAY", output_id, entity_type="integration_output") as event:
        require_protected_transport(ctx.request)
        delivery = await _service(ctx).replay(output_id, delivery_id)
        event.update(delivery_id=delivery.id, event_id=delivery.event_id)
        return delivery


@router.get(_OUTPUT + "/deliveries")
async def list_deliveries(
    output_id: UUID,
    ctx: Management,
    limit: int = Query(50, ge=1, le=200),
    status: Literal["PENDING", "SENDING", "SUCCESS", "FAILED", "CANCELLED"] | None = None,
    trace_id: UUID | None = None,
    cursor: str | None = Query(None, min_length=1, max_length=2048),
) -> dict:
    service = _service(ctx)
    output = await service.get(output_id)
    filters: dict[str, int | str] = {"limit": limit}
    if status:
        filters["status"] = status
    if trace_id:
        filters["trace_id"] = str(trace_id)
    binding = paging.context(
        # Cursor belongs to the authenticated administrator and current destination revision.
        _admin_principal(ctx, output),
        "integration-deliveries",
        filters,
        str(output.revision),
    )
    after = paging.decode(cursor, binding) if cursor else None
    items, tail = await service.deliveries(
        output_id, limit=limit, after=after, status=status, trace_id=trace_id,
    )
    return {"items": items, "next_cursor": paging.encode(tail, binding) if tail else None}


def _admin_principal(ctx: Management, output: Output):
    from factorix.application.integration_access import Principal

    return Principal(output.id, ctx.actor, ctx.access.tenant_id, ctx.access.installation_id, output.revision)
