"""Per-peer transaction-scoped serialization for replica materialization and permission mutations."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.modules.common import as_uuid, fetch_one

_REPLICA_PEER_LOCK_PREFIX = "factorix:replica-peer:v1"


def replica_peer_lock_scope(tenant_id: UUID | str, origin_installation_id: UUID | str) -> str:
    """Canonical installation identity shared by materializer and trust/catalog/policy mutations."""
    return f"{_REPLICA_PEER_LOCK_PREFIX}:{as_uuid(tenant_id)}:{as_uuid(origin_installation_id)}"


def _is_postgres(session: AsyncSession) -> bool:
    try:
        bind = session.get_bind()
        return getattr(getattr(bind, "dialect", None), "name", "") == "postgresql"
    except Exception:
        return False


async def lock_replica_peer(
    session: AsyncSession, *, tenant_id: UUID | str, origin_installation_id: UUID | str
) -> None:
    """Block only this peer's materializer/permission writers until the transaction commits or rolls back."""
    if not _is_postgres(session):
        return
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"),
        {"scope": replica_peer_lock_scope(tenant_id, origin_installation_id)},
    )


async def lock_replica_peer_for_fleet(
    session: AsyncSession,
    *,
    tenant_id: UUID | str,
    fleet_id: UUID | str,
    origin_installation_id: UUID | str | None = None,
) -> None:
    """Resolve immutable installation identity from a fleet row when the caller lacks it, then lock the peer."""
    if not _is_postgres(session):
        return
    resolved_origin = origin_installation_id
    if resolved_origin is None:
        row = await fetch_one(
            session,
            "SELECT origin_installation_id FROM fleet_installations WHERE id = :fid AND tenant_id = :tid",
            {"fid": as_uuid(fleet_id), "tid": as_uuid(tenant_id)},
        )
        if row is None:
            return
        resolved_origin = row["origin_installation_id"]
    await lock_replica_peer(session, tenant_id=tenant_id, origin_installation_id=resolved_origin)


async def lock_fleet_for_replica_write(
    session: AsyncSession, *, tenant_id: UUID, origin_installation_id: UUID
) -> None:
    """Take the fleet row before trust or catalog rows, as Live and heartbeat do.

    This transaction will update sync progress. Reserve that write up front to
    avoid waiting on a Live reader which is itself waiting on our trust lock.
    Authorization is still checked separately under the trust row lock.
    """
    if _is_postgres(session):
        await session.execute(
            text(
                "SELECT id FROM fleet_installations "
                "WHERE tenant_id = :tid AND origin_installation_id = :oiid "
                "ORDER BY id FOR NO KEY UPDATE"
            ),
            {"tid": tenant_id, "oiid": origin_installation_id},
        )
