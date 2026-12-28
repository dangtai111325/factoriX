"""Machine-to-machine replication protocol routes (`/api/v1/replication/*`)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.collector.config_notify import notify_config_changed
from factorix.transport.http.guards import require_machine_peer
from factorix.application.fleet import (
    confirm_credential_rotation,
    get_machine_identity,
    handle_heartbeat,
    handle_outbound_register,
    handle_pair_complete,
    handle_pair_register,
    handle_pair_request,
)
from factorix.application.replication import (
    apply_policy_ack_from_edge,
    get_checkpoints,
    handle_epoch_transition,
    ingest_catalog_deltas,
    ingest_catalog_snapshot_chunk,
    ingest_replication_batch,
    list_pending_backfill_for_peer,
    query_ingest_acks,
    report_backfill_progress_from_edge,
)
from factorix.application.fleet.endpoint_policy import DEFAULT_READ_TIMEOUT_S
from factorix.application.replication.delivery import MAX_BATCH_BYTES
from factorix.application.alarms.replication import Frame as AlarmFrame, PATH as ALARM_PATH, receive as receive_alarms
from factorix.application.replication.model_evaluations import ModelFrame, PATH as MODEL_FRAME_PATH, receive as receive_model_frame
from factorix.application.replication.export_withdrawal import WITHDRAW_PATH, Withdrawal, block_on_center
from factorix.application.replication.policy import get_edge_policy
from factorix.modules.common import parse_uuid
from factorix.platform.errors import AppError
from factorix.transport.http.deps import _commit_now, db_session
from factorix.transport.http.routing import RouteTable

router = RouteTable()
_machine_peer = require_machine_peer(required_scope="replication", required_local_role="CENTER")


@router.get("/api/v1/replication/identity")
async def replication_identity(session: AsyncSession = Depends(db_session, scope="function")) -> dict[str, Any]:
    return await get_machine_identity(session)


@router.post("/api/v1/replication/pair/request")
async def replication_pair_request(body: dict[str, Any], session: AsyncSession = Depends(db_session, scope="function")) -> dict[str, Any]:
    return await handle_pair_request(session, body)


@router.post("/api/v1/replication/pair/register")
async def replication_pair_register(body: dict[str, Any], session: AsyncSession = Depends(db_session, scope="function")) -> dict[str, Any]:
    res = await handle_pair_register(session, body)
    await _commit_now(session)
    return res


@router.post("/api/v1/replication/pair/outbound-register")
async def replication_pair_outbound_register(body: dict[str, Any], session: AsyncSession = Depends(db_session, scope="function")) -> dict[str, Any]:
    res = await handle_outbound_register(session, body)
    await _commit_now(session)
    return res


@router.post("/api/v1/replication/pair/complete")
async def replication_pair_complete(
    body: dict[str, Any],
    peer: dict[str, Any] = Depends(_machine_peer),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    res = await handle_pair_complete(session, peer, body)
    await _commit_now(session)
    return res


@router.post(WITHDRAW_PATH)
async def replication_withdraw_export(
    body: Withdrawal,
    peer: dict[str, Any] = Depends(_machine_peer),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    result = await block_on_center(session, peer, body)
    await _commit_now(session)
    return result


@router.post("/api/v1/replication/heartbeat")
async def replication_heartbeat(
    body: dict[str, Any],
    peer: dict[str, Any] = Depends(_machine_peer),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    return await handle_heartbeat(session, peer, body)


@router.post(ALARM_PATH)
async def replication_alarm_journal(body:AlarmFrame,peer:dict[str,Any]=Depends(_machine_peer),
                                   session:AsyncSession=Depends(db_session,scope="function")):
    result=await receive_alarms(session,peer,body)
    await _commit_now(session)
    return result


@router.post(MODEL_FRAME_PATH)
async def replication_model_evaluations(
    body: ModelFrame, peer: dict[str, Any] = Depends(_machine_peer),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    result = await receive_model_frame(session, peer, body)
    await _commit_now(session)
    return result


@router.post("/api/v1/replication/catalog/snapshot")
async def replication_catalog_snapshot(
    body: dict[str, Any],
    peer: dict[str, Any] = Depends(_machine_peer),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    res = await ingest_catalog_snapshot_chunk(session, peer=peer, body=body)
    if res["status"] == "APPLIED":
        await notify_config_changed(session, peer["tenant_id"])
    await _commit_now(session)
    return res


@router.post("/api/v1/replication/catalog/deltas")
async def replication_catalog_deltas(
    body: dict[str, Any],
    peer: dict[str, Any] = Depends(_machine_peer),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    res = await ingest_catalog_deltas(session, peer=peer, body=body)
    if res["status"] == "APPLIED":
        await notify_config_changed(session, peer["tenant_id"])
    await _commit_now(session)
    return res


@router.get("/api/v1/replication/checkpoints")
async def replication_checkpoints(
    peer: dict[str, Any] = Depends(_machine_peer),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    return await get_checkpoints(session, peer=peer)


async def _read_replication_batch(request: Request) -> dict[str, Any]:
    payload = bytearray()
    try:
        async with asyncio.timeout(DEFAULT_READ_TIMEOUT_S):
            async for chunk in request.stream():
                if len(payload) + len(chunk) > MAX_BATCH_BYTES:
                    raise AppError(413, "BATCH_TOO_LARGE", f"Maximum {MAX_BATCH_BYTES} bytes per batch.")
                payload.extend(chunk)
    except TimeoutError as exc:
        raise AppError(408, "BATCH_READ_TIMEOUT", "Timed out receiving the replication batch.") from exc
    try:
        body = json.loads(payload)
    except (ValueError, RecursionError) as exc:
        raise AppError(422, "INVALID_REPLICATION_BATCH", "Replication batch must be a JSON object.") from exc
    if not isinstance(body, dict):
        raise AppError(422, "INVALID_REPLICATION_BATCH", "Replication batch must be a JSON object.")
    return body


@router.post("/api/v1/replication/ingest/batch")
async def replication_ingest_batch(
    request: Request,
    peer: dict[str, Any] = Depends(_machine_peer),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    body = await _read_replication_batch(request)
    res = await ingest_replication_batch(session, peer=peer, body=body)
    await _commit_now(session)
    return res


@router.get("/api/v1/replication/ingest/acks")
async def replication_ingest_acks(
    keys: str = "",
    peer: dict[str, Any] = Depends(_machine_peer),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    return await query_ingest_acks(session, peer=peer, keys=keys)


@router.post("/api/v1/replication/epoch-transition")
async def replication_epoch_transition(
    body: dict[str, Any],
    peer: dict[str, Any] = Depends(_machine_peer),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    res = await handle_epoch_transition(session, peer=peer, body=body)
    await _commit_now(session)
    return res


@router.get("/api/v1/replication/policy")
async def replication_get_policy(
    peer: dict[str, Any] = Depends(_machine_peer),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    return await get_edge_policy(session, tenant_id=peer["tenant_id"], fleet_id=peer["fleet_installation_id"])


@router.post("/api/v1/replication/policy/ack")
async def replication_ack_policy(
    body: dict[str, Any],
    peer: dict[str, Any] = Depends(_machine_peer),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    res = await apply_policy_ack_from_edge(session, peer=peer, body=body)
    await _commit_now(session)
    return res


@router.get("/api/v1/replication/backfill/pending")
async def replication_backfill_pending(
    peer: dict[str, Any] = Depends(_machine_peer),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    return await list_pending_backfill_for_peer(session, peer=peer)


@router.post("/api/v1/replication/backfill/{job_id}/progress")
async def replication_backfill_progress(
    job_id: str,
    body: dict[str, Any],
    peer: dict[str, Any] = Depends(_machine_peer),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    res = await report_backfill_progress_from_edge(session, peer=peer, job_id=parse_uuid(job_id), body=body)
    await _commit_now(session)
    return res


@router.post("/api/v1/replication/credential/confirm")
async def replication_credential_confirm(
    body: dict[str, Any],
    peer: dict[str, Any] = Depends(_machine_peer),
    session: AsyncSession = Depends(db_session, scope="function"),
) -> dict[str, Any]:
    res = await confirm_credential_rotation(session, peer=peer, body=body)
    await _commit_now(session)
    return res
