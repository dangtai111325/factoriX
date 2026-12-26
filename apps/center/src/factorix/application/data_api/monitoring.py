"""Bounded monitoring of authorized signals, connections and synchronized origins."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.data_api.assets import AssetReader
from factorix.application.data_api.contracts_v1 import Contract, LatestBatchRequest, Timestamp
from factorix.application.data_api.signal_reader import SignalReader, _uuid
from factorix.application.fleet.service import _heartbeat_status
from factorix.application.integration_access import IntegrationAccess, Principal
from factorix.application.replication.adapters import _effective_link
from factorix.domain.quality import Freshness
from factorix.modules.common import fetch_all
from factorix.platform.errors import AppError


class MonitoringQuery(Contract):
    origin_id: UUID | None = None


class MonitoringPageQuery(Contract):
    limit: int = Field(default=50, ge=1, le=200)
    cursor: str | None = Field(default=None, min_length=1, max_length=2048)


class Measurement(Contract):
    measured_at: Timestamp
    scope: Literal["authorized_signals"] = "authorized_signals"
    origin_id: str | None
    signal_count: int


class SystemHealth(Measurement):
    fresh: int
    usable: int
    stale: int
    unknown: int
    no_data: int
    delayed: int
    status: Literal["HEALTHY", "DEGRADED", "UNKNOWN"]


class Statistics(Measurement):
    local: int
    replicated: int
    origins: int
    assets: int


class StorageStatus(Measurement):
    operational_sources: int
    recorded_sources: int
    bytes_used: int | None = None
    record_count: int | None = None


class EdgeStatus(Contract):
    id: str
    name: str
    measured_at: Timestamp
    link_status: str
    last_seen_at: Timestamp | None
    last_successful_sync_at: Timestamp | None
    sync_state: str


class ConnectionStatus(Contract):
    id: str
    name: str
    measured_at: Timestamp
    origin_id: str
    status: str
    health: str
    last_success_at: Timestamp | None


class SyncStatus(Contract):
    role: Literal["EDGE", "CENTER"]
    measured_at: Timestamp
    link_status: str | None
    last_heartbeat_at: Timestamp | None
    edges: list[EdgeStatus]


def _not_available() -> AppError:
    return AppError(404, "NOT_AVAILABLE", "The requested resource is unavailable.")


def _paginate(items, after: UUID | None, limit: int):
    if not 1 <= limit <= 200:
        raise AppError(422, "INVALID_LIMIT", "Page size must be between 1 and 200.")
    selected = sorted((item for item in items if after is None or UUID(item.id) > after), key=lambda item: item.id)
    return selected[:limit], UUID(selected[limit - 1].id) if len(selected) > limit else None


class MonitoringReader:
    def __init__(self, session: AsyncSession, access: IntegrationAccess):
        self.session = session
        self.access = access
        self.signals = SignalReader(session, access)
        self.assets = AssetReader(session, access)

    async def _rows(self, principal: Principal, origin_id: UUID | None = None) -> list[dict]:
        app = await self.access.revalidate(principal)
        if not {"monitoring.read", "assets.read", "signals.read"} <= app.scope.permissions:
            raise AppError(403, "INTEGRATION_FORBIDDEN", "Monitoring requires authorized assets and signals.")
        # Never aggregate a truncated page. Narrow large applications to an origin or smaller scope.
        rows = await self.signals._rows(app, "signals.read", origin_id=origin_id, count=1001)
        if len(rows) > 1000:
            raise AppError(422, "MONITORING_LIMIT", "Select a narrower scope of at most 1,000 signals.")
        ids = list({row["resource_id"] for row in rows})
        visible = {row["id"] for row in await self.assets._rows(app, ids=ids, count=len(ids))}
        result = [row for row in rows if row["resource_id"] in visible]
        if origin_id is not None and not result:
            raise _not_available()
        return result

    async def _confirm(self, principal: Principal, rows: list[dict], origin_id: UUID | None = None) -> None:
        current = await self._rows(principal, origin_id)
        keys = ("id", "original_id", "origin_id", "otid", "epoch", "version", "resource_id")
        if [tuple(row[key] for key in keys) for row in rows] != [tuple(row[key] for key in keys) for row in current]:
            raise AppError(409, "MONITORING_CHANGED", "Monitoring scope changed. Refresh the query.")
        await self.access.revalidate(principal)

    async def statistics(self, principal: Principal, *, origin_id: UUID | None = None) -> Statistics:
        rows = await self._rows(principal, origin_id)
        local = sum(not row["replica"] for row in rows)
        await self._confirm(principal, rows, origin_id)
        return Statistics(
            measured_at=datetime.now(timezone.utc), origin_id=str(origin_id) if origin_id else None,
            signal_count=len(rows), local=local, replicated=len(rows) - local,
            origins=len({row["origin_id"] for row in rows}), assets=len({row["resource_id"] for row in rows}),
        )

    async def health(self, principal: Principal, *, origin_id: UUID | None = None) -> SystemHealth:
        rows = await self._rows(principal, origin_id)
        app = await self.access.revalidate(principal)
        if "values.read" not in app.scope.permissions:
            raise AppError(403, "INTEGRATION_FORBIDDEN", "Freshness requires permission to read signal values.")
        samples = []
        for offset in range(0, len(rows), 200):
            request = LatestBatchRequest(point_ids=[str(row["id"]) for row in rows[offset:offset + 200]])
            samples.extend((await self.signals.latest(principal, request)).items)
        if any(sample.status != "OK" for sample in samples):
            raise AppError(409, "MONITORING_CHANGED", "Monitoring scope changed. Refresh the query.")
        await self._confirm(principal, rows, origin_id)
        usable = sum(sample.usable for sample in samples)
        counts = {freshness: sum(sample.freshness == freshness for sample in samples) for freshness in Freshness}
        status = "UNKNOWN" if not samples else "HEALTHY" if usable == len(samples) else "DEGRADED"
        return SystemHealth(
            measured_at=datetime.now(timezone.utc), origin_id=str(origin_id) if origin_id else None,
            signal_count=len(rows), fresh=counts[Freshness.FRESH], usable=usable,
            stale=counts[Freshness.STALE], unknown=counts[Freshness.UNKNOWN], no_data=counts[Freshness.NO_DATA],
            delayed=counts[Freshness.DELAYED], status=status,
        )

    async def storage(self, principal: Principal, *, origin_id: UUID | None = None) -> StorageStatus:
        rows = await self._rows(principal, origin_id)
        app = await self.access.revalidate(principal)
        if "history.read" not in app.scope.permissions:
            raise AppError(403, "INTEGRATION_FORBIDDEN", "Storage visibility requires history permission.")
        modes = await self.signals.history_sources(app, rows)
        await self._confirm(principal, rows, origin_id)
        return StorageStatus(
            measured_at=datetime.now(timezone.utc), origin_id=str(origin_id) if origin_id else None,
            signal_count=len(rows), operational_sources=sum("operational" in items for items in modes.values()),
            recorded_sources=sum("recorded" in items for items in modes.values()),
        )

    async def _edges(self, principal: Principal, origin_id: UUID | None = None) -> list[EdgeStatus]:
        rows = await self._rows(principal, origin_id)
        identities = {(row["origin_id"], row["otid"]) for row in rows if row["replica"]}
        peers = []
        if identities:
            peers = await fetch_all(self.session, """
                SELECT origin_installation_id, origin_tenant_id, label, link_status, last_seen_at,
                       last_successful_sync_at, sync_state
                  FROM fleet_installations WHERE tenant_id=:tenant
                   AND origin_installation_id=ANY(:ids) AND enrollment_state='CONFIRMED' AND revoked_at IS NULL
            """, {"tenant": principal.tenant_id, "ids": [item[0] for item in identities]})
        await self._confirm(principal, rows, origin_id)
        now = datetime.now(timezone.utc)
        return [
            EdgeStatus(
                id=str(row["origin_installation_id"]), name=row["label"], measured_at=now,
                link_status=_effective_link(row, now=now), last_seen_at=row["last_seen_at"],
                last_successful_sync_at=row["last_successful_sync_at"], sync_state=row["sync_state"],
            ) for row in peers if (row["origin_installation_id"], row["origin_tenant_id"]) in identities
        ]

    async def edges(self, principal: Principal, *, after: UUID | None = None, limit: int = 50):
        return _paginate(await self._edges(principal), after, limit)

    async def edge(self, principal: Principal, edge_id: str) -> EdgeStatus | None:
        sid = _uuid(edge_id)
        if sid is None:
            return None
        return next((row for row in await self._edges(principal, sid) if row.id == edge_id), None)

    async def sync(self, principal: Principal, *, origin_id: UUID | None = None) -> SyncStatus:
        role = self.access.repository.role
        if role == "CENTER":
            edges = await self._edges(principal, origin_id)
            return SyncStatus(role=role, measured_at=datetime.now(timezone.utc), link_status=None,
                              last_heartbeat_at=None, edges=edges)
        rows = await self._rows(principal, origin_id)
        if not rows:
            raise _not_available()
        links = await fetch_all(self.session, """
            SELECT last_heartbeat_at, sync_paused, security_suspended
              FROM peer_trust WHERE tenant_id=:tenant AND direction='EDGE_TO_CENTER'
                AND state='ACTIVE' AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at>now())
        """, {"tenant": principal.tenant_id})
        await self._confirm(principal, rows, origin_id)
        link = links[0] if len(links) == 1 else None
        last = link["last_heartbeat_at"] if link else None
        status = _heartbeat_status(last, missing="UNKNOWN", active="ONLINE")
        if link and (link["sync_paused"] or link["security_suspended"]):
            status = "PAUSED"
        return SyncStatus(role=role, measured_at=datetime.now(timezone.utc), link_status=status,
                          last_heartbeat_at=last, edges=[])

    async def _connections(self, principal: Principal) -> list[ConnectionStatus]:
        rows = await self._rows(principal)
        local = [row["id"] for row in rows if not row["replica"]]
        connections = []
        if local:
            connections = await fetch_all(self.session, """
                SELECT DISTINCT c.id, c.name, c.status, c.health, c.last_success_at
                  FROM connections c JOIN acquisition_jobs j ON j.connection_id=c.id AND j.enabled
                  JOIN source_fields f ON f.acquisition_job_id=j.id
                  JOIN signal_bindings b ON b.source_field_id=f.id AND b.enabled AND b.valid_to IS NULL
                 WHERE c.tenant_id=:tenant AND c.archived_at IS NULL AND c.status IN ('ACTIVE','PAUSED')
                   AND b.signal_id=ANY(:ids)
            """, {"tenant": principal.tenant_id, "ids": local})
        await self._confirm(principal, rows)
        now = datetime.now(timezone.utc)
        return [ConnectionStatus(
            id=str(row["id"]), name=row["name"], status=row["status"], health=row["health"],
            last_success_at=row["last_success_at"], origin_id=str(principal.installation_id), measured_at=now,
        ) for row in connections]

    async def connections(self, principal: Principal, *, after: UUID | None = None, limit: int = 50):
        return _paginate(await self._connections(principal), after, limit)

    async def connection(self, principal: Principal, connection_id: str) -> ConnectionStatus | None:
        return next((row for row in await self._connections(principal) if row.id == connection_id), None)
