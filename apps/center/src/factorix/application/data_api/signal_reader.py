"""Read-only, request-scoped external Signal catalog and Latest queries."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.data_api.assets import AssetReader
from factorix.application.data_api.contracts_v1 import (
    LatestBatch, LatestBatchRequest, LatestValue, PointCapabilities, PointMetadata,
)
from factorix.application.data_api.signal_catalog import candidates
from factorix.application.dashboards.sources import history_state
from factorix.application.fleet.clock import current_error
from factorix.application.integration_access.contracts import Application, Grant, Principal, Target
from factorix.application.integration_access.service import IntegrationAccess
from factorix.application.live.latest_api import latest_states
from factorix.application.replication.adapters import _effective_link
from factorix.application.replication.read_access import replica_grants
from factorix.domain.quality import Freshness, Quality
from factorix.domain.signal_state import SignalEvaluationResult, canonical_stale_after_ms, evaluate_signal_state
from factorix.modules.common import fetch_all
from factorix.platform.errors import AppError
from factorix.platform.tdengine import OP_STABLES, REPLICA_STABLES


def _grant(row: dict) -> Grant:
    return Grant(
        row["origin_id"], "signal", row["original_id"],
        origin_tenant_id=row["otid"] if row["replica"] else None,
        origin_epoch=row["epoch"] if row["replica"] else None,
    )


def _target(app: Application, row: dict) -> Target:
    # Candidate SQL already required the current origin's explicit onward-export permission.
    return Target(_grant(row), app.tenant_id, app.installation_id, active=True,
                  shared=True, export_allowed=True, ancestors=frozenset(row["ancestors"]))


def _uuid(point_id: str) -> UUID | None:
    try:
        result = UUID(point_id)
    except ValueError:
        return None
    return result if str(result) == point_id else None


def _time(value: Any) -> datetime | None:
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value


def _local_value(row: dict, latest: dict, now: datetime) -> LatestValue:
    state = SignalEvaluationResult(
        source_quality=latest["source_quality"], freshness=latest["freshness"],
        effective_status=latest["effective_status"], reason_code=latest["reason_code"],
        evaluated_at=latest["evaluated_at"], stale_after_ms=latest["stale_after_ms"], last_good=None,
    )
    observation_id = latest.get("observation_id")
    return LatestValue.from_observation(
        point_id=str(row["id"]), origin_id=str(row["origin_id"]), unit=latest.get("unit") or row["unit"],
        value=latest["value"], state=state, acquired_at=_time(latest.get("last_acquired_at") or latest.get("received_time")),
        served_at=now, clock_comparable=True, last_change_at=_time(latest.get("last_value_changed_at")),
        source_time=_time(latest.get("source_time")), epoch=row["epoch"],
        sample_id=str(observation_id) if observation_id else None,
    )


def _missing(row: dict, now: datetime) -> LatestValue:
    return LatestValue(point_id=str(row["id"]), origin_id=str(row["origin_id"]), value=None, unit=row["unit"],
                       quality=Quality.BAD, freshness=Freshness.NO_DATA, acquired_at=None, served_at=now,
                       age_basis=None, age_ms=None, epoch=row["epoch"], usable=False, reason="NO_OBSERVATIONS")


async def _replica_samples(session: AsyncSession, tenant: UUID, ids: list[UUID]) -> list[dict]:
    if not ids:
        return []
    return await fetch_all(session, """
        SELECT r.mapped_source_id AS id, r.origin_installation_id, r.origin_tenant_id, r.origin_epoch,
               r.value_json, r.unit, r.source_quality, r.event_time, r.edge_received_time, r.source_time,
               r.source_evidence_json, f.link_status, f.last_seen_at,
               f.health_summary_json->'clock_bound' AS clock_bound
          FROM replica_latest r JOIN fleet_installations f ON f.tenant_id=r.tenant_id
               AND f.origin_installation_id=r.origin_installation_id AND f.origin_tenant_id=r.origin_tenant_id
               AND f.enrollment_state='CONFIRMED' AND f.revoked_at IS NULL
         WHERE r.tenant_id=:tenant AND r.mapped_source_id=ANY(CAST(:ids AS uuid[])) AND r.representation='signal'
    """, {"tenant": tenant, "ids": ids})


def _replica_value(row: dict, latest: dict, now: datetime) -> LatestValue:
    payload = latest["value_json"]
    value = payload.get("v") if isinstance(payload, dict) and "v" in payload else payload
    evidence = latest["source_evidence_json"] or {}
    live = evidence.get("live_version") == 1
    # In live_apply event_time is the original sample's acquired_at, distinct from edge_received_time.
    acquired = latest["event_time"] if live else latest["edge_received_time"]
    raw = latest["source_quality"]
    state = evaluate_signal_state(has_observation=True, raw_quality=raw, raw_value=value, event_time=acquired,
                                  last_acquired_at=acquired, expected_interval_ms=row["expected_interval_ms"], now=now)
    if raw not in {q.value for q in Quality}:
        state = SignalEvaluationResult("UNCERTAIN", "UNKNOWN", "UNCERTAIN", "UNKNOWN_SOURCE_QUALITY",
                                      now.isoformat(), canonical_stale_after_ms(row["expected_interval_ms"]), None)
    error_ms = current_error(latest.get("clock_bound"), now) if live else None
    result = LatestValue.from_observation(
        point_id=str(row["id"]), origin_id=str(row["origin_id"]), value=value, unit=latest["unit"] or row["unit"],
        state=state, acquired_at=acquired, served_at=now, clock_comparable=error_ms is not None, source_time=latest["source_time"],
        epoch=latest["origin_epoch"], sample_id=evidence.get("event_uid") if live else None,
        version=evidence.get("source_sequence") if live else None,
    )
    if error_ms is not None:
        result = result.model_copy(update={"clock_error_ms": error_ms})
        if (result.freshness == Freshness.FRESH and result.age_ms is not None
                and result.age_ms + error_ms > state.stale_after_ms):
            result = result.model_copy(update={"freshness": Freshness.UNKNOWN, "reason": "CLOCK_UNCERTAINTY",
                                              "usable": False})
    # Connectivity is known independently of comparability of clocks on different hosts.
    if _effective_link(latest, now=now) != "ONLINE":
        result = result.model_copy(update={"freshness": Freshness.STALE, "reason": "EDGE_OFFLINE", "usable": False})
    return result


class SignalReader:
    def __init__(self, session: AsyncSession, access: IntegrationAccess):
        self.session = session
        self.access = access

    async def _rows(
        self, app: Application | None, permission: str, *, ids: list[UUID] | None = None,
        q: str = "", origin_id: UUID | None = None, asset_id: UUID | None = None,
        after: UUID | None = None, count: int, exact: frozenset[Grant] | None = None,
    ) -> list[dict]:
        grants = app.scope.grants if app else ()
        signals = [g.source_id for g in grants if g.source_kind == "signal"]
        assets = [g.source_id for g in grants if g.source_kind == "asset" and g.include_descendants]
        if app and permission not in app.scope.permissions:
            raise AppError(403, "INTEGRATION_FORBIDDEN", "Application access denied.")
        if app and asset_id is not None and "assets.read" not in app.scope.permissions:
            raise AppError(403, "INTEGRATION_FORBIDDEN", "Application access denied.")
        if ids == [] or (app and not signals and not assets):
            return []
        if app and asset_id is not None:
            permitted = await AssetReader(self.session, self.access)._rows(app, ids=[asset_id], count=1)
            if not permitted:
                return []
        rows = []
        # Filters and permissions precede the public page boundary. Scan only bounded SQL chunks.
        size = min(200, max(32, count))
        while len(rows) < count:
            chunk = await candidates(
                self.session, self.access.tenant_id, self.access.installation_id, ids=ids, after=after,
                origin=origin_id, asset=asset_id, q=q, limit=size, signals=signals, assets=assets, admin=app is None,
                originals=[g.source_id for g in exact] if exact is not None else None,
            )
            mirrors = [r["id"] for r in chunk if r["replica"]]
            shared = await replica_grants(self.session, self.access.tenant_id, mirrors) if mirrors else {}
            for row in chunk:
                if row["replica"]:
                    grant = shared.get(row["id"])
                    if grant is None or grant.kind != "signal" or grant.origin != row["origin_id"]:
                        continue
                if exact is not None and _grant(row) not in exact:
                    continue
                if app is None or _target(app, row).allowed_by(app, permission):
                    rows.append(row)
                    if len(rows) == count:
                        return rows
            if len(chunk) < size:
                break
            after = chunk[-1]["id"]
        return rows

    async def history_sources(self, app: Application, rows: list[dict]) -> dict[UUID, dict[str, UUID | None]]:
        """Only provider-backed modes, with one verifiable local dataset for recorded signals."""
        if "history.read" not in app.scope.permissions:
            return {row["id"]: {} for row in rows}
        return await physical_modes(self.session, app.tenant_id, rows)

    async def _metadata(self, app: Application, rows: list[dict]) -> list[PointMetadata]:
        sources = await self.history_sources(app, rows)
        visible_assets = set()
        if "assets.read" in app.scope.permissions:
            ids = list({row["resource_id"] for row in rows})
            visible_assets = {
                asset["id"] for asset in await AssetReader(self.session, self.access)._rows(app, ids=ids, count=len(ids))
            }
        items = []
        for row in rows:
            modes = list(sources[row["id"]])
            items.append(PointMetadata(
                id=str(row["id"]), source_type="signal", origin_id=str(row["origin_id"]), source_id=str(row["original_id"]),
                name=row["display_name"], code=row["key"], data_type=row["data_type"], unit=row["unit"],
                asset_id=str(row["resource_id"]) if row["resource_id"] in visible_assets else None,
                expected_interval_ms=row["expected_interval_ms"], schema_revision=row["version"],
                capabilities=PointCapabilities(latest="values.read" in app.scope.permissions,
                                               history=bool(modes), history_modes=modes),
            ))
        return items

    async def metadata(self, principal: Principal, point_id: str) -> PointMetadata | None:
        app = await self.access.revalidate(principal)
        sid = _uuid(point_id)
        rows = await self._rows(app, "signals.read", ids=[sid] if sid else [], count=1)
        items = await self._metadata(app, rows)
        await self.access.revalidate(principal)
        return items[0] if items else None

    async def search(self, principal: Principal, *, q: str = "", origin_id: UUID | None = None,
                     asset_id: UUID | None = None, after: UUID | None = None,
                     limit: int = 50) -> tuple[list[PointMetadata], UUID | None]:
        if not 1 <= limit <= 200:
            raise AppError(422, "INVALID_LIMIT", "Page size must be between 1 and 200.")
        app = await self.access.revalidate(principal)
        rows = await self._rows(app, "signals.read", q=q, origin_id=origin_id, asset_id=asset_id, after=after, count=limit+1)
        items = await self._metadata(app, rows[:limit])
        await self.access.revalidate(principal)
        return items, rows[limit-1]["id"] if len(rows) > limit else None

    async def grants_available(self, grants: frozenset[Grant]) -> bool:
        """Validate exact signal grants before an administrator issues or replaces a scope."""
        if not grants or any(g.source_kind != "signal" or not g.valid_for(self.access.installation_id) for g in grants):
            return False
        rows = await self._rows(None, "signals.read", exact=grants, count=len(grants))
        return {_grant(row) for row in rows} == grants

    async def grant_candidates(
        self, *, q: str = "", limit: int = 50, after: UUID | None = None, point_id: UUID | None = None,
    ) -> list[dict]:
        """Visible to a separately authorized instance administrator; no values or credentials returned."""
        if not 1 <= limit <= 201:
            raise AppError(422, "INVALID_LIMIT", "Page size must be between 1 and 200.")
        rows = await self._rows(None, "signals.read", ids=[point_id] if point_id else None,
                                q=q, after=after, count=limit)
        return [{"cursor_id": str(r["id"]), "point_id": str(r["id"]), "grant": _grant(r).to_dict(), "label": r["display_name"],
                 "path": r["display_name"] if r["replica"] else " / ".join([*r["labels"], r["display_name"]]), "origin_name": r["origin_name"] or str(r["origin_id"]),
                 "permissions": ["signals.read", "values.read", "history.read","alarms.read"]} for r in rows]

    async def latest(self, principal: Principal, request: LatestBatchRequest) -> LatestBatch:
        app = await self.access.revalidate(principal)
        result = await self._project_latest(app, request)
        await self.access.revalidate(principal)
        return result

    async def _project_latest(self, app: Application, request: LatestBatchRequest) -> LatestBatch:
        ids = list(dict.fromkeys(sid for raw in request.point_ids if (sid := _uuid(raw)) is not None))
        rows = await self._rows(app, "values.read", ids=ids, count=max(1, len(ids)))
        local_ids = [r["id"] for r in rows if not r["replica"]]
        replica_ids = [r["id"] for r in rows if r["replica"]]
        local = {r["signal_id"]: r for r in await latest_states(self.session, app.tenant_id, local_ids)}
        replicas = {r["id"]: r for r in await _replica_samples(self.session, app.tenant_id, replica_ids)}
        # Grants and origin policy can change while providers read. Check both again before projection.
        final = await self._rows(app, "values.read", ids=[r["id"] for r in rows], count=max(1, len(rows)))
        now = datetime.now(timezone.utc)
        visible = {}
        for row in final:
            sid = row["id"]
            result = _missing(row, now)
            if row["replica"]:
                sample = replicas.get(sid)
                if (sample and sample["origin_installation_id"] == row["origin_id"]
                        and sample["origin_tenant_id"] == row["otid"] and sample["origin_epoch"] == row["epoch"]):
                    result = _replica_value(row, sample, now)
            else:
                sample = local.get(sid)
                if sample and not sample.get("read_only") and sample.get("data_epoch") == row["epoch"]:
                    result = _local_value(row, sample, now)
            visible[str(sid)] = result
        return LatestBatch.from_visible(request, visible)


async def physical_modes(session: AsyncSession, tenant_id: UUID, rows: list[dict]) -> dict[UUID, dict[str, UUID | None]]:
    """Resolve storage only after a caller has authorized each row."""
    modes: dict[UUID, dict[str, UUID | None]] = {row["id"]: {} for row in rows}
    if not history_state()["history"]:
        return modes
    for row in rows:
        if row["replica"]:
            if row["data_type"] in REPLICA_STABLES and "signal_operational" in (row["history_modes"] or []):
                modes[row["id"]]["operational"] = None
        elif row["data_type"] in OP_STABLES:
            modes[row["id"]]["operational"] = None
    local = [row["id"] for row in rows if not row["replica"]]
    if local:
        bindings = await fetch_all(session, """
            SELECT r.signal_id, r.dataset_id
              FROM storage_physical_registry r
              JOIN storage_field_bindings b ON b.tenant_id=r.tenant_id AND b.dataset_id=r.dataset_id
                AND b.signal_id=r.signal_id AND b.source_kind='signal'
              JOIN storage_datasets d ON d.tenant_id=r.tenant_id AND d.id=r.dataset_id
              JOIN storage_designs design ON design.tenant_id=r.tenant_id AND design.id=r.design_id
             WHERE r.tenant_id=:tenant AND r.signal_id=ANY(:ids)
               AND r.tier='MANAGED' AND r.status IN ('ACTIVE','PAUSED')
        """, {"tenant": tenant_id, "ids": local})
        counts: dict[UUID, list[UUID]] = {}
        for binding in bindings:
            counts.setdefault(binding["signal_id"], []).append(binding["dataset_id"])
        for sid, datasets in counts.items():
            if len(datasets) == 1:
                modes[sid]["recorded"] = datasets[0]
    return modes
