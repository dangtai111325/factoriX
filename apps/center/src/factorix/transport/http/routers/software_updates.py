"""Demo V1 software update admin endpoints and authenticated agent poll endpoint."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, Request
from fastapi.responses import Response

from factorix.application import software_updates as updates
from factorix.transport.http.deps import admin
from factorix.transport.http.routing import RouteTable

router = RouteTable()


@router.get("/api/software-updates/status")
async def software_update_status(principal: dict[str, Any] = Depends(admin)) -> dict[str, Any]:
    del principal
    return updates.admin_status()


@router.post("/api/software-updates/check")
async def software_update_check(
    body: updates.UpdateCheckIn,
    principal: dict[str, Any] = Depends(admin),
) -> dict[str, Any]:
    del body, principal
    return updates.queue_check()


@router.post("/api/software-updates/apply")
async def software_update_apply(
    body: updates.UpdateApplyIn,
    principal: dict[str, Any] = Depends(admin),
) -> dict[str, Any]:
    del principal
    return updates.queue_apply(body.release_id, body.plan_id)


@router.post("/api/software-updates/agent/poll")
async def software_update_agent_poll(request: Request) -> Response:
    raw_body = await request.body()
    body_bytes, response_headers = updates.handle_agent_poll(
        headers=request.headers,
        raw_body=raw_body,
    )
    return Response(content=body_bytes, media_type="application/json", headers=response_headers)
