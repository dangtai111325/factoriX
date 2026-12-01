"""Legacy Edge machine-to-machine API ``/api/v1/edge-sync/*`` — permanently retired (410 Gone, P0.03)."""

from __future__ import annotations

from fastapi import Depends

from factorix.platform.errors import AppError
from factorix.transport.http.routing import RouteTable

router = RouteTable()


def _legacy_edge_sync_enabled() -> None:
    """P0.03 safety guard: the legacy Edge M2M API is permanently disabled regardless of env flags."""
    raise AppError(410, "EDGE_SYNC_DISABLED", "The legacy Edge sync API is permanently retired; use local acquisition or Edge-Center v1 replication.")


@router.post("/api/v1/edge-sync/enroll", dependencies=[Depends(_legacy_edge_sync_enabled)])
async def edge_enroll() -> dict[str, str]:
    raise AppError(410, "EDGE_SYNC_DISABLED", "Retired.")


@router.post("/api/v1/edge-sync/heartbeat", dependencies=[Depends(_legacy_edge_sync_enabled)])
async def edge_heartbeat() -> dict[str, str]:
    raise AppError(410, "EDGE_SYNC_DISABLED", "Retired.")


@router.get("/api/v1/edge-sync/config", dependencies=[Depends(_legacy_edge_sync_enabled)])
async def edge_config() -> dict[str, str]:
    raise AppError(410, "EDGE_SYNC_DISABLED", "Retired.")


@router.post("/api/v1/edge-sync/ack", dependencies=[Depends(_legacy_edge_sync_enabled)])
async def edge_ack() -> dict[str, str]:
    raise AppError(410, "EDGE_SYNC_DISABLED", "Retired.")


@router.get("/api/v1/edge-sync/secrets/{secret_id}", dependencies=[Depends(_legacy_edge_sync_enabled)])
async def edge_secret(secret_id: str) -> dict[str, str]:
    del secret_id
    raise AppError(410, "EDGE_SYNC_DISABLED", "Retired.")


@router.post("/api/v1/edge-sync/observations", dependencies=[Depends(_legacy_edge_sync_enabled)])
async def edge_observations() -> dict[str, str]:
    raise AppError(410, "EDGE_SYNC_DISABLED", "Retired.")


@router.get("/api/v1/edge-sync/commands", dependencies=[Depends(_legacy_edge_sync_enabled)])
async def edge_commands() -> dict[str, str]:
    raise AppError(410, "EDGE_SYNC_DISABLED", "Retired.")


@router.post("/api/v1/edge-sync/commands/{job_id}", dependencies=[Depends(_legacy_edge_sync_enabled)])
async def edge_command_result(job_id: str) -> dict[str, str]:
    del job_id
    raise AppError(410, "EDGE_SYNC_DISABLED", "Retired.")
