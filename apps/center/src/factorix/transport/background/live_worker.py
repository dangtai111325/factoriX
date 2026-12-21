"""One leader-owned Edge sender fed by committed notification identities."""
from __future__ import annotations

import asyncio
import logging
from uuid import UUID

from factorix.application.replication.live_cutover import activate_edge_after_snapshot
from factorix.application.replication.live_sender import (
    DirtyKey, EdgeLiveSender, LiveSenderCallbacks, LiveSenderConfig, load_edge_live_context,
    read_pg_committed_snapshot, read_pg_latest_for_keys,
)
from factorix.platform.db import session_factory
from factorix_core.contracts.replication_live import LiveSessionLimits

logger = logging.getLogger(__name__)

_pending: set[tuple[str, DirtyKey]] = set()
_overflow = False
_pending_ready: asyncio.Event | None = None


def note_committed_ids(tenant: str, kind: str, ids) -> None:
    global _overflow
    try:
        tenant_id = str(UUID(str(tenant)))
    except (ValueError, TypeError):
        return
    for raw in ids:
        try:
            key = DirtyKey(kind, str(UUID(str(raw))))
        except (ValueError, TypeError):
            continue
        if len(_pending) >= 5000:
            _overflow = True
            break
        _pending.add((tenant_id, key))
    if _pending and _pending_ready is not None:
        _pending_ready.set()


async def run_edge_live_worker() -> None:
    global _pending_ready
    db = session_factory()

    async def context():
        async with db() as session:
            return await load_edge_live_context(session)

    async def latest(ctx, keys):
        return await read_pg_latest_for_keys(db, context=ctx, keys=keys)

    async def reconcile(ctx):
        return await read_pg_committed_snapshot(db, context=ctx, limits=LiveSessionLimits())

    sender = EdgeLiveSender(LiveSenderCallbacks(load_context=context, session_factory=db,
        load_latest=latest, enumerate_latest=reconcile, on_snapshot_applied=activate_edge_after_snapshot),
        config=LiveSenderConfig(reconcile_interval_s=5.0))

    ready = asyncio.Event()

    async def feed():
        global _overflow
        loop = asyncio.get_running_loop()
        next_read = 0.0
        while True:
            if not _pending and not _overflow:
                ready.clear()
                await ready.wait()
            # Rate-limit starts rather than adding a full sleep to every DB
            # read. A burst arriving on an idle worker starts immediately.
            delay = next_read - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            next_read = loop.time() + sender.config.flush_interval_ms / 1000.0
            try:
                ctx = await context()
                if ctx is None or ctx.paused:
                    _pending.clear()
                    _overflow = False
                    continue
                keys = [key for tenant, key in _pending if tenant == ctx.tenant_id]
                _pending.clear()
                if _overflow:
                    sender.dirty.overflow = True
                    _overflow = False
                if keys:
                    for sample in await latest(ctx, keys):
                        sender.mark_dirty(sample)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # The committed snapshot is authoritative; recover dropped notifications on reconnect.
                sender.dirty.overflow = True
                logger.warning("Live committed-id refresh failed (%s)", type(exc).__name__)
                await asyncio.sleep(1)

    _pending_ready = ready
    try:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(sender.run())
            tasks.create_task(feed())
    finally:
        _pending_ready = None
