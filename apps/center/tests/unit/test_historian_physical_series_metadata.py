"""Physical series retain Stored semantics and only exact registered column units."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.modules import historian_recorded as HR
from factorix.modules import historian_service as HS
from factorix.platform.errors import AppError

TENANT = uuid4()
NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)
TABLE = "subtable:metrics.device_flow_rate"


@pytest.mark.asyncio
async def test_unit_metadata_is_scoped_to_registered_physical_column(monkeypatch):
    async def fetch(_session, sql, params):
        assert params == {"tid": TENANT, "db": "metrics", "sub": "device_flow_rate", "column": None}
        assert "o.id=b.subtable_id" in sql
        assert "s.tenant_id=b.tenant_id" in sql
        assert "b.canonical_source_id=concat('sig:',s.id::text)" in sql
        assert "rs.accessible" in sql
        return [
            {"target_column": "flow", "unit": "L/s"},
            {"target_column": "rpm", "unit": "rpm"},
            {"target_column": "unregistered_unit", "unit": None},
            {"target_column": "ambiguous", "unit": "bar"},
            {"target_column": "ambiguous", "unit": "kg"},
        ]

    monkeypatch.setattr(HR, "fetch_all", fetch)
    units = await HR.subtable_column_units(object(), TENANT, "metrics", "device_flow_rate", None)
    assert units == {"flow": "L/s", "rpm": "rpm"}


@pytest.mark.asyncio
async def test_physical_table_and_exact_columns_read_same_physical_series_and_accurate_units(monkeypatch):
    read_columns = []

    class Reader:
        async def schema(self, db, table):
            assert (db, table) == ("metrics", "device_flow_rate")
            return [("ts", "TIMESTAMP", ""), ("flow", "DOUBLE", ""),
                    ("rpm", "INT", ""), ("unbound", "DOUBLE", "")]

        async def raw(self, db, table, ts_col, value_col, quality_col, *_args, **_kwargs):
            assert (db, table, ts_col) == ("metrics", "device_flow_rate", "ts")
            read_columns.append(value_col)
            return [{"ts": NOW, "value": 12.0, "quality": None, "source_time": None}]

    async def units(_session, _tenant, db, table, column):
        assert (db, table) == ("metrics", "device_flow_rate")
        values = {"rpm": "rpm", "flow": "L/s"}  # registered order differs from physical order
        return values if column is None else {column: values[column]} if column in values else {}

    monkeypatch.setattr(HS, "fetch_one", AsyncMock(return_value={"display_name": "Fresh inlet"}))
    monkeypatch.setattr(HS, "fetch_all", AsyncMock(return_value=[]))
    monkeypatch.setattr(HS, "_tenant_owns_database", AsyncMock(return_value=True))
    monkeypatch.setattr(HS, "_active_epoch", AsyncMock(return_value=1))
    monkeypatch.setattr(HS.HR, "subtable_column_units", units)
    monkeypatch.setattr(HS.HSRC, "TableSeriesReader", lambda _client: Reader())

    tokens = [TABLE, TABLE + ":flow", TABLE + ":rpm", TABLE + ":unbound", TABLE + ":absent"]
    result = await HS.query_historian(
        object(), TENANT,
        {"sources": tokens, "mode": "operational", "resolution": "raw",
         "start": (NOW - timedelta(minutes=1)).isoformat(), "end": (NOW + timedelta(minutes=1)).isoformat()},
        history_provider=SimpleNamespace(client=object()),
    )
    assert result["mode"] == "operational"  # caller's requested global representation is retained
    rows = result["series_list"]
    assert [row["series_key"] for row in rows] == tokens
    assert read_columns == ["flow", "flow", "rpm", "unbound"]
    assert [row["column"] for row in rows] == ["flow", "flow", "rpm", "unbound", None]
    assert [row["unit"] for row in rows] == ["L/s", "L/s", "rpm", None, None]
    assert [row["stats"]["unit"] for row in rows] == ["L/s", "L/s", "rpm", None, None]
    assert [row["value_type"] for row in rows] == ["DOUBLE", "DOUBLE", "INT", "DOUBLE", None]
    assert all(row["mode"] == "recorded" and row["fidelity"] == "managed_recorded" for row in rows)
    assert all(row["points"][0]["record_kind"] == "MANAGED_RECORDED" for row in rows[:-1])
    assert rows[0]["display_name"] == "Fresh inlet.flow"
    assert rows[-1]["status"] == "NO_VALUE_COLUMN"


@pytest.mark.asyncio
async def test_no_unit_lookup_for_unshared_mirror_binding(monkeypatch):
    monkeypatch.setattr(HS, "fetch_one", AsyncMock(return_value={"display_name": "Fresh inlet"}))
    monkeypatch.setattr(HS, "_tenant_owns_database", AsyncMock(return_value=True))
    monkeypatch.setattr(HS, "fetch_all", AsyncMock(return_value=[{"canonical_source_id": "sig:unshared", "target_column": "flow"}]))
    monkeypatch.setattr(HS.SB, "replica_recorded_targets", AsyncMock(return_value={}))
    lookup = AsyncMock()
    monkeypatch.setattr(HS.HR, "subtable_column_units", lookup)
    with pytest.raises(AppError) as exc:
        await HS.query_historian(object(), TENANT, {"sources": [TABLE + ":flow"]})
    assert exc.value.code == "NOT_FOUND"
    lookup.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["signal", "model"])
async def test_recorded_never_substitutes_observations_or_snapshots(monkeypatch, source):
    async def enrich(_session, _tenant, sources):
        sources[0].value_type = "float64"

    monkeypatch.setattr(HS, "_enrich_sources", enrich)
    monkeypatch.setattr(HS, "enrich_replica_historian_sources", AsyncMock(return_value={}))
    monkeypatch.setattr(HS, "_active_epoch", AsyncMock(return_value=1))
    monkeypatch.setattr(HS.HR, "direct_signal_targets", AsyncMock(return_value={}))
    monkeypatch.setattr(HS.HR, "recorded_for_signals", AsyncMock(return_value={}))
    monkeypatch.setattr(HS, "get_history_provider", lambda: None)
    monkeypatch.setattr(HS, "pg_fallback_enabled", lambda: True)
    observations, snapshots = AsyncMock(), AsyncMock()
    monkeypatch.setattr(HS, "_pg_signal_points", observations)
    monkeypatch.setattr(HS, "get_model_snapshot_provider", lambda: SimpleNamespace(list_snapshots=snapshots))

    signal = source == "signal"
    result = await HS.query_historian(
        object(), TENANT,
        {"sources": [str(uuid4()) if signal else f"mod:{uuid4()}:speed"], "mode": "recorded"},
        history_provider=None if signal else SimpleNamespace(client=object()),
    )
    row = result["series_list"][0]
    assert row["status"] == ("UNAVAILABLE" if signal else "NO_DATA")
    assert row["points"] == [] and row["fidelity"] == "managed_recorded"
    observations.assert_not_awaited()
    snapshots.assert_not_awaited()
