"""Explicit peer transport activation, used only with migration 0028."""
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.replication.peer_lock import lock_replica_peer
from factorix.modules.common import fetch_one, execute, execute_rowcount
from factorix.platform.errors import AppError


async def authorize_transport(session: AsyncSession, peer: dict, snapshot: bool) -> None:
    """Recheck the fleet and trust in heartbeat lock order before accepting a write."""
    params = {"id": peer["peer_trust_id"], "tid": peer["tenant_id"],
              "origin": peer["origin_installation_id"], "otid": peer["origin_tenant_id"],
              "version": peer["key_version"], "fid": peer["fleet_installation_id"]}
    if snapshot:
        await lock_replica_peer(
            session,
            tenant_id=peer["tenant_id"],
            origin_installation_id=peer["origin_installation_id"],
        )
    fleet = await fetch_one(session, """
        SELECT id FROM fleet_installations
        WHERE id=:fid AND tenant_id=:tid AND origin_installation_id=:origin AND origin_tenant_id=:otid
          AND enrollment_state='CONFIRMED' AND NOT desired_paused AND revoked_at IS NULL
        FOR SHARE
    """, params)
    if fleet is None:
        raise AppError(403, 'LIVE_TRANSPORT_DENIED', 'Live fleet binding is not authorized.')
    row_lock = "FOR UPDATE" if snapshot else "FOR SHARE"
    row = await fetch_one(session, f"""
        SELECT live_transport FROM peer_trust
        WHERE id=:id AND tenant_id=:tid AND fleet_installation_id=:fid
          AND peer_installation_id=:origin AND peer_tenant_id=:otid
          AND key_version=:version AND direction='CENTER_TO_EDGE' AND peer_role='EDGE'
          AND state IN ('ACTIVE','ROTATING') AND revoked_at IS NULL
          AND (expires_at IS NULL OR expires_at > now()) AND NOT sync_paused
          AND NOT local_paused AND NOT center_paused AND NOT security_suspended
        {row_lock}
    """, params)
    if row is None or row['live_transport'] not in ('LEGACY', 'WSS_V1'):
        raise AppError(403, 'LIVE_TRANSPORT_DENIED', 'Live transport is not authorized.')
    if snapshot:
        await execute(session, "UPDATE peer_trust SET live_transport='WSS_V1' WHERE id=:id AND tenant_id=:tid", params)
    elif row['live_transport'] != 'WSS_V1':
        raise AppError(409, 'LIVE_SNAPSHOT_REQUIRED', 'Live transport has not committed a snapshot.')


async def activate_edge_after_snapshot(context, ack) -> None:
    """Persist only a verified sender ACK under the existing capture serialization."""
    from sqlalchemy import text
    from factorix.application.replication.live_sender import load_edge_live_context, _context_fingerprint
    from factorix.platform.db import session_factory
    from factorix.modules.common import as_uuid

    async with session_factory()() as session, session.begin():
        await session.execute(text("SELECT pg_advisory_xact_lock(74200401)"))
        current = await load_edge_live_context(session)
        if current is None or current.paused or _context_fingerprint(current) != _context_fingerprint(context):
            raise AppError(409, 'LIVE_CONTEXT_CHANGED', 'Live peer changed before transport activation.')
        changed = await execute_rowcount(session, """UPDATE peer_trust SET live_transport='WSS_V1'
            WHERE id=:id AND tenant_id=:tid AND direction='EDGE_TO_CENTER'
              AND key_version=:version AND state IN ('ACTIVE','ROTATING') AND NOT sync_paused
              AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now())""",
            {'id':as_uuid(context.peer_trust_id),'tid':as_uuid(context.tenant_id),'version':context.key_version})
        if changed != 1:
            raise AppError(409, 'LIVE_CONTEXT_CHANGED', 'Live peer activation did not update its original binding.')
