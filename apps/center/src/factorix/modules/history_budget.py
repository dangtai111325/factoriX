"""Bounded synchronous history reads, shared by both storage paths and HTTP contracts."""

from datetime import datetime, timedelta, timezone
import json
from typing import Any
from uuid import UUID

from factorix.platform.errors import AppError


MAX_SERIES = 20
MAX_ROWS = 5_000
MAX_WINDOW = timedelta(days=31)
MAX_BYTES = 1_048_576
AGGREGATES = frozenset({"min", "max", "avg", "count", "sum"})
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_US = timedelta(microseconds=1)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _too_large(
    signal_ids: list[UUID], start: datetime, end: datetime, bucket_ms: int, reason: str,
) -> AppError:
    # Allow one partially occupied interval for windows straddling UTC boundaries.
    # Leave space for a timestamp, source identity, value and counts per result.
    per_signal = min(MAX_ROWS, MAX_BYTES // 384) // max(1, len(set(signal_ids)))
    width_us = (_utc(end) - _utc(start)) // _US
    divisor = 1000 * max(1, per_signal - 1)
    suggested = max(bucket_ms + 1, (width_us + divisor - 1) // divisor)
    if suggested <= 86_400_000:
        hint = f"Try bucket_ms={suggested}, fewer signals or a shorter window."
        extra = {"suggested_bucket_ms": suggested}
    else:
        hint = "Choose fewer signals or a shorter window."
        extra = {}
    return AppError(422, "HISTORY_TOO_LARGE", f"{reason} {hint}", extra=extra)


def aligned_buckets(start: datetime, end: datetime, bucket_ms: int) -> int:
    """UTC-aligned intervals overlapping [start, end), without rounding timestamps."""
    width_us = bucket_ms * 1000
    first = ((_utc(start) - _EPOCH) // _US) // width_us
    last = (((_utc(end) - _EPOCH) // _US) - 1) // width_us
    return last - first + 1


def validate_aggregate(
    signal_ids: list[UUID], start: datetime, end: datetime, bucket_ms: int, fn: str,
) -> None:
    """Count all UTC-aligned buckets intersecting [start, end), including partial edges."""
    if fn not in AGGREGATES:
        raise AppError(422, "AGGREGATE", "Unsupported aggregate function.")
    if not 1_000 <= bucket_ms <= 86_400_000:
        raise AppError(422, "BUCKET", "Bucket must be between 1 second and 1 day.")
    if len(signal_ids) > MAX_SERIES:
        raise AppError(422, "LIMIT", f"At most {MAX_SERIES} signals per aggregation query.")
    start, end = _utc(start), _utc(end)
    if end <= start:
        raise AppError(422, "RANGE", "Invalid time range.")
    if end - start > MAX_WINDOW:
        raise AppError(422, "RANGE", f"Choose a time range of at most {MAX_WINDOW.days} days.")
    n = aligned_buckets(start, end, bucket_ms) * len(set(signal_ids))
    if n > MAX_ROWS:
        raise _too_large(signal_ids, start, end, bucket_ms,
                         f"Requested {n:,} buckets. At most {MAX_ROWS:,} buckets are allowed.")


def bounded_aggregate(
    response: dict[str, Any], signal_ids: list[UUID], start: datetime, end: datetime, bucket_ms: int,
) -> dict[str, Any]:
    """Refuse oversized replies as a whole, never return an apparently complete prefix."""
    if len(response["buckets"]) > MAX_ROWS:
        raise _too_large(signal_ids, start, end, bucket_ms, f"More than {MAX_ROWS:,} buckets.")
    if len(json.dumps(response, default=str, separators=(",", ":")).encode("utf-8")) > MAX_BYTES:
        raise _too_large(signal_ids, start, end, bucket_ms, "Aggregate response exceeds 1 MiB.")
    return response
