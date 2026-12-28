"""Read both recorded signal layouts without modifying the sender or its replay hash."""

from __future__ import annotations

from typing import Any

from factorix.platform.errors import AppError


def _key(row: dict[str, Any]):
    return row["event_time"], row["event_key"]


async def _prefix_split(read, total: int) -> tuple[int, int]:
    """Split a global equal-time cursor across two sorted TD subtables.

    Find the partition where both tails follow both consumed prefixes.
    Only two adjacent keys per table are needed at each step. Never use a
    client-supplied offset as a memory allocation or apply it to both tables.
    """
    async def adjacent(wrapped: bool, consumed: int):
        rows, _ = await read(wrapped, max(0, consumed - 1), 2)
        if consumed:
            return (_key(rows[0]) if rows else None, _key(rows[1]) if len(rows) > 1 else None)
        return None, _key(rows[0]) if rows else None

    low, high = 0, total
    while low <= high:
        i = (low + high) // 2
        j = total - i
        prev_a, next_a = await adjacent(False, i)
        prev_b, next_b = await adjacent(True, j)
        if i and (prev_a is None or (next_b is not None and prev_a > next_b)):
            high = i - 1
        elif j and (prev_b is None or (next_a is not None and prev_b >= next_a)):
            low = i + 1
        else:
            return i, j
    raise AppError(422, "INVALID_CURSOR", "Recorded history changed. Refresh the query.")


async def read_wrapped_recordings(provider, tenant_id, *, value_type: str, max_points: int,
                                  at_offset: int, **window):
    """Return None when this window has only native rows.

    Managed recording writes a scalar into a typed subtable. The versioned
    backfill contract instead stores {physical_column: scalar} under JSON.
    Read only the same recorded stream, mapped signal and exact source epoch.
    """
    async def read(wrapped, offset, limit):
        return await provider.query_replica_history(
            tenant_id, **window, stream_kinds=("signal_recorded",),
            value_type="json" if wrapped else value_type, max_points=limit, at_offset=offset,
        )

    # A cheap existence check also protects auto/bucket queries. An aggregate
    # of only the native table would silently omit the backfilled values.
    first, _ = await read(True, 0, 1)
    if not first:
        return None
    a, b = await _prefix_split(read, at_offset) if at_offset else (0, 0)
    native, more_a = await read(False, a, max_points)
    wrapped, more_b = await read(True, b, max_points)
    merged = sorted([*native, *wrapped], key=_key)
    return merged[:max_points], more_a or more_b or len(merged) > max_points


def unpack_signal_value(value, value_type: str):
    """Do not guess a column when an envelope is ambiguous or a type differs."""
    if not isinstance(value, dict):
        return value
    if len(value) == 1:
        scalar = next(iter(value.values()))
        if scalar is None or (
            (value_type == "float64" and type(scalar) in {int, float})
            or (value_type == "int64" and type(scalar) is int)
            or (value_type == "bool" and type(scalar) is bool)
            or (value_type in {"string", "enum"} and isinstance(scalar, str))
        ):
            return scalar
    raise AppError(503, "REPLICA_HISTORY_UNAVAILABLE", "Recorded signal value cannot be verified.")
