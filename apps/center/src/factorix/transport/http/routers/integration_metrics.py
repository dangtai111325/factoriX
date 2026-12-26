"""Operator-visible local integration rates and delivery backlog."""

from fastapi import Query

from factorix.application.integration_metrics import snapshot
from factorix.transport.http.routers.integrations import Management
from factorix.transport.http.routing import RouteTable

router = RouteTable()


@router.get("/api/v1/integrations/metrics")
async def integration_metrics(ctx: Management, minutes: int = Query(60, ge=1, le=1440)) -> dict:
    return await snapshot(ctx.session, ctx.access.tenant_id, ctx.access.installation_id, minutes)
