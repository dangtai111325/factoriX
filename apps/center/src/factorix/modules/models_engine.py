"""Data Model v2 engine: one background scheduler, the only writer of model state.

Every RUNNING model is sampled every ``sample_ms`` (independent of the collectors). A sample:

1. reads the latest value of every referenced signal with one query per tenant and tick; a STALE /
   PAUSED signal keeps its last value and a BAD one its last good value (the field quality shows the
   condition, R1-02); only signals without any value (NO_DATA / DISABLED) are emitted as null;
2. evaluates the body (:func:`factorix.domain.body.evaluate_detailed`); ``value_at`` lookups use
   the ``observations (tenant_id, signal_id, source_time DESC)`` index and are cached;
3. stores the ordered JSON text in ``model_state`` and appends it to the ``model_snapshots`` ring
   (last :data:`SNAPSHOT_KEEP` per model, pruned continuously);
4. pushes ``{"type": "model_body", group_id, body, sampled_at, errors, fields}`` to ``/stream``
   subscribers through the after-commit queue.

A body is produced every period even when nothing changed (live heartbeat). The engine yields to
the event loop between models and caps the work per cycle (:data:`CYCLE_BUDGET_S`); models that
did not fit are sampled in the next cycle. Stateful filter state is kept in memory per model and
field; it resets when the server restarts or the model is edited.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.model_evidence import latest_input_metadata, latest_outcomes, receipt_outcomes
from factorix.domain import rules as R
from factorix.domain import strict_model as SM
from factorix.domain.body import BodyContext, CompiledSpec, EvalResult, compile_spec, dumps_ordered, evaluate_detailed
from factorix.modules import storage_model_recorder
from factorix.modules.common import execute, fetch_all, queue_stream_event, utcnow
from factorix.platform import after_commit

log = logging.getLogger(__name__)

SNAPSHOT_KEEP = 100
PRUNE_EVERY = 120
SIGNAL_META_TTL_S = 60.0
CYCLE_BUDGET_S = 0.25
MODELS_PER_TX = 64
RELOAD_EVERY_S = 30.0
CATALOG_TTL_S = 60.0
MIN_SLEEP_S = 0.05
MAX_SLEEP_S = 1.0
LOOKUP_ROUNDS = 2
VALID_QUALITIES = ("GOOD", "UNCERTAIN")
CHANGE_EVENT = "data_model_changed"
MIN_SAMPLE_MS = 200
MAX_SAMPLE_MS = 3_600_000
DEFAULT_SAMPLE_MS = 1000
STRICT_SAMPLE_MS = 1000


def _json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _uuids(values: Iterable[Any]) -> list[UUID]:
    out: set[UUID] = set()
    for value in values:
        try:
            out.add(value if isinstance(value, UUID) else UUID(str(value)))
        except (TypeError, ValueError):
            log.warning("Ignoring invalid id %r", value)
    return sorted(out, key=str)


# ============================================================================================
# Caches
# ============================================================================================


class _Lru:
    """Small LRU with optional per-entry expiry (monotonic seconds)."""

    MISS = object()

    def __init__(self, size: int) -> None:
        self.size = size
        self._data: OrderedDict[Any, tuple[float | None, Any]] = OrderedDict()

    def get(self, key: Any) -> Any:
        item = self._data.get(key)
        if item is None:
            return self.MISS
        expires, value = item
        if expires is not None and time.monotonic() >= expires:
            self._data.pop(key, None)
            return self.MISS
        self._data.move_to_end(key)
        return value

    def put(self, key: Any, value: Any, ttl_s: float | None = None) -> None:
        self._data[key] = (None if ttl_s is None else time.monotonic() + ttl_s, value)
        self._data.move_to_end(key)
        while len(self._data) > self.size:
            self._data.popitem(last=False)

    def clear(self) -> None:
        self._data.clear()


_value_at_cache = _Lru(4096)
_signal_meta_cache: dict[tuple[UUID, tuple[UUID, ...]], tuple[float, dict[UUID, dict[str, Any]]]] = {}


def _value_at_ttl(at: datetime, now: datetime, found: bool) -> float | None:
    """Past values are immutable except very recent ones (late samples) and misses."""
    age = now - at
    if age < timedelta(seconds=10):
        # Still being written: re-read almost every cycle so the model tracks live data.
        return 2.0
    if age < timedelta(minutes=2):
        return 30.0 if found else 5.0
    return None if found else 30.0


# ============================================================================================
# Data access (module-level so tests can replace them)
# ============================================================================================


async def load_catalog(session: AsyncSession, tenant_id: UUID, signal_ids: Iterable[Any] | None = None) -> R.Catalog:
    """Resources (all, with type keys) and signals (all, or only ``signal_ids``) of a tenant."""
    resources = await fetch_all(
        session,
        """
        SELECT r.id, r.parent_id, r.name, r.code, r.status, r.archived_at, t.key AS type_key
        FROM resources r JOIN resource_types t ON t.id = r.type_id
        WHERE r.tenant_id = :tenant_id
        """,
        {"tenant_id": tenant_id},
    )
    types = await fetch_all(session, "SELECT key FROM resource_types WHERE tenant_id = :tenant_id", {"tenant_id": tenant_id})
    if signal_ids is None:
        signals = await fetch_all(
            session,
            "SELECT id, resource_id, key, display_name, data_type, unit, status, version FROM signal_definitions WHERE tenant_id = :tenant_id",
            {"tenant_id": tenant_id},
        )
    else:
        ids = _uuids(signal_ids)
        signals = await fetch_all(
            session,
            """
            SELECT id, resource_id, key, display_name, data_type, unit, status, version FROM signal_definitions
            WHERE tenant_id = :tenant_id AND id = ANY(:ids)
            """,
            {"tenant_id": tenant_id, "ids": ids},
        ) if ids else []

    # Merge mounted/mirrored Edge catalog (EDGE-013: Enterprise Data Model across multiple Edges)
    res_list = [
        {
            "id": row["id"],
            "parent_id": row.get("parent_id"),
            "name": row.get("name"),
            "code": row.get("code"),
            "type_key": row.get("type_key"),
            "active": row.get("status") == "ACTIVE" and row.get("archived_at") is None,
        }
        for row in resources
    ]
    sig_list = [
        {
            "id": row["id"],
            "revision": row.get("version"),
            "resource_id": row["resource_id"],
            "key": row.get("key"),
            "name": row.get("display_name"),
            "data_type": row.get("data_type"),
            "unit": row.get("unit"),
            "active": row.get("status") == "ACTIVE",
        }
        for row in signals
    ]
    type_keys = [str(row["key"]) for row in types]
    try:
        from factorix.application.replication.adapters import (
            load_replica_resource_index,
            resolve_replica_signals_by_id,
        )

        rep_res = await load_replica_resource_index(session, tenant_id)
        seen_res = {str(r["id"]).lower() for r in res_list}
        for rcid, rinfo in rep_res.items():
            if rcid.lower() not in seen_res:
                res_list.append(
                    {
                        "id": rinfo["id"],
                        "parent_id": rinfo.get("parent_id"),
                        "name": rinfo.get("name"),
                        "code": rinfo.get("code"),
                        "type_key": rinfo.get("type_key"),
                        "active": rinfo.get("status") == "ACTIVE",
                    }
                )
                if rinfo.get("type_key") and str(rinfo["type_key"]) not in type_keys:
                    type_keys.append(str(rinfo["type_key"]))

        if signal_ids is None:
            rep_sigs = await fetch_all(
                session,
                """
                SELECT rs.center_id AS id, rs.mapped_resource_id AS resource_id, rs.key, rs.display_name, rs.data_type, rs.unit, rs.status,
                       rs.origin_installation_id, rs.version
                FROM replica_signals rs JOIN fleet_installations fi
                  ON fi.tenant_id=rs.tenant_id AND fi.origin_installation_id=rs.origin_installation_id
                JOIN replica_identity_map m ON m.tenant_id=rs.tenant_id AND m.center_id=rs.center_id
                  AND m.origin_installation_id=rs.origin_installation_id AND m.origin_id=rs.origin_id
                  AND m.origin_tenant_id=fi.origin_tenant_id AND m.kind='signal'
                WHERE rs.tenant_id = :tid AND rs.accessible = TRUE AND rs.status='ACTIVE'
                  AND fi.enrollment_state <> 'REVOKED'
                """,
                {"tid": tenant_id},
            )
            seen_sig = {str(s["id"]).lower() for s in sig_list}
            for s in rep_sigs:
                if str(s["id"]).lower() not in seen_sig:
                    sig_list.append(
                        {
                            "origin_installation_id": s.get("origin_installation_id"),
                            "revision": s.get("version"),
                            "id": s["id"],
                            "resource_id": s.get("resource_id"),
                            "key": s.get("key"),
                            "name": s.get("display_name"),
                            "data_type": s.get("data_type"),
                            "unit": s.get("unit"),
                            "active": s.get("status") == "ACTIVE",
                        }
                    )
        elif ids:
            local_found = {str(s["id"]).lower() for s in sig_list}
            missing_ids = [sid for sid in ids if str(sid).lower() not in local_found]
            if missing_ids:
                rep_map = await resolve_replica_signals_by_id(session, tenant_id, missing_ids)
                for s in rep_map.values():
                    sig_list.append(
                        {
                            "origin_installation_id": s.get("origin_installation_id"),
                            "revision": s.get("version"),
                            "id": s["id"],
                            "resource_id": s.get("resource_id"),
                            "key": s.get("key"),
                            "name": s.get("display_name"),
                            "data_type": s.get("data_type"),
                            "unit": s.get("unit"),
                            "active": s.get("status") == "ACTIVE",
                        }
                    )
    except Exception:
        pass

    return R.Catalog(res_list, sig_list, types=type_keys)


#: Effective statuses whose last value is still published in the body (flagged by the field quality,
#: never blanked to null — R1-02 / v6 contract Q3). BAD publishes the last GOOD value.
HOLD_LAST_QUALITIES = ("STALE", "PAUSED", "DELAYED")


def live_sample(rec: Any, status: str, last_good_source_time: datetime | None = None) -> R.Sample | None:
    """Sample handed to the body for a live-state record with effective ``status``.

    GOOD/UNCERTAIN → current value; STALE/PAUSED/DELAYED → last value with that quality;
    BAD → the last good value (and its source time) with quality BAD; DISABLED → no sample.
    """
    status = str(status or "").upper()
    if status in VALID_QUALITIES or status in HOLD_LAST_QUALITIES:
        value = rec.value
        if value is None and getattr(rec, "last_good_value", None) is not None and status in HOLD_LAST_QUALITIES:
            value = rec.last_good_value
        return R.Sample(value, status, rec.source_time, rec.last_acquired_at)
    if status == "BAD":
        good = getattr(rec, "last_good_value", None)
        if good is None:
            return None
        return R.Sample(good, "BAD", last_good_source_time, getattr(rec, "last_good_at", None) or rec.last_acquired_at)
    return None


def sample_from_latest(
    row: Mapping[str, Any], *, now: datetime | None = None, freshness: Any = None
) -> tuple[R.Sample | None, str]:
    """Apply canonical freshness (``FreshnessService``: job-interval fallback, pipeline evidence,
    connection health) before making a PostgreSQL sample available to the model (R2-E C1 / CT-10)."""
    from factorix.application.live.freshness_service import freshness_service

    value_json = _json(row.get("value_json"))
    value = value_json.get("v") if isinstance(value_json, dict) else None
    received_at = R.as_utc(row.get("received_time"))
    service = freshness or freshness_service()
    evaluation = service.evaluate(
        signal_id=row.get("signal_id"),
        has_observation=True,
        raw_quality=row.get("quality"),
        raw_value=value,
        event_time=received_at,
        last_acquired_at=R.as_utc(row.get("last_acquired_at")),
        expected_interval_ms=row.get("expected_interval_ms"),
        job_interval_ms=row.get("job_interval_ms"),
        connection_id=row.get("connection_id"),
        null_allowed=bool(row.get("nullable")),
        binding_enabled=bool(row.get("binding_enabled", True)),
        connection_paused=row.get("connection_status") == "PAUSED",
        connection_health=row.get("connection_health"),
        now=now,
    )
    quality = evaluation.effective_status
    if quality == "BAD":
        good_json = _json(row.get("last_good_value_json"))
        good = good_json.get("v") if isinstance(good_json, dict) else None
        if good is None:
            return None, quality
        good_at = R.as_utc(row.get("last_good_event_time"))
        return R.Sample(good, quality, good_at, good_at), quality
    if quality not in VALID_QUALITIES and quality not in HOLD_LAST_QUALITIES:
        return None, quality
    return R.Sample(value, quality, R.as_utc(row.get("source_time")), received_at), quality


def _evidence_kwargs(provider: Any, meta: Mapping[str, Any]) -> dict[str, Any]:
    """connection / job interval for ``evaluate_signal`` (only for providers that accept them)."""
    from factorix.modules.live_state import TDengineLiveStateProvider

    if not isinstance(provider, TDengineLiveStateProvider):
        return {}
    return {"connection_id": meta.get("connection_id"), "job_interval_ms": meta.get("job_interval_ms")}


async def _merge_replica_samples(
    session: AsyncSession, tenant_id: UUID, ids: list[UUID],
    samples: dict[str, R.Sample | None], qualities: dict[str, str | None], now: datetime,
) -> None:
    missing = [sid for sid in ids if str(sid).lower() not in samples]
    if not missing or not isinstance(session, AsyncSession):
        return
    from factorix.application.replication.adapters import load_replica_latest_states

    try:
        rows = await load_replica_latest_states(session, tenant_id, missing, now=now)
    except SQLAlchemyError:
        log.warning("Could not load mirrored signal samples", exc_info=True)
        return
    for row in rows:
        sid = str(row["signal_id"]).lower()
        quality = str(row.get("effective_status") or row.get("quality") or "UNKNOWN").upper()
        if quality != "NO_DATA":
            samples[sid] = R.Sample(row.get("value"), quality, R.as_utc(row.get("source_time")),
                                     R.as_utc(row.get("event_time")), origin_epoch=row.get("data_epoch"))
            qualities[sid] = quality


async def load_samples(
    session: AsyncSession,
    tenant_id: UUID,
    signal_ids: Iterable[Any],
    *,
    live_provider: Any = None,
) -> tuple[dict[str, R.Sample | None], dict[str, str | None]]:
    """Latest valid sample and effective quality of each signal via LiveStateProvider (when enabled) or PG."""
    ids = _uuids(signal_ids)
    if not ids:
        return {}, {}

    from factorix.modules.live_state import get_live_state_provider, record_from_pg_row

    provider = live_provider or (get_live_state_provider() if isinstance(session, AsyncSession) else None)
    if provider is not None:
        from sqlalchemy import text as _sa_text
        from sqlalchemy.exc import SQLAlchemyError as _SQLAlchemyError

        from factorix.modules.history_repository import _active_epoch_for

        active_epoch = 1
        meta_by_id: dict[UUID, dict[str, Any]] = {}
        pg_by_id: dict[UUID, dict[str, Any]] = {}
        now = utcnow()
        if isinstance(session, AsyncSession):
            active_epoch = await _active_epoch_for(session, tenant_id)

            use_cache = os.environ.get("FACTORIX_ENVIRONMENT") != "test"
            cache_key = (tenant_id, tuple(ids))
            cached_entry = _signal_meta_cache.get(cache_key) if use_cache else None
            if cached_entry is not None and time.monotonic() - cached_entry[0] < SIGNAL_META_TTL_S:
                try:
                    async with session.begin_nested():
                        conn_res = await session.execute(
                            _sa_text("SELECT id, status, health FROM connections WHERE tenant_id = :tenant_id"),
                            {"tenant_id": tenant_id},
                        )
                        conn_map = {UUID(str(r["id"])): (r["status"], r["health"]) for r in conn_res.mappings().all()}
                    for sid_u, entry in cached_entry[1].items():
                        item = dict(entry)
                        cid = item.get("connection_id")
                        if cid is not None:
                            cid_u = cid if isinstance(cid, UUID) else UUID(str(cid))
                            if cid_u in conn_map:
                                item["connection_status"], item["connection_health"] = conn_map[cid_u]
                        meta_by_id[sid_u] = item
                except _SQLAlchemyError:
                    meta_by_id = {}
                    _signal_meta_cache.pop(cache_key, None)

            if not meta_by_id:
                try:
                    async with session.begin_nested():
                        meta_res = await session.execute(
                            _sa_text(
                                """
                                SELECT s.id, s.resource_id, s.data_type, s.unit, s.expected_interval_ms, s.status AS signal_status,
                                       COALESCE(nb.nullable, FALSE) AS nullable,
                                       COALESCE(nb.enabled, TRUE) AS binding_enabled,
                                       nb.connection_status, nb.connection_health, nb.connection_id, nb.job_interval_ms
                                FROM signal_definitions s
                                LEFT JOIN (
                                    SELECT DISTINCT ON (b.signal_id)
                                           b.signal_id,
                                           COALESCE((f.address_json->>'nullable') = 'true', FALSE) AS nullable,
                                           b.enabled,
                                           c.status AS connection_status, c.health AS connection_health,
                                           c.id AS connection_id, j.interval_ms AS job_interval_ms
                                    FROM signal_bindings b
                                    JOIN source_fields f ON f.id = b.source_field_id
                                    LEFT JOIN acquisition_jobs j ON j.id = f.acquisition_job_id
                                    LEFT JOIN connections c ON c.id = j.connection_id
                                    WHERE b.signal_id = ANY(:ids) AND b.valid_to IS NULL
                                    ORDER BY b.signal_id, b.enabled DESC, b.valid_from DESC
                                ) nb ON nb.signal_id = s.id
                                WHERE s.tenant_id = :tenant_id AND s.id = ANY(:ids)
                                """
                            ),
                            {"tenant_id": tenant_id, "ids": ids},
                        )
                        for mr in meta_res.mappings().all():
                            meta_by_id[UUID(str(mr["id"]))] = dict(mr)
                    if use_cache and meta_by_id:
                        if len(_signal_meta_cache) > 256:
                            _signal_meta_cache.clear()
                        _signal_meta_cache[cache_key] = (time.monotonic(), {k: dict(v) for k, v in meta_by_id.items()})
                except _SQLAlchemyError:
                    meta_by_id = {}

            try:
                async with session.begin_nested():
                    pg_res = await session.execute(
                        _sa_text(
                            """
                            SELECT signal_id, resource_id, observation_id, event_uid, value_type, value_json,
                                   unit, quality, reason_code, event_time, received_time, last_acquired_at,
                                   last_value_changed_at, source_time, data_epoch, source_sequence,
                                   config_revision, origin, last_good_value_json, last_good_event_time, updated_at
                            FROM latest_signal_state
                            WHERE tenant_id = :tenant_id AND signal_id = ANY(:ids)
                            """
                        ),
                        {"tenant_id": tenant_id, "ids": ids},
                    )
                    for pr in pg_res.mappings().all():
                        pg_by_id[UUID(str(pr["signal_id"]))] = dict(pr)
            except _SQLAlchemyError:
                pg_by_id = {}

        if hasattr(provider, "set_active_epoch"):
            provider.set_active_epoch(tenant_id, active_epoch)

        # Seed the live-state cache from PostgreSQL *before* asking TDengine for
        # anything: those rows carry the last known value and source sequence, so
        # ``warm_from_tdengine`` only has to fill genuinely cold signals instead of
        # paying a multi-second cold scan for every sample on the first cycle.
        for sid_u, pr in pg_by_id.items():
            if int(pr.get("data_epoch") or 1) < active_epoch:
                continue
            pg_rec, pg_seq, pg_upd = record_from_pg_row(pr, tenant_id=tenant_id)
            post_boot = (
                hasattr(provider, "is_verified_in_session") and provider.is_verified_in_session(tenant_id, sid_u)
            ) or (
                hasattr(provider, "started_at")
                and pg_upd is not None
                and pg_upd > provider.started_at
                and pg_rec.last_acquired_at > provider.started_at
            )
            meta = meta_by_id.get(sid_u, {})
            if hasattr(provider, "seed_from_record"):
                provider.seed_from_record(
                    pg_rec,
                    source_sequence=pg_seq,
                    restored_unverified=not post_boot,
                    expected_interval_ms=meta.get("expected_interval_ms"),
                    null_allowed=bool(meta.get("nullable")),
                )

        if hasattr(provider, "warm_from_tdengine") and meta_by_id:
            missing_specs = {
                sid_u: meta
                for sid_u, meta in meta_by_id.items()
                if provider.get_entry(tenant_id, sid_u) is None
            }
            if missing_specs:
                await provider.warm_from_tdengine(
                    tenant_id, missing_specs, active_epoch=active_epoch, mark_unverified=True
                )
        elif hasattr(provider, "get_latest"):
            try:
                await provider.get_latest(tenant_id, ids)
            except TypeError:
                pass

        samples_p: dict[str, R.Sample | None] = {}
        qualities_p: dict[str, str | None] = {}
        for sid_u in ids:
            sid_key = str(sid_u).lower()
            meta = meta_by_id.get(sid_u, {})
            binding_enabled = bool(meta.get("binding_enabled", True)) and str(meta.get("signal_status") or "ACTIVE") == "ACTIVE"
            conn_paused = str(meta.get("connection_status") or "") == "PAUSED"
            evaluated = provider.evaluate_signal(
                tenant_id,
                sid_u,
                binding_enabled=binding_enabled,
                expected_interval_ms=meta.get("expected_interval_ms"),
                null_allowed=bool(meta.get("nullable")),
                connection_paused=conn_paused,
                connection_health=meta.get("connection_health"),
                connection_status=meta.get("connection_status"),
                active_bindings=1 if binding_enabled else 0,
                now=now,
                **_evidence_kwargs(provider, meta),
            )
            rec = evaluated.record
            ev = evaluated.evaluation
            if rec is None or ev.effective_status == "NO_DATA":
                continue
            qualities_p[sid_key] = ev.effective_status
            samples_p[sid_key] = live_sample(rec, ev.effective_status, evaluated.last_good_source_time)
        await _merge_replica_samples(session, tenant_id, ids, samples_p, qualities_p, now)
        return samples_p, qualities_p

    rows = await fetch_all(
        session,
        """
        SELECT l.signal_id, l.value_json, l.quality, l.source_time, l.received_time, l.last_acquired_at,
               s.expected_interval_ms,
               COALESCE(b.enabled, TRUE) AND s.status = 'ACTIVE' AS binding_enabled,
               COALESCE((f.address_json->>'nullable') = 'true', FALSE) AS nullable,
               c.status AS connection_status, c.health AS connection_health,
               c.id AS connection_id, j.interval_ms AS job_interval_ms
        FROM latest_signal_state l
        JOIN signal_definitions s ON s.id = l.signal_id AND s.tenant_id = l.tenant_id
        LEFT JOIN (
            SELECT DISTINCT ON (sb.signal_id)
                   sb.signal_id, sb.enabled, sb.source_field_id
            FROM signal_bindings sb
            WHERE sb.signal_id = ANY(:ids) AND sb.valid_to IS NULL
            ORDER BY sb.signal_id, sb.enabled DESC, sb.valid_from DESC
        ) b ON b.signal_id = l.signal_id
        LEFT JOIN source_fields f ON f.id = b.source_field_id
        LEFT JOIN acquisition_jobs j ON j.id = f.acquisition_job_id
        LEFT JOIN connections c ON c.id = j.connection_id
        WHERE l.tenant_id = :tenant_id AND l.signal_id = ANY(:ids)
        """,
        {"tenant_id": tenant_id, "ids": ids},
    )
    samples: dict[str, R.Sample | None] = {}
    qualities: dict[str, str | None] = {}
    now = utcnow()
    for row in rows:
        sid = str(row["signal_id"]).lower()
        samples[sid], qualities[sid] = sample_from_latest(row, now=now)
    await _merge_replica_samples(session, tenant_id, ids, samples, qualities, now)
    return samples, qualities


async def fetch_value_at(
    session: AsyncSession, tenant_id: UUID, requests: list[tuple[str, datetime, str]]
) -> dict[tuple[str, datetime], R.Sample | None]:
    """Value of each signal as of an instant: ``requests`` = ``[(signal_id, at, mode)]``.

    ``mode`` ``"s"`` searches by source_time; ``"e"`` by event_time. Reads through
    ``HistoryQueryService.value_at`` (TDengine first; PostgreSQL ``observations`` only for epoch 1 and
    only when the PG fallback setting allows it, R2-E C3).
    """
    if not requests:
        return {}
    from factorix.application.history.query_service import history_query_service

    raw = await history_query_service().value_at(session, tenant_id, requests)
    out: dict[tuple[str, datetime], R.Sample | None] = {}
    for key, hit in raw.items():
        if hit is None:
            out[key] = None
            continue
        value, quality, source_time, received_time = hit
        out[key] = R.Sample(value=value, quality=quality, source_time=R.as_utc(source_time), received_time=R.as_utc(received_time))
    return out


async def evaluate_once(
    session: AsyncSession,
    tenant_id: UUID,
    compiled: CompiledSpec,
    catalog: R.Catalog,
    now: datetime,
    state: R.FilterState,
    samples: Mapping[str, R.Sample | None] | None = None,
    qualities: Mapping[str, str | None] | None = None,
) -> EvalResult:
    """Evaluate a compiled body against current data, resolving ``value_at`` lookups in rounds."""
    if compiled.strict is not None:
        readings = await load_strict_readings(session, tenant_id, compiled.signal_ids, now=now)
        return evaluate_strict_model(compiled, readings, now)
    if samples is None:
        samples, qualities = await load_samples(session, tenant_id, compiled.signal_ids)
    qualities = qualities or {}
    tenant_key = str(tenant_id)
    from factorix.modules.history_repository import _active_epoch_for

    active_epoch = await _active_epoch_for(session, tenant_id) if isinstance(session, AsyncSession) else 1

    def lookup(signal_id: str, at: datetime) -> R.Sample | None:
        hit = _value_at_cache.get((tenant_key, active_epoch, signal_id, at))
        if hit is _Lru.MISS:
            raise R.LookupPending(signal_id, at)
        return hit

    def lookup_final(signal_id: str, at: datetime) -> R.Sample | None:
        hit = _value_at_cache.get((tenant_key, active_epoch, signal_id, at))
        return None if hit is _Lru.MISS else hit

    result: EvalResult | None = None
    for round_no in range(LOOKUP_ROUNDS + 1):
        final = round_no == LOOKUP_ROUNDS
        context = BodyContext(catalog=catalog, lookup=lookup_final if final else lookup, qualities=qualities, capture_coalesce=True)
        result = evaluate_detailed(compiled, samples, context, now, state)
        if not result.pending:
            return result
        requests: list[tuple[str, datetime, str]] = []
        for signal_id, at in dict.fromkeys(result.pending):
            current = samples.get(signal_id)
            mode = "s" if current is None or current.source_time is not None else "e"
            requests.append((signal_id, at, mode))
        fetched = await fetch_value_at(session, tenant_id, requests)
        for (signal_id, at), sample in fetched.items():
            _value_at_cache.put((tenant_key, active_epoch, signal_id, at), sample, _value_at_ttl(at, now, sample is not None))
    assert result is not None
    return result


async def load_strict_readings(
    session: AsyncSession,
    tenant_id: UUID,
    signal_ids: Iterable[Any],
    *,
    now: datetime | None = None,
) -> dict[str, SM.StrictReading]:
    """Load canonical per-source metadata for strict multi-origin models, keyed by lowercase signal id.

    Strict multi-origin mode is Edge-replica only (no local Center fallback). Mirrored signals come
    from ``replica_latest`` with confirmed-origin/accessible/active checks and ``event_time``
    (persisted ``acquired_at``) as observed time; Center receive time and device ``source_time``
    are never used.
    """
    ids = _uuids(signal_ids)
    if not ids:
        return {}
    now_dt = now or utcnow()
    out: dict[str, SM.StrictReading] = {}
    from factorix.application.replication.adapters import load_replica_strict_inputs

    for row in await load_replica_strict_inputs(session, tenant_id, ids, now=now_dt):
        sid = str(row["signal_id"]).lower()
        out[sid] = SM.StrictReading(
            key=sid,
            value=row.get("value"),
            quality=row.get("quality"),
            unit=row.get("unit"),
            observed_at=R.as_utc(row.get("observed_at")),
            authorized=bool(row.get("authorized")),
            active=bool(row.get("active")),
            origin_installation_id=str(row.get("origin_installation_id") or "").lower() or None,
            origin_confirmed=bool(row.get("origin_confirmed")),
        )
    return out


def evaluate_strict_model(
    compiled: CompiledSpec,
    readings: Mapping[str, SM.StrictReading],
    now: datetime,
) -> EvalResult:
    """Evaluate a strict multi-Edge model with one shared clock and explicit null/reason coverage."""
    strict = compiled.strict or {}
    production_unit = str(strict.get("production_unit") or SM.PRODUCTION_RATE_UNIT)
    power_unit = str(strict.get("power_unit") or SM.POWER_UNIT)
    ratio_unit = str(strict.get("specific_energy_unit") or SM.SPECIFIC_ENERGY_UNIT)
    factory_configs = [factory for factory in (strict.get("factories") or []) if isinstance(factory, Mapping)]
    origins = [str(factory.get("origin_installation_id") or "").lower() for factory in factory_configs]
    valid_origin_config = (
        SM.STRICT_MIN_ORIGINS <= len(factory_configs) <= SM.STRICT_MAX_ORIGINS
        and all(origins) and len(set(origins)) == len(factory_configs)
    )
    factories: list[SM.StrictFactory] = []
    field_readings: dict[str, SM.StrictReading | None] = {}
    for factory in factory_configs:
        factory_key = str(factory.get("key") or "")
        origin = str(factory.get("origin_installation_id") or "").lower()
        prod_key = f"{factory_key}_production_rate"
        power_key = f"{factory_key}_power"
        prod_source = str(factory.get("production_rate_signal_id") or "").lower()
        power_source = str(factory.get("power_signal_id") or "").lower()
        prod = readings.get(prod_source)
        prod = replace(prod, key=prod_key) if prod is not None else SM.StrictReading(
            key=prod_key, quality="NO_DATA", unit=production_unit
        )
        power = readings.get(power_source)
        power = replace(power, key=power_key) if power is not None else SM.StrictReading(
            key=power_key, quality="NO_DATA", unit=power_unit
        )
        for reading in (prod, power):
            if not valid_origin_config or not reading.origin_confirmed or (reading.origin_installation_id or "").lower() != origin:
                # No local fallback and no cross-origin mixing: omit source details and values.
                prod = replace(prod, authorized=False, active=True, value=None, quality=None, unit=None, observed_at=None)
                power = replace(power, authorized=False, active=True, value=None, quality=None, unit=None, observed_at=None)
                break
        field_readings[prod_key] = prod
        field_readings[power_key] = power
        factories.append(SM.StrictFactory(factory_key, prod, power))

    summary = SM.evaluate_strict_summary(
        factories,
        now=now,
        production_unit=production_unit,
        power_unit=power_unit,
        ratio_unit=ratio_unit,
    )
    input_by_key = {item.key: item for item in summary.inputs}
    body: dict[str, Any] = {}
    field_reasons: dict[str, str | None] = {}
    for factory in factory_configs:
        factory_key = str(factory.get("key") or "")
        for field_key in (f"{factory_key}_production_rate", f"{factory_key}_power"):
            reading = field_readings.get(field_key)
            status = input_by_key.get(field_key)
            if status is not None and status.valid and reading is not None and reading.authorized:
                body[field_key] = reading.value
                field_reasons[field_key] = None
            else:
                body[field_key] = None
                field_reasons[field_key] = (
                    status.reason if status is not None and status.reason else summary.reason
                )
    for field_name, field_result in (
        ("total_production_rate", summary.total_production_rate),
        ("total_power", summary.total_power),
        ("specific_energy_rate", summary.specific_energy_rate),
    ):
        body[field_name] = field_result.value
        field_reasons[field_name] = field_result.reason
    all_inputs_valid = bool(summary.inputs) and len(summary.inputs) == len(field_readings) and all(item.valid for item in summary.inputs)
    observed = [
        reading.observed_at
        for reading in field_readings.values()
        if reading is not None and reading.authorized and reading.observed_at is not None
    ]
    source_timestamp = max(observed) if all_inputs_valid and observed else None
    evaluated_at = R.fmt_ts(summary.evaluated_at)
    body["status"] = summary.status
    body["reason"] = summary.reason
    body["evaluated_at"] = evaluated_at
    body["publish_timestamp"] = evaluated_at
    body["source_timestamp"] = R.fmt_ts(source_timestamp) if source_timestamp is not None else None
    body["coverage"] = summary.coverage
    body["inputs"] = [
        {"key": item.key, "valid": item.valid, "reason": item.reason}
        for item in summary.inputs
    ]

    errors: list[dict[str, Any]] = []
    for field_name, value in body.items():
        if field_name in field_reasons and value is None:
            reason = field_reasons.get(field_name) or summary.reason or "STRICT_INCOMPLETE"
            errors.append({"path": f"/{field_name}", "code": reason, "message": reason})
    errors_by_path = {item["path"]: item["message"] for item in errors}
    fields_rows: list[dict[str, Any]] = []
    for item in compiled.fields:
        key = item.path.lstrip("/") if item.path.count("/") == 1 else None
        row: dict[str, Any] = {"path": item.path, "value": body.get(key) if key is not None else None, "error": errors_by_path.get(item.path)}
        if item.node_id:
            row["node_id"] = item.node_id
        fields_rows.append(row)
    return EvalResult(dumps_ordered(body), body, errors, fields_rows, [])


async def write_samples(session: AsyncSession, rows: list[dict[str, Any]]) -> None:
    """Upsert ``model_state`` (PG control plane) and append ``model_snapshots`` (TDengine or PG fallback)."""
    if not rows:
        return
    rows = sorted(rows, key=lambda row: (str(row["group_id"]), row["sampled_at"]))
    latest_by_group: dict[str, dict[str, Any]] = {}
    for row in rows:
        latest_by_group[str(row["group_id"])] = row
    state_rows = [latest_by_group[k] for k in sorted(latest_by_group)]
    state_params = {
        "ids": [row["group_id"] for row in state_rows],
        "tenants": [row["tenant_id"] for row in state_rows],
        "bodies": [row["body"] for row in state_rows],
        "ats": [row["sampled_at"] for row in state_rows],
        "errors": [row["errors_json"] for row in state_rows],
        "counts": [row["error_count"] for row in state_rows],
        "evaluations": [row.get("evaluation_id") for row in state_rows],
        "revisions": [row.get("model_revision") for row in state_rows],
        "epochs": [row.get("evaluation_epoch") for row in state_rows],
        "outcomes": [json.dumps(latest_outcomes(row)) for row in state_rows],
    }
    params = {
        "ids": [row["group_id"] for row in rows],
        "tenants": [row["tenant_id"] for row in rows],
        "bodies": [row["body"] for row in rows],
        "ats": [row["sampled_at"] for row in rows],
        "errors": [row["errors_json"] for row in rows],
        "counts": [row["error_count"] for row in rows],
    }
    await execute(
        session,
        """
        INSERT INTO model_state (group_id, tenant_id, body_text, sampled_at, errors_json, error_count, updated_at,
                                 evaluation_id,schema_revision,evaluation_epoch,field_outcomes)
        SELECT t.group_id,t.tenant_id,t.body,t.at,CAST(t.errors AS jsonb),t.n,t.at,t.evaluation,t.revision,
               t.epoch,CAST(t.outcomes AS jsonb)
        FROM unnest(CAST(:ids AS uuid[]),CAST(:tenants AS uuid[]),CAST(:bodies AS text[]),CAST(:ats AS timestamptz[]),
                    CAST(:errors AS text[]),CAST(:counts AS integer[]),CAST(:evaluations AS uuid[]),
                    CAST(:revisions AS integer[]),CAST(:epochs AS bigint[]),CAST(:outcomes AS text[]))
             AS t(group_id,tenant_id,body,at,errors,n,evaluation,revision,epoch,outcomes)
        JOIN output_groups og ON og.id=t.group_id AND og.tenant_id=t.tenant_id
        ON CONFLICT (group_id) DO UPDATE SET
            body_text = EXCLUDED.body_text, sampled_at = EXCLUDED.sampled_at, errors_json = EXCLUDED.errors_json,
            error_count = EXCLUDED.error_count, updated_at = EXCLUDED.updated_at, evaluation_id = EXCLUDED.evaluation_id,
            schema_revision = EXCLUDED.schema_revision, evaluation_epoch = EXCLUDED.evaluation_epoch,
            field_outcomes = EXCLUDED.field_outcomes
        """,
        state_params,
    )

    # Keep evidence only for actual evaluator rows. TDengine writes are not transactional with
    # PostgreSQL: a receipt exists only after the evaluation transaction commits.
    verified = [r for r in rows if r.get("evaluation_id") and r.get("model_revision") is not None
                and r.get("evaluation_epoch") and isinstance(r.get("field_outcomes"), dict)]
    if verified:
        await execute(session, """
            INSERT INTO integration_model_receipts
                (tenant_id,model_id,sampled_at,evaluation_id,schema_revision,evaluation_epoch,body_digest,field_outcomes)
            SELECT t.tid,t.mid,t.at,t.eid,t.rev,t.epoch,sha256(convert_to(t.body,'UTF8')),CAST(t.outcomes AS jsonb)
              FROM unnest(CAST(:tids AS uuid[]),CAST(:mids AS uuid[]),CAST(:ats AS timestamptz[]),
                          CAST(:eids AS uuid[]),CAST(:revs AS integer[]),CAST(:epochs AS bigint[]),
                          CAST(:bodies AS text[]),CAST(:outcomes AS text[])) AS t(tid,mid,at,eid,rev,epoch,body,outcomes)
              JOIN output_groups g ON g.tenant_id=t.tid AND g.id=t.mid
            ON CONFLICT(tenant_id,model_id,sampled_at) DO NOTHING
        """, {
            "tids":[r["tenant_id"] for r in verified], "mids":[r["group_id"] for r in verified],
            "ats":[r["sampled_at"] for r in verified], "eids":[r["evaluation_id"] for r in verified],
            "revs":[r["model_revision"] for r in verified], "epochs":[r["evaluation_epoch"] for r in verified],
            "bodies":[r["body"] for r in verified], "outcomes":[json.dumps(r.get("receipt_outcomes", r["field_outcomes"])) for r in verified],
        })

    from factorix.modules.history_repository import _active_epoch_for, get_model_snapshot_provider
    from factorix.modules.providers import ModelSnapshotRecord

    snap_provider = get_model_snapshot_provider() if isinstance(session, AsyncSession) else None
    if snap_provider is not None:
        by_tenant: dict[UUID, list[dict[str, Any]]] = {}
        for row in rows:
            tid = row["tenant_id"] if isinstance(row["tenant_id"], UUID) else UUID(str(row["tenant_id"]))
            by_tenant.setdefault(tid, []).append(row)
        for tid, t_rows in by_tenant.items():
            epoch = await _active_epoch_for(session, tid)
            records = []
            for r in t_rows:
                raw_errs = _json(r.get("errors_json"))
                errs_list = raw_errs if isinstance(raw_errs, list) else []
                records.append(
                    ModelSnapshotRecord(
                        group_id=r["group_id"] if isinstance(r["group_id"], UUID) else UUID(str(r["group_id"])),
                        sampled_at=r["sampled_at"],
                        body=str(r.get("body") or ""),
                        errors=errs_list,
                        error_count=int(r.get("error_count") or len(errs_list)),
                        data_epoch=r.get("evaluation_epoch") or epoch,
                    )
                )
            await snap_provider.append_snapshots_batch(tid, records)
        return

    await execute(
        session,
        """
        INSERT INTO model_snapshots (group_id, tenant_id, sampled_at, body_text, errors_json, error_count)
        SELECT t.group_id, t.tenant_id, t.at, t.body, CAST(t.errors AS jsonb), t.n
        FROM unnest(CAST(:ids AS uuid[]), CAST(:tenants AS uuid[]), CAST(:bodies AS text[]),
                    CAST(:ats AS timestamptz[]), CAST(:errors AS text[]), CAST(:counts AS integer[]))
             AS t(group_id, tenant_id, body, at, errors, n)
        JOIN output_groups og ON og.id = t.group_id
        """,
        params,
    )


async def prune_snapshots(session: AsyncSession, group_ids: list[Any], keep: int = SNAPSHOT_KEEP) -> None:
    ids = _uuids(group_ids)
    if not ids:
        return
    from factorix.modules.history_repository import get_model_snapshot_provider

    await execute(session, """
        DELETE FROM integration_model_receipts r USING (
            SELECT gid, (SELECT sampled_at FROM integration_model_receipts
                          WHERE model_id=gid ORDER BY sampled_at DESC OFFSET :keep LIMIT 1) AS cutoff
            FROM unnest(CAST(:ids AS uuid[])) AS groups(gid)
        ) expired WHERE r.model_id=expired.gid AND r.sampled_at<=expired.cutoff
    """, {"ids": ids, "keep": max(1, int(keep))})

    snap_provider = get_model_snapshot_provider() if isinstance(session, AsyncSession) else None
    if snap_provider is not None:
        owner_rows = await fetch_all(
            session,
            "SELECT id, tenant_id FROM output_groups WHERE id = ANY(:ids)",
            {"ids": ids},
        )
        by_tenant: dict[UUID, list[UUID]] = {}
        for orow in owner_rows:
            tid = orow["tenant_id"] if isinstance(orow["tenant_id"], UUID) else UUID(str(orow["tenant_id"]))
            gid = orow["id"] if isinstance(orow["id"], UUID) else UUID(str(orow["id"]))
            by_tenant.setdefault(tid, []).append(gid)
        for tid, gids in by_tenant.items():
            await snap_provider.prune_snapshots(tid, gids, keep=keep)
        return

    await execute(
        session,
        """
        DELETE FROM model_snapshots s
        USING (
            SELECT g.id AS group_id,
                   (SELECT x.id FROM model_snapshots x WHERE x.group_id = g.id ORDER BY x.id DESC OFFSET :keep LIMIT 1) AS cutoff
            FROM unnest(CAST(:ids AS uuid[])) AS g(id)
        ) c
        WHERE s.group_id = c.group_id AND c.cutoff IS NOT NULL AND s.id <= c.cutoff
        """,
        {"ids": ids, "keep": keep - 1},
    )


async def load_model_rows(session: AsyncSession) -> list[dict[str, Any]]:
    return await fetch_all(
        session,
        """
        SELECT id, tenant_id, display_name, version, sample_ms, state, spec_json
        FROM output_groups
        WHERE status = 'ACTIVE' AND spec_json IS NOT NULL
        ORDER BY id
        """,
        {},
    )


# ============================================================================================
# Scheduler
# ============================================================================================


async def _lock_current_evaluations(session: AsyncSession, rows: list[dict[str, Any]]) -> set[str]:
    """Fence a completed batch against edits in other web/worker processes.

    Wait for no editing transaction. A locked model is retried after a fresh
    definition load, and unrelated models in this transaction keep moving.
    Keep the share locks through persistence and outbox capture.
    """
    if not rows:
        return set()
    retained = await fetch_all(session, """
        SELECT g.id
          FROM output_groups g
          JOIN unnest(CAST(:tenants AS uuid[]), CAST(:ids AS uuid[]), CAST(:revisions AS integer[]))
               AS x(tenant_id, model_id, revision)
            ON g.id=x.model_id AND g.tenant_id=x.tenant_id AND g.version=x.revision
         WHERE g.status='ACTIVE' AND g.state='RUNNING' AND g.spec_json IS NOT NULL
         ORDER BY g.id
         FOR SHARE OF g SKIP LOCKED
    """, {
        "tenants": [row["tenant_id"] for row in rows],
        "ids": [row["group_id"] for row in rows],
        "revisions": [row["model_revision"] for row in rows],
    })
    return {str(item["id"]) for item in retained}


def clamp_sample_ms(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return DEFAULT_SAMPLE_MS
    return min(max(number, MIN_SAMPLE_MS), MAX_SAMPLE_MS)


@dataclass
class ModelDef:
    id: str
    tenant_id: str
    name: str
    version: int
    sample_ms: int
    state: str
    compiled: CompiledSpec
    filter_state: R.FilterState = field(default_factory=R.FilterState)
    last_sample: datetime | None = None
    samples_since_prune: int = 0


def body_message(
    model_id: Any, body: str, sampled_at: datetime, errors: list[dict[str, Any]],
    *, field_quality: Mapping[str, tuple[str, str | None]] | None = None,
) -> dict[str, Any]:
    """Publish values and verdicts from one evaluation, without altering ordered body text."""
    message = {"type": "model_body", "group_id": str(model_id), "body": body, "sampled_at": R.fmt_ts(sampled_at), "errors": errors}
    if field_quality is not None:
        message["fields"] = [
            {"path": path, "quality": quality.lower(), **({"reason": reason} if reason else {})}
            for path, (quality, reason) in field_quality.items()
        ]
    return message


class ModelEngine:
    """Single-writer scheduler. ``session_factory`` returns an async session context manager."""

    def __init__(self, session_factory: Any = None, live_provider: Any = None) -> None:
        self._session_factory = session_factory
        self.live_provider = live_provider
        self.models: dict[str, ModelDef] = {}
        self._catalogs: dict[str, tuple[float, R.Catalog]] = {}
        self._reload_at = 0.0
        self._task: asyncio.Task[Any] | None = None
        self._generation = 0

    # ---- lifecycle -----------------------------------------------------------------------------

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="data-model-engine")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001 - shutdown continues; the error is logged
            log.exception("Data model engine failed during shutdown")

    def invalidate(self) -> None:
        """Reload model definitions (and catalogs) at the next cycle."""
        self._generation += 1
        self._reload_at = 0.0
        self._catalogs.clear()
        _signal_meta_cache.clear()

    async def _on_events(self, events: list[dict[str, Any]]) -> None:
        if any(event.get("kind") in {CHANGE_EVENT, "catalog_changed"} for event in events):
            self.invalidate()

    def _session(self) -> Any:
        if self._session_factory is None:
            from factorix.platform.db import session_factory

            self._session_factory = session_factory()
        return self._session_factory()

    async def _loop(self) -> None:
        while True:
            try:
                delay = await self.cycle()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one failing cycle must not stop the engine
                log.exception("Data model engine cycle failed")
                self.invalidate()
                delay = MAX_SLEEP_S
            await asyncio.sleep(delay)

    # ---- one cycle -----------------------------------------------------------------------------

    def apply_rows(self, rows: list[dict[str, Any]]) -> None:
        """Replace the model set; unchanged models keep their filter state and schedule."""
        fresh: dict[str, ModelDef] = {}
        for row in rows:
            model_id = str(row["id"])
            version = int(row.get("version") or 1)
            current = self.models.get(model_id)
            state = str(row.get("state") or "RUNNING")
            sample_ms = clamp_sample_ms(row.get("sample_ms"))
            if current is not None and current.version == version:
                if current.compiled.strict is not None:
                    sample_ms = STRICT_SAMPLE_MS
                current.state, current.sample_ms, current.name = state, sample_ms, str(row.get("display_name") or "")
                if state != "RUNNING":
                    current.last_sample = None
                fresh[model_id] = current
                continue
            spec = _json(row.get("spec_json")) or {}
            compiled = compile_spec(spec if isinstance(spec, dict) else {})
            if compiled.strict is not None:
                sample_ms = STRICT_SAMPLE_MS
            fresh[model_id] = ModelDef(
                id=model_id,
                tenant_id=str(row["tenant_id"]),
                name=str(row.get("display_name") or ""),
                version=version,
                sample_ms=sample_ms,
                state=state,
                compiled=compiled,
            )
        self.models = fresh

    def due(self, now: datetime) -> list[ModelDef]:
        due = [
            m
            for m in self.models.values()
            if m.state == "RUNNING" and (m.last_sample is None or now >= m.last_sample + timedelta(milliseconds=m.sample_ms))
        ]
        return sorted(due, key=lambda m: (m.last_sample or datetime.min.replace(tzinfo=now.tzinfo), m.id))

    def next_delay(self, now: datetime) -> float:
        waits = [
            (m.last_sample + timedelta(milliseconds=m.sample_ms) - now).total_seconds()
            for m in self.models.values()
            if m.state == "RUNNING" and m.last_sample is not None
        ]
        if any(m.state == "RUNNING" and m.last_sample is None for m in self.models.values()):
            waits.append(0.0)
        if not waits:
            return MAX_SLEEP_S
        return min(max(min(waits), MIN_SLEEP_S), MAX_SLEEP_S)

    async def cycle(self) -> float:
        if time.monotonic() >= self._reload_at:
            generation = self._generation
            async with self._session() as session:
                definitions = await load_model_rows(session)
            if generation != self._generation:
                return MIN_SLEEP_S
            self.apply_rows(definitions)
            self._reload_at = time.monotonic() + RELOAD_EVERY_S
        started = time.monotonic()
        now = utcnow()
        due = self.due(now)
        while due and time.monotonic() - started < CYCLE_BUDGET_S:
            batch, due = due[:MODELS_PER_TX], due[MODELS_PER_TX:]
            async with self._session() as session:
                await self.process(session, batch, now)
                await session.commit()
                await after_commit.flush(session)
        return self.next_delay(utcnow())

    async def _catalog(
        self,
        session: AsyncSession,
        tenant_id: str,
        extra_signal_ids: Iterable[str] | None = None,
    ) -> R.Catalog:
        cached = self._catalogs.get(tenant_id)
        if cached is not None and time.monotonic() - cached[0] < CATALOG_TTL_S:
            return cached[1]
        signal_ids: set[str] = set(extra_signal_ids or ())
        for model in self.models.values():
            if model.tenant_id == tenant_id:
                signal_ids |= model.compiled.signal_ids
        catalog = await load_catalog(session, UUID(tenant_id), signal_ids or None)
        self._catalogs[tenant_id] = (time.monotonic(), catalog)
        return catalog

    async def process(self, session: AsyncSession, models: list[ModelDef], now: datetime) -> int:
        """Sample ``models`` now: one latest query per tenant, one write batch. Returns the count."""
        by_tenant: dict[str, list[ModelDef]] = {}
        for model in models:
            model.last_sample = now  # also on failure: a broken model must not spin the loop
            by_tenant.setdefault(model.tenant_id, []).append(model)
        rows: list[dict[str, Any]] = []
        prune: list[str] = []
        messages: dict[str, tuple[str, dict[str, Any]]] = {}
        recorded: dict[UUID, list[Any]] = {}
        for tenant_id, group in by_tenant.items():
            tenant = UUID(tenant_id)
            signal_ids: set[str] = set()
            strict_ids: set[str] = set()
            for model in group:
                signal_ids |= model.compiled.signal_ids
                if model.compiled.strict is not None:
                    strict_ids |= model.compiled.signal_ids
            from factorix.modules.history_repository import _active_epoch_for
            from factorix.application.data_api.model_contracts import field_outcomes

            evaluation_epoch = await _active_epoch_for(session, tenant)
            catalog = await self._catalog(session, tenant_id, signal_ids)
            await storage_model_recorder.ensure_targets(session, tenant)
            samples, qualities = (
                await load_samples(session, tenant, signal_ids, live_provider=self.live_provider)
                if self.live_provider is not None
                else await load_samples(session, tenant, signal_ids)
            )
            strict_readings = (
                await load_strict_readings(session, tenant, strict_ids, now=now) if strict_ids else {}
            )
            for model in group:
                try:
                    if model.compiled.strict is not None:
                        result = evaluate_strict_model(model.compiled, strict_readings, now)
                        model_qualities = dict(qualities)
                        for sid, reading in strict_readings.items():
                            if reading.quality is not None:
                                model_qualities[sid] = reading.quality
                    else:
                        result = await evaluate_once(session, tenant, model.compiled, catalog, now, model.filter_state, samples, qualities)
                        model_qualities = qualities
                except Exception:  # noqa: BLE001 - one model never stops the others; logged
                    log.exception("Data model %s (%s) could not be evaluated", model.name, model.id)
                    continue
                errors = result.errors
                field_quality = storage_model_recorder.field_quality_map(model.compiled, result, model_qualities)
                source_times = storage_model_recorder.field_source_times(
                    model.compiled,samples,strict_readings=strict_readings if model.compiled.strict is not None else None,
                    strict_body=result.body if model.compiled.strict is not None else None,
                )
                rows.append(
                    {
                        "group_id": UUID(model.id),
                        "tenant_id": tenant,
                        "body": result.text,
                        "sampled_at": now,
                        "errors_json": json.dumps(errors, ensure_ascii=False),
                        "error_count": len(errors), "evaluation_id": uuid4(), "model_revision": model.version,
                        "evaluation_epoch": evaluation_epoch, "field_outcomes": field_outcomes(field_quality, errors, source_times),
                        "input_metadata": latest_input_metadata(result.coalesce_traces, samples, model_qualities, catalog),
                    }
                )
                if rows[-1]["input_metadata"]:
                    rows[-1]["receipt_outcomes"] = receipt_outcomes(rows[-1], result.body, catalog, samples)
                payload = body_message(model.id, result.text, now, errors, field_quality=field_quality)
                messages[model.id] = (tenant_id, payload)
                if storage_model_recorder.has_targets(tenant_id, model.id):
                    recorded.setdefault(tenant, []).append(
                        storage_model_recorder.ModelResult(
                            model_id=model.id,
                            model_revision=model.version,
                            sampled_at=now,
                            body=result.body,
                            field_quality=field_quality,
                            # R2-20: a mapping field's own sample time (guide D2 field provenance)
                            field_source_ts=source_times,
                        )
                    )
                model.samples_since_prune += 1
                if model.samples_since_prune >= PRUNE_EVERY:
                    model.samples_since_prune = 0
                    prune.append(model.id)
                await asyncio.sleep(0)  # yield between models
        # Check only after the slower catalog and input reads. Do not publish
        # stale values to the stream, snapshots, replication or recorder.
        retained = await _lock_current_evaluations(session, rows)
        skipped = messages.keys() - retained
        if skipped:
            log.info("Discarded %d model evaluations pending reload after state changes or concurrent edits", len(skipped))
            for model_id in skipped:
                self.models.pop(model_id, None)
            self.invalidate()
            rows = [row for row in rows if str(row["group_id"]) in retained]
            prune = [model_id for model_id in prune if model_id in retained]
        if not rows:
            return 0
        for model_id, (tenant_id, payload) in messages.items():
            if model_id in retained:
                queue_stream_event(session, "model_body", tenant_id, payload, group_id=model_id)
        await write_samples(session, rows)
        from factorix.application.replication.capture import capture_model_samples_safely

        await capture_model_samples_safely(session, rows)
        # Bound Data Model fields -> durable outbox, in the same transaction as model_state (G-05).
        for tenant, results in recorded.items():
            active = [item for item in results if item.model_id in retained]
            if active:
                await storage_model_recorder.capture_safely(session, tenant, active)
        if prune:
            await prune_snapshots(session, prune)
        return len(rows)


ENGINE = ModelEngine()
after_commit.listen(ENGINE._on_events)  # model edits (after commit) reload the definitions


def notify_changed(session: AsyncSession, tenant_id: Any, model_id: Any) -> None:
    """Tell the engine (after commit) that a model definition or state changed."""
    from factorix.platform.after_commit import queue

    queue(session, {"kind": CHANGE_EVENT, "tenant_id": str(tenant_id), "model_id": str(model_id)})
