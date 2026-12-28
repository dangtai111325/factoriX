"""Historian Service (S12) for multi-series queries, events, saved views, and CSV exports.

Architectural invariants (§5.2, §5.3, §6.2, §8.3, ADR-002, ADR-008):
- Multi-series query with mode in (operational | recorded | reconstructed).
- Reconstructed step-hold timeline with canonical_stale_after_ms gap truncation.
- Formula-injection safe CSV exports backed by `export_jobs` table.
- Saved Views backed by `saved_queries` table without schema duplication.
- Truthful quality transitions, storage operations, and epoch reset event feed.
- Expired download enforcement returning HTTP 410 EXPORT_EXPIRED.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from hashlib import sha256
import json
import logging
import math
import re
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.history.query_service import pg_fallback_enabled
from factorix.application.live.freshness_service import freshness_service
from factorix.application.replication.adapters import enrich_replica_historian_sources, query_replica_history
from factorix.application.replication.read_access import replica_grants
from factorix_core.tdengine.naming import REPLICA_STABLES, is_replica_subtable
from factorix.domain.quality import Quality
from factorix.domain.signal_state import canonical_stale_after_ms  # noqa: F401
from factorix.modules.common import (
    as_uuid,
    audit,
    execute,
    execute_rowcount,
    fetch_all,
    fetch_one,
    iso_ms,
    parse_uuid,
    utcnow,
)
from factorix.modules.history_repository import (
    HistoricalBucket,
    HistoricalPage,
    HistoricalPoint,
    TDengineHistoryRepository,
    get_history_provider,
    get_model_snapshot_provider,
)
from factorix.modules.live_state import (
    compute_health_dimensions,
    extract_runtime_health,
    get_live_state_provider,
)
from factorix.modules import historian_export as HX
from factorix.modules import historian_recorded as HR
from factorix.modules import historian_sources as HSRC
from factorix.modules.history_budget import MAX_BYTES, MAX_ROWS, MAX_SERIES
from factorix.modules.providers import ModelSnapshotRecord
from factorix.modules import historian_views as HV
from factorix.modules import storage_bindings as SB
from factorix.modules.storage_dsl import tenant_td_database
from factorix.platform.errors import AppError
from factorix.platform import operational_v2 as op2
from factorix.platform.tdengine import (
    TDEngineError,
    op_subtable_name,
    quote_fq_table,
    to_td_timestamp_us,
    to_utc_datetime,
)

logger = logging.getLogger(__name__)


def _safe_uuid(val: Any) -> UUID | None:
    if val is None or val == "":
        return None
    try:
        return as_uuid(val)
    except Exception:
        return None

_RANGE_MAP: dict[str, int] = {
    "5m": 5 * 60 * 1000,
    "15m": 15 * 60 * 1000,
    "1h": 60 * 60 * 1000,
    "6h": 6 * 60 * 60 * 1000,
    "24h": 24 * 60 * 60 * 1000,
    "7d": 7 * 24 * 60 * 60 * 1000,
    "30d": 30 * 24 * 60 * 60 * 1000,
}


def _safe_json_dict(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return val
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def _dump_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _parse_time_bounds(
    start_raw: str | datetime | None,
    end_raw: str | datetime | None,
    range_preset: str | None = None,
) -> tuple[datetime, datetime]:
    now = utcnow()
    if range_preset and range_preset.lower() in _RANGE_MAP:
        span_ms = _RANGE_MAP[range_preset.lower()]
        return now - timedelta(milliseconds=span_ms), now

    end_dt: datetime = now
    if end_raw:
        if isinstance(end_raw, datetime):
            end_dt = end_raw.replace(tzinfo=timezone.utc) if end_raw.tzinfo is None else end_raw.astimezone(timezone.utc)
        else:
            try:
                end_dt = datetime.fromisoformat(str(end_raw).replace("Z", "+00:00"))
            except ValueError:
                raise AppError(422, "INVALID_TIME", f"'{end_raw}' is not an ISO-8601 timestamp.") from None
            if end_dt.tzinfo is None:
                end_dt = end_dt.replace(tzinfo=timezone.utc)

    start_dt: datetime = end_dt - timedelta(minutes=15)
    if start_raw:
        if isinstance(start_raw, datetime):
            start_dt = start_raw.replace(tzinfo=timezone.utc) if start_raw.tzinfo is None else start_raw.astimezone(timezone.utc)
        else:
            try:
                start_dt = datetime.fromisoformat(str(start_raw).replace("Z", "+00:00"))
            except ValueError:
                raise AppError(422, "INVALID_TIME", f"'{start_raw}' is not an ISO-8601 timestamp.") from None
            if start_dt.tzinfo is None:
                start_dt = start_dt.replace(tzinfo=timezone.utc)

    if start_dt >= end_dt:
        # R2-15: an inverted / empty range is an input error, not "the last 15 minutes" silently.
        raise AppError(
            422, "INVALID_RANGE", "The start of the range must be before its end.",
            extra={"start": _iso(start_dt), "end": _iso(end_dt)},
        )

    return start_dt, end_dt


async def _active_epoch(session: AsyncSession, tenant_id: UUID) -> int:
    """Active telemetry epoch of the tenant (single source: ``telemetry_generations``)."""
    row = await fetch_one(
        session,
        "SELECT active_epoch FROM telemetry_generations WHERE tenant_id = :tenant_id",
        {"tenant_id": tenant_id},
    )
    if row and row.get("active_epoch") is not None:
        return max(1, int(row["active_epoch"]))
    return 1


# ==============================================================================
# S12 Historian Latest Values & Health
# ==============================================================================


async def get_historian_latest(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    signal_ids: Sequence[UUID | str] | None = None,
    signals: Sequence[UUID | str] | None = None,
    design_id: UUID | str | None = None,
    dataset_id: UUID | str | None = None,
    dataset_name: str | None = None,
) -> dict[str, Any]:
    """Retrieve latest values and the 4 health dimensions for selected signals or design bindings."""
    target_signal_ids: list[UUID] = []
    effective_signals = signal_ids if signal_ids is not None else signals
    if effective_signals:
        for s in effective_signals:
            u = _safe_uuid(s)
            if u and u not in target_signal_ids:
                target_signal_ids.append(u)

    if (not target_signal_ids) and (design_id or dataset_id or dataset_name):
        params: dict[str, Any] = {"tenant_id": tenant_id}
        clauses = ["fb.tenant_id = :tenant_id", "fb.signal_id IS NOT NULL"]
        d_id = _safe_uuid(design_id)
        if d_id:
            clauses.append("ds.design_id = :design_id")
            params["design_id"] = d_id
        ds_id = _safe_uuid(dataset_id)
        if ds_id:
            clauses.append("fb.dataset_id = :dataset_id")
            params["dataset_id"] = ds_id
        if dataset_name:
            clauses.append("(ds.dataset_key = :ds_name OR ds.display_name = :ds_name)")
            params["ds_name"] = dataset_name
        where_sql = " AND ".join(clauses)
        bound_rows = await fetch_all(
            session,
            f"""
            SELECT DISTINCT fb.signal_id
            FROM storage_field_bindings fb
            JOIN storage_datasets ds ON ds.id = fb.dataset_id
            WHERE {where_sql}
            """,
            params,
        )
        target_signal_ids = [as_uuid(r["signal_id"]) for r in bound_rows]

    # Active epoch
    epoch_row = await fetch_one(
        session,
        "SELECT active_epoch FROM telemetry_generations WHERE tenant_id = :tenant_id",
        {"tenant_id": tenant_id},
    )
    active_epoch = int(epoch_row["active_epoch"]) if epoch_row and epoch_row.get("active_epoch") is not None else 1

    id_filter = ""
    query_params: dict[str, Any] = {"tenant_id": tenant_id, "epoch": active_epoch}
    if target_signal_ids:
        id_filter = "AND s.id = ANY(:sig_ids)"
        query_params["sig_ids"] = target_signal_ids

    rows = await fetch_all(
        session,
        f"""
        SELECT s.id AS signal_id, s.key, s.unit, s.data_type, s.status AS signal_status,
               s.expected_interval_ms,
               r.id AS resource_id, r.name AS resource_name,
               l.value_json, l.quality, l.reason_code, l.source_time,
               l.received_time, l.last_acquired_at, l.last_value_changed_at,
               l.data_epoch, l.source_sequence, l.event_uid,
               c.health AS connection_health, c.status AS connection_status,
               c.connection_id, c.job_interval_ms
        FROM signal_definitions s
        LEFT JOIN resources r ON r.id = s.resource_id
        LEFT JOIN latest_signal_state l ON l.signal_id = s.id AND l.tenant_id = s.tenant_id
        LEFT JOIN LATERAL (
            SELECT c.health, c.status, c.id AS connection_id, j.interval_ms AS job_interval_ms
            FROM signal_bindings b
            JOIN source_fields f ON f.id = b.source_field_id
            LEFT JOIN acquisition_jobs j ON j.id = f.acquisition_job_id
            LEFT JOIN connections c ON c.id = j.connection_id
            WHERE b.signal_id = s.id AND b.valid_to IS NULL
            ORDER BY b.enabled DESC, b.valid_from DESC
            LIMIT 1
        ) c ON TRUE
        WHERE s.tenant_id = :tenant_id AND s.status = 'ACTIVE'
          {id_filter}
        ORDER BY s.key ASC
        LIMIT 500
        """,
        query_params,
    )

    items: list[dict[str, Any]] = []
    now = utcnow()

    for r in rows:
        row_epoch = int(r.get("data_epoch") or 1)
        is_fresh_epoch = row_epoch >= active_epoch

        val_obj = _safe_json_dict(r.get("value_json")) if r.get("value_json") else None
        raw_val = val_obj.get("v") if val_obj else None
        raw_qual = str(r.get("quality") or "NO_DATA").upper() if is_fresh_epoch else "NO_DATA"
        reason = str(r["reason_code"]) if (r.get("reason_code") and is_fresh_epoch) else None

        last_acq = r.get("last_acquired_at") or r.get("received_time")
        if not is_fresh_epoch:
            last_acq = None
            raw_val = None

        # Compute 4 dimensions of health
        src_health = str(r.get("source_health") or ("ONLINE" if raw_qual == "GOOD" else ("DEGRADED" if raw_qual in {"UNCERTAIN", "STALE"} else "UNKNOWN"))).upper()
        conn_health = str(r.get("connection_health") or "CONNECTED").upper()
        broker_health = str(r.get("broker_health") or "HEALTHY").upper()
        storage_health = str(r.get("storage_health") or "HEALTHY").upper()

        sig_key = str(r.get("key") or r.get("signal_key") or "")
        # Server verdict (R2-E C1): additive; ``quality`` stays the stored raw quality.
        verdict = freshness_service().evaluate(
            signal_id=r.get("signal_id") or r.get("id"),
            has_observation=last_acq is not None,
            raw_quality=raw_qual if last_acq is not None else None,
            raw_value=raw_val,
            last_acquired_at=last_acq,
            expected_interval_ms=r.get("expected_interval_ms"),
            job_interval_ms=r.get("job_interval_ms"),
            connection_id=r.get("connection_id"),
            connection_health=r.get("connection_health"),
            raw_reason_code=reason,
            connection_paused=str(r.get("connection_status") or "") == "PAUSED",
            now=now,
        )
        items.append(
            {
                "signal_id": str(r.get("signal_id") or r.get("id")),
                "key": sig_key,
                "display_name": str(r.get("display_name") or sig_key),
                "resource_id": str(r["resource_id"]) if r.get("resource_id") else None,
                "resource_name": str(r.get("resource_name") or ""),
                "value": raw_val,
                "value_type": str(r.get("data_type") or "float64"),
                "unit": r.get("unit"),
                "quality": raw_qual,
                "reason_code": reason,
                "source_time": iso_ms(r["source_time"]) if (r.get("source_time") and is_fresh_epoch) else None,
                "last_acquired_at": iso_ms(last_acq) if last_acq else None,
                "last_value_changed_at": iso_ms(r["last_value_changed_at"]) if (r.get("last_value_changed_at") and is_fresh_epoch) else None,
                "data_epoch": row_epoch,
                "source_health": src_health,
                "connection_health": conn_health,
                "broker_health": broker_health,
                "storage_health": storage_health,
                "effective_status": verdict.effective_status,
                "freshness": verdict.freshness,
                "stale_after_ms": verdict.stale_after_ms,
            }
        )

    return {"items": items, "active_epoch": active_epoch}


# ==============================================================================
# S12 Historian Multi-Series Query & Aggregation
# ==============================================================================


def _build_sql_preview(
    tenant_id: UUID,
    signal_ids: Sequence[str],
    dataset_key: str | None,
    mode: str,
    time_axis: str,
    start_iso: str,
    end_iso: str,
    quality_filter: str | None,
    bucket_ms: int | None,
    agg: str | None,
    limit: int,
) -> str:
    db = tenant_td_database(tenant_id)
    time_col = "`source_time`" if time_axis == "source_time" else "`ts`"
    table_target = (
        f"`{db}`.`md_{re.sub(r'[^A-Za-z0-9_]', '_', dataset_key)}`"
        if mode == "recorded" and dataset_key
        else f"`{db}`.`op_float64`"
    )

    sig_clause = ""
    if signal_ids:
        sample_ids = [f"'{s[:8]}...'" for s in signal_ids[:4]]
        sig_clause = f" AND `signal_id` IN ({', '.join(sample_ids)})"

    qual_clause = f" AND `raw_quality` = '{quality_filter}'" if quality_filter and quality_filter != "ALL" else ""

    if bucket_ms and bucket_ms > 0 and agg:
        fn_sql = agg.upper()
        return (
            f"-- Read-only TDengine Parameterized Query Preview ({mode.upper()})\n"
            f"SELECT _WSTART AS `bucket_ts`, `signal_id`, {fn_sql}(`val`) AS `{agg}_val`, COUNT(`val`) AS `samples`\n"
            f"FROM {table_target}\n"
            f"WHERE {time_col} >= '{start_iso}' AND {time_col} < '{end_iso}'\n"
            f"  AND `data_epoch` >= :active_epoch{sig_clause}{qual_clause}\n"
            f"PARTITION BY `signal_id` INTERVAL({bucket_ms}a) FILL(NONE)\n"
            f"ORDER BY `bucket_ts` ASC LIMIT {limit};"
        )

    return (
        f"-- Read-only TDengine Parameterized Query Preview ({mode.upper()})\n"
        f"SELECT `ts`, `val`, `acquired_at`, `source_time`, `raw_quality`, `reason_code`, `event_uid`, `record_kind`, `data_epoch`\n"
        f"FROM {table_target}\n"
        f"WHERE {time_col} >= '{start_iso}' AND {time_col} < '{end_iso}'\n"
        f"  AND `data_epoch` >= :active_epoch{sig_clause}{qual_clause}\n"
        f"ORDER BY {time_col} ASC LIMIT {limit};"
    )


MAX_CHART_POINTS = MAX_SERIES * MAX_ROWS
MAX_CHART_BYTES = 32 * MAX_BYTES
DEFAULT_MAX_POINTS = 1500


def _collect_sources(payload: Mapping[str, Any]) -> list[HSRC.SeriesSource]:
    """Every requested series: ``sources`` (objects or tokens), ``signal_ids``/``signals``/``signal_id``,
    ``source_id`` (+ ``kind``). Duplicates are removed, order is kept."""
    tokens: list[Any] = []
    raw_sources = payload.get("sources")
    if isinstance(raw_sources, str):
        raw_sources = [t for t in raw_sources.split(",") if t.strip()]
    tokens.extend(raw_sources or [])
    for key in ("signal_ids", "signals"):
        val = payload.get(key)
        if isinstance(val, str):
            val = [t for t in val.split(",") if t.strip()]
        tokens.extend(val or [])
    for key in ("signal_id", "source_id"):
        if payload.get(key):
            tokens.append({"kind": payload.get("kind") or payload.get("source_kind"), "id": payload[key]}
                          if key == "source_id" else payload[key])
    out: list[HSRC.SeriesSource] = []
    seen: set[str] = set()
    for tok in tokens:
        src = HSRC.parse_source_token(tok)
        if src is not None and src.key not in seen:
            seen.add(src.key)
            out.append(src)
    return out


async def _enrich_sources(session: AsyncSession, tenant_id: UUID, sources: list[HSRC.SeriesSource]) -> None:
    sig_ids = [s.signal_id for s in sources if s.signal_id]
    if sig_ids:
        rows = await fetch_all(
            session,
            """
            SELECT s.id, s.key, s.display_name, s.unit, s.data_type, s.expected_interval_ms,
                   r.id AS resource_id, r.code AS resource_code, r.name AS resource_name,
                   nb.connection_id, nb.job_interval_ms
            FROM signal_definitions s LEFT JOIN resources r ON r.id = s.resource_id
            LEFT JOIN LATERAL (
                SELECT j.connection_id, j.interval_ms AS job_interval_ms
                FROM signal_bindings b
                JOIN source_fields f ON f.id = b.source_field_id
                JOIN acquisition_jobs j ON j.id = f.acquisition_job_id
                WHERE b.signal_id = s.id AND b.valid_to IS NULL
                ORDER BY b.enabled DESC, b.valid_from DESC
                LIMIT 1
            ) nb ON TRUE
            WHERE s.tenant_id = :tenant_id AND s.id = ANY(:ids)
            """,
            {"tenant_id": tenant_id, "ids": sig_ids},
        )
        meta = {as_uuid(r["id"]): r for r in rows}
        for src in sources:
            m = meta.get(src.signal_id) if src.signal_id else None
            if src.kind == "signal":
                if m is None:
                    src.notes.append("Signal not found in this tenant.")
                    continue
                src.value_type = str(m.get("data_type") or "float64")
                src.unit = m.get("unit")
                src.expected_interval_ms = int(m.get("expected_interval_ms") or 0) or None
                # Threshold evidence for the gap / quality segments: the job interval is the fallback
                # of the signal interval (R2-E C1 / CT-10; was a fixed 1000 ms).
                freshness_service().evidence.note_signal(
                    src.signal_id, m.get("connection_id"), src.expected_interval_ms or m.get("job_interval_ms")
                )
                src.resource_id = str(m["resource_id"]) if m.get("resource_id") else None
                src.resource_name = m.get("resource_name")
                resource_label = m.get("resource_code") or src.resource_name
                src.label = f"{resource_label} \u00b7 {m['key']}" if resource_label else str(m["key"])
    model_ids = [s.model_id for s in sources if s.model_id]
    if model_ids:
        rows = await fetch_all(
            session,
            """
            SELECT m.id, m.display_name, m.spec_json, m.version, r.id AS resource_id, r.name AS resource_name
            FROM output_groups m LEFT JOIN resources r ON r.id = m.resource_id
            WHERE m.tenant_id = :tenant_id AND m.id = ANY(:ids)
            """,
            {"tenant_id": tenant_id, "ids": model_ids},
        )
        models = {as_uuid(r["id"]): r for r in rows}
        bindings = await SB.bound_model_fields(session, tenant_id)
        for src in sources:
            if src.kind != "model_field":
                continue
            m = models.get(src.model_id)
            if m is None:
                src.notes.append("Data Model not found in this tenant.")
                continue
            leaves = {leaf["path"]: leaf for leaf in SB.model_leaf_fields(m.get("spec_json"), include_generated=True)}
            leaf = leaves.get(src.field_path or "")
            src.value_type = leaf["data_type"] if leaf else None
            src.unit = leaf.get("unit") if leaf else None
            src.resource_id = str(m["resource_id"]) if m.get("resource_id") else None
            src.resource_name = m.get("resource_name")
            src.label = f"{m['display_name']} \u00b7 {src.field_path}"
            owner = bindings.get((str(src.model_id), src.field_path or ""))
            if owner:
                src.database, src.table, src.column = owner["database"], owner["subtable"], owner["column"]
            else:
                src.snapshot_group = src.model_id
                src.model_revision = m.get("version")
    for src in sources:
        if src.kind == "subtable" and src.database and src.table:
            reg = await fetch_one(
                session,
                "SELECT display_name FROM storage_objects WHERE tenant_id = :tenant_id AND physical_db = :db "
                "AND physical_name = :name AND status <> 'PURGED' LIMIT 1",
                {"tenant_id": tenant_id, "db": src.database, "name": src.table},
            )
            src.label = (reg or {}).get("display_name") or src.table


async def _tenant_owns_database(session: AsyncSession, tenant_id: UUID, db: str) -> bool:
    if db == tenant_td_database(tenant_id):
        return True
    row = await fetch_one(
        session,
        "SELECT 1 FROM storage_objects WHERE tenant_id = :tenant_id AND physical_db = :db AND status <> 'PURGED' LIMIT 1",
        {"tenant_id": tenant_id, "db": db},
    )
    return bool(row)


_iso = HSRC.sample_timestamp


def _point(src: HSRC.SeriesSource, ts: datetime, value: Any, quality: str | None, record_kind: str,
           extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compact point: series-level facts (key, label, unit, type) live on the series, not on every
    point (D1: the old shape was ~400 bytes/point and was repeated 4x in the response)."""
    pt: dict[str, Any] = {"ts": _iso(ts), "value": value, "quality": quality, "record_kind": record_kind}
    if extra:
        for k, v in extra.items():
            if v is not None and v is not False:
                pt[k] = v
    return pt


_SERIES_CURSOR = "series-v1:"


def _cursor_for_series(sources: list[HSRC.SeriesSource], cursor: str | None) -> dict[str, str | None]:
    """An exhausted source remains exhausted when another series still has rows."""
    keys = {source.key for source in sources}
    if not cursor or (len(keys) == 1 and not cursor.startswith(_SERIES_CURSOR)):
        return dict.fromkeys(keys, cursor)
    if cursor.startswith(_SERIES_CURSOR):
        try:
            positions = json.loads(cursor[len(_SERIES_CURSOR):])
        except (ValueError, RecursionError):
            positions = None
        if (isinstance(positions, dict) and set(positions) == keys and any(positions.values())
                and all(v is None or (isinstance(v, str) and v) for v in positions.values())):
            return positions
    raise AppError(422, "INVALID_CURSOR", "Use the cursor returned for the same set of series.")


def _next_query_cursor(series: list[dict[str, Any]]) -> str | None:
    if len(series) == 1:
        return series[0].get("next_cursor")
    positions = {sr["series_key"]: sr.get("next_cursor") for sr in series}
    if not any(positions.values()):
        return None
    return _SERIES_CURSOR + json.dumps(positions, separators=(",", ":"))


def _raw_position(cursor: str | None, start: datetime, end: datetime, composite: str | None) -> tuple[datetime | None, int]:
    """A plain ISO cursor resumes after a timestamp. At a composite-key boundary, retain
    the number of rows already consumed at that timestamp in deterministic key order."""
    if not cursor:
        return None, 0
    iso, sep, count = cursor.partition("#")
    after = HSRC._utc(iso)
    if after is None or after < start or after >= end:
        raise AppError(422, "INVALID_CURSOR", "Use a raw cursor within the same time window.")
    if not sep:
        return after, 0
    if not composite or not re.fullmatch(r"[1-9][0-9]{0,8}", count):
        raise AppError(422, "INVALID_CURSOR", "Use the returned cursor for this table.")
    return after, int(count)


async def _read_table_series(
    reader: HSRC.TableSeriesReader,
    src: HSRC.SeriesSource,
    *,
    db: str,
    table: str,
    value_col: str | None,
    start_dt: datetime,
    end_dt: datetime,
    epoch: int,
    resolution: str,
    max_points: int,
    cursor: str | None,
    bucket_ms: int | None,
    record_kind: str,
    schema: list[tuple[str, str, str]] | None = None,
    include_total: bool = True,
) -> dict[str, Any]:
    """One series. Usually ONE TDengine round trip:

    * ``bucket`` or a window that clearly holds more than ``max_points`` samples (expected interval
      known) -> INTERVAL buckets directly (avg/min/max/count/last), ``total`` = sum of counts;
    * otherwise the newest ``max_points + 1`` rows; ``<= max_points`` -> complete raw series;
      more -> numeric: buckets (2nd query); text: the most recent ``max_points`` rows + COUNT.
    """
    schema = schema or await reader.schema(db, table)
    if not schema:
        return {"points": [], "total": 0, "status": "NO_TABLE"}
    names = [c[0] for c in schema]
    types = {c[0]: c[1] for c in schema}
    ts_col = names[0]
    if value_col is not None and value_col not in types:
        return {"points": [], "total": 0, "status": "NO_VALUE_COLUMN"}
    if value_col is None:
        value_col = next(
            (n for n, t, note in schema[1:] if "COMPOSITE" not in note and n not in _WRITER_COLUMNS and n != "val"),
            "val" if "val" in types else None,
        )
    if value_col is None:
        return {"points": [], "total": 0, "status": "NO_VALUE_COLUMN"}
    quality_col = "quality" if "quality" in types else ("raw_quality" if "raw_quality" in types else None)
    source_time_col = next((c for c in HSRC.SOURCE_TIME_COLUMNS if c in types and c != ts_col), None)
    epoch_col = "data_epoch" in types
    base = types[value_col]
    numeric = base in HSRC.NUMERIC_TYPES
    meta: dict[str, Any] = {"column": value_col, "column_type": base, "downsampled": False,
                            "truncated": False, "bucket_ms": None, "next_cursor": None}
    if numeric:
        # Raw and auto use the same sample eligibility as TableSeriesReader.buckets.
        meta["endpoint_policy"] = "numeric_contributors" if quality_col else "non_null"

    async def as_buckets() -> dict[str, Any]:
        bms = bucket_ms or HSRC.choose_bucket_ms(start_dt, end_dt, max_points)
        rows = await reader.buckets(db, table, ts_col, value_col, quality_col, start_dt, end_dt, epoch_col, epoch, bms)
        # A partial leading window begins before the requested range. Keep its samples on the chart.
        times = [max(r["ts"], start_dt) for r in rows]
        meta.update(downsampled=True, bucket_ms=bms, total=sum(r["count"] for r in rows), times=times)
        meta["points"] = [
            _point(src, ts, r["avg"], None, "AGGREGATE", {
                "min": r["min"], "max": r["max"], "count": r["count"],
                "first": r.get("first"), "last": r.get("last"),
                "first_quality": r.get("first_quality"), "last_quality": r.get("last_quality"),
                "first_ts": _iso(r["first_ts"]) if r.get("first_ts") else None,
                "last_ts": _iso(r["last_ts"]) if r.get("last_ts") else None,
            })
            for ts, r in zip(times, rows, strict=True)
        ]
        return meta

    def as_raw(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if epoch_col:
            meta["data_epoch"] = epoch
        meta["times"] = [r["ts"] for r in rows]  # kept as datetimes for gap stats / quality segments
        return [_point(src, r["ts"], HSRC.decode_value(r["value"], base),
                       (str(r["quality"]).upper() if r.get("quality") else None), record_kind,
                       {"source_time": _iso(r["source_time"]) if r.get("source_time") else None,
                        "event_uid": r.get("event_uid"), "data_epoch": r.get("data_epoch")}) for r in rows]

    if numeric and resolution == "bucket":
        return await as_buckets()
    composite = next((name for name, _, note in schema[1:] if "COMPOSITE" in note), None)
    if resolution == "raw":
        after, at_offset = _raw_position(cursor, start_dt, end_dt, composite)
        rows = await reader.raw(db, table, ts_col, value_col, quality_col, start_dt, end_dt, epoch_col, epoch,
                                max_points + 1, after=after, source_time_col=source_time_col,
                                composite=composite, at_offset=at_offset, event_uid_col="event_uid" in types)
        page = rows[:max_points]
        meta["points"] = as_raw(page)
        if len(rows) > max_points:
            last = page[-1]["ts"]
            position = _iso(last)
            if rows[max_points]["ts"] == last:
                if not composite:
                    raise AppError(422, "AMBIGUOUS_CURSOR", "Cannot page identical timestamps without a secondary key.")
                consumed = sum(r["ts"] == last for r in page) + (at_offset if after == last else 0)
                position += f"#{consumed}"
            meta["next_cursor"] = position
        if include_total and (meta["next_cursor"] or cursor):
            meta["total"] = await reader.count(db, table, ts_col, value_col, start_dt, end_dt, epoch_col, epoch)
        else:
            meta["total"] = len(page)
        return meta
    span_ms = (end_dt - start_dt).total_seconds() * 1000.0
    if numeric and src.expected_interval_ms and span_ms / max(1, src.expected_interval_ms) > 2 * max_points:
        return await as_buckets()
    rows = await reader.raw(db, table, ts_col, value_col, quality_col, start_dt, end_dt, epoch_col, epoch,
                            max_points + 1, newest_first=True, source_time_col=source_time_col,
                            **({"composite": composite, "event_uid_col": True} if composite == "op_key" else {}))
    if len(rows) <= max_points:
        meta.update(points=as_raw(rows), total=len(rows))
        return meta
    if numeric:
        return await as_buckets()
    meta.update(points=as_raw(rows[-max_points:]), truncated=True,
                total=await reader.count(db, table, ts_col, value_col, start_dt, end_dt, epoch_col, epoch))
    return meta


_WRITER_COLUMNS = frozenset({
    "event_key", "source_timestamp", "publish_timestamp", "field_source_timestamp", "quality",
    "quality_reason", "is_null", "model_ref", "model_field_path", "model_revision", "data_epoch",
    "source_event_uid", "time_basis", "acquired_at", "source_time", "raw_quality", "reason_code",
    "origin", "unit", "event_uid", "config_rev", "record_kind",
})
#: Concurrent TDengine reads per request (the client pool has 4 workers shared with the API process).
TD_PARALLEL = 4


async def _authorize_subtable(session: AsyncSession, tenant_id: UUID, src: HSRC.SeriesSource) -> set[str]:
    """Only canonical sources may address internal replica storage, never a raw model body."""
    if (is_replica_subtable(src.table) or src.table.lower() in REPLICA_STABLES.values()
            or not await _tenant_owns_database(session, tenant_id, src.database)):
        raise AppError(404, "NOT_FOUND", "Recorded table not found.")
    bindings = await fetch_all(session, """
        SELECT b.canonical_source_id, b.target_column, b.physical_subtable FROM storage_bindings b
        WHERE b.tenant_id=:tid AND lower(b.physical_db)=lower(:db)
          AND b.policy_config_json->>'source_origin'='REPLICA'
          AND (CAST(:column AS text) IS NULL OR lower(b.target_column)=lower(:column))
          AND (lower(b.physical_subtable)=lower(:sub) OR EXISTS (
              SELECT 1 FROM storage_objects o
              WHERE o.tenant_id=b.tenant_id AND o.physical_db=b.physical_db AND o.object_type='subtable'
                AND o.physical_name=b.physical_subtable AND lower(o.parent_name)=lower(:sub)
          ))
    """, {"tid": tenant_id, "db": src.database, "sub": src.table, "column": src.column})
    refs = {row["canonical_source_id"] for row in bindings}
    if refs:
        allowed = await SB.replica_recorded_targets(session, tenant_id, list(refs))
        for row in bindings:
            if not any(t["database"] == src.database and t["subtable"] == row.get("physical_subtable", src.table) and t["column"] == row["target_column"]
                       for t in allowed.get(row["canonical_source_id"], [])):
                raise AppError(404, "NOT_FOUND", "Recorded mirror source is no longer shared.")
    return refs


async def query_historian(
    session: AsyncSession,
    tenant_id: UUID,
    payload: Mapping[str, Any],
    *,
    history_provider: TDengineHistoryRepository | None = None,
    _export_refs: set[str] | None = None,
) -> dict[str, Any]:
    """Multi-series Historian query over signals, Data Model fields and user subtables.

    Flow (D1): resolve sources, epoch and permissions, then verify each local snapshot ring against
    the committed evaluations. Remaining TDengine reads run concurrently (bounded by ``TD_PARALLEL``),
    one round trip per series in the common case, long ranges aggregated by TDengine (INTERVAL).
    Points are compact (``ts, value, quality, record_kind`` + bucket/lineage extras when present) and the
    response carries them once, in ``series_list``. Recorded mode requires stored rows. Operational history may
    use the labelled PostgreSQL fallback when configured.
    """
    payload_dict = dict(payload)
    sources = _collect_sources(payload_dict)
    if len(sources) > MAX_SERIES:
        raise AppError(422, "TOO_MANY_SERIES", f"At most {MAX_SERIES} series per query.")
    mode = str(payload_dict.get("mode") or "operational").lower()
    if mode not in {"operational", "recorded", "reconstructed"}:
        mode = "operational"
    start_val = payload_dict.get("start") or payload_dict.get("from_ts") or payload_dict.get("from")
    end_val = payload_dict.get("end") or payload_dict.get("to_ts") or payload_dict.get("to")
    start_dt, end_dt = _parse_time_bounds(start_val, end_val, payload_dict.get("range"))
    if end_dt - start_dt > timedelta(days=366):
        raise AppError(422, "RANGE", "The Historian window is limited to 366 days.")
    # Exports use the same bounded pages. No request property can raise the limit.
    try:
        requested = int(payload_dict.get("max_points") or payload_dict.get("limit") or DEFAULT_MAX_POINTS)
        bucket_ms = int(payload_dict["bucket_ms"]) if payload_dict.get("bucket_ms") is not None else None
    except (ValueError, TypeError, OverflowError) as exc:
        raise AppError(422, "HISTORY_LIMIT", "Use integer values for max_points and bucket_ms.") from exc
    max_points = min(max(requested, 1), MAX_ROWS)
    cursor = str(payload_dict.get("cursor")) if payload_dict.get("cursor") else None
    if bucket_ms is not None and not 1000 <= bucket_ms <= 86_400_000:
        raise AppError(422, "BUCKET", "Bucket must be between 1 second and 1 day.")
    try:
        compare_ms = HSRC.parse_offset_ms(payload_dict.get("compare_offset"))
    except ValueError as exc:
        raise AppError(422, "INVALID_COMPARE_OFFSET", str(exc)) from exc
    resolution = str(payload_dict.get("resolution") or ("bucket" if bucket_ms else "auto")).lower()
    if resolution not in {"auto", "raw", "bucket"}:
        resolution = "auto"
    quality_filter = payload_dict.get("quality_filter") or payload_dict.get("quality")
    # Buckets have no per-sample quality. Read the same bounded raw pages for
    # every source, including managed tables and both comparison windows.
    filtered = str(quality_filter or "ALL").upper() != "ALL"
    if filtered:
        resolution, bucket_ms = "raw", None
    positions = _cursor_for_series(sources, cursor)
    if cursor:
        if compare_ms or resolution == "bucket":
            raise AppError(422, "INVALID_CURSOR", "Page the raw series of each comparison window separately.")
        resolution = "raw"

    # A comparison consumes a second independent set of intervals. Never
    # discard the trailing part of a bucketed series to make it fit.
    if _export_refs is None:
        per_series = min(MAX_ROWS, MAX_CHART_POINTS // (max(1, len(sources)) * (2 if compare_ms else 1)))
        if resolution != "raw" and bucket_ms is not None:
            HSRC.check_buckets(start_dt, end_dt, bucket_ms, limit=per_series)
            if compare_ms:
                shift = timedelta(milliseconds=compare_ms)
                HSRC.check_buckets(start_dt - shift, end_dt - shift, bucket_ms, limit=per_series)
        if max_points > per_series:
            raise AppError(422, "HISTORY_TOO_LARGE",
                           f"This comparison supports max_points={per_series}. Choose fewer series or lower max_points.")

    # ---- PostgreSQL phase (one session, sequential)
    await _enrich_sources(session, tenant_id, sources)
    replica_meta = await enrich_replica_historian_sources(session, tenant_id, sources)
    canonical = {src.key: (f"sig:{src.signal_id}" if src.kind == "signal" else f"mod:{src.model_id}:{src.field_path}")
                 for src in sources if src.key in replica_meta}
    if _export_refs is not None:
        _export_refs.update(canonical.values())
    recorded_targets = await SB.replica_recorded_targets(session, tenant_id, list(canonical.values())) if mode == "recorded" else {}
    center_targets = {key: recorded_targets.get(can, []) for key, can in canonical.items()}
    direct = await HR.direct_signal_targets(session, tenant_id, [
        src.signal_id for src in sources
        if src.kind == "signal" and src.signal_id and src.value_type and src.key not in replica_meta
    ]) if mode == "recorded" else {}
    for src in sources:
        if src.kind != "subtable" or not src.database or not src.table:
            continue
        refs = await _authorize_subtable(session, tenant_id, src)
        if _export_refs is not None:
            _export_refs.update(refs)
        src.subtable_units = await HR.subtable_column_units(session, tenant_id, src.database, src.table, src.column)
    active_epoch_num = await _active_epoch(session, tenant_id)
    provider = history_provider or get_history_provider()
    ctx = _SeriesContext(
        reader=HSRC.TableSeriesReader(provider.client) if provider is not None else None,
        tenant_id=tenant_id, tenant_db=tenant_td_database(tenant_id), epoch=active_epoch_num, mode=mode,
        resolution=resolution, max_points=max_points, cursor=None, bucket_ms=bucket_ms,
        exporting=_export_refs is not None,
    )
    # Session-bound series (PG fallback, designer recorded/reconstructed, or Edge replica) cannot run concurrently.
    session_bound: dict[str, dict[str, Any]] = {}
    managed_reads: dict[str, dict[str, Any]] = {}
    # One permission check for both windows and every series, isolated to this request.
    grants = await replica_grants(session, tenant_id, list({m["mapped_source_id"] for m in replica_meta.values()}))
    for window in [(start_dt, end_dt)] + ([(start_dt - timedelta(milliseconds=compare_ms),
                                            end_dt - timedelta(milliseconds=compare_ms))] if compare_ms else []):
        for src in sources:
            if cursor and positions[src.key] is None:
                session_bound[f"{src.key}|{window[0].isoformat()}"] = {
                    "points": [], "total": 0, "status": "NO_DATA", "notes": ["This series ended on an earlier page."],
                }
                continue
            if src.key in replica_meta:
                key = f"{src.key}|{window[0].isoformat()}"
                targets = center_targets.get(src.key, [])
                meta = replica_meta[src.key]
                grant = grants.get(meta["mapped_source_id"])
                if not grant or grant.origin != meta["origin_installation_id"] or not grant.allows(meta.get("field_path")):
                    raise AppError(404, "NOT_FOUND", "Recorded mirror source is no longer shared.")
                origin_history = bool(meta.get("capabilities", {}).get("historical"))
                if mode == "recorded" and targets and not origin_history:
                    if len(targets) != 1:
                        session_bound[key] = {"points": [], "total": 0, "notes": ["Choose a recorded table; multiple Center Managed targets exist."], "recorded_in": targets}
                    elif ctx.reader is None:
                        session_bound[key] = {"points": [], "total": 0, "status": "UNAVAILABLE", "recorded_in": targets}
                    else:
                        managed_reads[key] = targets[0]
                else:
                    after, at_offset = _raw_position(positions[src.key], window[0], window[1], "event_key")
                    if after is not None and not at_offset:
                        raise AppError(422, "INVALID_CURSOR", "Use the returned replica cursor.")
                    info = await query_replica_history(
                        session, tenant_id, src, meta, window[0], window[1], max_points,
                        after=after, at_offset=at_offset,
                        mode=mode, _request_grants=grants, bucket_ms=bucket_ms,
                        resolution=resolution,
                    )
                    if targets:
                        info['recorded_in'] = targets
                    session_bound[key] = info
            elif src.kind == "signal" and src.value_type and (provider is None or mode in ("recorded", "reconstructed")):
                key = f"{src.key}|{window[0].isoformat()}"
                local = direct.get(src.signal_id, [])
                if local and (len(local) > 1 or local[0]["has_legacy"]):
                    session_bound[key] = {
                        "points": [], "total": 0, "status": "NO_DATA", "fidelity": "managed_recorded",
                        "notes": ["Multiple Managed targets exist. Choose a specific recorded table."],
                    }
                    continue
                if provider is None and mode in ("recorded", "reconstructed"):
                    session_bound[key] = {
                        "points": [], "total": 0, "status": "UNAVAILABLE", "fidelity": "managed_recorded",
                        "notes": ["Stored and Reconstructed history require TDengine. No Raw values were substituted."],
                    }
                    continue
                if local:
                    managed_reads[key] = local[0]
                    continue
                if provider is None and not pg_fallback_enabled():
                    info = {"status": "NO_DATA", "points": [], "total": 0, "fidelity": "operational",
                            "notes": ["TDengine history is not configured and the PostgreSQL observations fallback is disabled."]}
                elif provider is None:
                    info = await _pg_signal_points(session, tenant_id, src, window[0], window[1], max_points,
                                                   positions[src.key])
                    info["fidelity"] = "postgres_fallback"
                    info["notes"] = ["TDengine history is not configured; showing PostgreSQL observations."]
                else:
                    info = await _legacy_mode_points(provider, session, tenant_id, src, window[0], window[1], mode,
                                                     max_points, positions[src.key], active_epoch_num,
                                                     exporting=_export_refs is not None)
                    info["fidelity"] = "managed_recorded" if mode == "recorded" else "reconstructed"
                session_bound[key] = info

    # ---- TDengine phase (concurrent, no session)
    sem = asyncio.Semaphore(TD_PARALLEL)

    async def one(src: HSRC.SeriesSource, w_start: datetime, w_end: datetime) -> dict[str, Any]:
        pre = session_bound.get(f"{src.key}|{w_start.isoformat()}")
        if pre is not None:
            return pre
        async with sem:
            target = managed_reads.get(f"{src.key}|{w_start.isoformat()}")
            if target is None:
                return await _series_info(replace(ctx, cursor=positions[src.key]), src, w_start, w_end)
            try:
                info = await _read_table_series(
                    ctx.reader, src, db=target["database"], table=target["subtable"], value_col=target["column"],
                    start_dt=w_start, end_dt=w_end, epoch=ctx.epoch, resolution=ctx.resolution,
                    max_points=ctx.max_points, cursor=positions[src.key], bucket_ms=ctx.bucket_ms, record_kind="MANAGED_RECORDED",
                    include_total=not ctx.exporting,
                )
            except TDEngineError:
                info = {"points": [], "total": 0, "status": "ERROR", "notes": ["Managed history query failed."]}
            if src.key not in replica_meta:
                info.update(fidelity="managed_recorded",
                            recorded_in=[{k: v for k, v in target.items() if k != "has_legacy"}])
                return info
            info.update(fidelity="managed_recorded", provenance={**replica_meta[src.key]["provenance"], "fidelity": "center_managed_latest"}, recorded_in=center_targets[src.key])
            info.setdefault("notes", []).append("Center Managed · recorded from received Latest, not every Edge sample.")
            return info

    windows = [(start_dt, end_dt)]
    if compare_ms:
        shift = timedelta(milliseconds=compare_ms)
        windows.append((start_dt - shift, end_dt - shift))
    if mode == "operational" and ctx.reader is not None:
        # Finish session-bound receipt reads before gathering independent TDengine queries.
        local = [src for src in sources if src.snapshot_group and src.value_type and src.key not in replica_meta]
        await _snapshot_windows(session, ctx, local, windows, session_bound)
    infos = await asyncio.gather(*[one(src, w0, w1) for (w0, w1) in windows for src in sources])
    main = [_series_result(src, infos[i], start_dt, end_dt, mode, quality_filter) for i, src in enumerate(sources)]
    if _export_refs is not None:
        # Account for raw samples before quality and field filters. This is
        # private to the synchronous export, not part of the chart response.
        for sr, info in zip(main, infos, strict=True):
            sr["_scanned"] = info.get("scanned", len(info.get("points", [])))
    elif mode == "recorded":
        await _add_recorded_in(session, tenant_id, sources, main)
    compare: dict[str, Any] | None = None
    if compare_ms:
        w0, w1 = windows[1]
        prev = [_series_result(src, infos[len(sources) + i], w0, w1, mode, quality_filter) for i, src in enumerate(sources)]
        shift = timedelta(milliseconds=compare_ms)
        for sr in prev:
            for pt in sr["points"]:
                moved = HSRC._utc(pt["ts"])
                if moved is not None:
                    pt["original_ts"] = pt["ts"]
                    pt["ts"] = _iso(moved + shift)
        compare = {"offset_ms": compare_ms, "start": _z(w0), "end": _z(w1),
                   "series_list": prev, "stats": [sr["stats"] for sr in prev]}

    return {
        "mode": mode,
        "start": _z(start_dt),
        "end": _z(end_dt),
        "compare": compare,
        "resolution": resolution,
        "bucket_ms": bucket_ms,
        "agg": "avg" if any(sr["downsampled"] for sr in main) else None,
        "max_points": max_points,
        "downsampled": any(sr["downsampled"] for sr in main),
        "history_available": provider is not None,
        # Per-series summary by key (no points; the points are only in series_list).
        "series": {sr["series_key"]: {k: v for k, v in sr.items() if k not in ("points", "quality_segments")} for sr in main},
        "series_list": main,
        "stats": [sr["stats"] for sr in main],
        "next_cursor": _next_query_cursor(main) if not compare_ms else None,
        "coverage_notes": [n for sr in main for n in sr["coverage_notes"]],
    }


async def _add_recorded_in(session: AsyncSession, tenant_id: UUID, sources: list[HSRC.SeriesSource],
                           results: list[dict[str, Any]]) -> None:
    """R2-17: a raw signal in Recorded mode has no managed rows of its own; when a recorded table stores
    it (directly or through the Data Model field that maps it), say where (``recorded_in`` tokens)."""
    empty = [(src, sr) for src, sr in zip(sources, results, strict=True)
             if src.kind == "signal" and src.signal_id is not None and not sr["points"]]
    if not empty:
        return
    where = await HR.recorded_for_signals(session, tenant_id, [str(src.signal_id) for src, _ in empty])
    for src, sr in empty:
        hits = where.get(str(src.signal_id).lower()) or []
        sr["recorded_in"] = sr.get("recorded_in") or hits
        if hits:
            sr["coverage_notes"].append(
                "This signal is recorded in " + ", ".join(h["label"] for h in hits[:3])
                + ("…" if len(hits) > 3 else "") + "; open that recorded table to see its rows.")


def _z(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


@dataclass
class _SeriesContext:
    reader: HSRC.TableSeriesReader | None
    tenant_id: UUID
    tenant_db: str
    epoch: int
    mode: str
    resolution: str
    max_points: int
    cursor: str | None
    bucket_ms: int | None
    exporting: bool = False


def _snapshot_info(
    src: HSRC.SeriesSource, records: list[ModelSnapshotRecord], start: datetime, end: datetime,
    verdicts: dict[datetime, dict[str, str]],
) -> dict[str, Any]:
    path = src.field_path or ""
    points = HSRC.snapshot_points(records, path, start, end)
    for point in points:
        # A field error is direct negative evidence, even if a contradictory receipt says GOOD.
        if point["quality"] is None:
            quality = verdicts.get(point["ts"], {}).get(path)
            point["quality"] = "BAD" if quality == "GOOD" and point["value"] is None else quality
    notes = [*src.notes, "This field is not recorded. Only the model's recent samples are kept "
             f"({len(records)} available); record it in Storage Management for full history."]
    if any(p["quality"] is None for p in points):
        notes.append("Unverified snapshots are excluded from the GOOD average.")
    return {"fidelity": "model_snapshots", "notes": notes, "total": len(points),
            "points": [_point(src, p["ts"], p["value"], p["quality"], "MODEL_SAMPLE") for p in points]}


async def _snapshot_verdicts(
    session: AsyncSession, ctx: _SeriesContext, sources: list[HSRC.SeriesSource],
    records: list[ModelSnapshotRecord],
) -> dict[datetime, dict[str, str]]:
    """Verify the retained bytes and each selected field against the committed evaluation."""
    model, revision = sources[0].model_id, sources[0].model_revision
    if not model or revision is None:
        return {}
    expected = {r.sampled_at: sha256(r.body.encode("utf-8")).digest() for r in records
                if r.group_id == model and r.data_epoch == ctx.epoch}
    if not expected:
        return {}
    paths = [s.field_path for s in sources if s.field_path]
    # Bound both dimensions (500 ring samples and the selected paths). The receipt primary
    # key is (tenant_id, model_id, sampled_at). Keep diagnostic details out of the response.
    rows = await fetch_all(session, """
        SELECT sampled_at, body_digest,
               ARRAY(SELECT field_outcomes -> p.path ->> 'quality'
                     FROM unnest(CAST(:paths AS text[])) WITH ORDINALITY p(path, n) ORDER BY p.n) AS qualities
          FROM integration_model_receipts
         WHERE tenant_id=:tenant AND model_id=:model AND evaluation_epoch=:epoch
           AND schema_revision=:revision AND sampled_at=ANY(CAST(:times AS timestamptz[]))
    """, {"tenant": ctx.tenant_id, "model": model, "epoch": ctx.epoch, "revision": revision,
          "times": list(expected), "paths": paths})
    known = {q.value for q in Quality}
    return {row["sampled_at"]: {path: q for path, q in zip(paths, row["qualities"], strict=True) if q in known}
            for row in rows if expected.get(row["sampled_at"]) == bytes(row["body_digest"])}


async def _snapshot_windows(
    session: AsyncSession, ctx: _SeriesContext, sources: list[HSRC.SeriesSource],
    windows: list[tuple[datetime, datetime]], results: dict[str, dict[str, Any]],
) -> None:
    """One bounded ring and one projected receipt query per model across all paths and windows."""
    groups: dict[UUID, list[HSRC.SeriesSource]] = {}
    for src in sources:
        if src.model_id and any(f"{src.key}|{start.isoformat()}" not in results for start, _ in windows):
            groups.setdefault(src.model_id, []).append(src)
    if not groups:
        return
    snap = get_model_snapshot_provider()
    for model, fields in groups.items():
        try:
            records = await snap.list_snapshots(ctx.tenant_id, model, limit=500, active_epoch=ctx.epoch) if snap else []
        except TDEngineError:
            for src in fields:
                for start, _ in windows:
                    results.setdefault(f"{src.key}|{start.isoformat()}", {
                        "points": [], "total": 0, "fidelity": "model_snapshots", "status": "ERROR",
                        "notes": ["Model snapshot history query failed."],
                    })
            continue
        records = [r for r in records if r.group_id == model and r.data_epoch == ctx.epoch]
        selected = [r for r in records if any(start <= r.sampled_at < end for start, end in windows)]
        verdicts = await _snapshot_verdicts(session, ctx, fields, selected)
        for src in fields:
            for start, end in windows:
                key = f"{src.key}|{start.isoformat()}"
                if key not in results:
                    results[key] = _snapshot_info(src, records, start, end, verdicts)


async def _series_info(ctx: _SeriesContext, src: HSRC.SeriesSource, start_dt: datetime, end_dt: datetime) -> dict[str, Any]:
    """TDengine read of one series in one window; never raises for data problems (status + note)."""
    info: dict[str, Any] = {"points": [], "total": 0, "notes": list(src.notes), "fidelity": "operational_full"}
    kw = dict(start_dt=start_dt, end_dt=end_dt, epoch=ctx.epoch, resolution=ctx.resolution,
              max_points=ctx.max_points, cursor=ctx.cursor, bucket_ms=ctx.bucket_ms, include_total=not ctx.exporting)
    try:
        if src.kind == "signal" and src.value_type and src.signal_id is not None:
            if ctx.reader is None:
                return {**info, "status": "UNAVAILABLE"}
            schema = HSRC.operational_schema(src.value_type)
            table = op_subtable_name(src.signal_id, src.value_type)
            client = getattr(ctx.reader, "client", None)
            if isinstance(client, op2.OfflineOperationalV2):
                if client.tenant_id != ctx.tenant_id or client.db != ctx.tenant_db:
                    raise op2.PilotError("TENANT_MISMATCH")
                table = op2.table_name(src.signal_id, src.value_type)
                schema.insert(1, ("op_key", "VARCHAR", "COMPOSITE KEY"))
            info.update(await _read_table_series(
                ctx.reader, src, db=ctx.tenant_db, table=table, value_col="val",
                record_kind="RAW_OPERATIONAL", schema=schema, **kw))
        elif src.kind == "model_field" and src.model_id:
            if not src.value_type:
                return {**info, "status": "NO_DATA"}
            if ctx.mode in ("recorded", "reconstructed") and not (src.table and src.database):
                info["notes"].append("No Managed recording for this field. Switch to Raw for recent model snapshots.")
                return {**info, "status": "UNAVAILABLE" if ctx.mode == "reconstructed" else "NO_DATA",
                        "fidelity": "not_recorded" if ctx.mode == "reconstructed" else "managed_recorded",
                        "effective_mode": None}
            if ctx.reader is None:
                info["notes"].append("TDengine history is not configured.")
                return {**info, "status": "UNAVAILABLE"}
            if src.table and src.database:
                info["fidelity"] = "managed_recorded"
                info["notes"].append(f"Recorded in {src.database}.{src.table} ({src.column}) according to its recording policy.")
                info.update(await _read_table_series(ctx.reader, src, db=src.database, table=src.table,
                                                     value_col=src.column, record_kind="MANAGED_RECORDED", **kw))
            else:
                # Direct callers without an evaluation session cannot attest positive quality.
                snap = get_model_snapshot_provider()
                records = await snap.list_snapshots(ctx.tenant_id, src.model_id, limit=500, active_epoch=ctx.epoch) if snap else []
                return _snapshot_info(src, records, start_dt, end_dt, {})
        elif src.kind == "subtable" and src.database and src.table:
            info["fidelity"] = "managed_recorded"
            if ctx.reader is None:
                info["notes"].append("TDengine history is not configured.")
                return {**info, "status": "UNAVAILABLE"}
            info.update(await _read_table_series(ctx.reader, src, db=src.database, table=src.table,
                                                 value_col=src.column, record_kind="MANAGED_RECORDED", **kw))
        else:
            info["status"] = "NOT_FOUND"
    except TDEngineError as exc:
        low = str(exc).lower()
        if "not exist" in low or "0x2603" in low or "0x2662" in low:
            info.update(status="NO_DATA", points=[], total=0)
            info["notes"].append("No rows have been stored for this series yet.")
        else:
            info.update(status="ERROR", points=[], total=0)
            info["notes"].append(f"History query failed: {exc}")
            logger.warning("History query failed for %s: %s", src.key, exc)
    return info


_MAX_SAFE_INTEGER = 2**53 - 1
_POINT_VALUES = ("value", "first", "last", "min", "max")


def _unsafe_integer(value: Any) -> bool:
    return type(value) is int and abs(value) > _MAX_SAFE_INTEGER


def _average(values: list[int | float]) -> int | float | str | None:
    if not values:
        return None
    if any(_unsafe_integer(v) for v in values) and all(type(v) is int for v in values):
        with localcontext() as ctx:
            ctx.prec = 40
            mean = round(Decimal(sum(values)) / len(values), 6)
            if mean == mean.to_integral_value():
                return int(mean)
            return format(mean, "f").rstrip("0")
    return round(sum(values) / len(values), 6)


def _sample_endpoints(points: list[dict[str, Any]], policy: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Select boundary samples without dropping diagnostic readings from raw data or exports."""
    if not points:
        return {}, {}
    if policy == "selected_rows":
        return points[0], points[-1]

    def eligible(point: dict[str, Any]) -> bool:
        return point.get("value") is not None and (
            policy == "non_null" or str(point.get("quality") or "").upper() in ("GOOD", "UNCERTAIN")
        )

    first = next(filter(eligible, points), None)
    if first is None:
        return {}, {}
    return first, next(filter(eligible, reversed(points)))


def _series_result(src: HSRC.SeriesSource, info: dict[str, Any], start_dt: datetime, end_dt: datetime,
                   mode: str, quality_filter: Any) -> dict[str, Any]:
    status = info.get("status") or "OK"
    points = info.get("points", [])
    times = info.get("times")
    if times is None or len(times) != len(points):
        times = [HSRC._utc(p["ts"]) for p in points]
    # Keep unknown and filtered model samples as timeline boundaries. Otherwise an
    # earlier GOOD interval can paint over a sample whose receipt is missing.
    snapshot_boundaries = None
    if info.get("fidelity") == "model_snapshots":
        selected = str(quality_filter or "ALL").upper()
        snapshot_boundaries = []
        for t, point in zip(times, points, strict=True):
            if t is not None:
                quality = str(point.get("quality") or "").upper()
                snapshot_boundaries.append((t, quality if selected in ("ALL", quality) else ""))
    filtered = bool(quality_filter) and str(quality_filter).upper() != "ALL"
    if filtered:
        keep = [i for i, pt in enumerate(points) if str(pt.get("quality") or "").upper() == str(quality_filter).upper()]
        points, times = [points[i] for i in keep], [times[i] for i in keep]
    partial_filter = filtered and bool(info.get("next_cursor") or info.get("truncated"))
    if partial_filter and status in {"OK", "NO_DATA"}:
        status = "PARTIAL"
    elif status == "OK" and not points:
        status = "NO_DATA"
    downsampled = bool(info.get("downsampled"))
    verified: list[int | float] = []
    if downsampled:
        mins = [p["min"] for p in points if p.get("min") is not None]
        maxs = [p["max"] for p in points if p.get("max") is not None]
        cnt = sum(int(p.get("count") or 0) for p in points)
        wsum = sum(float(p["value"]) * int(p.get("count") or 0) for p in points if p.get("value") is not None)
        min_val, max_val = (min(mins) if mins else None), (max(maxs) if maxs else None)
        avg_val = round(wsum / cnt, 6) if cnt else None
        good_count, good_pct, count = None, None, cnt
    else:
        nums = [pt["value"] for pt in points if type(pt.get("value")) in (int, float) and math.isfinite(pt["value"])]
        verified = [pt["value"] for pt in points if str(pt.get("quality") or "").upper() == "GOOD"
                    and type(pt.get("value")) in (int, float) and math.isfinite(pt["value"])]
        min_val = min(nums) if nums else None
        max_val = max(nums) if nums else None
        avg_val = _average(nums)
        known = [pt for pt in points if pt.get("quality")]
        good_count = sum(1 for pt in known if str(pt["quality"]).upper() == "GOOD")
        good_pct = round(good_count / len(known) * 100.0, 1) if known else None
        count = len(points)
    if downsampled:
        gap_threshold = int(info.get("bucket_ms") or 0) or None
    elif src.kind == "signal" and mode == "operational":
        gap_threshold = freshness_service().stale_after_ms(src.signal_id, expected_interval_ms=src.expected_interval_ms)
    else:
        gap_threshold = None
    gaps = HSRC.gap_stats([t for t in times if t is not None], start_dt, end_dt, gap_threshold) if status != "ERROR" else {}
    total = info.get("total")
    label = src.label or src.key
    unit = src.unit
    value_type = src.value_type
    series_mode = mode
    if src.kind == "subtable":
        series_mode = "recorded"
        actual_column = info.get("column")
        unit = src.subtable_units.get(actual_column) if actual_column else None
        value_type = info.get("column_type")
        if actual_column or src.column:
            label = f"{label}.{actual_column or src.column}"
    # The chart value and timestamp of an aggregate identify its mean and window, never a sample.
    policy = info.get("endpoint_policy")
    if filtered or policy not in ("numeric_contributors", "non_null"):
        policy = "selected_rows"
    first, last = _sample_endpoints(points, "selected_rows" if downsampled else policy)
    stats = {
        "signal_id": src.key, "series_key": src.key, "key": label, "display_name": label,
        "unit": unit, "value_type": value_type, "min": min_val, "max": max_val, "avg": avg_val,
        "verified_numeric_count": len(verified) if not downsampled else None,
        "verified_avg": _average(verified),
        "endpoint_policy": policy,
        "first_quality": first.get("first_quality" if downsampled else "quality"),
        "last_quality": last.get("last_quality" if downsampled else "quality"),
        "last": last.get("last" if downsampled else "value"),
        "last_ts": last.get("last_ts" if downsampled else "ts"),
        "count": count, "total": total if total is not None else count, "good_count": good_count, "good_pct": good_pct,
        "fidelity": info.get("fidelity"), "first": first.get("first" if downsampled else "value"),
        "first_ts": first.get("first_ts" if downsampled else "ts"), "gap_count": gaps.get("gap_count"),
        "longest_gap_ms": gaps.get("longest_gap_ms"), "coverage_pct": gaps.get("coverage_pct"),
        "gap_threshold_ms": gap_threshold,
        "max_silence_ms": gaps.get("max_silence_ms") if not info.get("truncated") else None,
    }
    notes = list(info.get("notes") or [])
    if partial_filter:
        notes.append("Quality is filtered on this page of raw readings. Narrow the time range for complete statistics.")
    # Convert only at the JSON boundary, after computing numeric statistics. A string
    # such as a batch identifier "0012" must never become a number.
    limited = False
    for pt in points:
        for field in (_POINT_VALUES if downsampled else ("value",)):
            if _unsafe_integer(pt.get(field)):
                limited = True
                pt[field] = str(pt[field])
    if limited:
        for field, value in stats.items():
            if _unsafe_integer(value):
                stats[field] = str(value)
        notes.append("Large integer values use decimal strings. Use Records or a raw export for exact values.")
        if downsampled:
            notes.append("Bucket averages are floating-point estimates.")
    info.pop("times", None)
    effective_mode = info.get("effective_mode", "recorded" if info.get("fidelity") == "managed_recorded" else series_mode)
    if status == "UNAVAILABLE":
        effective_mode = None
    out = {
        "requested_mode": mode, "effective_mode": effective_mode,
        "integer_precision_limited": limited,
        "signal_id": src.key, "series_key": src.key, "source_kind": src.kind, "key": label,
        "display_name": label, "resource_id": src.resource_id, "resource_name": src.resource_name,
        "value_type": value_type, "unit": unit, "mode": series_mode, "fidelity": info.get("fidelity"),
        "status": status, "points": points, "total": total if total is not None else len(points),
        "downsampled": downsampled, "bucket_ms": info.get("bucket_ms"), "truncated": bool(info.get("truncated")),
        "next_cursor": info.get("next_cursor"), "column": info.get("column"), "stats": stats,
        "quality_segments": [] if downsampled else _build_quality_segments(
            snapshot_boundaries if snapshot_boundaries is not None else
            [(t, str(p.get("quality") or "").upper()) for t, p in zip(times, points, strict=False) if t is not None and p.get("quality")],
            start_dt, end_dt, timedelta(milliseconds=freshness_service().stale_after_ms(
                src.signal_id, expected_interval_ms=src.expected_interval_ms))),
        "coverage_notes": notes,
    }
    if "data_epoch" in info:
        out["data_epoch"] = info["data_epoch"]
    if "recorded_in" in info:
        out["recorded_in"] = info["recorded_in"]
    if "coverage" in info:
        out["coverage"] = info["coverage"]
    if "gap_ranges" in info:
        out["gap_ranges"] = info["gap_ranges"]
    if "provenance" in info:
        out["provenance"] = info["provenance"]
    return out


async def _pg_signal_points(session: AsyncSession, tenant_id: UUID, src: HSRC.SeriesSource,
                            start_dt: datetime, end_dt: datetime, max_points: int, cursor: str | None = None) -> dict[str, Any]:
    after, at_offset = _raw_position(cursor, start_dt, end_dt, "id")
    if after is not None and not at_offset:
        raise AppError(422, "INVALID_CURSOR", "Use the returned observation cursor.")
    obs_rows = await fetch_all(
        session,
        """
        SELECT id, event_uid, signal_id, received_time, event_time, source_time, value_json, value_type, unit, quality
        FROM observations
        WHERE tenant_id = :tenant_id AND signal_id = :signal_id
          AND event_time >= :start_dt AND event_time < :end_dt
        ORDER BY event_time ASC, id ASC
        LIMIT :lim OFFSET :at_offset
        """,
        {"tenant_id": tenant_id, "signal_id": src.signal_id, "start_dt": after or start_dt, "end_dt": end_dt,
         "lim": max_points + 1, "at_offset": at_offset},
    )
    pts = []
    page = obs_rows[:max_points]
    next_cursor = None
    if len(obs_rows) > max_points:
        last = page[-1]["event_time"]
        consumed = sum(o["event_time"] == last for o in page) + (at_offset if after == last else 0)
        next_cursor = f"{_iso(last)}#{consumed}"
    for o in page:
        ts = o.get("event_time") or o.get("received_time")
        if ts is None:
            continue
        v_val = _safe_json_dict(o.get("value_json")).get("v") if o.get("value_json") else None
        pts.append(_point(src, ts, v_val, str(o.get("quality") or "").upper() or None, "RAW_OPERATIONAL",
                          {"source_time": _iso(o["source_time"]) if o.get("source_time") else None,
                           "event_uid": o.get("event_uid")}))
    return {"points": pts, "total": len(pts), "truncated": bool(next_cursor), "next_cursor": next_cursor}


async def _legacy_mode_points(provider: TDengineHistoryRepository, session: AsyncSession, tenant_id: UUID,
                              src: HSRC.SeriesSource, start_dt: datetime, end_dt: datetime, mode: str,
                              max_points: int, cursor: str | None, epoch: int, *, exporting: bool = False) -> dict[str, Any]:
    """Recorded / reconstructed signal history (designer datasets), paged to ``max_points``.

    A recorded series can hold far more rows than one page (e.g. 1,500 rows covered only the first
    45 minutes of a 24 h window), so reading the window from its start made the Historian look as if
    the series had stopped a day ago. ``recorded`` therefore returns the **most recent**
    ``max_points`` stored rows and says so; ``reconstructed`` keeps the chronological walk because
    it needs an unbroken step-hold timeline from the window start.
    """
    pts: list[dict[str, Any]] = []
    notes: list[str] = []
    win_end = min(end_dt, start_dt + timedelta(days=31))
    if win_end < end_dt:
        if exporting:
            raise AppError(422, "RANGE", "Split this recorded export into windows of at most 31 days.")
        notes.append("Recorded/reconstructed views are limited to 31 days; showing the first 31 days.")
    if mode == "recorded" and not exporting:
        page = await provider.query_raw(
            tenant_id, signal_id=src.signal_id, start=start_dt, end=win_end, limit=max_points,
            mode=mode, session=session, value_type=src.value_type, active_epoch=epoch,  # type: ignore[arg-type]
            order="newest",
        )
        notes = list(dict.fromkeys([*notes, *page.coverage_notes]))
        # The repository adds its own "most recent" note when it trims the page; keep only the wording
        # below so the panel shows one clear sentence instead of two near-duplicates.
        truncated = bool(page.next_cursor) or any(n.startswith("Showing the most recent ") for n in notes)
        notes = [n for n in notes if not n.startswith("Showing the most recent ")]
        pts = [_point(src, p.event_time, p.value, p.quality, p.record_kind,
                      {"source_time": iso_ms(p.source_time) if p.source_time else None,
                       "reason_code": p.reason_code, "event_uid": p.event_uid, "virtual": p.virtual,
                       "data_epoch": p.data_epoch})
               for p in page.items]
        if truncated:
            notes.append(
                f"Showing the most recent {len(pts):,} stored rows of this window; "
                "narrow the range to read older rows."
            )
        return {"points": pts, "total": len(pts), "next_cursor": None, "notes": notes, "truncated": truncated}
    next_cursor = None
    visited = set()
    while len(pts) < max_points:
        if cursor in visited:
            raise AppError(409, "HISTORY_CHANGED", "History paging did not advance. Restart the query.")
        visited.add(cursor)
        page = await provider.query_raw(
            tenant_id, signal_id=src.signal_id, start=start_dt, end=win_end, limit=min(2000, max_points - len(pts)),
            cursor=cursor, mode=mode, session=session, value_type=src.value_type, active_epoch=epoch,  # type: ignore[arg-type]
        )
        notes = list(dict.fromkeys([*notes, *page.coverage_notes]))
        for p in page.items:
            pts.append(_point(src, p.event_time, p.value, p.quality, p.record_kind,
                              {"source_time": iso_ms(p.source_time) if p.source_time else None,
                               "reason_code": p.reason_code, "event_uid": p.event_uid, "virtual": p.virtual,
                               "data_epoch": p.data_epoch}))
        if not page.next_cursor:
            next_cursor = None
            break
        cursor = page.next_cursor
        next_cursor = page.next_cursor
    else:
        next_cursor = cursor
    return {"points": pts, "total": len(pts), "next_cursor": next_cursor if len(pts) >= max_points else None,
            "notes": notes}


def _build_quality_segments(
    points: list[dict[str, Any]] | list[tuple[datetime, str]],
    start_dt: datetime,
    end_dt: datetime,
    hold_delta: timedelta,
) -> list[dict[str, Any]]:
    """Quality timeline: consecutive points of the same quality form ONE segment; a silence longer
    than ``hold_delta`` after a GOOD/UNCERTAIN point becomes a STALE segment (was one segment per point)."""
    segments: list[dict[str, Any]] = []

    raw: list[list[Any]] = []  # [start, end, quality, reason] as datetimes; rendered once at the end

    def push(a: datetime, b: datetime, q: str, reason: str | None = None) -> None:
        if b <= a:
            return
        last = raw[-1] if raw else None
        if last and last[2] == q and last[1] == a and last[3] == reason:
            last[1] = b
        else:
            raw.append([a, b, q, reason])

    parsed = [p if isinstance(p, tuple) else (HSRC._utc(p["ts"]), str(p.get("quality") or "").upper()) for p in points]
    parsed = [(t, q) for t, q in parsed if t is not None]
    for i, (ts, qual) in enumerate(parsed):
        if not qual:
            continue
        nxt = parsed[i + 1][0] if i + 1 < len(parsed) else end_dt
        norm = "GOOD" if qual == "GOOD" else ("UNCERTAIN" if qual in {"UNCERTAIN", "WARN", "DELAYED"} else
                                              ("STALE" if qual in {"STALE", "PAUSED"} else "BAD"))
        held = min(nxt, ts + hold_delta) if norm in {"GOOD", "UNCERTAIN"} else nxt
        push(ts, held, norm)
        if held < nxt:
            push(held, nxt, "STALE", "STALE_GAP")
    segments.extend({"start": _iso(a), "end": _iso(b), "quality": q, "reason_code": r} for a, b, q, r in raw)
    return segments


# ==============================================================================
# S12 Historian Events Feed
# ==============================================================================


async def list_historian_events(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    signal_ids: Sequence[UUID | str] | None = None,
    signals: Sequence[UUID | str] | None = None,
    design_id: UUID | str | None = None,
    start: str | datetime | None = None,
    end: str | datetime | None = None,
    range_preset: str | None = None,
    types: Sequence[str] | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """Return chronological quality transitions, storage operations, and epoch reset markers."""
    start_dt, end_dt = _parse_time_bounds(start, end, range_preset)
    bounded_limit = min(max(int(limit), 1), 500)
    events: list[dict[str, Any]] = []
    effective_sig_ids = signal_ids if signal_ids is not None else signals

    # 1. Storage Operations
    op_clauses = ["tenant_id = :tenant_id", "requested_at >= :start_dt", "requested_at <= :end_dt"]
    op_params: dict[str, Any] = {"tenant_id": tenant_id, "start_dt": start_dt, "end_dt": end_dt}
    if design_id:
        d_id = _safe_uuid(design_id)
        if d_id:
            op_clauses.append("(target_id = :design_id OR step_state_json->>'design_id' = :did_str)")
            op_params["design_id"] = d_id
            op_params["did_str"] = str(d_id)

    op_rows = await fetch_all(
        session,
        f"""
        SELECT id, operation_type, target_type, target_id, status, requested_at, completed_at
        FROM storage_operations
        WHERE {' AND '.join(op_clauses)}
        ORDER BY requested_at DESC
        LIMIT :lim
        """,
        {**op_params, "lim": bounded_limit},
    )
    for r in op_rows:
        events.append(
            {
                "id": str(r["id"]),
                "ts": iso_ms(r["requested_at"]),
                "timestamp": iso_ms(r["requested_at"]),
                "kind": "STORAGE_OPERATION",
                "design_id": str(r["target_id"]) if r.get("target_id") else None,
                "summary": f"{r['operation_type']} ({r['status']})",
                "message": f"{r['operation_type']} on {r['target_type']} ({r['status']})",
            }
        )

    # 2. Telemetry epoch resets
    epoch_rows = await fetch_all(
        session,
        """
        SELECT active_epoch, updated_at, reset_operation_id
        FROM telemetry_generations
        WHERE tenant_id = :tenant_id AND updated_at >= :start_dt AND updated_at <= :end_dt
        """,
        {"tenant_id": tenant_id, "start_dt": start_dt, "end_dt": end_dt},
    )
    for er in epoch_rows:
        events.append(
            {
                "id": f"epoch-{er['active_epoch']}",
                "ts": iso_ms(er["updated_at"]),
                "timestamp": iso_ms(er["updated_at"]),
                "kind": "EPOCH_RESET",
                "data_epoch": int(er["active_epoch"]),
                "summary": f"Telemetry Epoch Reset: Active Epoch {er['active_epoch']}",
                "message": f"Telemetry Epoch boundary advanced to {er['active_epoch']}",
            }
        )

    # 3. Quality transitions — real history (D3): TDengine STATE_WINDOW over the stored raw quality of
    #    each requested signal in the window (not the current latest state). Only computed when the
    #    caller names signals and asks for them (or does not filter by type).
    wanted = {t.strip().upper() for t in types or [] if t.strip()}
    sig_uuids = [u for u in (_safe_uuid(s) for s in (effective_sig_ids or [])) if u is not None][:MAX_SERIES]
    provider = get_history_provider()
    if sig_uuids and provider is not None and (not wanted or "QUALITY_TRANSITION" in wanted):
        active_epoch_num = await _active_epoch(session, tenant_id)
        meta_rows = await fetch_all(
            session,
            "SELECT id, key, data_type FROM signal_definitions WHERE tenant_id = :tenant_id AND id = ANY(:ids)",
            {"tenant_id": tenant_id, "ids": sig_uuids},
        )
        db = tenant_td_database(tenant_id)
        sem = asyncio.Semaphore(TD_PARALLEL)

        async def transitions(row: Mapping[str, Any]) -> list[dict[str, Any]]:
            table = op_subtable_name(as_uuid(row["id"]), str(row.get("data_type") or "float64"))
            sql = (
                f"SELECT _wstart AS ws, _wend AS we, raw_quality AS q, COUNT(*) AS n FROM {quote_fq_table(db, table)} "
                f"WHERE ts >= {HSRC.ts_literal(start_dt)} AND ts < {HSRC.ts_literal(end_dt)} "
                f"AND data_epoch >= {int(active_epoch_num)} STATE_WINDOW(raw_quality) LIMIT {bounded_limit + 1}"
            )
            async with sem:
                try:
                    windows = await provider.client.query_rows(sql)
                except TDEngineError as exc:
                    if "not exist" not in str(exc).lower():
                        logger.warning("Quality transition query failed for %s: %s", row["id"], exc)
                    return []
            out: list[dict[str, Any]] = []
            prev: str | None = None
            for w in windows or []:
                q = str(w.get("q") or "UNKNOWN").upper()
                ts_val = HSRC._utc(w.get("ws"))
                if prev is not None and q != prev and ts_val is not None:
                    out.append({
                        "id": f"qual-{row['id']}-{iso_ms(ts_val)}",
                        "ts": iso_ms(ts_val), "timestamp": iso_ms(ts_val), "kind": "QUALITY_TRANSITION",
                        "signal_id": str(row["id"]), "signal_key": str(row["key"]),
                        "from_state": prev, "to_state": q, "quality": q, "samples": int(w.get("n") or 0),
                        "until": iso_ms(HSRC._utc(w.get("we"))) if w.get("we") else None,
                        "summary": f"{row['key']}: {prev} \u2192 {q}",
                        "message": f"Signal {row['key']} quality changed from {prev} to {q}",
                    })
                prev = q
            return out

        for chunk in await asyncio.gather(*[transitions(r) for r in meta_rows]):
            events.extend(chunk)

    if types:
        wanted = {t.strip().upper() for t in types if t.strip()}
        events = [e for e in events if str(e.get("kind", "")).upper() in wanted]

    events.sort(key=lambda e: str(e.get("ts") or ""), reverse=True)
    return {"items": events[:bounded_limit]}


# ==============================================================================
# S12 Saved Views (backed by saved_queries table)
# ==============================================================================


async def list_saved_views(
    session: AsyncSession, tenant_id: UUID, *, q: str | None = None, limit: int = 100, actor_id: UUID | None = None,
) -> list[dict[str, Any]]:
    """Saved views (see :mod:`factorix.modules.historian_views`)."""
    return await HV.list_views(session, tenant_id, actor_id, q=q, limit=limit)


async def create_saved_view(
    session: AsyncSession, tenant_id: UUID, actor_id: UUID | None, payload: Mapping[str, Any], correlation_id: str = "",
) -> dict[str, Any]:
    return await HV.create_view(session, tenant_id, actor_id, payload)


async def delete_saved_view(
    session: AsyncSession,
    tenant_id: UUID,
    view_id_or_actor: UUID,
    view_id: UUID | None = None,
    *,
    actor_id: UUID | None = None,
    correlation_id: str = "",
) -> None:
    actor = view_id_or_actor if view_id is not None else actor_id
    await HV.delete_view(session, tenant_id, actor, view_id if view_id is not None else view_id_or_actor)


# ==============================================================================
# S12 Historian CSV Exports (backed by export_jobs table)
# ==============================================================================


def _uninterrupted_export() -> None:
    """Non-HTTP callers only need ordinary asyncio task cancellation."""


async def create_export_job(
    session: AsyncSession,
    tenant_id: UUID,
    actor_id: UUID | None,
    payload: Mapping[str, Any],
    *,
    history_provider: TDengineHistoryRepository | None = None,
    correlation_id: str = "",
    checkpoint: Callable[[], None] = _uninterrupted_export,
) -> dict[str, Any]:
    """Create a bounded CSV or JSON artifact from forward pages of one pinned time window."""
    checkpoint()
    if not actor_id:
        raise AppError(403, "EXPORT_ACTOR_REQUIRED", "Sign in to run an export.")
    payload_dict = dict(payload)
    job_id = uuid4()
    now = utcnow()
    expires_at = now + timedelta(days=7)
    fmt = str(payload_dict.get("format") or "csv").lower()
    if fmt not in {"csv", "json"}:
        raise AppError(422, "EXPORT_FORMAT", "Supported export formats: csv, json.")
    # R2-23: the server stamps names as yyyyMMdd_HHmmss (UTC); a client name may carry "{ts}" for it.
    stamp = now.strftime("%Y%m%d_%H%M%S")
    file_name = str(payload_dict.get("file_name") or f"historian_{stamp}.{fmt}").strip().replace("{ts}", stamp)
    file_name = re.sub(r"[^A-Za-z0-9._-]+", "_", file_name)[:120] or f"historian_{stamp}.{fmt}"
    if not file_name.lower().endswith(f".{fmt}"):
        file_name = f"{file_name.rsplit('.', 1)[0]}.{fmt}"
    active_epoch_num = await _active_epoch(session, tenant_id)

    # Pin relative times once so a page cannot drift into a later window. Exports
    # have always contained only the main series. Avoid querying the unused comparison.
    start, end = _parse_time_bounds(
        payload_dict.get("start") or payload_dict.get("from_ts") or payload_dict.get("from"),
        payload_dict.get("end") or payload_dict.get("to_ts") or payload_dict.get("to"),
        payload_dict.get("range"),
    )
    page_size = max(1, MAX_ROWS // max(1, len(_collect_sources(payload_dict))))
    export_payload = {**payload_dict, "resolution": "raw", "max_points": page_size, "start": _iso(start), "end": _iso(end)}
    for ignored in ("cursor", "range", "compare_offset", "bucket_ms", "_max_points_cap"):
        export_payload.pop(ignored, None)
    labels = payload_dict.get("labels") if isinstance(payload_dict.get("labels"), dict) else {}
    encoded = HX.ExportBuffer(fmt, labels)
    try:
        refs: set[str] = set()
        seen: set[str] = set()
        epochs: dict[str, int] = {}
        keys: list[str] = []
        scanned = 0
        truncated_series: list[str] = []
        while True:
            checkpoint()
            page_refs: set[str] = set()
            page = await query_historian(session, tenant_id, export_payload, history_provider=history_provider,
                                         _export_refs=page_refs)
            checkpoint()
            series = page.get("series_list", [])
            for sr in series:
                if page.get("mode") == "reconstructed" and sr.get("status") == "UNAVAILABLE":
                    raise AppError(422, "HISTORY_MODE_UNAVAILABLE",
                                   "Reconstructed history is unavailable for a selected source. Choose Raw for snapshots or remove the source.")
                if sr.get("status") == "ERROR":
                    raise AppError(503, "HISTORY_UNAVAILABLE", "A history page could not be read. Retry the export.")
                if sr.get("data_epoch") is not None:
                    epoch = int(sr["data_epoch"])
                    if epochs.setdefault(sr["series_key"], epoch) != epoch:
                        raise AppError(409, "HISTORY_CHANGED", "Source epoch changed. Restart the export.")
                if sr.get("truncated") and not sr.get("next_cursor"):
                    raise HX.too_large()
                scanned += sr.get("_scanned", len(sr["points"]))
            page_keys = [sr["series_key"] for sr in series]
            if not seen:
                refs, keys = page_refs, page_keys
                query_res = {k: page.get(k) for k in ("mode", "start", "end")}
                series_names = [sr["display_name"] for sr in series]
            elif page_refs != refs or page_keys != keys:
                raise AppError(409, "HISTORY_CHANGED", "Export sources changed. Restart the export.")
            if scanned > HX.MAX_EXPORT_ROWS:
                raise HX.too_large()
            await HX.in_worker(encoded.add_page, series)
            cursor = page.get("next_cursor")
            if not cursor:
                break
            if cursor in seen:
                raise AppError(409, "HISTORY_CHANGED", "History paging did not advance. Restart the export.")
            if scanned >= HX.MAX_EXPORT_ROWS or len(seen) >= HX.MAX_EXPORT_ROWS // page_size + MAX_SERIES:
                raise HX.too_large()
            seen.add(cursor)
            export_payload["cursor"] = cursor

        if await _active_epoch(session, tenant_id) != active_epoch_num:
            raise AppError(409, "HISTORY_CHANGED", "Telemetry epoch changed. Restart the export.")
        csv_text, byte_size = await HX.in_worker(encoded.finish, {**query_res, "truncated_series": truncated_series})
        row_count = encoded.count

        checkpoint()
        values = {
            "id": job_id,
            "tenant_id": tenant_id,
            "actor_id": actor_id,
            "query_json": _dump_json({**payload_dict, "_result": {
                "mirrors": sorted(refs),
                "series": series_names,
                "truncated_series": truncated_series, "start": query_res.get("start"), "end": query_res.get("end"),
            }}),
            "status": "COMPLETED",
            "format": fmt,
            "row_count": row_count,
            "output_ref": f"db://export_jobs/{job_id}",
            "file_name": file_name,
            "byte_size": byte_size,
            "expires_at": expires_at,
            "now": now,
            "epoch": active_epoch_num,
            "created_at": now,
        }
        if isinstance(csv_text, str):
            await execute(
                session,
                """
                INSERT INTO export_jobs (
                    id, tenant_id, requested_by, query_json, status, row_count, csv_text,
                    format, output_ref, file_name, byte_size, expires_at, started_at,
                    completed_at, data_epoch, created_at
                ) VALUES (
                    :id, :tenant_id, :actor_id, CAST(:query_json AS jsonb), :status, :row_count, :csv_text,
                    :format, :output_ref, :file_name, :byte_size, :expires_at, :now,
                    :now, :epoch, :created_at
                )
                """,
                {**values, "csv_text": csv_text},
            )
        else:
            await HX.stream_insert(session, values, csv_text, checkpoint)
    finally:
        encoded.close()
    # Let the caller roll back an inserted row when the client left during the write.
    checkpoint()

    return {
        "id": str(job_id),
        "status": "COMPLETED",
        "format": fmt,
        "truncated_series": truncated_series,
        "progress_pct": 100,
        "title": str(payload_dict.get("title") or "").strip()[:300] or None,
        "labels": payload_dict.get("labels") if isinstance(payload_dict.get("labels"), dict) else {},
        "series": series_names,
        "start": query_res.get("start"),
        "end": query_res.get("end"),
        "file_name": file_name,
        "row_count": row_count,
        "byte_size": byte_size,
        "query_spec": payload_dict,
        "data_epoch": active_epoch_num,
        "created_at": iso_ms(now),
        "completed_at": iso_ms(now),
        "expires_at": iso_ms(expires_at),
        "download_url": f"/api/v1/historian/exports/{job_id}/download",
    }


_EXPORT_COLUMNS = """
        SELECT id, status, format, file_name, row_count, byte_size, query_json,
               error_code, error_message, data_epoch, created_at, started_at, completed_at, expires_at
        FROM export_jobs
"""


def _export_item(r: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    exp_at = r.get("expires_at")
    status_val = str(r.get("status") or "COMPLETED").upper()
    if exp_at and exp_at < now and status_val != "EXPIRED":
        status_val = "EXPIRED"
    spec = dict(_safe_json_dict(r.get("query_json")))
    result = spec.pop("_result", {}) if isinstance(spec.get("_result"), dict) else {}
    series = result.get("series") or []
    title = str(spec.get("title") or "").strip()[:300] or (
        f"{len(series)} series · {result.get('start') or spec.get('start') or spec.get('range') or ''}"
        f" → {result.get('end') or spec.get('end') or ''} · {spec.get('mode') or 'operational'}"
    )
    return {
        "id": str(r["id"]),
        "status": status_val,
        "progress_pct": 100 if status_val in ("COMPLETED", "READY", "FAILED", "EXPIRED", "CANCELLED") else 0,
        "title": title,
        "series": series,
        "start": result.get("start"),
        "end": result.get("end"),
        "mode": spec.get("mode") or "operational",
        "truncated_series": result.get("truncated_series") or [],
        "format": str(r.get("format") or "csv").lower(),
        "file_name": str(r.get("file_name") or f"export-{str(r['id'])[:8]}.csv"),
        "row_count": int(r["row_count"]) if r.get("row_count") is not None else None,
        "byte_size": int(r["byte_size"]) if r.get("byte_size") is not None else None,
        "query_spec": spec,
        "error_code": r.get("error_code"),
        "error_message": r.get("error_message"),
        "data_epoch": int(r.get("data_epoch") or 1),
        "created_at": iso_ms(r.get("created_at") or now),
        "started_at": iso_ms(r["started_at"]) if r.get("started_at") else None,
        "completed_at": iso_ms(r["completed_at"]) if r.get("completed_at") else None,
        "expires_at": iso_ms(exp_at) if exp_at else None,
        "download_url": f"/api/v1/historian/exports/{r['id']}/download" if status_val in ("COMPLETED", "READY") else None,
    }


async def _shared_exports(
    session: AsyncSession, tenant_id: UUID, jobs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Reauthorize saved requests, including pre-manifest jobs and mixed local/mirror exports."""
    requests = []
    ids: set[UUID] = set()
    for job in jobs:
        spec = _safe_json_dict(job.get("query_json"))
        sources = _collect_sources(spec)
        # New jobs retain canonical mirror references even if a physical binding disappears.
        refs = (spec.get("_result") or {}).get("mirrors", [])
        saved = _collect_sources({"sources": refs})
        if not sources and job.get("row_count") != 0:
            continue
        requests.append((job, sources, saved))
        ids.update(src.signal_id or src.model_id for src in sources + saved if src.signal_id or src.model_id)
    grants = await replica_grants(session, tenant_id, list(ids))
    shared = []
    tables: dict[str, bool] = {}
    for job, sources, saved in requests:
        for src in sources + saved:
            if src.kind == "subtable":
                if src.key not in tables:
                    try:
                        await _authorize_subtable(session, tenant_id, src)
                        tables[src.key] = True
                    except AppError as error:
                        if error.status != 404:
                            raise
                        tables[src.key] = False
                if not tables[src.key]:
                    break
                continue
            sid = src.signal_id or src.model_id
            if sid not in grants and src not in saved:
                continue  # Local definition, no mirror identity.
            grant = grants.get(sid)
            if not grant or not grant.allows(src.field_path):
                break
        else:
            shared.append(job)
    return shared


async def list_export_jobs(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    status: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Export jobs of the tenant, newest first, with progress and a readable title."""
    rows = await fetch_all(
        session,
        _EXPORT_COLUMNS + """
        WHERE tenant_id = :tenant_id AND (CAST(:status AS text) IS NULL OR UPPER(status) = :status)
        ORDER BY created_at DESC
        LIMIT :lim
        """,
        {"tenant_id": tenant_id, "lim": min(max(int(limit), 1), 200),
         "status": str(status).strip().upper() if status else None},
    )
    now = utcnow()
    return [_export_item(r, now) for r in await _shared_exports(session, tenant_id, rows)]


async def get_export_job(
    session: AsyncSession,
    tenant_id: UUID,
    export_id: UUID,
    *,
    correlation_id: str = "",
) -> dict[str, Any]:
    r = await fetch_one(session, _EXPORT_COLUMNS + " WHERE tenant_id = :tenant_id AND id = :id",
                        {"tenant_id": tenant_id, "id": export_id})
    if not r or not await _shared_exports(session, tenant_id, [r]):
        raise AppError(404, "NOT_FOUND", f"Export job {export_id} not found.")
    return _export_item(r, utcnow())


async def cancel_export_job(
    session: AsyncSession,
    tenant_id: UUID,
    actor_or_export_id: UUID,
    export_id: UUID | None = None,
    *,
    correlation_id: str = "",
) -> dict[str, Any]:
    """Cancel an owned pending/running row only. In-request exports have no row until complete."""
    if not actor_or_export_id or not export_id:
        raise AppError(403, "EXPORT_ACTOR_REQUIRED", "Sign in as the export owner to cancel it.")
    params = {"tenant_id": tenant_id, "actor_id": actor_or_export_id, "id": export_id}
    owner_scope = " WHERE tenant_id = :tenant_id AND requested_by = :actor_id AND id = :id"
    row = await fetch_one(session, _EXPORT_COLUMNS + owner_scope + " FOR UPDATE", params)
    if not row or not await _shared_exports(session, tenant_id, [row]):
        raise AppError(404, "NOT_FOUND", f"Export job {export_id} not found.")
    if row["status"] == "CANCELLED":
        return _export_item(row, utcnow())

    # Recheck state and wall-clock expiry at the write, including after any lock wait.
    changed = await fetch_one(
        session,
        "UPDATE export_jobs SET status = 'CANCELLED', completed_at = clock_timestamp()" + owner_scope + """
          AND status IN ('PENDING', 'RUNNING')
          AND (expires_at IS NULL OR expires_at > clock_timestamp())
        RETURNING status, completed_at
        """,
        params,
    )
    if not changed:
        raise AppError(409, "EXPORT_NOT_CANCELLABLE", "Only pending or running exports can be cancelled.")
    return _export_item({**row, **changed}, utcnow())


async def retry_export_job(
    session: AsyncSession,
    tenant_id: UUID,
    actor_or_export_id: UUID,
    export_id: UUID | None = None,
    *,
    history_provider: TDengineHistoryRepository | None = None,
    correlation_id: str = "",
    checkpoint: Callable[[], None] = _uninterrupted_export,
) -> dict[str, Any]:
    """Reauthorize a shared query and create a separate export owned by the current actor."""
    checkpoint()
    if not actor_or_export_id or not export_id:
        raise AppError(403, "EXPORT_ACTOR_REQUIRED", "Sign in to retry an export.")
    job = await get_export_job(session, tenant_id, export_id, correlation_id=correlation_id)
    return await create_export_job(
        session,
        tenant_id,
        actor_or_export_id,
        job.get("query_spec") or {},
        history_provider=history_provider,
        correlation_id=correlation_id,
        checkpoint=checkpoint,
    )


async def download_export_csv(
    session: AsyncSession,
    tenant_id: UUID,
    export_id: UUID,
    *,
    correlation_id: str = "",
    stream_large: bool = False,
) -> tuple[str | HX.DownloadFile, str]:
    """Retrieve the CSV text and file name for an export job, enforcing tenant isolation and expiry (HTTP 410)."""
    r = await fetch_one(
        session,
        """
        SELECT id, file_name, status, expires_at, query_json, row_count, octet_length(csv_text) AS payload_size,
               CASE WHEN :stream_large AND octet_length(csv_text)>:threshold THEN NULL ELSE csv_text END AS csv_text
        FROM export_jobs
        WHERE tenant_id = :tenant_id AND id = :id
        """,
        {"tenant_id": tenant_id, "id": export_id, "stream_large": stream_large, "threshold": HX.STREAM_AFTER_BYTES},
    )
    if not r:
        raise AppError(404, "NOT_FOUND", f"Export job {export_id} not found.")

    exp_at = r.get("expires_at")
    status_val = str(r.get("status") or "COMPLETED").upper()
    if (exp_at and exp_at < utcnow()) or status_val == "EXPIRED":
        raise AppError(410, "EXPORT_EXPIRED", "This export file has expired.")

    if status_val not in {"COMPLETED", "READY"}:
        raise AppError(409, "EXPORT_NOT_READY", f"Export job is in status {status_val}.")

    if not await _shared_exports(session, tenant_id, [r]):
        raise AppError(404, "NOT_FOUND", f"Export job {export_id} not found.")

    csv_text = str(r.get("csv_text") or r.get("csv_content") or "")
    file_name = str(r.get("file_name") or f"export-{str(export_id)[:8]}.csv")
    size = int(r.get("payload_size") or 0)
    if stream_large and size > HX.STREAM_AFTER_BYTES:
        return await HX.stage_download(session, tenant_id, export_id, size), file_name
    return csv_text, file_name


async def purge_expired_export_payloads(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    tenant_id: UUID | None = None,
    batch: int = 200,
    max_batches: int = 10,
) -> int:
    """Periodically clear ``csv_text`` on expired ``export_jobs`` rows in bounded batches.

    Preserves row metadata (including ``byte_size`` from migration 0008) for audit history while
    reclaiming PostgreSQL TOAST storage independently of whether new export requests arrive.
    """
    from factorix.modules.common import execute_rowcount

    cutoff = now or utcnow()
    total = 0
    for _ in range(max(1, int(max_batches))):
        if tenant_id is not None:
            sql = """
                UPDATE export_jobs
                SET csv_text = NULL,
                    status = 'EXPIRED'
                WHERE id IN (
                    SELECT id
                    FROM export_jobs
                    WHERE tenant_id = CAST(:tenant_id AS uuid)
                      AND expires_at <= CAST(:now AS timestamptz)
                      AND csv_text IS NOT NULL
                    ORDER BY expires_at ASC
                    LIMIT :batch
                )
            """
            params: dict[str, Any] = {"tenant_id": tenant_id, "now": cutoff, "batch": int(batch)}
        else:
            sql = """
                UPDATE export_jobs
                SET csv_text = NULL,
                    status = 'EXPIRED'
                WHERE id IN (
                    SELECT id
                    FROM export_jobs
                    WHERE expires_at <= CAST(:now AS timestamptz)
                      AND csv_text IS NOT NULL
                    ORDER BY expires_at ASC
                    LIMIT :batch
                )
            """
            params = {"now": cutoff, "batch": int(batch)}
        purged = await execute_rowcount(session, sql, params)
        if hasattr(session, "commit"):
            await session.commit()
        total += purged
        if purged < int(batch):
            break
    return total
