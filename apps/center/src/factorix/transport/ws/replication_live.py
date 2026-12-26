"""Center's machine Live socket; registration belongs to the gated cutover tranche."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

from fastapi import WebSocket, WebSocketDisconnect
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from factorix.application import live_trace
from factorix.application.fleet.machine_auth import authenticate_live_peer
from factorix.application.replication.live_apply import authorize_live_samples, persist_live_latest
from factorix.application.replication.live_fence import live_peer_fence, verify_live_fence
from factorix.application.replication.live_snapshot import LiveSnapshotStage
from factorix.modules.common import utcnow
from factorix.platform.db import session_factory
from factorix.platform.errors import AppError
from factorix_core.contracts.replication_live import (
    DEFAULT_LIMITS, Accept, Credit, Delta, Hello, LiveAck, LiveMessage, LiveProtocolError,
    Observed, Ping, Pong, ResyncRequired, SnapshotAck, SnapshotBegin, SnapshotChunk, SnapshotEnd,
    decode_live_message, encode_live_message,
)

# The guarded tranche locks and checks the persisted peer transport before any write.
Cutover = Callable[[AsyncSession, dict[str, Any], bool], Awaitable[None]]
_MAX_IDLE_S = 30


async def _receive(socket: WebSocket) -> tuple[LiveMessage, bytes, Any]:
    async with asyncio.timeout(_MAX_IDLE_S):
        message = await socket.receive()
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message.get("code", 1000))
    received_at = utcnow()
    raw = message.get("bytes")
    if raw is None:
        raw = (message.get("text") or "").encode("utf-8")
    return decode_live_message(raw), raw, received_at


async def _run_frames(
    socket: WebSocket, peer: dict[str, Any],
    apply: Callable[..., Awaitable[None]],
) -> None:
    limits = DEFAULT_LIMITS.session
    session_id = str(uuid4())
    stage = LiveSnapshotStage()
    await socket.accept()

    async def send(message: LiveMessage) -> None:
        await socket.send_bytes(encode_live_message(message))

    snapshot_ready = False
    last_seq = 0
    last_frame: bytes | None = None
    last_ack: LiveAck | None = None
    roots: tuple[str, ...] = ()
    try:
        hello, _, received = await _receive(socket)
        if not isinstance(hello, Hello) or "live-v1" not in hello.capabilities:
            raise AppError(422, "LIVE_HELLO_REQUIRED", "Live v1 HELLO is required before data.")
        await apply(hello.catalog_rev, hello.policy_rev, (), received, check_only=True)
        await send(Accept(session_id, hello.catalog_rev, hello.policy_rev, ("live-v1",), limits))
        while True:
            frame, raw, received = await _receive(socket)
            if getattr(frame, "session", None) != session_id:
                raise AppError(409, "LIVE_SESSION_CHANGED", "Live frame belongs to another session.")
            if isinstance(frame, Ping):
                await apply(hello.catalog_rev, hello.policy_rev, (), received, check_only=True)
                await send(Pong(session=session_id, nonce=frame.nonce))
                continue
            if (getattr(frame, "catalog_rev", None), getattr(frame, "policy_rev", None)) != (hello.catalog_rev, hello.policy_rev):
                raise AppError(409, "LIVE_CATALOG_POLICY_CHANGED", "Live stream revisions have changed.")
            if live_trace.ENABLED and isinstance(frame, (SnapshotChunk, Delta, Observed)):
                live_trace.frame(peer["origin_tenant_id"], frame.items,
                                 snapshot=isinstance(frame, SnapshotChunk), received=received)
            if isinstance(frame, SnapshotBegin):
                if snapshot_ready or stage.active:
                    raise AppError(409, "LIVE_SNAPSHOT_UNEXPECTED", "A new snapshot requires a new Live session.")
                if (frame.scope.tenant_id != str(peer["origin_tenant_id"])
                        or frame.scope.origin_installation_id != str(peer["origin_installation_id"])):
                    raise AppError(403, "LIVE_SCOPE_MISMATCH", "Snapshot scope does not match the authenticated origin.")
                stage.begin(frame, now=received)
                roots = frame.scope.resource_ids
            elif isinstance(frame, SnapshotChunk):
                stage.chunk(frame, now=received)
                await send(Credit(session_id, limits.max_credit_items, limits.max_credit_bytes))
            elif isinstance(frame, SnapshotEnd):
                samples = stage.end(frame, now=received)
                if not samples:
                    raise AppError(409, "LIVE_SNAPSHOT_EMPTY", "An empty manifest cannot activate the Live writer.")
                await apply(frame.catalog_rev, frame.policy_rev, samples, received, roots=roots, snapshot=True, checkpoint=frame.checkpoint)
                snapshot_ready = True
                await send(SnapshotAck(session_id, frame.snapshot_id, frame.generation,
                                       limits.max_credit_items, limits.max_credit_bytes))
            elif isinstance(frame, (Delta, Observed)):
                if not snapshot_ready:
                    raise AppError(409, "LIVE_SNAPSHOT_REQUIRED", "Live requires a committed snapshot before deltas.")
                if len(raw) > limits.max_credit_bytes or len(frame.items) > limits.max_credit_items:
                    raise AppError(413, "LIVE_CREDIT_EXCEEDED", "Live frame exceeds granted item or byte credit.")
                if frame.frame_seq == last_seq and raw == last_frame and last_ack is not None:
                    await apply(frame.catalog_rev, frame.policy_rev, (), received, check_only=True)
                    await send(last_ack)
                    continue
                if frame.frame_seq != last_seq + 1:
                    raise AppError(409, "LIVE_FRAME_SEQUENCE", "Live frame sequence has a gap or conflicting replay.")
                await apply(frame.catalog_rev, frame.policy_rev, frame.items, received, roots=roots)
                last_seq, last_frame = frame.frame_seq, raw
                last_ack = LiveAck(session_id, last_seq, "APPLIED", limits.max_credit_items, limits.max_credit_bytes)
                await send(last_ack)
            else:
                raise AppError(422, "LIVE_FRAME_NOT_SUPPORTED", "This Live frame is not accepted by Center.")
    except (AppError, LiveProtocolError) as exc:
        if live_trace.ENABLED:
            # Only locally generated reason codes. Do not log frame data, peer IDs or tokens.
            logging.getLogger(__name__).info("Live receiver resync (%s)", exc.code)
        await send(ResyncRequired(session_id, str(exc.code), {"action": "snapshot"}))
        await socket.close(code=1008)
    finally:
        stage.discard()


async def _write_frame(
    conn: AsyncConnection, *, peer: dict[str, Any], reauthenticate: Callable[..., Awaitable[dict[str, Any]]],
    authorize_transport: Cutover, catalog_rev: int, policy_rev: int, samples: Any, received: Any,
    check_only: bool = False, roots: tuple[str, ...] = (), snapshot: bool = False, checkpoint: dict[str, Any] | None = None,
) -> None:
    async with AsyncSession(bind=conn) as session, session.begin():
        writer_conn = await session.connection()
        await verify_live_fence(writer_conn, peer["tenant_id"], peer["origin_installation_id"])
        current = await reauthenticate(session)
        for key in ("peer_trust_id", "key_version", "credential_id", "tenant_id", "origin_installation_id", "origin_tenant_id"):
            if current[key] != peer[key]:
                raise AppError(403, "LIVE_PEER_CHANGED", "Live peer identity or credential changed.")
        if not check_only:
            await authorize_transport(session, current, snapshot)
        authorized = await authorize_live_samples(
            session, peer=current, catalog_rev=catalog_rev, policy_rev=policy_rev, samples=samples, resource_ids=roots, checkpoint=checkpoint,
        )
        if not check_only:
            changed = await persist_live_latest(
                session, tenant_id=peer["tenant_id"], origin_id=peer["origin_installation_id"],
                origin_tenant_id=peer["origin_tenant_id"], authorized=authorized, received_at=received,
            )
    # Only now may the caller return a successful ACK, never during the transaction.
    if live_trace.ENABLED and not check_only:
        live_trace.center_commit(peer["origin_tenant_id"], authorized, changed, snapshot=snapshot)


async def serve_replication_live(socket: WebSocket, authorize_transport: Cutover) -> None:
    listener = socket.scope.get("server")

    async def reauthenticate(session: AsyncSession) -> dict[str, Any]:
        return await authenticate_live_peer(
            session, socket.headers.get("authorization"), scheme=socket.scope["scheme"],
            listener_port=listener[1] if listener else None,
        )

    try:
        async with session_factory()() as session:
            peer = await reauthenticate(session)
        async with live_peer_fence(peer["tenant_id"], peer["origin_installation_id"]) as conn:
            async def apply(catalog_rev, policy_rev, samples, received, **kwargs):
                return await _write_frame(
                    conn, peer=peer, reauthenticate=reauthenticate, authorize_transport=authorize_transport,
                    catalog_rev=catalog_rev, policy_rev=policy_rev, samples=samples, received=received, **kwargs,
                )

            await _run_frames(socket, peer, apply)
    except WebSocketDisconnect:
        return
    except (AppError, asyncio.TimeoutError):
        await socket.close(code=1008)
