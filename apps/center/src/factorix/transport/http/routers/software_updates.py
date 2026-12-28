"""Software update admin endpoints and authenticated agent poll endpoint."""

from __future__ import annotations

from functools import partial
from typing import Any

import anyio

from fastapi import Depends, Request
from fastapi.responses import Response

from factorix.application import software_updates as updates
from factorix.platform.errors import AppError
from factorix.transport.http.deps import admin
from factorix.transport.http.routing import RouteTable

router = RouteTable()

# Leave capacity for unrelated routes even if a slow filesystem blocks fsync
# or the other listener owns the shared state lock.
_state_io = anyio.CapacityLimiter(2)


async def _read_bounded_poll_body(request: Request) -> bytes:
    limit = updates.MAX_POLL_BODY_BYTES
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            length = int(declared.strip())
        except ValueError as exc:
            raise AppError(400, "INVALID_CONTENT_LENGTH", "Invalid Content-Length header.") from exc
        if length < 0:
            raise AppError(400, "INVALID_CONTENT_LENGTH", "Invalid Content-Length header.")
        if length > limit:
            raise AppError(413, "UPDATE_PAYLOAD_TOO_LARGE", "Update poll payload is too large.")
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > limit:
            raise AppError(413, "UPDATE_PAYLOAD_TOO_LARGE", "Update poll payload is too large.")
        chunks.append(chunk)
    return b"".join(chunks)


@router.get("/api/software-updates/status")
async def software_update_status(principal: dict[str, Any] = Depends(admin)) -> dict[str, Any]:
    del principal
    return await anyio.to_thread.run_sync(updates.admin_status, limiter=_state_io)


@router.post("/api/software-updates/check")
async def software_update_check(
    body: updates.UpdateCheckIn,
    principal: dict[str, Any] = Depends(admin),
) -> dict[str, Any]:
    del body, principal
    return await anyio.to_thread.run_sync(updates.queue_check, limiter=_state_io)


@router.post("/api/software-updates/apply")
async def software_update_apply(
    body: updates.UpdateApplyIn,
    principal: dict[str, Any] = Depends(admin),
) -> dict[str, Any]:
    del principal
    return await anyio.to_thread.run_sync(updates.queue_apply, body.release_id, body.plan_id, limiter=_state_io)


@router.post("/api/software-updates/agent/poll")
async def software_update_agent_poll(request: Request) -> Response:
    raw_body = await _read_bounded_poll_body(request)
    body_bytes, response_headers = await anyio.to_thread.run_sync(
        partial(updates.handle_agent_poll, headers=request.headers, raw_body=raw_body),
        limiter=_state_io,
    )
    return Response(content=body_bytes, media_type="application/json", headers=response_headers)
