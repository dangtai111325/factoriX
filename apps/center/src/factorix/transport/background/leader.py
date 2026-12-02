"""Distributed leader lock for background schedulers across multi-listener processes (EDGE-015)."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

LEADER_LOCK_KEY = 74200901


class BackgroundLeaderLock:
    """Holds a dedicated PostgreSQL session advisory lock so only one uvicorn process runs background loops."""

    def __init__(self, database_url: str | None, *, lock_key: int = LEADER_LOCK_KEY) -> None:
        self._database_url = (database_url or "").strip()
        self._lock_key = int(lock_key)
        self._conn: Any = None
        self._acquired = False

    @property
    def acquired(self) -> bool:
        return self._acquired

    async def acquire(self) -> bool:
        if not self._database_url or "sqlite" in self._database_url.lower():
            self._acquired = True
            return True
        try:
            import asyncpg
        except Exception:
            self._acquired = True
            return True

        dsn = self._database_url
        if dsn.startswith("postgresql+asyncpg://"):
            dsn = "postgresql://" + dsn[len("postgresql+asyncpg://") :]
        try:
            self._conn = await asyncpg.connect(dsn, timeout=5)
            ok = await self._conn.fetchval("SELECT pg_try_advisory_lock($1)", self._lock_key)
            self._acquired = bool(ok)
            if not self._acquired:
                await self._conn.close()
                self._conn = None
            return self._acquired
        except Exception:
            logger.warning("BackgroundLeaderLock could not acquire PG advisory lock; falling back to disabled", exc_info=True)
            if self._conn is not None:
                try:
                    await self._conn.close()
                except Exception:
                    pass
                self._conn = None
            self._acquired = False
            return False

    async def release(self) -> None:
        if self._conn is not None:
            try:
                if self._acquired:
                    await self._conn.fetchval("SELECT pg_advisory_unlock($1)", self._lock_key)
            except Exception:
                pass
            try:
                await self._conn.close()
            except Exception:
                pass
            self._conn = None
        self._acquired = False
