"""TDengine Historical Value & Model Snapshot Repositories (S09).

Implements ``HistoricalValueProvider`` and ``ModelSnapshotProvider`` over TDengine
per-tenant Operational History STables (``op_float64``, ``op_int64``, ``op_bool``,
``op_string``, ``op_json``), Managed Dataset STables, and ``model_snapshots``.

Design guarantees:
- All queries enforce ``data_epoch >= active_epoch`` so reset epochs never leak prior data.
- Missing tenant databases or subtables (before first write or immediately post-reset)
  degrade cleanly to empty result sets without erroring.
- Numeric aggregates enforce ``value_type IN ('float64', 'int64')``, ``raw_quality = 'GOOD'``,
  and non-null values matching existing PostgreSQL contract semantics.
- Managed history supports both sparse ``mode='recorded'`` events and canonical
  ``mode='reconstructed'`` timelines with pre-window carry-in seeds, gap truncation
  at ``max(interval_ms * 2.0, 12000)``, and explicit ``BAD``/``STALE`` fidelity.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
import json
import logging
import math
from typing import Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import text as sa_text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.domain.signal_state import canonical_stale_after_ms
from factorix.modules.history_budget import MAX_ROWS, validate_aggregate
from factorix.modules.live_state import _decode_td_value
from factorix.modules.providers import (
    HistoricalBucket,
    HistoricalPage,
    HistoricalPoint,
    ModelSnapshotRecord,
)
from factorix.platform.errors import AppError
from factorix.platform import operational_v2 as op2
from factorix.platform.tdengine import (
    MODEL_SNAPSHOTS_STABLE,
    OP_STABLE_COL_TYPES,
    REPLICA_STABLE_COL_TYPES,
    REPLICA_STABLES,
    SubtableWriteItem,
    TDEngineClient,
    TDEngineError,
    model_snapshot_subtable_name,
    op_subtable_name,
    quote_fq_table,
    quote_ident,
    quote_str,
    replica_subtable_name,
    tenant_database_name,
    to_td_timestamp_us,
    to_utc_datetime,
)
from factorix_core.time import utcnow as _core_utcnow

logger = logging.getLogger(__name__)

_MAX_BODY_BYTES = 47_000
_MAX_ERRORS_BYTES = 7_800
_NUMERIC_TYPES = frozenset({"float64", "int64"})

_HISTORY_PROVIDER: TDengineHistoryRepository | None = None
_MODEL_SNAPSHOT_PROVIDER: TDengineModelSnapshotProvider | None = None


def configure_history_provider(provider: TDengineHistoryRepository | None) -> None:
    global _HISTORY_PROVIDER
    _HISTORY_PROVIDER = provider


def get_history_provider() -> TDengineHistoryRepository | None:
    return _HISTORY_PROVIDER


def configure_model_snapshot_provider(provider: TDengineModelSnapshotProvider | None) -> None:
    global _MODEL_SNAPSHOT_PROVIDER
    _MODEL_SNAPSHOT_PROVIDER = provider


def get_model_snapshot_provider() -> TDengineModelSnapshotProvider | None:
    return _MODEL_SNAPSHOT_PROVIDER


_utcnow = _core_utcnow  # shared kernel ``factorix_core.time.utcnow`` (R2-E B7)


def _utc(dt: datetime | str | int | None) -> datetime | None:
    if dt is None:
        return None
    if isinstance(dt, datetime):
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    return to_utc_datetime(dt)


def _is_missing_td_object(exc: TDEngineError) -> bool:
    msg = (exc.message or "").lower()
    return (
        "not exist" in msg
        or "doesn't exist" in msg
        or "does not exist" in msg
        or "0x0362" in msg
        or "0x2103" in msg
        or "0x2603" in msg
    )


def _finite_snapshot_number(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite snapshot number.")
    return number


def _snapshot_json(raw: str) -> Any:
    if not raw.isascii():
        raw.encode("utf-8")
    decoded = json.loads(raw, parse_constant=_finite_snapshot_number, parse_float=_finite_snapshot_number)
    # A UTF-8 JSON text may still contain a standalone surrogate via an escape.
    if "\\u" in raw:
        json.dumps(decoded, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return decoded


def _body_issue(body: Any, *, writing: bool) -> dict[str, str] | None:
    """Check the whole object without normalizing text attested by the PG receipt."""
    try:
        if isinstance(body, str):
            if writing and (len(body) > _MAX_BODY_BYTES or len(body.encode("utf-8")) > _MAX_BODY_BYTES):
                return {"code": "SNAPSHOT_BODY_TOO_LARGE", "message": f"Snapshot omitted above {_MAX_BODY_BYTES} UTF-8 bytes."}
            if isinstance(_snapshot_json(body), dict):
                return None
    except (ValueError, RecursionError, OverflowError):
        pass
    return {"code": "SNAPSHOT_BODY_INVALID", "message": "Snapshot omitted: expected a complete JSON object."}


def snapshot_errors(raw: Any, *, require_lossless: bool = False) -> list[dict[str, Any]]:
    """Accept a native array from PG or serialized diagnostics from TDengine."""
    try:
        parsed = _snapshot_json(raw) if isinstance(raw, str) else raw
        if isinstance(parsed, (list, tuple)) and all(isinstance(item, dict) for item in parsed):
            return list(parsed)
    except (ValueError, RecursionError, OverflowError):
        pass
    if require_lossless:
        raise TDEngineError("SNAPSHOT_ERRORS_INVALID", "Expected a JSON array of snapshot diagnostics.")
    return [{"code": "SNAPSHOT_ERRORS_INVALID", "message": "Snapshot diagnostics are invalid."}]


def _safe_errors_json(
    errors: list[dict[str, Any]], *, require_lossless: bool,
) -> str:
    """Keep whole diagnostics. Encode each at most once and reserve space for a marker."""
    parts: list[str] = []
    size = 2  # []
    for error in errors:
        try:
            part = json.dumps(error, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            size += len(part.encode("utf-8")) + bool(parts)
        except (TypeError, ValueError, OverflowError, RecursionError):
            if require_lossless:
                raise TDEngineError("SNAPSHOT_ERRORS_INVALID", "Invalid snapshot diagnostic.") from None
            part = '{"code":"SNAPSHOT_ERRORS_INVALID","message":"Invalid snapshot diagnostic."}'
            size += len(part) + bool(parts)
        if size > _MAX_ERRORS_BYTES:
            if require_lossless:
                raise TDEngineError("SNAPSHOT_ERRORS_TOO_LARGE", f"Diagnostics exceed {_MAX_ERRORS_BYTES} UTF-8 bytes.")
            # Remove only whole errors, keeping any body failure first in the list.
            size = len(("[" + ",".join(parts) + "]").encode("utf-8"))
            while parts and size + 128 > _MAX_ERRORS_BYTES:
                size -= len(parts.pop().encode("utf-8")) + bool(parts)
            omitted = len(errors) - len(parts)
            parts.append(f'{{"code":"TRUNCATED","message":"{omitted} error(s) truncated"}}')
            break
        parts.append(part)
    return "[" + ",".join(parts) + "]"


def _synthetic_point_id(signal_id: UUID, ts_us: int, event_uid: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"{signal_id}:{ts_us}:{event_uid}"))


def _format_cursor(ts: datetime, point_id: str) -> str:
    moment = _utc(ts) or _utcnow()
    return f"{moment.isoformat().replace('+00:00', 'Z')}|{point_id}"


def _parse_cursor(cursor: str | None, *, composite: bool = False) -> tuple[int, str] | None:
    if not cursor:
        return None
    moment_text, sep, id_text = cursor.partition("|")
    if not sep or not moment_text or not id_text:
        raise AppError(422, "INVALID_CURSOR", "Invalid pagination cursor.")
    try:
        parsed_dt = datetime.fromisoformat(moment_text.strip().replace("Z", "+00:00"))
        if parsed_dt.tzinfo is None:
            parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
        uid_norm = op2.parse_key(id_text) if composite else str(UUID(id_text.strip()))
    except (ValueError, TypeError, op2.PilotError) as exc:
        raise AppError(422, "INVALID_CURSOR", "Invalid pagination cursor.") from exc
    return to_td_timestamp_us(parsed_dt), uid_norm


async def _active_epoch_for(session: AsyncSession | None, tenant_id: UUID) -> int:
    if not isinstance(session, AsyncSession):
        return 1
    cache: dict[UUID, int] = session.info.setdefault("_fx_active_epoch", {})
    if tenant_id in cache:
        return cache[tenant_id]
    epoch = 1
    try:
        async with session.begin_nested():
            row = (
                await session.execute(
                    sa_text("SELECT active_epoch FROM telemetry_generations WHERE tenant_id = :tenant_id"),
                    {"tenant_id": tenant_id},
                )
            ).mappings().first()
            if row and row.get("active_epoch") is not None:
                epoch = max(1, int(row["active_epoch"]))
    except SQLAlchemyError:
        epoch = 1
    cache[tenant_id] = epoch
    return epoch


class TDengineModelSnapshotProvider:
    """``ModelSnapshotProvider`` implementation backed by TDengine ``model_snapshots`` STable."""

    def __init__(self, client: TDEngineClient) -> None:
        self._client = client

    @property
    def client(self) -> TDEngineClient:
        return self._client

    async def append_snapshot(self, tenant_id: UUID, record: ModelSnapshotRecord) -> None:
        await self.append_snapshots_batch(tenant_id, [record])

    async def append_snapshots_batch(
        self, tenant_id: UUID, records: Sequence[ModelSnapshotRecord], *, require_lossless: bool = False,
    ) -> None:
        """Runtime isolates bad samples. PG migration must preflight the entire chunk before any write."""
        if not records:
            return
        db = tenant_database_name(tenant_id, prefix=self._client.config.db_prefix)
        items: list[SubtableWriteItem] = []
        seen_by_sub: dict[str, set[int]] = {}
        for rec in records:
            subtable = model_snapshot_subtable_name(rec.group_id)
            ts_dt = _utc(rec.sampled_at) or _utcnow()
            ts_us = to_td_timestamp_us(ts_dt)
            used = seen_by_sub.setdefault(subtable, set())
            while ts_us in used:
                ts_us += 1
            used.add(ts_us)
            safe_ts = to_utc_datetime(ts_us)
            issue = _body_issue(rec.body, writing=True)
            if issue and require_lossless:
                raise TDEngineError(issue["code"], issue["message"])
            body_safe = "{}" if issue else rec.body
            errors = snapshot_errors(rec.errors, require_lossless=require_lossless)
            eff_count = max(int(rec.error_count or 0), len(errors))
            if issue:
                errors.insert(0, issue)
                eff_count += 1
            err_json_safe = _safe_errors_json(errors, require_lossless=require_lossless)
            items.append(
                SubtableWriteItem(
                    item_id=f"{rec.group_id}:{ts_us}",
                    stable=MODEL_SNAPSHOTS_STABLE,
                    subtable=subtable,
                    tags=(str(rec.group_id),),
                    columns=("ts", "body_text", "errors_json", "error_count", "data_epoch"),
                    values=(safe_ts, body_safe, err_json_safe, eff_count, max(1, int(rec.data_epoch))),
                    value_types=("timestamp", "string", "string", "int64", "int64"),
                )
            )

        res = await self._client.write_batch(db, items)
        if res.failures:
            missing_failures = any(
                "not exist" in f.message.lower()
                or "doesn't exist" in f.message.lower()
                or "does not exist" in f.message.lower()
                or "0x0362" in f.message.lower()
                or "0x2103" in f.message.lower()
                for f in res.failures
            )
            if missing_failures:
                await self._client.ensure_operational_schema(tenant_id)
                failed_ids = {f.item_id for f in res.failures}
                retry_items = [it for it in items if it.item_id in failed_ids]
                retry_res = await self._client.write_batch(db, retry_items)
                if retry_res.failures:
                    first = retry_res.failures[0]
                    err_code = getattr(first, "code", getattr(first, "error_code", "UNKNOWN"))
                    raise TDEngineError(err_code, first.message, retryable=first.retryable)
            else:
                first = res.failures[0]
                err_code = getattr(first, "code", getattr(first, "error_code", "UNKNOWN"))
                raise TDEngineError(err_code, first.message, retryable=first.retryable)

    async def list_snapshots(
        self,
        tenant_id: UUID,
        group_id: UUID,
        *,
        limit: int = 20,
        active_epoch: int | None = 1,
    ) -> list[ModelSnapshotRecord]:
        db = tenant_database_name(tenant_id, prefix=self._client.config.db_prefix)
        fq = quote_fq_table(db, model_snapshot_subtable_name(group_id))
        bounded = min(max(int(limit), 1), 500)
        epoch_filter = f" WHERE `data_epoch` >= {int(active_epoch)}" if active_epoch is not None else ""
        try:
            rows = await self._client.query_rows(
                f"SELECT `ts`, `body_text`, `errors_json`, `error_count`, `data_epoch` "
                f"FROM {fq}{epoch_filter} ORDER BY `ts` DESC LIMIT {bounded}"
            )
        except TDEngineError as exc:
            if _is_missing_td_object(exc):
                return []
            raise

        return self._decode_snapshot_rows(group_id, rows)

    async def list_snapshots_window(
        self,
        tenant_id: UUID,
        group_id: UUID,
        *,
        from_ts: datetime,
        to_ts: datetime,
        after_ts_us: int | None = None,
        limit: int = 500,
        active_epoch: int | None = 1,
    ) -> list[ModelSnapshotRecord]:
        """Read an ascending historical page without changing recent snapshot semantics."""
        db = tenant_database_name(tenant_id, prefix=self._client.config.db_prefix)
        fq = quote_fq_table(db, model_snapshot_subtable_name(group_id))
        bounded = min(max(int(limit), 1), 1001)
        lower = f"`ts` >= {to_td_timestamp_us(from_ts)}"
        if after_ts_us is not None:
            lower += f" AND `ts` > {int(after_ts_us)}"
        epoch_filter = f" AND `data_epoch` >= {int(active_epoch)}" if active_epoch is not None else ""
        try:
            rows = await self._client.query_rows(
                f"SELECT `ts`, `body_text`, `errors_json`, `error_count`, `data_epoch` "
                f"FROM {fq} WHERE {lower} AND `ts` < {to_td_timestamp_us(to_ts)}{epoch_filter} "
                f"ORDER BY `ts` ASC LIMIT {bounded}"
            )
        except TDEngineError as exc:
            if _is_missing_td_object(exc):
                return []
            raise
        return self._decode_snapshot_rows(group_id, rows)

    async def snapshots_at(self, tenant_id: UUID, group_id: UUID, timestamps: Sequence[datetime],
                           *, epoch: int) -> list[ModelSnapshotRecord]:
        """Fetch the exact bounded snapshot timestamps attested by the committed evaluation journal."""
        if not timestamps:
            return []
        if len(timestamps) > 1001 or epoch < 1:
            raise ValueError("Invalid model snapshot page")
        db = tenant_database_name(tenant_id, prefix=self._client.config.db_prefix)
        fq = quote_fq_table(db, model_snapshot_subtable_name(group_id))
        instants = ",".join(str(to_td_timestamp_us(ts)) for ts in timestamps)
        try:
            rows = await self._client.query_rows(
                f"SELECT `ts`, `body_text`, `errors_json`, `error_count`, `data_epoch` FROM {fq} "
                f"WHERE `data_epoch` = {int(epoch)} AND `ts` IN ({instants}) ORDER BY `ts` ASC"
            )
        except TDEngineError as exc:
            if _is_missing_td_object(exc):
                return []
            raise
        return self._decode_snapshot_rows(group_id, rows)

    @staticmethod
    def _decode_snapshot_rows(group_id: UUID, rows: Sequence[dict[str, Any]]) -> list[ModelSnapshotRecord]:
        out: list[ModelSnapshotRecord] = []
        for row in rows:
            sampled_at = _utc(row.get("ts"))
            if sampled_at is None:
                continue
            body = row.get("body_text")
            issue = _body_issue(body, writing=False)
            parsed_errs = snapshot_errors(row.get("errors_json", []))
            count = max(int(row.get("error_count") or 0), len(parsed_errs))
            if issue:
                # Old rows may hold a clipped prefix. Never pass that text to model export/backfill.
                body = "{}"
                parsed_errs.insert(0, issue)
                count += 1
            out.append(
                ModelSnapshotRecord(
                    group_id=group_id,
                    sampled_at=sampled_at,
                    body=body,
                    errors=parsed_errs,
                    error_count=count,
                    data_epoch=int(row.get("data_epoch") or 1),
                )
            )
        return out

    async def prune_snapshots(
        self,
        tenant_id: UUID,
        group_ids: Sequence[UUID],
        *,
        keep: int = 100,
    ) -> int:
        if not group_ids:
            return 0
        bounded_keep = max(1, int(keep))
        db = tenant_database_name(tenant_id, prefix=self._client.config.db_prefix)
        total_deleted = 0
        for gid in group_ids:
            fq = quote_fq_table(db, model_snapshot_subtable_name(gid))
            try:
                rows = await self._client.query_rows(
                    f"SELECT `ts` FROM {fq} ORDER BY `ts` DESC LIMIT {bounded_keep + 1}"
                )
            except TDEngineError as exc:
                if _is_missing_td_object(exc):
                    continue
                raise
            if len(rows) <= bounded_keep:
                continue
            cutoff_ts = _utc(rows[bounded_keep].get("ts"))
            if cutoff_ts is None:
                continue
            cutoff_us = to_td_timestamp_us(cutoff_ts)
            try:
                total_deleted += await self._client.execute_sql(f"DELETE FROM {fq} WHERE `ts` <= {cutoff_us}")
            except TDEngineError as exc:
                if not _is_missing_td_object(exc):
                    raise
        return total_deleted

    async def delete_model_snapshots(self, tenant_id: UUID, group_id: UUID) -> None:
        db = tenant_database_name(tenant_id, prefix=self._client.config.db_prefix)
        fq = quote_fq_table(db, model_snapshot_subtable_name(group_id))
        try:
            await self._client.execute_sql(f"DROP TABLE IF EXISTS {fq}")
        except TDEngineError as exc:
            if not _is_missing_td_object(exc):
                raise

    async def clear_epoch(self, tenant_id: UUID, max_epoch: int) -> int:
        db = tenant_database_name(tenant_id, prefix=self._client.config.db_prefix)
        try:
            subtables = await self._client.list_subtables(db, stable=MODEL_SNAPSHOTS_STABLE)
        except TDEngineError as exc:
            if _is_missing_td_object(exc):
                return 0
            raise
        deleted = 0
        for sub in subtables:
            fq = quote_fq_table(db, sub)
            try:
                deleted += await self._client.execute_sql(f"DELETE FROM {fq} WHERE `data_epoch` <= {int(max_epoch)}")
            except TDEngineError as exc:
                if not _is_missing_td_object(exc):
                    raise
        return deleted


class TDengineHistoryRepository:
    """``HistoricalValueProvider`` backed by TDengine Operational & Managed History."""

    def __init__(self, client: TDEngineClient | op2.OfflineOperationalV2) -> None:
        self._client = client
        self.operational_v2 = isinstance(client, op2.OfflineOperationalV2)

    @property
    def client(self) -> TDEngineClient:
        return self._client

    async def _signal_meta_map(
        self,
        session: AsyncSession | None,
        tenant_id: UUID,
        signal_ids: Sequence[UUID],
    ) -> dict[UUID, dict[str, Any]]:
        out: dict[UUID, dict[str, Any]] = {}
        if not signal_ids:
            return out
        if isinstance(session, AsyncSession):
            try:
                async with session.begin_nested():
                    res = await session.execute(
                        sa_text(
                            """
                            SELECT id, data_type, expected_interval_ms, unit
                            FROM signal_definitions
                            WHERE tenant_id = :tenant_id AND id = ANY(:ids)
                            """
                        ),
                        {"tenant_id": tenant_id, "ids": list(signal_ids)},
                    )
                    for r in res.mappings().all():
                        out[UUID(str(r["id"]))] = dict(r)
            except SQLAlchemyError:
                out = {}

        missing = [sid for sid in signal_ids if sid not in out]
        if missing:
            db = tenant_database_name(tenant_id, prefix=self._client.config.db_prefix)
            try:
                existing = set(await self._client.list_subtables(db))
            except TDEngineError as exc:
                if _is_missing_td_object(exc):
                    existing = set()
                else:
                    raise
            if existing:
                for sid in missing:
                    for vtype in ("float64", "int64", "bool", "string", "json"):
                        candidate = op_subtable_name(sid, vtype)
                        if candidate in existing:
                            out[sid] = {
                                "id": sid,
                                "data_type": vtype,
                                "expected_interval_ms": None,
                                "unit": None,
                            }
                            break
        return out

    async def _managed_binding(
        self,
        session: AsyncSession | None,
        tenant_id: UUID,
        signal_id: UUID,
        *,
        dataset_id: UUID | None = None,
    ) -> dict[str, Any] | None:
        if not isinstance(session, AsyncSession):
            return None
        params: dict[str, Any] = {"tenant_id": tenant_id, "signal_id": signal_id}
        ds_filter = ""
        if dataset_id is not None:
            ds_filter = " AND r.dataset_id = :dataset_id"
            params["dataset_id"] = dataset_id
        try:
            async with session.begin_nested():
                row = (
                    await session.execute(
                        sa_text(
                            f"""
                            SELECT r.td_database, r.td_stable, r.td_subtable, r.dataset_id, r.value_type,
                                   r.status AS registry_status,
                                   ds.dataset_key, ds.status AS dataset_status,
                                   d.status AS design_status,
                                   fb.field_key,
                                   COALESCE(rp.policy_json, '{{}}'::jsonb) AS policy_json,
                                   COALESCE(rp.mode, 'ON_CHANGE') AS recording_mode,
                                   COALESCE(rp.enabled, TRUE) AS policy_enabled,
                                   s.expected_interval_ms
                            FROM storage_physical_registry r
                            JOIN storage_datasets ds ON ds.id = r.dataset_id
                            JOIN storage_designs d ON d.id = r.design_id
                            JOIN signal_definitions s ON s.id = r.signal_id
                            JOIN storage_field_bindings fb
                              ON fb.dataset_id = r.dataset_id AND fb.signal_id = r.signal_id
                            LEFT JOIN storage_recording_policies rp
                              ON rp.dataset_id = r.dataset_id
                            WHERE r.tenant_id = :tenant_id
                              AND r.tier = 'MANAGED'
                              AND r.signal_id = :signal_id
                              AND r.status IN ('ACTIVE', 'PAUSED')
                              {ds_filter}
                            ORDER BY CASE WHEN r.status = 'ACTIVE' THEN 0 ELSE 1 END,
                                     d.updated_at DESC NULLS LAST,
                                     r.updated_at DESC
                            LIMIT 1
                            """
                        ),
                        params,
                    )
                ).mappings().first()
                return dict(row) if row else None
        except SQLAlchemyError:
            return None

    async def _model_field_binding(
        self,
        session: AsyncSession | None,
        tenant_id: UUID,
        signal_id: UUID,
    ) -> dict[str, Any] | None:
        """A Managed recording written from a Data Model field (``storage_bindings.model_field``).

        The recorder writes model-field rows into ``physical_db.physical_subtable`` with the value in
        ``target_column``; those rows have no ``storage_physical_registry``/dataset entry, so the
        dataset-based lookup above cannot see them. One physical subtable exists per (machine,
        field), so the binding that belongs to *this* signal is the one whose storage object carries
        the signal's machine in ``tags_json.machine_ref`` and the signal key in ``tags_json.field_key``
        (``output_groups.resource_id`` is NULL for model-field output groups and cannot be used).
        """
        if not isinstance(session, AsyncSession):
            return None
        try:
            async with session.begin_nested():
                row = (
                    await session.execute(
                        sa_text(
                            """
                            SELECT sb.physical_db AS td_database,
                                   sb.physical_subtable AS td_subtable,
                                   sb.target_column AS field_key,
                                   sb.model_field_path,
                                   s.data_type AS value_type,
                                   s.expected_interval_ms,
                                   'ON_CHANGE' AS recording_mode
                            FROM storage_bindings sb
                            JOIN signal_definitions s ON s.id = :signal_id
                            JOIN storage_objects o ON o.id = sb.subtable_id
                            WHERE sb.tenant_id = :tenant_id
                              AND sb.source_kind = 'model_field'
                              AND sb.status = 'ACTIVE'
                              AND sb.physical_db IS NOT NULL
                              AND sb.physical_subtable IS NOT NULL
                              AND s.resource_id IS NOT NULL
                              AND sb.model_field_path = s.key
                              AND o.tags_json->>'machine_ref' = s.resource_id::text
                              AND o.tags_json->>'field_key' = s.key
                            ORDER BY sb.updated_at DESC NULLS LAST
                            LIMIT 1
                            """
                        ),
                        {"tenant_id": tenant_id, "signal_id": signal_id},
                    )
                ).mappings().first()
                return dict(row) if row else None
        except SQLAlchemyError:
            return None

    async def _query_operational_rows(
        self,
        tenant_id: UUID,
        *,
        signal_id: UUID,
        value_type: str,
        start: datetime,
        end: datetime,
        limit: int,
        active_epoch: int,
        cursor_tuple: tuple[int, str] | None = None,
        newest: bool = False,
        strict_epoch: bool = False,
    ) -> list[HistoricalPoint]:
        """Rows of the window in ascending order. ``newest=True`` (no cursor) returns the most recent
        ``limit`` rows instead of the oldest ones (R1-A P1-10: a sparkline must end at "now")."""
        db = tenant_database_name(tenant_id, prefix=self._client.config.db_prefix)
        subtable = (op2.table_name if self.operational_v2 else op_subtable_name)(signal_id, value_type)
        fq = quote_fq_table(db, subtable)
        start_us = to_td_timestamp_us(start)
        end_us = to_td_timestamp_us(end)
        epoch_op = "=" if strict_epoch or self.operational_v2 else ">="
        where = f"`ts` >= {start_us} AND `ts` < {end_us} AND `data_epoch` {epoch_op} {int(active_epoch)}"
        if cursor_tuple is not None:
            if self.operational_v2:
                stamp, key = cursor_tuple
                # parse_key accepts only the canonical, lossless ASCII epoch/UID encoding.
                where += f" AND (`ts` > {stamp} OR (`ts` = {stamp} AND `op_key` > {quote_str(op2.parse_key(key))}))"
            else:
                where += f" AND `ts` >= {cursor_tuple[0]}"
        direction = "DESC" if newest and cursor_tuple is None else "ASC"
        order = f"`ts` {direction}" + (f", `op_key` {direction}" if self.operational_v2 else "")
        fetch_cap = min(limit + 8, 10_000)
        try:
            rows = await self._client.query_rows(
                f"SELECT `ts`, `val`, `acquired_at`, `source_time`, `raw_quality`, `reason_code`, "
                f"`origin`, `unit`, `event_uid`, `config_rev`, `data_epoch`, `record_kind` "
                f"FROM {fq} WHERE {where} ORDER BY {order} LIMIT {fetch_cap}"
            )
        except TDEngineError as exc:
            if _is_missing_td_object(exc):
                return []
            raise

        points: list[HistoricalPoint] = []
        for r in rows:
            ts_dt = _utc(r.get("ts"))
            if ts_dt is None:
                continue
            ts_us = to_td_timestamp_us(ts_dt)
            ev_uid = str(r.get("event_uid") or "")
            identity = op2.event_key(r["data_epoch"], ev_uid) if self.operational_v2 else ev_uid
            pt_id = _synthetic_point_id(signal_id, ts_us, identity)
            if cursor_tuple is not None and not self.operational_v2 and (ts_us, pt_id) <= cursor_tuple:
                continue
            acq_dt = _utc(r.get("acquired_at")) or ts_dt
            src_dt = _utc(r.get("source_time"))
            decoded_val = _decode_td_value(r.get("val"), value_type)
            points.append(
                HistoricalPoint(
                    id=pt_id,
                    event_uid=ev_uid,
                    signal_id=signal_id,
                    event_time=ts_dt,
                    received_time=acq_dt,
                    source_time=src_dt,
                    value_type=value_type,
                    value=decoded_val,
                    unit=r.get("unit"),
                    quality=str(r.get("raw_quality") or ("UNCERTAIN" if strict_epoch else "GOOD")),
                    reason_code=r.get("reason_code"),
                    origin=str(r.get("origin") or "LIVE"),
                    config_revision=int(r.get("config_rev") or 1),
                    data_epoch=int(r.get("data_epoch") or 1),
                    record_kind=str(r.get("record_kind") or "RAW_OPERATIONAL"),  # type: ignore[arg-type]
                    virtual=False,
                    dataset_id=None,
                )
            )
        if self.operational_v2:
            points.sort(key=lambda p: (p.event_time, p.data_epoch, p.event_uid))
        else:
            points.sort(key=lambda p: (to_td_timestamp_us(p.event_time), p.id))
        if newest and cursor_tuple is None:
            return points[-limit:]
        return points[:limit]

    async def _query_managed_rows(
        self,
        binding: Mapping[str, Any],
        *,
        signal_id: UUID,
        start: datetime,
        end: datetime,
        limit: int,
        active_epoch: int,
        unit: str | None = None,
        cursor_tuple: tuple[int, str] | None = None,
        newest: bool = False,
        strict_epoch: bool = False,
    ) -> list[HistoricalPoint]:
        db = str(binding["td_database"])
        subtable = str(binding["td_subtable"])
        field_key = str(binding["field_key"])
        vtype = str(binding.get("value_type") or "float64")
        dataset_uuid = UUID(str(binding["dataset_id"]))
        fq = quote_fq_table(db, subtable)
        col = quote_ident(field_key, kind="column")
        start_us = to_td_timestamp_us(start)
        end_us = to_td_timestamp_us(end)
        epoch_op = "=" if strict_epoch else ">="
        where = f"`ts` >= {start_us} AND `ts` < {end_us} AND `data_epoch` {epoch_op} {int(active_epoch)}"
        if cursor_tuple is not None:
            where += f" AND `ts` >= {cursor_tuple[0]}"
        fetch_cap = min(limit + 8, 10_000)
        descending = newest and cursor_tuple is None
        try:
            rows = await self._client.query_rows(
                f"SELECT `ts`, {col} AS `val`, `acquired_at`, `source_time`, `raw_quality`, `reason_code`, "
                f"`event_uid`, `data_epoch`, `record_kind` "
                f"FROM {fq} WHERE {where} ORDER BY `ts` {'DESC' if descending else 'ASC'} LIMIT {fetch_cap}"
            )
        except TDEngineError as exc:
            if _is_missing_td_object(exc):
                return []
            raise

        points: list[HistoricalPoint] = []
        for r in rows:
            ts_dt = _utc(r.get("ts"))
            if ts_dt is None:
                continue
            ts_us = to_td_timestamp_us(ts_dt)
            ev_uid = str(r.get("event_uid") or "")
            pt_id = _synthetic_point_id(signal_id, ts_us, ev_uid)
            if cursor_tuple is not None and (ts_us, pt_id) <= cursor_tuple:
                continue
            acq_dt = _utc(r.get("acquired_at")) or ts_dt
            src_dt = _utc(r.get("source_time"))
            decoded_val = _decode_td_value(r.get("val"), vtype)
            points.append(
                HistoricalPoint(
                    id=pt_id,
                    event_uid=ev_uid,
                    signal_id=signal_id,
                    event_time=ts_dt,
                    received_time=acq_dt,
                    source_time=src_dt,
                    value_type=vtype,
                    value=decoded_val,
                    unit=unit,
                    quality=str(r.get("raw_quality") or ("UNCERTAIN" if strict_epoch else "GOOD")),
                    reason_code=r.get("reason_code"),
                    origin="MANAGED",
                    config_revision=1,
                    data_epoch=int(r.get("data_epoch") or 1),
                    record_kind=str(r.get("record_kind") or "MANAGED_RECORDED"),  # type: ignore[arg-type]
                    virtual=False,
                    dataset_id=dataset_uuid,
                )
            )
        points.sort(key=lambda p: (to_td_timestamp_us(p.event_time), p.id))
        return points[-limit:] if descending else points[:limit]

    async def _query_model_field_rows(
        self,
        binding: Mapping[str, Any],
        *,
        signal_id: UUID,
        start: datetime,
        end: datetime,
        limit: int,
        active_epoch: int,
        unit: str | None = None,
        cursor_tuple: tuple[int, str] | None = None,
        newest: bool = False,
    ) -> list[HistoricalPoint]:
        """Rows of a Managed recording whose columns are the model-recorder audit schema
        (``ts``/``value_*``/``quality``/``source_timestamp``), not the dataset schema.

        ``newest=True`` (no cursor) reads back from the end of the window so a caller asking for the
        most recent rows does not get the oldest ones; the returned list stays ascending.
        """
        db = str(binding["td_database"])
        subtable = str(binding["td_subtable"])
        field_key = str(binding["field_key"])
        vtype = str(binding.get("value_type") or "float64")
        fq = quote_fq_table(db, subtable)
        col = quote_ident(field_key, kind="column")
        start_us = to_td_timestamp_us(start)
        end_us = to_td_timestamp_us(end)
        where = f"`ts` >= {start_us} AND `ts` < {end_us} AND `data_epoch` >= {int(active_epoch)}"
        if cursor_tuple is not None:
            where += f" AND `ts` >= {cursor_tuple[0]}"
        fetch_cap = min(limit + 8, 10_000)
        descending = newest and cursor_tuple is None
        try:
            rows = await self._client.query_rows(
                f"SELECT `ts`, {col} AS `val`, `source_timestamp`, `publish_timestamp`, `quality`, "
                f"`quality_reason`, `is_null`, `data_epoch`, `event_key` "
                f"FROM {fq} WHERE {where} ORDER BY `ts` {'DESC' if descending else 'ASC'} LIMIT {fetch_cap}"
            )
        except TDEngineError as exc:
            if _is_missing_td_object(exc):
                return []
            raise

        points: list[HistoricalPoint] = []
        for r in rows:
            ts_dt = _utc(r.get("ts"))
            if ts_dt is None:
                continue
            ts_us = to_td_timestamp_us(ts_dt)
            ev_uid = str(r.get("event_key") or "")
            pt_id = _synthetic_point_id(signal_id, ts_us, ev_uid)
            if cursor_tuple is not None and (ts_us, pt_id) <= cursor_tuple:
                continue
            if bool(r.get("is_null")):
                continue  # a null-state transition carries no reading
            pub_dt = _utc(r.get("publish_timestamp")) or ts_dt
            src_dt = _utc(r.get("source_timestamp"))
            points.append(
                HistoricalPoint(
                    id=pt_id,
                    event_uid=ev_uid,
                    signal_id=signal_id,
                    event_time=ts_dt,
                    received_time=pub_dt,
                    source_time=src_dt,
                    value_type=vtype,
                    value=_decode_td_value(r.get("val"), vtype),
                    unit=unit,
                    quality=str(r.get("quality") or "GOOD"),
                    reason_code=r.get("quality_reason"),
                    origin="MANAGED",
                    config_revision=1,
                    data_epoch=int(r.get("data_epoch") or 1),
                    record_kind="MANAGED_RECORDED",
                    virtual=False,
                    dataset_id=None,
                )
            )
        points.sort(key=lambda p: (to_td_timestamp_us(p.event_time), p.id))
        # A descending read fetched the newest rows; keep the newest `limit`, still ascending.
        return points[-limit:] if descending else points[:limit]

    async def _pre_window_seed(
        self,
        *,
        db: str,
        subtable: str,
        val_col_sql: str,
        value_type: str,
        signal_id: UUID,
        start: datetime,
        active_epoch: int,
        origin: str,
        unit: str | None,
        dataset_id: UUID | None,
    ) -> HistoricalPoint | None:
        fq = quote_fq_table(db, subtable)
        start_us = to_td_timestamp_us(start)
        try:
            rows = await self._client.query_rows(
                f"SELECT `ts`, {val_col_sql} AS `val`, `acquired_at`, `source_time`, `raw_quality`, `reason_code`, "
                f"`event_uid`, `data_epoch`, `record_kind` "
                f"FROM {fq} WHERE `ts` < {start_us} AND `data_epoch` >= {int(active_epoch)} "
                "ORDER BY `ts` DESC LIMIT 1"
            )
        except TDEngineError as exc:
            if _is_missing_td_object(exc):
                return None
            raise
        if not rows:
            return None
        r = rows[0]
        ts_dt = _utc(r.get("ts"))
        if ts_dt is None:
            return None
        ts_us = to_td_timestamp_us(ts_dt)
        ev_uid = str(r.get("event_uid") or "")
        return HistoricalPoint(
            id=_synthetic_point_id(signal_id, ts_us, f"seed:{ev_uid}"),
            event_uid=ev_uid,
            signal_id=signal_id,
            event_time=ts_dt,
            received_time=_utc(r.get("acquired_at")) or ts_dt,
            source_time=_utc(r.get("source_time")),
            value_type=value_type,
            value=_decode_td_value(r.get("val"), value_type),
            unit=unit,
            quality=str(r.get("raw_quality") or "GOOD"),
            reason_code=r.get("reason_code"),
            origin=origin,
            config_revision=1,
            data_epoch=int(r.get("data_epoch") or 1),
            record_kind=str(r.get("record_kind") or "RAW_OPERATIONAL"),  # type: ignore[arg-type]
            virtual=True,
            dataset_id=dataset_id,
        )

    async def query_raw(
        self,
        tenant_id: UUID,
        *,
        signal_id: UUID,
        start: datetime,
        end: datetime,
        limit: int,
        cursor: str | None = None,
        mode: Literal["operational", "recorded", "reconstructed"] = "operational",
        dataset_id: UUID | None = None,
        session: AsyncSession | None = None,
        value_type: str | None = None,
        active_epoch: int | None = None,
        order: Literal["oldest", "newest"] = "oldest",
        strict_epoch: bool = False,
    ) -> HistoricalPage:
        """``order="newest"`` (operational, first page) returns the most recent ``limit`` rows of the
        window instead of the oldest ones (R1-A P1-10); the default keeps the paging contract of
        ``/api/v1/observations/history`` (ascending pages with ``next_cursor``)."""
        start_utc = _utc(start)
        end_utc = _utc(end)
        if start_utc is None or end_utc is None or end_utc <= start_utc:
            raise AppError(422, "RANGE", "Invalid time range.")
        if end_utc - start_utc > timedelta(days=31):
            raise AppError(422, "RANGE", "Split the range into windows of at most 31 days.")

        bounded_limit = min(max(int(limit), 1), 2000)
        if self.operational_v2 and (
            mode != "operational" or not value_type or active_epoch is None or tenant_id != self._client.tenant_id
        ):
            raise op2.PilotError("UNSUPPORTED_SHADOW_QUERY")
        cursor_tuple = _parse_cursor(cursor, composite=self.operational_v2)
        eff_epoch = active_epoch if active_epoch is not None else await _active_epoch_for(session, tenant_id)

        # External readers have already resolved the exact tenant, signal and type.
        # Avoid a redundant metadata lookup and its legacy TDengine subtable discovery.
        if (strict_epoch or self.operational_v2) and mode == "operational" and value_type:
            sig_meta = {}
        else:
            meta_map = await self._signal_meta_map(session, tenant_id, [signal_id])
            sig_meta = meta_map.get(signal_id, {})
        eff_vtype = value_type or sig_meta.get("data_type")
        unit = sig_meta.get("unit")
        expected_interval_ms = sig_meta.get("expected_interval_ms")

        if mode == "operational":
            if not eff_vtype:
                return HistoricalPage(items=[], next_cursor=None, downsampled=False, fidelity="operational_full")
            pts = await self._query_operational_rows(
                tenant_id,
                signal_id=signal_id,
                value_type=str(eff_vtype),
                start=start_utc,
                end=end_utc,
                limit=bounded_limit + 1,
                active_epoch=eff_epoch,
                cursor_tuple=cursor_tuple,
                strict_epoch=strict_epoch,
                newest=order == "newest" and cursor_tuple is None,
            )
            next_cur = None
            notes: list[str] = []
            if len(pts) > bounded_limit:
                if order == "newest" and cursor_tuple is None:
                    # First page = the most recent rows of the window (never the oldest minutes).
                    pts = pts[-bounded_limit:]
                    notes.append(f"Showing the most recent {bounded_limit} rows of the window.")
                else:
                    last_pt = pts[bounded_limit - 1]
                    position = op2.event_key(last_pt.data_epoch, last_pt.event_uid) if self.operational_v2 else last_pt.id
                    next_cur = _format_cursor(last_pt.event_time, position)
                    pts = pts[:bounded_limit]
            return HistoricalPage(items=pts, next_cursor=next_cur, downsampled=False, fidelity="operational_full",
                                  coverage_notes=notes)

        binding = await self._managed_binding(session, tenant_id, signal_id, dataset_id=dataset_id)
        if mode == "recorded":
            if binding is None:
                if dataset_id is not None:
                    raise AppError(404, "DATASET_NOT_FOUND", "Managed dataset binding not found for signal.")
                # A Managed recording of a Data Model field has no dataset row; read its physical
                # table by the model field that matches this signal's machine and name.
                model_field = await self._model_field_binding(session, tenant_id, signal_id)
                if model_field is not None:
                    want_newest = order == "newest" and cursor_tuple is None
                    pts = await self._query_model_field_rows(
                        model_field,
                        signal_id=signal_id,
                        start=start_utc,
                        end=end_utc,
                        limit=bounded_limit + 1,
                        active_epoch=eff_epoch,
                        unit=unit,
                        cursor_tuple=cursor_tuple,
                        newest=want_newest,
                    )
                    next_cur = None
                    notes = [
                        "Recorded from the Data Model field "
                        f"`{model_field['model_field_path']}` into "
                        f"`{model_field['td_database']}.{model_field['td_subtable']}`."
                    ]
                    if len(pts) > bounded_limit:
                        if want_newest:
                            pts = pts[-bounded_limit:]
                            notes.append(f"Showing the most recent {bounded_limit} rows of the window.")
                        else:
                            last_pt = pts[bounded_limit - 1]
                            next_cur = _format_cursor(last_pt.event_time, last_pt.id)
                            pts = pts[:bounded_limit]
                    return HistoricalPage(
                        items=pts,
                        next_cursor=next_cur,
                        downsampled=False,
                        fidelity="managed_recorded",
                        coverage_notes=notes,
                    )
                return HistoricalPage(
                    items=[],
                    next_cursor=None,
                    downsampled=False,
                    fidelity="managed_recorded",
                    coverage_notes=["Signal has no active or paused Managed dataset binding; showing 0 recorded events."],
                )
            pts = await self._query_managed_rows(
                binding,
                signal_id=signal_id,
                start=start_utc,
                end=end_utc,
                limit=bounded_limit + 1,
                active_epoch=eff_epoch,
                unit=unit,
                cursor_tuple=cursor_tuple,
                strict_epoch=strict_epoch,
                newest=strict_epoch and order == "newest" and cursor_tuple is None,
            )
            next_cur = None
            if strict_epoch and order == "newest" and cursor_tuple is None:
                pts = pts[-bounded_limit:]
            elif len(pts) > bounded_limit:
                last_pt = pts[bounded_limit - 1]
                next_cur = _format_cursor(last_pt.event_time, last_pt.id)
                pts = pts[:bounded_limit]
            notes: list[str] = []
            if str(binding.get("recording_mode") or "").upper() in {"ON_CHANGE", "INTERVAL"}:
                notes.append(
                    f"Sparse Managed recording ({binding['recording_mode']}): unchanged intervals are compressed."
                )
            return HistoricalPage(
                items=pts,
                next_cursor=next_cur,
                downsampled=False,
                fidelity="managed_recorded",
                coverage_notes=notes,
            )

        # mode == "reconstructed"
        coverage_notes: list[str] = []
        policy_paused = False
        policy_interval_ms: int | None = None
        if binding is not None:
            ds_uuid = UUID(str(binding["dataset_id"]))
            db = str(binding["td_database"])
            subtable = str(binding["td_subtable"])
            field_key = str(binding["field_key"])
            val_col_sql = quote_ident(field_key, kind="column")
            src_vtype = str(binding.get("value_type") or eff_vtype or "float64")
            src_origin = "MANAGED"
            policy_paused = (
                str(binding.get("registry_status") or "").upper() == "PAUSED"
                or str(binding.get("dataset_status") or "").upper() == "PAUSED"
                or str(binding.get("design_status") or "").upper() == "PAUSED"
            )
            raw_pj = binding.get("policy_json")
            if isinstance(raw_pj, str):
                try:
                    raw_pj = json.loads(raw_pj)
                except json.JSONDecodeError:
                    raw_pj = {}
            if isinstance(raw_pj, Mapping) and raw_pj.get("interval_ms"):
                try:
                    policy_interval_ms = int(raw_pj["interval_ms"])
                except (TypeError, ValueError):
                    policy_interval_ms = None
            events = await self._query_managed_rows(
                binding,
                signal_id=signal_id,
                start=start_utc,
                end=end_utc,
                limit=5000,
                active_epoch=eff_epoch,
                unit=unit,
                cursor_tuple=None,
            )
        else:
            if dataset_id is not None:
                raise AppError(404, "DATASET_NOT_FOUND", "Managed dataset binding not found for signal.")
            if not eff_vtype:
                return HistoricalPage(items=[], next_cursor=None, downsampled=False, fidelity="reconstructed")
            ds_uuid = None
            db = tenant_database_name(tenant_id, prefix=self._client.config.db_prefix)
            subtable = op_subtable_name(signal_id, str(eff_vtype))
            val_col_sql = "`val`"
            src_vtype = str(eff_vtype)
            src_origin = "LIVE"
            coverage_notes.append("No Managed dataset binding found; reconstructed from full Operational History.")
            events = await self._query_operational_rows(
                tenant_id,
                signal_id=signal_id,
                value_type=src_vtype,
                start=start_utc,
                end=end_utc,
                limit=5000,
                active_epoch=eff_epoch,
                cursor_tuple=None,
            )

        pre_seed = await self._pre_window_seed(
            db=db,
            subtable=subtable,
            val_col_sql=val_col_sql,
            value_type=src_vtype,
            signal_id=signal_id,
            start=start_utc,
            active_epoch=eff_epoch,
            origin=src_origin,
            unit=unit,
            dataset_id=ds_uuid,
        )

        eff_interval_ms = expected_interval_ms
        if policy_interval_ms is not None:
            eff_interval_ms = max(int(eff_interval_ms or 0), policy_interval_ms)
        stale_after_ms = canonical_stale_after_ms(eff_interval_ms)
        hold_delta = timedelta(milliseconds=stale_after_ms)

        timeline: list[HistoricalPoint] = []
        held_anchor: HistoricalPoint | None = None

        if pre_seed is not None:
            pre_valid = (
                pre_seed.quality in {"GOOD", "UNCERTAIN"}
                and pre_seed.value is not None
                and pre_seed.record_kind not in {"gap_marker", "interval_null"}
            )
            if not policy_paused and pre_valid and start_utc <= pre_seed.event_time + hold_delta:
                seed_pt = HistoricalPoint(
                    id=_synthetic_point_id(signal_id, to_td_timestamp_us(start_utc), f"seed:{pre_seed.event_uid}"),
                    event_uid=f"seed:{pre_seed.event_uid}",
                    signal_id=signal_id,
                    event_time=start_utc,
                    received_time=start_utc,
                    source_time=pre_seed.source_time,
                    value_type=src_vtype,
                    value=pre_seed.value,
                    unit=unit,
                    quality=pre_seed.quality,
                    reason_code="RECONSTRUCTED_PRE_WINDOW_SEED",
                    origin="RECONSTRUCTED",
                    config_revision=pre_seed.config_revision,
                    data_epoch=pre_seed.data_epoch,
                    record_kind="RECONSTRUCTED_STEP",
                    virtual=True,
                    dataset_id=ds_uuid,
                )
                timeline.append(seed_pt)
                held_anchor = pre_seed

        def _maybe_insert_gap(until_ts: datetime) -> None:
            nonlocal held_anchor
            if held_anchor is None:
                return
            gap_ts = held_anchor.event_time + hold_delta
            if gap_ts < until_ts and start_utc <= gap_ts < end_utc:
                gap_us = to_td_timestamp_us(gap_ts)
                timeline.append(
                    HistoricalPoint(
                        id=_synthetic_point_id(signal_id, gap_us, f"gap:{gap_us}"),
                        event_uid=f"gap:{gap_us}",
                        signal_id=signal_id,
                        event_time=gap_ts,
                        received_time=gap_ts,
                        source_time=None,
                        value_type=src_vtype,
                        value=None,
                        unit=unit,
                        quality="STALE",
                        reason_code="STALE_NO_DATA",
                        origin="RECONSTRUCTED",
                        config_revision=1,
                        data_epoch=held_anchor.data_epoch,
                        record_kind="RECONSTRUCTED_STEP",
                        virtual=True,
                        dataset_id=ds_uuid,
                    )
                )
                held_anchor = None

        for ev in events:
            _maybe_insert_gap(ev.event_time)
            timeline.append(ev)
            ev_valid = (
                ev.quality in {"GOOD", "UNCERTAIN"}
                and ev.record_kind not in {"gap_marker", "interval_null"}
                and not policy_paused
            )
            if ev_valid and ev.value is not None:
                held_anchor = ev
            else:
                held_anchor = None

        reconstruct_horizon = min(end_utc, _utcnow())
        _maybe_insert_gap(reconstruct_horizon)

        if cursor_tuple is not None:
            timeline = [p for p in timeline if (to_td_timestamp_us(p.event_time), p.id) > cursor_tuple]

        next_cur = None
        if len(timeline) > bounded_limit:
            last_pt = timeline[bounded_limit - 1]
            next_cur = _format_cursor(last_pt.event_time, last_pt.id)
            timeline = timeline[:bounded_limit]

        return HistoricalPage(
            items=timeline,
            next_cursor=next_cur,
            downsampled=False,
            fidelity="reconstructed",
            coverage_notes=coverage_notes,
        )

    async def aggregate(
        self,
        tenant_id: UUID,
        *,
        signal_ids: list[UUID],
        start: datetime,
        end: datetime,
        bucket_ms: int,
        fn: Literal["min", "max", "avg", "count", "sum"],
        session: AsyncSession | None = None,
        active_epoch: int | None = None,
    ) -> list[HistoricalBucket]:
        start_utc = _utc(start)
        end_utc = _utc(end)
        if start_utc is None or end_utc is None:
            raise AppError(422, "RANGE", "Invalid time range.")
        validate_aggregate(signal_ids, start_utc, end_utc, bucket_ms, fn)
        if not signal_ids:
            return []

        eff_epoch = active_epoch if active_epoch is not None else await _active_epoch_for(session, tenant_id)
        meta_map = await self._signal_meta_map(session, tenant_id, signal_ids)
        db = tenant_database_name(tenant_id, prefix=self._client.config.db_prefix)
        start_us = to_td_timestamp_us(start_utc)
        end_us = to_td_timestamp_us(end_utc)
        # Keep the denominator in the same snapshot as the GOOD_ONLY
        # result. Filtering the entire query would erase BAD and null rows.
        eligible = "CASE WHEN `raw_quality` = 'GOOD' AND `val` IS NOT NULL THEN `val` END"
        fn_sql = f"{fn.upper()}({eligible})"

        buckets: list[HistoricalBucket] = []
        for sid in sorted(dict.fromkeys(signal_ids), key=str):
            vtype = str((meta_map.get(sid) or {}).get("data_type") or "").lower()
            if vtype not in _NUMERIC_TYPES:
                continue
            fq = quote_fq_table(db, op_subtable_name(sid, vtype))
            try:
                rows = await self._client.query_rows(
                    f"SELECT _WSTART AS `bucket`, {fn_sql} AS `value`, COUNT({eligible}) AS `sample_count`, "
                    "COUNT(*) AS `observed_count`, "
                    "COUNT(CASE WHEN `raw_quality` = 'GOOD' THEN 1 END) AS `good_quality_count` "
                    f"FROM {fq} "
                    f"WHERE `ts` >= {start_us} AND `ts` < {end_us} "
                    f"AND `data_epoch` >= {int(eff_epoch)} "
                    f"INTERVAL({int(bucket_ms)}a) FILL(NONE) ORDER BY `bucket` ASC LIMIT {MAX_ROWS - len(buckets) + 1}"
                )
            except TDEngineError as exc:
                if _is_missing_td_object(exc):
                    continue
                raise

            if len(rows) + len(buckets) > MAX_ROWS:
                raise AppError(422, "HISTORY_TOO_LARGE", "Increase bucket_ms or use a shorter window.")
            for r in rows:
                b_dt = _utc(r.get("bucket"))
                if b_dt is None:
                    continue
                cnt = int(r.get("sample_count") or 0)
                raw_v = r.get("value")
                val_f: float | None = None
                if raw_v is not None:
                    f = float(raw_v)
                    val_f = f if math.isfinite(f) else None
                buckets.append(
                    HistoricalBucket(
                        signal_id=sid,
                        bucket=b_dt,
                        value=val_f,
                        good_count=cnt,
                        sample_count=cnt,
                        observed_count=int(r["observed_count"]),
                        good_quality_count=int(r["good_quality_count"]),
                    )
                )

        buckets.sort(key=lambda b: (str(b.signal_id), b.bucket))
        return buckets

    async def value_at(
        self,
        tenant_id: UUID,
        *,
        signal_id: UUID,
        at: datetime,
        axis: Literal["source", "event"] = "event",
        lookback_ms: int | None = None,
        session: AsyncSession | None = None,
        active_epoch: int | None = None,
    ) -> tuple[Any, str | None, datetime | None] | None:
        batch = await self.value_at_batch(
            tenant_id,
            requests=[(signal_id, at, axis)],
            lookback_ms=lookback_ms,
            session=session,
            active_epoch=active_epoch,
        )
        hit = batch.get((str(signal_id), at))
        if hit is None:
            return None
        val, qual, src_ts, _rcv_ts = hit
        return (val, qual, src_ts)

    async def value_at_batch(
        self,
        tenant_id: UUID,
        *,
        requests: Sequence[tuple[UUID | str, datetime, str]],
        lookback_ms: int | None = None,
        session: AsyncSession | None = None,
        active_epoch: int | None = None,
    ) -> dict[tuple[str, datetime], tuple[Any, str, datetime | None, datetime | None] | None]:
        if not requests:
            return {}
        eff_epoch = active_epoch if active_epoch is not None else await _active_epoch_for(session, tenant_id)
        unique_sids = list({UUID(str(sid)) for sid, _at, _mode in requests})
        meta_map = await self._signal_meta_map(session, tenant_id, unique_sids)
        db = tenant_database_name(tenant_id, prefix=self._client.config.db_prefix)

        out: dict[tuple[str, datetime], tuple[Any, str, datetime | None, datetime | None] | None] = {}

        # ``at`` lookups are single-row *point* queries, so they must stay tightly
        # bounded on the primary key (``ts``).  Without a ``ts`` window TDengine
        # cannot use the index and scans the entire stable (millions of rows on
        # every model-evaluation cycle).  We try a narrow window first, widen if
        # nothing was found, and only then fall back to the unbounded scan.
        async def _query_one(sql: str) -> list[dict[str, Any]]:
            try:
                return await self._client.query_rows(sql)
            except TDEngineError as exc:
                if _is_missing_td_object(exc):
                    return []
                raise

        def _select_sql(
            fq: str, norm_mode: str, at_us: int, eff: int, min_clause: str, ts_window: str
        ) -> str:
            if norm_mode == "s":
                return (
                    f"SELECT `ts`, `val`, `raw_quality`, `source_time`, `acquired_at` FROM {fq} "
                    f"WHERE `source_time` IS NOT NULL AND `source_time` <= {at_us}{min_clause}{ts_window} "
                    f"AND `data_epoch` >= {int(eff)} AND `raw_quality` IN ('GOOD', 'UNCERTAIN') "
                    "ORDER BY `source_time` DESC, `ts` DESC LIMIT 1"
                )
            return (
                f"SELECT `ts`, `val`, `raw_quality`, `source_time`, `acquired_at` FROM {fq} "
                f"WHERE `ts` <= {at_us}{min_clause}{ts_window} "
                f"AND `data_epoch` >= {int(eff)} AND `raw_quality` IN ('GOOD', 'UNCERTAIN') "
                "ORDER BY `ts` DESC LIMIT 1"
            )

        async def _resolve(
            fq: str, vtype: str, norm_mode: str, at_us: int, lookback: int | None
        ) -> tuple[Any, str, datetime | None, datetime | None] | None:
            def window(lo_us: int) -> str:
                lo = max(0, lo_us)
                hi = at_us + 300_000_000  # tolerate small clock skew on received ts
                if lo > hi:
                    lo = hi
                return f" AND `ts` >= {lo} AND `ts` <= {hi}"

            # ``lookback_ms`` is a hard floor on the caller's time axis: it must survive
            # every attempt, including the unbounded fallback.
            min_clause = ""
            if lookback is not None and lookback > 0:
                floor_us = max(0, at_us - lookback * 1000)
                min_clause = f" AND `{'source_time' if norm_mode == 's' else 'ts'}` >= {floor_us}"

            candidates: list[str] = []
            if norm_mode != "s":
                # ``ts`` is the primary key: ``ts <= at ORDER BY ts DESC LIMIT 1`` already
                # uses the reverse index, so one query is both correct and fast.
                candidates.append("")
            elif lookback is not None and lookback > 0:
                candidates.append(window(at_us - lookback * 1000 - 300_000_000))
                candidates.append("")  # clock skew beyond the window: keep the lookback floor
            else:
                candidates.append(window(at_us - 900_000_000))     # 15 min
                candidates.append(window(at_us - 86_400_000_000))  # 1 day
                candidates.append("")  # last resort

            rows: list[dict[str, Any]] = []
            for ts_window in candidates:
                rows = await _query_one(
                    _select_sql(fq, norm_mode, at_us, eff_epoch, min_clause, ts_window)
                )
                if rows:
                    break
            if not rows:
                return None

            r = rows[0]
            return (
                _decode_td_value(r.get("val"), vtype),
                str(r.get("raw_quality") or "GOOD"),
                _utc(r.get("source_time")),
                _utc(r.get("acquired_at")) or _utc(r.get("ts")),
            )

        # Collapse duplicate (signal, at, axis) requests to a single TDengine round
        # trip, then run the remaining lookups concurrently.
        plan: dict[tuple[str, datetime, str], tuple[str, str, str, int, int] | None] = {}
        for sid_raw, at, mode in requests:
            sid_uuid = UUID(str(sid_raw))
            sid_str = str(sid_raw)
            norm_mode = "s" if mode in {"s", "source"} else "e"
            dedup_key = (str(sid_uuid), at, norm_mode)
            if dedup_key in plan:
                continue
            vtype = str((meta_map.get(sid_uuid) or {}).get("data_type") or "")
            at_utc = _utc(at)
            if not vtype or at_utc is None:
                plan[dedup_key] = None
                continue
            plan[dedup_key] = (
                quote_fq_table(db, op_subtable_name(sid_uuid, vtype)),
                vtype,
                norm_mode,
                to_td_timestamp_us(at_utc),
                int(lookback_ms) if lookback_ms is not None else 0,
            )

        async def _run(
            dedup_key: tuple[str, datetime, str], spec: tuple[str, str, str, int, int] | None
        ):
            if spec is None:
                return dedup_key, None
            fq, vtype, norm_mode, at_us, lookback = spec
            return dedup_key, await _resolve(fq, vtype, norm_mode, at_us, lookback)

        keys = [k for k in plan if plan[k] is not None]
        results: dict[tuple[str, datetime, str], tuple[Any, str, datetime | None, datetime | None] | None] = {}
        if keys:
            gathered = await asyncio.gather(
                *(_run(k, plan[k]) for k in keys), return_exceptions=True
            )
            for item in gathered:
                if isinstance(item, BaseException):
                    raise item
                key, value = item
                results[key] = value

        for sid_raw, at, mode in requests:
            sid_uuid = UUID(str(sid_raw))
            norm_mode = "s" if mode in {"s", "source"} else "e"
            dedup_key = (str(sid_uuid), at, norm_mode)
            if plan.get(dedup_key) is None:
                out[(str(sid_raw), at)] = None
            else:
                out[(str(sid_raw), at)] = results.get(dedup_key)

        return out

    async def fallback_source_times(
        self,
        tenant_id: UUID,
        pairs: Sequence[tuple[UUID | str, datetime]],
        *,
        session: AsyncSession | None = None,
        active_epoch: int | None = None,
    ) -> dict[tuple[str, datetime], datetime | None]:
        if not pairs:
            return {}
        eff_epoch = active_epoch if active_epoch is not None else await _active_epoch_for(session, tenant_id)
        sids = list({UUID(str(sid)) for sid, _ in pairs})
        meta_map = await self._signal_meta_map(session, tenant_id, sids)
        db = tenant_database_name(tenant_id, prefix=self._client.config.db_prefix)

        out: dict[tuple[str, datetime], datetime | None] = {}
        for sid_raw, at in pairs:
            sid_uuid = UUID(str(sid_raw))
            vtype = str((meta_map.get(sid_uuid) or {}).get("data_type") or "")
            at_utc = _utc(at)
            if not vtype or at_utc is None:
                out[(str(sid_raw).lower(), at)] = None
                continue
            fq = quote_fq_table(db, op_subtable_name(sid_uuid, vtype))
            at_us = to_td_timestamp_us(at_utc)
            try:
                rows = await self._client.query_rows(
                    f"SELECT `source_time` FROM {fq} "
                    f"WHERE `ts` = {at_us} AND `data_epoch` >= {int(eff_epoch)} "
                    "ORDER BY `acquired_at` DESC LIMIT 1"
                )
            except TDEngineError as exc:
                if _is_missing_td_object(exc):
                    rows = []
                else:
                    raise
            src_dt = _utc(rows[0].get("source_time")) if rows else None
            out[(str(sid_raw).lower(), at)] = src_dt
        return out

    async def storage_overview_metrics(
        self,
        tenant_id: UUID,
        *,
        active_epoch: int = 1,
        include_disk: bool = True,
    ) -> dict[str, Any]:
        db = tenant_database_name(tenant_id, prefix=self._client.config.db_prefix)
        total_obs = 0
        oldest: datetime | None = None
        newest: datetime | None = None

        # TDengine answers a bare COUNT(*), FIRST(ts) or LAST(ts) from block metadata (30–90 ms each
        # for 8.4 M rows), but combining them in one SELECT, or adding a predicate on a non-timestamp
        # column such as data_epoch, makes it scan every row (2 s idle, 5–15 s under load; run every
        # 5 min per open Overview it was one of the periodic TDengine load spikes, R2-01). So: three
        # metadata queries per STable, and the epoch filter only after a reset (epoch > 1), where the
        # old-epoch rows are deleted anyway and the filter is a safety net.
        epoch_filter = f" WHERE `data_epoch` >= {int(active_epoch)}" if int(active_epoch) > 1 else ""
        for stable in OP_STABLE_COL_TYPES:
            fq_st = quote_fq_table(db, stable)
            try:
                r: dict[str, Any] = {}
                for alias, expr in (("cnt", "COUNT(*)"), ("oldest", "FIRST(`ts`)"), ("newest", "LAST(`ts`)")):
                    part = await self._client.query_rows(f"SELECT {expr} AS `{alias}` FROM {fq_st}{epoch_filter}")
                    if part:
                        r[alias] = part[0].get(alias)
            except TDEngineError as exc:
                if _is_missing_td_object(exc):
                    continue
                raise
            if not r:
                continue
            total_obs += int(r.get("cnt") or 0)
            o_dt = _utc(r.get("oldest"))
            n_dt = _utc(r.get("newest"))
            if o_dt is not None and (oldest is None or o_dt < oldest):
                oldest = o_dt
            if n_dt is not None and (newest is None or n_dt > newest):
                newest = n_dt

        disk_bytes: int | None = None
        if include_disk:
            try:
                disk_bytes = await self._client.measured_disk_bytes(db)
            except Exception:  # noqa: BLE001
                disk_bytes = None

        return {
            "observations": total_obs,
            "oldest": oldest,
            "newest": newest,
            "disk_bytes": disk_bytes,
            "approximate": False,
            "hourly_ingestion_24h": await self._hourly_ingestion_24h(db, active_epoch=active_epoch),
        }

    async def _hourly_ingestion_24h(
        self, database: str, *, active_epoch: int = 1
    ) -> list[dict[str, Any]]:
        """Committed samples per clock hour over the last 24 h, across every operational STable.

        Purely presentational: any TDengine error (missing table, refused connection, unexpected
        result shape) yields an empty list so the Overview falls back to its compact stat grid.
        The caller (``_compute_observation_totals``) already caches this for 5 minutes, so the
        extra per-STable aggregate costs nothing on page refreshes.
        """
        buckets: dict[datetime, int] = {}
        try:
            start_us = to_td_timestamp_us(_utcnow() - timedelta(hours=24))
            epoch_filter = f" AND `data_epoch` >= {int(active_epoch)}" if int(active_epoch) > 1 else ""
            for stable in OP_STABLE_COL_TYPES:
                fq_st = quote_fq_table(database, stable)
                try:
                    rows = await self._client.query_rows(
                        f"SELECT _WSTART AS `bucket_start`, COUNT(*) AS `cnt` FROM {fq_st} "
                        f"WHERE `ts` >= {start_us}{epoch_filter} "
                        f"INTERVAL(3600000a) ORDER BY `bucket_start` ASC"
                    )
                except TDEngineError as exc:
                    if _is_missing_td_object(exc):
                        continue
                    raise
                for row in rows or []:
                    bucket = _utc(row.get("bucket_start"))
                    if bucket is None:
                        continue
                    buckets[bucket] = buckets.get(bucket, 0) + int(row.get("cnt") or 0)
        except Exception:  # noqa: BLE001 - a trend chart must never break the storage totals
            logger.debug("hourly ingestion trend unavailable", exc_info=True)
            return []
        return [
            {"ts": bucket.isoformat().replace("+00:00", "Z"), "hour": bucket.strftime("%H:00"), "count": count}
            for bucket, count in sorted(buckets.items())
        ]

    async def query_replica_buckets(
        self, tenant_id: UUID, *, mapped_source_id: UUID, stream_kind: str, value_type: str,
        active_epoch: int, start_dt: datetime, end_dt: datetime, bucket_ms: int, max_points: int,
        strict_epoch: bool = False,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Bounded numeric series across the requested window, preserving empty intervals."""
        if stream_kind not in {"signal_operational", "signal_recorded"} or value_type not in {"float64", "int64"}:
            raise ValueError("Expected a numeric replica signal")
        db = tenant_database_name(tenant_id, prefix=self._client.config.db_prefix)
        fq = quote_fq_table(db, replica_subtable_name(stream_kind, value_type, mapped_source_id))
        epoch_op = "=" if strict_epoch else ">="
        limit = max(1, int(max_points))
        try:
            result = await self._client.query_rows(
                f"SELECT _WSTART AS bucket, AVG(val) AS mean_v, MIN(val) AS low_v, MAX(val) AS high_v, "
                f"COUNT(val) AS num_v, FIRST(val) AS first_v, LAST(val) AS last_v, "
                # One typed subtable, ordered by its composite (ts, event_key)
                # key as in the raw read. All selectors see the same non-null
                # contributors, including when several keys share a timestamp.
                f"FIRST(ts) AS first_ts, LAST(ts) AS last_ts, "
                f"FIRST(raw_quality) AS first_quality, LAST(raw_quality) AS last_quality FROM {fq} "
                f"WHERE origin_epoch {epoch_op} {max(1, int(active_epoch))} "
                f"AND ts >= {to_td_timestamp_us(start_dt)} AND ts < {to_td_timestamp_us(end_dt)} "
                f"AND raw_quality IN ('GOOD', 'UNCERTAIN') AND val IS NOT NULL "
                f"INTERVAL({max(1000, int(bucket_ms))}a) FILL(NONE) ORDER BY bucket ASC LIMIT {limit + 1}"
            )
        except TDEngineError as exc:
            if _is_missing_td_object(exc):
                return [], False
            raise
        rows = []
        for row in result[:limit]:
            stamp = _utc(row.get("bucket"))
            if stamp is None:
                continue
            rows.append({
                "event_time": max(stamp, start_dt), "stream_kind": stream_kind,
                "value": row["mean_v"], "min": row["low_v"], "max": row["high_v"],
                "count": int(row["num_v"]), "first": row.get("first_v"), "last": row["last_v"],
                "first_ts": _utc(row.get("first_ts")), "last_ts": _utc(row.get("last_ts")),
                "first_quality": row.get("first_quality"), "last_quality": row.get("last_quality"),
            })
        return rows, len(result) > limit

    async def query_replica_history(
        self,
        tenant_id: UUID,
        *,
        mapped_source_id: UUID,
        stream_kinds: Sequence[str],
        value_type: str | None,
        active_epoch: int,
        start_dt: datetime,
        end_dt: datetime,
        max_points: int,
        strict_epoch: bool = False,
        newest: bool = False,
        at_offset: int = 0,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Query Central TDengine replicated subtables (`rep_*`) for Historian/Dashboard (EDGE-004).

        Returns ``(rows, truncated)`` where each row has ``event_time``, ``source_time``,
        ``value``, ``source_quality``, ``stream_kind``, ``event_key``.
        """
        db = tenant_database_name(tenant_id, prefix=self._client.config.db_prefix)
        start_us = to_td_timestamp_us(start_dt)
        end_us = to_td_timestamp_us(end_dt)
        limit_plus = max(1, int(max_points)) + 1
        epoch_op = "=" if strict_epoch else ">="
        direction = "DESC" if newest else "ASC"

        candidate_vts: list[str]
        if value_type and str(value_type).lower() in REPLICA_STABLES:
            candidate_vts = [str(value_type).lower()]
        else:
            candidate_vts = ["float64", "int64", "bool", "string", "json"]

        if at_offset and (newest or len(stream_kinds) != 1 or len(candidate_vts) != 1):
            raise AppError(422, "INVALID_CURSOR", "A replica cursor requires one typed, ascending stream.")
        offset_sql = f" OFFSET {int(at_offset)}" if at_offset else ""
        collected: list[dict[str, Any]] = []
        seen_subtables: set[str] = set()
        for skind in stream_kinds:
            for vt in candidate_vts:
                sub = replica_subtable_name(skind, vt, mapped_source_id)
                if sub in seen_subtables:
                    continue
                seen_subtables.add(sub)
                fq = quote_fq_table(db, sub)
                # quality_reason / is_null are optional on purpose (EDGE-024): a replica stable created
                # before this protocol version is still readable and simply lacks the two columns.
                try:
                    raw_rows = await self._client.query_rows(
                        f"SELECT `ts`, `event_key`, `val`, `source_time`, `raw_quality`, `quality_reason`, "
                        f"`is_null`, `stream_kind` "
                        f"FROM {fq} "
                        f"WHERE `origin_epoch` {epoch_op} {max(1, int(active_epoch))} "
                        f"AND `ts` >= {start_us} AND `ts` < {end_us} "
                        f"ORDER BY `ts` {direction}, `event_key` {direction} LIMIT {limit_plus}{offset_sql}"
                    )
                except TDEngineError as exc:
                    if not _is_missing_td_object(exc):
                        raise
                    try:
                        raw_rows = await self._client.query_rows(
                            f"SELECT `ts`, `event_key`, `val`, `source_time`, `raw_quality`, `stream_kind` "
                            f"FROM {fq} "
                            f"WHERE `origin_epoch` {epoch_op} {max(1, int(active_epoch))} "
                            f"AND `ts` >= {start_us} AND `ts` < {end_us} "
                            f"ORDER BY `ts` {direction}, `event_key` {direction} LIMIT {limit_plus}{offset_sql}"
                        )
                    except TDEngineError as inner:
                        if _is_missing_td_object(inner):
                            continue
                        raise
                for r in raw_rows:
                    et = _utc(r.get("ts"))
                    if et is None:
                        continue
                    val = _decode_td_value(r.get("val"), vt)
                    collected.append(
                        {
                            "event_time": et,
                            "source_time": _utc(r.get("source_time")),
                            "value": val,
                            "source_quality": str(r.get("raw_quality") or "UNKNOWN").upper(),
                            "quality_reason": r.get("quality_reason"),
                            "is_null": r.get("is_null"),
                            "stream_kind": str(r.get("stream_kind") or skind),
                            "event_key": str(r.get("event_key") or ""),
                        }
                    )

        collected.sort(key=lambda item: (item["event_time"], item["event_key"]))
        truncated = len(collected) > int(max_points)
        return (collected[-int(max_points):] if newest else collected[:int(max_points)]), truncated
