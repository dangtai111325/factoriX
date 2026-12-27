"""Batch retained sync counts with checkpoints from one read-only PostgreSQL snapshot."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import time
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from factorix.application.installation import get_profile
from factorix.application.replication.delivery import list_sync_progress
from factorix.platform.db import session_factory
from factorix.platform.errors import AppError

logger = logging.getLogger(__name__)

# Sharing a batch never changes its timestamp. Active reports always read the
# pending indexes directly. No broad query until requested explicitly.
SHARE_SECONDS = 5
RECONCILE_SECONDS = 30
INTEREST_SECONDS = 90
MAX_TENANTS = 32
MAX_RETAINED_GROUPS = 2048


@dataclass(frozen=True)
class LedgerScope:
    tenant: UUID
    installation: str
    role: str
    version: int

    @classmethod
    def from_profile(cls, tenant: UUID, profile: dict[str, Any]) -> LedgerScope:
        return cls(tenant, str(profile["installation_id"]), str(profile["role"]).upper(), int(profile["version"]))


@dataclass
class _Batch:
    last_request: float
    started: float = float("-inf")
    data: dict[str, Any] | None = None
    running: asyncio.Task | None = None
    dirty: bool = False


def _unavailable() -> AppError:
    return AppError(503, "SYNC_LEDGER_UNAVAILABLE", "Retained counts are unavailable. Retry shortly.", retryable=True)


async def read_ledger(scope: LedgerScope) -> dict[str, Any]:
    """Refresh every group together, including transitions and removals.

    There is no reliable change log for all writers. A count delta inferred
    from sequence numbers or timestamps could miss repairs and retention.
    """
    factory = session_factory()
    async with factory() as session:
        async with session.begin():
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            sampled = await session.scalar(text("SELECT statement_timestamp()"))
            profile = await get_profile(session)
            if not profile or LedgerScope.from_profile(scope.tenant, profile) != scope:
                raise _unavailable()
            snapshot = await list_sync_progress(session, tenant_id=scope.tenant, view="ledger")
            snapshot["sampled_at"] = sampled
            return snapshot


def _pending(rows: list[dict[str, Any]], role: str) -> dict[tuple, int]:
    edge = role == "EDGE"
    peer = "peer_installation_id" if edge else "origin_installation_id"
    states = {"READY", "IN_FLIGHT", "RECEIPTED"} if edge else {"RECEIVED", "WAITING_METADATA", "APPLYING"}
    return {
        (r[peer], r["stream_kind"], r["stream_generation"], r["source_epoch"], r["state"]): r["cnt"]
        for r in rows if r["state"] in states
    }


class LedgerBatches:
    """One per HTTP process. A cancelled waiter never owns a shared DB session."""

    def __init__(self, *, clock=time.monotonic, reader=read_ledger):
        self._clock = clock
        self._reader = reader
        self._entries: dict[LedgerScope, _Batch] = {}
        self._gate = asyncio.Lock()
        self._closed = False

    async def _refresh(self, scope: LedgerScope, entry: _Batch) -> dict[str, Any]:
        entry.data = None
        try:
            # Include waiting for the process-local gate and DB pool. No lock
            # on the ingestion or replication write paths is needed.
            async with asyncio.timeout(20):
                async with self._gate:
                    entry.started = self._clock()
                    result = await self._reader(scope)
                    if len(result["stream_counts"]) + len(result["checkpoints"]) <= MAX_RETAINED_GROUPS:
                        entry.data = result
                        entry.dirty = False
                    return result
        except (TimeoutError, SQLAlchemyError) as exc:
            raise _unavailable() from exc
        finally:
            entry.running = None

    @staticmethod
    def _observe(task: asyncio.Task) -> None:
        if not task.cancelled() and (exc := task.exception()) is not None:
            # Retrieve failures even if there are no waiters. Do not log SQL or data.
            logger.warning("Sync ledger refresh failed (%s)", type(exc).__name__)

    def _start(self, scope: LedgerScope, entry: _Batch) -> asyncio.Task:
        task = asyncio.create_task(self._refresh(scope, entry), name="sync-ledger-batch")
        entry.running = task
        task.add_done_callback(self._observe)
        return task

    async def read(self, scope: LedgerScope) -> dict[str, Any]:
        if self._closed:
            raise _unavailable()
        now = self._clock()
        entry = self._entries.get(scope)
        if entry is None:
            if len(self._entries) >= MAX_TENANTS:
                idle = [k for k, v in self._entries.items() if v.running is None]
                if not idle:
                    raise _unavailable()
                del self._entries[min(idle, key=lambda k: self._entries[k].last_request)]
            entry = self._entries[scope] = _Batch(now)
        entry.last_request = now
        if entry.running is not None:
            return await asyncio.shield(entry.running)
        if entry.data is not None and not entry.dirty and now - entry.started < SHARE_SECONDS:
            return entry.data
        return await asyncio.shield(self._start(scope, entry))

    def reconcile(self, tenant: UUID, active: dict[str, Any]) -> None:
        """Compare pending counts with the last detail batch on a live poll.

        Only refresh on observed drift after explicit interest. No scans on a
        timer, no guessed changes to terminal states, no stale fallback on error.
        """
        if self._closed:
            return
        now = self._clock()
        for scope, entry in self._entries.items():
            if scope.tenant != tenant or scope.role != active["role"] or entry.running is not None:
                continue
            if entry.data is None or now - entry.last_request >= INTEREST_SECONDS:
                continue
            if not entry.dirty:
                entry.dirty = _pending(active["stream_counts"], scope.role) != _pending(
                    entry.data["stream_counts"], scope.role
                )
            if entry.dirty and now - entry.started >= RECONCILE_SECONDS and not self._gate.locked():
                self._start(scope, entry)

    async def close(self) -> None:
        self._closed = True
        tasks = [e.running for e in self._entries.values() if e.running is not None]
        self._entries.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
