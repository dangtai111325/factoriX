"""Coalesce optional replication work after a committed heartbeat; never hold a DB connection during network I/O."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass,field
import logging
from time import monotonic
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from factorix.application.alarms import replication as alarms
from factorix.application.replication import model_evaluations as models
from factorix.modules.common import fetch_one
from factorix.platform.db import session_factory
from factorix.platform.errors import AppError
from factorix.platform.security import decrypt_secret
from factorix.platform.settings import get_settings
from .endpoint_policy import fetch_peer_json

logger=logging.getLogger(__name__)


@dataclass(frozen=True)
class Work:
    tenant:UUID
    trust:UUID
    key_version:int
    model_proof:dict|None
    alarm_checkpoint:dict|None
    scheduled:float=field(default_factory=monotonic)


_pending: asyncio.Queue[Work]=asyncio.Queue(maxsize=1)


def publish(work:Work):
    # A newer heartbeat supersedes the old pointer. Both cursors are retry-safe.
    if _pending.full():
        _pending.get_nowait()
    _pending.put_nowait(work)


async def _prepare(work,kind):
    async with session_factory()() as session:
        trust=await fetch_one(session,"""SELECT id,peer_endpoint,peer_tls_fingerprint,encrypted_token,key_version
            FROM peer_trust WHERE tenant_id=:tenant AND id=:trust AND key_version=:key AND direction='EDGE_TO_CENTER'
             AND peer_role='CENTER' AND state='ACTIVE' AND revoked_at IS NULL AND NOT security_suspended
             AND NOT local_paused AND NOT center_paused AND NOT sync_paused AND rotation_state NOT IN ('PENDING_DELIVERY','DELIVERED')
             AND (expires_at IS NULL OR expires_at>now())""",{"tenant":work.tenant,"trust":work.trust,"key":work.key_version})
        if not trust or not trust["peer_tls_fingerprint"]:
            return None
        if kind=="model":
            frame,progress=await models.prepare_page(session,work.tenant,trust,work.model_proof)
            path=models.PATH
        else:
            frame=await alarms.outgoing(session,work.tenant,trust,work.alarm_checkpoint)
            progress=None
            path=alarms.PATH
        # Only immutable request material survives closing the read transaction.
        return trust["peer_endpoint"],trust["peer_tls_fingerprint"],bytes(trust["encrypted_token"]),path,frame,progress


async def dispatch(work,kind):
    if monotonic()-work.scheduled>=12:
        return
    ready=await _prepare(work,kind)
    if not ready:
        return
    endpoint,fingerprint,encrypted,path,frame,progress=ready
    if frame:
        if monotonic()-work.scheduled>=12:
            return
        token=decrypt_secret(get_settings().data_key,encrypted)
        status,_,_=await fetch_peer_json(endpoint,path,method="POST",json_body=frame.model_dump(mode="json"),
                    headers={"Authorization":f"Bearer {token}"},expected_fingerprint=fingerprint,timeout_s=4.0)
        if status!=200:
            return
    if progress is not None:
        models.confirm_page(progress)


async def run_transfers():
    while True:
        work=await _pending.get()
        tasks=[]
        if work.model_proof:
            tasks.append(dispatch(work,"model"))
        if work.alarm_checkpoint is not None:
            tasks.append(dispatch(work,"alarm"))
        if tasks:
            for result in await asyncio.gather(*tasks,return_exceptions=True):
                if isinstance(result,Exception):
                    logger.warning("Optional peer transfer will resume on a later heartbeat (%s)",type(result).__name__)
