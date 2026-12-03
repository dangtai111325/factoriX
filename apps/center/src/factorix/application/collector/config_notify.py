"""Local acquisition config-change notification and runtime readiness (replaces legacy_edge.fleet)."""

from __future__ import annotations

import json
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.domain.health import heartbeat_fresh
from factorix.modules.common import execute, fetch_one, utcnow
from factorix.platform.errors import AppError


async def notify_config_changed(session: AsyncSession, tenant_id: UUID) -> None:
    """Wake local acquisition via PG NOTIFY on channel ``factorix_config_changed``."""
    await execute(
        session,
        "SELECT pg_notify(CAST(:channel AS text), CAST(:payload AS text))",
        {"channel": "factorix_config_changed", "payload": json.dumps({"tenant_id": str(tenant_id)})},
    )


async def assert_local_acquisition_can_run(session: AsyncSession) -> None:
    """Allow commissioning/capture when local appliance/acquisition mode is active or heartbeat is fresh."""
    from factorix.platform.settings import get_settings

    settings = get_settings()
    if settings.appliance or settings.collector_mode == "acquisition":
        return
    row = await fetch_one(
        session,
        "SELECT last_heartbeat, health FROM collector_runtime_status WHERE role = 'acquisition' ORDER BY last_heartbeat DESC LIMIT 1",
        {},
    )
    if row is not None and heartbeat_fresh(row.get("last_heartbeat"), utcnow()):
        return
    raise AppError(409, "EDGE_NOT_ENROLLED", "Local acquisition worker is not running. Start factorix-acquisition first.")
