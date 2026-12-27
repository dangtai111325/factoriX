"""One dedicated session owns background writers. Losing the session revokes ownership."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)
LEADER_LOCK_KEY = 74200901

# bigint advisory locks use the high and low unsigned words with objsubid 1.
# Repeating pg_try_advisory_lock here would increase the session's lock count.
_OWNS = """
SELECT EXISTS (
    SELECT 1 FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid()
    AND granted AND mode='ExclusiveLock' AND objsubid=1
    AND classid::bigint=(($1::bigint >> 32) & 4294967295)
    AND objid::bigint=($1::bigint & 4294967295)
)
"""


class BackgroundLeaderLock:
    def __init__(self, database_url: str | None, *, lock_key: int = LEADER_LOCK_KEY) -> None:
        self._database_url = (database_url or "").strip()
        self._lock_key = int(lock_key)
        self._conn: Any = None
        self._acquired = False
        self._lost = asyncio.Event()

    @property
    def acquired(self) -> bool:
        return self._acquired and not self._lost.is_set()

    def _disconnected(self, conn: Any) -> None:
        if conn is self._conn:
            self._lost.set()

    async def acquire(self) -> bool:
        if self.acquired:
            return True
        await self.release()
        self._lost.clear()
        if not self._database_url or self._database_url.startswith("sqlite"):
            self._acquired = True  # in-process test configuration
            return True
        dsn = self._database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
        try:
            import asyncpg

            self._conn = await asyncpg.connect(dsn, timeout=5, command_timeout=3)
            self._conn.add_termination_listener(self._disconnected)
            self._acquired = bool(await self._conn.fetchval("SELECT pg_try_advisory_lock($1)", self._lock_key))
            if self.acquired:
                return True
        except Exception as exc:
            logger.warning("Background lock unavailable (%s). Writers remain suspended.", type(exc).__name__)
        finally:
            if not self.acquired:
                await self.release()
        return False

    async def wait_lost(self, interval: float = 2.0) -> None:
        while self.acquired:
            try:
                await asyncio.wait_for(self._lost.wait(), timeout=interval)
            except asyncio.TimeoutError:
                if self._conn is None:
                    continue
                try:
                    if not await self._conn.fetchval(_OWNS, self._lock_key):
                        self._lost.set()
                except Exception:
                    self._lost.set()

    async def release(self) -> None:
        self._acquired = False
        self._lost.set()
        conn, self._conn = self._conn, None
        if conn is not None and not conn.is_closed():
            # Closing this dedicated session releases the advisory lock even after a failed probe.
            try:
                await conn.close(timeout=2)
            except (Exception, asyncio.CancelledError) as exc:
                conn.terminate()
                if isinstance(exc, asyncio.CancelledError):
                    raise
