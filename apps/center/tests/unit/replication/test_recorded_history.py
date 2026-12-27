"""Stable ordering across native recorded points and column-wrapped backfill."""

from datetime import datetime, timezone
from uuid import uuid4

import pytest

from factorix.application.replication.recorded_history import read_wrapped_recordings, unpack_signal_value
from factorix.platform.errors import AppError


@pytest.mark.parametrize("kind,value", [
    ("float64", 1.25), ("int64", 9007199254740993), ("bool", False), ("string", "0012"),
    ("enum", "0012"), ("float64", None),
])
def test_recorded_column_keeps_scalar_type(kind, value):
    assert unpack_signal_value({"any_column": value}, kind) is value
    assert unpack_signal_value(value, kind) is value


@pytest.mark.parametrize("value", [{}, {"x": 1, "y": 2}, {"x": True}, {"x": "99"}, {"x": [1]}])
def test_ambiguous_recorded_signal_does_not_fabricate_numeric_value(value):
    with pytest.raises(AppError, match="cannot be verified"):
        unpack_signal_value(value, "float64")


@pytest.mark.asyncio
@pytest.mark.parametrize("native", [set(), {0}, {0, 1, 7}, {1, 3, 5, 7}, set(range(7))])
async def test_recorded_cursor_splits_once_at_any_tie_position(native):
    now = datetime.now(timezone.utc)
    rows = [dict(event_time=now, event_key=str(i)) for i in range(8)]
    limits = []

    class Reader:
        async def query_replica_history(self, tenant_id, *, value_type, stream_kinds, max_points, at_offset):
            assert stream_kinds == ("signal_recorded",)
            limits.append(max_points)
            table = [row for i, row in enumerate(rows) if (i in native) == (value_type == "float64")]
            return table[at_offset:at_offset + max_points], len(table) > at_offset + max_points

    for count in (1, 2, 5):
        for offset in range(len(rows) + 1):
            page, more = await read_wrapped_recordings(
                Reader(), uuid4(), value_type="float64", max_points=count, at_offset=offset,
            )
            assert page == rows[offset:offset + count]
            assert more == (offset + count < len(rows))
    limits.clear()
    with pytest.raises(AppError, match="Refresh"):
        await read_wrapped_recordings(
            Reader(), uuid4(), value_type="float64", max_points=5, at_offset=999999999,
        )
    assert max(limits) == 2 and len(limits) < 65
