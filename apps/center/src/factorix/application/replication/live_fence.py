"""One PostgreSQL session owns the right to accept Live frames from a peer."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import lru_cache
from hashlib import sha256
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from factorix.platform.errors import AppError
from factorix.platform.settings import get_settings


@lru_cache(maxsize=1)
def _engine() -> AsyncEngine:
    # An advisory lock must never be returned to the regular application pool.
    return create_async_engine(get_settings().database_url, poolclass=NullPool)


def _lock_key(tenant_id: UUID, origin_id: UUID) -> int:
    digest = sha256(b"factorix:replication:live:v1\0" + tenant_id.bytes + origin_id.bytes).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=True)


@asynccontextmanager
async def live_peer_fence(tenant_id: UUID, origin_id: UUID) -> AsyncIterator[AsyncConnection]:
    """Yield a dedicated connection, not a transaction, until the socket is done."""
    async with _engine().connect() as conn:
        async with asyncio.timeout(5):
            acquired = await conn.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": _lock_key(tenant_id, origin_id)})
            await conn.commit()
        if not acquired:
            raise AppError(409, "LIVE_PEER_BUSY", "This peer already has an authoritative Live session.")
        yield conn
        # NullPool closes the backend on exit (also on disconnect or cancellation), releasing the lock.


def require_live_fence(conn: AsyncConnection) -> None:
    """An invalidated connection cannot be transparently replaced for Live writes."""
    if conn.invalidated or conn.closed:
        raise AppError(409, "LIVE_FENCE_LOST", "The Live writer lost its database session.")


async def verify_live_fence(conn: AsyncConnection, tenant_id: UUID, origin_id: UUID) -> None:
    """Run inside the write transaction; the backend itself must own the session lock."""
    require_live_fence(conn)
    key = _lock_key(tenant_id, origin_id)
    high = (key >> 32) & 0xFFFFFFFF
    low = key & 0xFFFFFFFF
    owns = await conn.scalar(text("""
        SELECT EXISTS (
            SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
              AND classid=CAST(:high AS oid) AND objid=CAST(:low AS oid)
              AND objsubid=1 AND mode='ExclusiveLock' AND granted
        )
    """), {"high": high, "low": low})
    if not owns:
        raise AppError(409, "LIVE_FENCE_LOST", "The current database session does not own the Live writer fence.")
