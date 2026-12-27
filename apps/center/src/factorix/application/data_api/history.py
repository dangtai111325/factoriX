"""Authorized point history. Read a single physical stream, never fall back to a different source."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from math import fsum
from uuid import UUID

from cryptography.fernet import InvalidToken
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.data_api.history_contracts import (
    MAX_BYTES, MAX_WINDOW, AggregateBucket, AggregateRequest, AggregateResponse, AggregateSeries,
    AvailabilityMode, Gaps, HistoryAvailability, HistoryPoint, HistoryQuery, HistoryRequest, HistoryResponse,
    HistorySeries, SeriesInput,
)
from factorix.application.data_api.model_history import model_snapshot_points
from factorix.application.data_api.signal_reader import SignalReader
from factorix.application.integration_access import IntegrationAccess, Principal
from factorix.domain.quality import Quality
from factorix.domain.signal_state import canonical_stale_after_ms
from factorix.modules.historian_sources import gap_stats
from factorix.modules.history_repository import TDengineHistoryRepository, get_history_provider, get_model_snapshot_provider
from factorix.platform.errors import AppError
from factorix.platform import operational_v2 as op2
from factorix.platform.security import hash_token, new_fernet
from factorix.platform.settings import get_settings
from factorix.platform.tdengine import TDEngineError

__all__ = [
    "HistoryReader", "HistoryRequest", "HistoryResponse", "HistoryQuery", "HistoryAvailability",
    "AggregateRequest", "AggregateResponse",
]


def _unavailable() -> AppError:
    return AppError(404, "NOT_AVAILABLE", "The requested resource is unavailable.")


def _changed() -> AppError:
    return AppError(409, "HISTORY_CHANGED", "History access or source changed. Restart the query.")


def _invalid_cursor() -> AppError:
    return AppError(409, "INVALID_CURSOR", "The history cursor is invalid or expired. Restart the query.")


def _provider_error() -> AppError:
    return AppError(503, "PROVIDER_UNAVAILABLE", "The history provider is unavailable.", retryable=True)


def _quality(raw: str) -> Quality:
    return Quality(raw) if raw in {q.value for q in Quality} else Quality.UNCERTAIN


def _value(value):
    return value.isoformat() if isinstance(value, datetime) else value


def _identity(row: dict, dataset: UUID | None) -> tuple:
    return (
        row["id"], row["origin_id"], row["otid"], row["original_id"], row["replica"],
        row["epoch"], row["version"], row["data_type"], row["unit"], row["expected_interval_ms"], dataset,
        row.get("field_id"), row.get("field_path"), row.get("valid_from"), row.get("schema_revision"),
    )


def _fidelity(mode: str) -> str:
    return {"operational": "operational_full", "recorded": "managed_recorded", "snapshot": "model_snapshots"}[mode]


def _binding(
    principal: Principal, snapshot: str, request: HistoryRequest, item: SeriesInput, identity: tuple,
) -> str:
    return hash_token(json.dumps([
        "factorix-v1-history", principal.tenant_id, principal.installation_id, principal.application_id,
        principal.scope_revision, snapshot, item.mode, request.start, request.end, request.limit, identity,
    ], default=str, separators=(",", ":")))


def _cursor(binding: str, timestamp: datetime, *, uid: str | None = None) -> str:
    content = json.dumps([binding, timestamp.isoformat()]).encode()
    if uid is not None:
        # Canonical UIDs cannot contain line breaks. Raw UTF-8 keeps even 256
        # four-byte characters below the public 2048-byte encrypted cursor cap.
        content += b"\n" + uid.encode("utf-8")
    return new_fernet(get_settings().data_key).encrypt(content).decode("ascii")


def _resume(binding: str, token: str, request: HistoryRequest, *, composite: bool = False) -> tuple[datetime, str | None]:
    try:
        encoded = token.encode("ascii")
        if base64.urlsafe_b64encode(base64.urlsafe_b64decode(encoded)) != encoded:
            raise _invalid_cursor()
        content = new_fernet(get_settings().data_key).decrypt(encoded, ttl=900)
        head, separator, tail = content.partition(b"\n")
        if bool(separator) != composite:
            raise _invalid_cursor()
        uid = tail.decode("utf-8") if separator else None
        if uid is not None:
            op2.event_key(1, uid)
        owner, time = json.loads(head)
        timestamp = datetime.fromisoformat(time)
        if owner != binding or not request.start <= timestamp < request.end:
            raise _invalid_cursor()
        return timestamp, uid
    except (InvalidToken, UnicodeError, ValueError, TypeError, OverflowError, op2.PilotError):
        raise _invalid_cursor() from None


async def _points(
    provider: TDengineHistoryRepository | None, session: AsyncSession, tenant_id: UUID,
    row: dict, item: SeriesInput, dataset: UUID | None, start: datetime, end: datetime, limit: int,
    *, newest: bool = False, after_uid: str | None = None,
) -> list[HistoryPoint]:
    """Read one extra event to distinguish a full page from a truncated page."""
    if item.mode == "snapshot":
        snapshots = get_model_snapshot_provider()
        if snapshots is None:
            raise _provider_error()
        return await model_snapshot_points(
            snapshots, tenant_id, row, start, end, limit + 1, newest=newest, session=session,
        )
    if provider is None:
        raise _provider_error()
    sid = row["id"]
    epoch = row["epoch"]
    if row["replica"]:
        records, _ = await provider.query_replica_history(
            tenant_id, mapped_source_id=sid, stream_kinds=("signal_operational",),
            value_type=row["data_type"], active_epoch=epoch, start_dt=start, end_dt=end,
            max_points=limit + 1, strict_epoch=True, newest=newest,
        )
        if any(record["stream_kind"] != "signal_operational" for record in records):
            raise _provider_error()
        return [
            HistoryPoint(
                id=record["event_key"], timestamp=record["event_time"], source_time=record["source_time"],
                value=None if record.get("is_null") else _value(record["value"]), quality=_quality(record["source_quality"]),
                unit=row["unit"],
            ) for record in records
        ]

    page = await provider.query_raw(
        tenant_id, signal_id=sid, start=start, end=end, limit=limit + 1,
        mode=item.mode, dataset_id=dataset, active_epoch=epoch, value_type=row["data_type"],
        session=session, strict_epoch=True, order="newest" if newest else "oldest",
        **({"cursor": start.isoformat() + "|" + op2.event_key(epoch, after_uid)} if after_uid is not None else {}),
    )
    fidelity = _fidelity(item.mode)
    if page.downsampled or page.fidelity != fidelity or (page.next_cursor and len(page.items) <= limit):
        raise _provider_error()
    if any(
        point.signal_id != sid or point.data_epoch != epoch or point.virtual or point.dataset_id != dataset
        or point.record_kind != ("MANAGED_RECORDED" if dataset else "RAW_OPERATIONAL")
        for point in page.items
    ):
        raise _changed()
    return [
        HistoryPoint(
            id=point.event_uid or point.id, timestamp=point.event_time, source_time=point.source_time,
            value=_value(point.value), quality=_quality(point.quality), unit=point.unit,
        ) for point in page.items
    ]


def _bucket(
    points: list[HistoryPoint], start: datetime, end: datetime, threshold: int | None, method: str,
) -> AggregateBucket:
    gaps = Gaps(**gap_stats([point.timestamp for point in points], start, end, threshold), threshold_ms=threshold)
    good = [point.value for point in points if point.quality == Quality.GOOD and point.value is not None]
    status = "EMPTY" if not points else "INCOMPLETE"
    value = None
    quality = Quality.BAD
    if points and len(good) == len(points) and not gaps.gap_count:
        status = "VALID"
        quality = Quality.GOOD
        if method == "count":
            value = len(good)
        else:
            numeric = [int(v) if isinstance(v, str) else v for v in good]
            if method == "min":
                value = min(numeric)
            elif method == "max":
                value = max(numeric)
            elif method == "avg":
                value = fsum(numeric) / len(numeric)
            else:
                value = sum(numeric) if all(type(v) is int for v in numeric) else fsum(numeric)
    elif points and all(point.quality != Quality.BAD for point in points):
        quality = Quality.UNCERTAIN
    return AggregateBucket(
        start=start, end=end, value=value, status=status, quality=quality, sample_count=len(points),
        good_count=len(good), gaps=gaps,
    )


def _aggregate_series(series: HistorySeries, request: AggregateRequest) -> AggregateSeries:
    width = timedelta(milliseconds=request.bucket_ms)
    buckets = []
    offset = 0
    start = request.start
    while start < request.end:
        end = min(start + width, request.end)
        begin = offset
        while offset < len(series.points) and series.points[offset].timestamp < end:
            offset += 1
        buckets.append(_bucket(series.points[begin:offset], start, end, series.gaps.threshold_ms, request.method))
        start = end
    return AggregateSeries(
        point_id=series.point_id, origin_id=series.origin_id, epoch=series.epoch, mode=series.mode,
        unit=None if request.method == "count" else series.unit, buckets=buckets,
    )


class HistoryReader:
    def __init__(self, session: AsyncSession, access: IntegrationAccess, *, snapshot: str):
        self.session = session
        self.access = access
        self.snapshot = snapshot
        self.reader = SignalReader(session, access)

    async def _resolve(self, principal: Principal, ids: list[UUID]) -> tuple[dict[UUID, dict], dict]:
        app = await self.access.revalidate(principal)
        rows = await self.reader._rows(app, "history.read", ids=ids, count=len(ids))
        by_id = {row["id"]: row for row in rows}
        modes = await self.reader.history_sources(app, rows)
        missing = [sid for sid in ids if sid not in by_id]
        if missing and any(g.source_kind in {"model", "model_field"} for g in app.scope.grants):
            from factorix.application.data_api.model_reader import ModelReader

            fields = await ModelReader(self.session, self.access).history_targets(principal, missing)
            by_id.update(fields)
            for sid, field in fields.items():
                modes[sid] = {"snapshot": None} if not field["replica"] and get_model_snapshot_provider() else {}
        if set(by_id) != set(ids):
            raise _unavailable()
        return by_id, modes

    async def _sources(self, principal: Principal, request: HistoryRequest) -> dict:
        ids = list(dict.fromkeys(UUID(item.point_id) for item in request.series))
        by_id, modes = await self._resolve(principal, ids)
        sources = {}
        for item in request.series:
            sid = UUID(item.point_id)
            if item.mode not in modes[sid]:
                raise AppError(422, "HISTORY_MODE_UNAVAILABLE", "This source does not provide the requested mode.")
            if item.mode == "snapshot" and request.start < by_id[sid]["valid_from"]:
                raise AppError(422, "HISTORY_BEFORE_REVISION", "Use a window within the current field revision.")
            sources[(item.point_id, item.mode)] = (by_id[sid], modes[sid][item.mode])
        return sources

    async def availability(self, principal: Principal, point_id: str) -> HistoryAvailability:
        try:
            sid = UUID(point_id)
        except (ValueError, TypeError):
            raise _unavailable() from None
        if str(sid) != point_id:
            raise _unavailable()
        source_rows, supported = await self._resolve(principal, [sid])
        row = source_rows[sid]
        modes = supported[sid]
        provider = get_history_provider()
        end = datetime.now(timezone.utc)
        start = end - MAX_WINDOW
        if row.get("valid_from"):
            start = max(start, row["valid_from"])
        available = []
        reason = None
        if (get_model_snapshot_provider() if "field_id" in row else provider) is None:
            reason = "PROVIDER_UNAVAILABLE"
        elif not modes:
            reason = "NOT_REPLICATED" if row["replica"] else "UNSUPPORTED"
        else:
            for mode, dataset in modes.items():
                item = SeriesInput(point_id=point_id, mode=mode)
                try:
                    first = await _points(
                        provider, self.session, principal.tenant_id, row, item, dataset, start, end, 1,
                    ) if start < end else []
                    last = await _points(
                        provider, self.session, principal.tenant_id, row, item, dataset, start, end, 1, newest=True,
                    ) if first else []
                except (TDEngineError, ValidationError):
                    raise _provider_error() from None
                if first and (not last or not start <= first[0].timestamp <= last[-1].timestamp < end):
                    raise _changed()
                available.append(AvailabilityMode(
                    mode=mode, fidelity=_fidelity(mode),
                    first_sample=first[0].timestamp if first else None, last_sample=last[-1].timestamp if last else None,
                ))
            if not any(entry.first_sample for entry in available):
                reason = "NO_SAMPLES"
        current, current_modes = await self._resolve(principal, [sid])
        if _identity(row, None) != _identity(current[sid], None) or current_modes[sid] != modes:
            raise _changed()
        await self.access.revalidate(principal)
        return HistoryAvailability(
            point_id=point_id, origin_id=str(row["origin_id"]), epoch=row["epoch"],
            scanned_from=start, scanned_to=end, modes=available, reason=reason,
        )

    async def aggregate(self, principal: Principal, request: AggregateRequest) -> AggregateResponse:
        sources = await self._sources(principal, request)
        if request.method != "count" and any(row["data_type"] not in {"int64", "float64"} for row, _ in sources.values()):
            raise AppError(422, "NOT_NUMERIC", "Numeric aggregation requires a numeric signal.")
        raw = await self.query(principal, request)
        if any(item.next_cursor for item in raw.series):
            raise AppError(422, "HISTORY_TOO_LARGE", "Narrow the range to aggregate all samples.")
        try:
            result = AggregateResponse(
                method=request.method, bucket_ms=request.bucket_ms,
                series=[_aggregate_series(item, request) for item in raw.series],
            )
        except (TypeError, ValueError, OverflowError):
            raise _provider_error() from None
        if len(result.model_dump_json().encode("utf-8")) > MAX_BYTES:
            raise AppError(422, "HISTORY_TOO_LARGE", "Reduce the window or increase the bucket size to fit 1 MiB.")
        await self.access.revalidate(principal)
        return result

    async def query(self, principal: Principal, request: HistoryRequest) -> HistoryResponse:
        sources = await self._sources(principal, request)
        provider = get_history_provider()
        output = []
        size = 0
        for item in request.series:
            row, dataset = sources[item.point_id, item.mode]
            binding = _binding(principal, self.snapshot, request, item, _identity(row, dataset))
            composite = (item.mode == "operational" and not row["replica"]
                         and getattr(provider, "operational_v2", False) is True)
            anchor, uid = _resume(binding, item.cursor, request, composite=composite) if item.cursor else (request.start, None)
            start = anchor + timedelta(microseconds=1) if item.cursor and not composite else anchor
            try:
                points = await _points(
                    provider, self.session, principal.tenant_id, row, item, dataset, start, request.end, request.limit,
                    **({"after_uid": uid} if uid is not None else {}),
                )
            except (TDEngineError, ValidationError):
                raise _provider_error() from None
            if (
                len(points) > request.limit + 1
                or any(not start <= point.timestamp < request.end for point in points)
                or (uid is not None and points and (points[0].timestamp, points[0].id) <= (anchor, uid))
                or any(a.timestamp > b.timestamp or
                       (a.timestamp == b.timestamp and (not composite or a.id >= b.id))
                       for a, b in zip(points, points[1:]))
            ):
                raise _provider_error()

            more = len(points) > request.limit
            points = points[:request.limit]
            page_to = points[-1].timestamp if more else request.end
            threshold = canonical_stale_after_ms(row["expected_interval_ms"]) if item.mode == "operational" else None
            gaps = gap_stats([point.timestamp for point in points], anchor, page_to, threshold)
            series = HistorySeries(
                point_id=item.point_id, origin_id=str(row["origin_id"]), epoch=row["epoch"], mode=item.mode,
                fidelity=_fidelity(item.mode),
                unit=row["unit"], page_from=anchor, page_to=page_to, points=points,
                good_count=sum(point.quality == Quality.GOOD and point.value is not None for point in points),
                gaps=Gaps(**gaps, threshold_ms=threshold),
                next_cursor=_cursor(binding, page_to, uid=points[-1].id if composite else None) if more else None,
            )
            size += len(series.model_dump_json().encode("utf-8")) + 1
            if size + 12 > MAX_BYTES:
                raise AppError(422, "HISTORY_TOO_LARGE", "Reduce the number of series or samples to fit 1 MiB.")
            output.append(series)

        current = await self._sources(principal, request)
        if any(_identity(*source) != _identity(*current[key]) for key, source in sources.items()):
            raise _changed()
        await self.access.revalidate(principal)
        return HistoryResponse(series=output)
