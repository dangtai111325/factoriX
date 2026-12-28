"""Historian uses committed per-field evidence for the exact local ring and window."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.modules import historian_service as history
from factorix.modules.historian_sources import SeriesSource
from factorix.modules.providers import ModelSnapshotRecord
from factorix.platform.tdengine import TDEngineError


@pytest.mark.asyncio
async def test_one_ring_and_projected_receipt_read_for_both_windows(monkeypatch):
    model, tenant = uuid4(), uuid4()
    fields = [SeriesSource("model_field", f"mod:{model}:{p}", model_id=model,
                           field_path=p, value_type="float64", snapshot_group=model, model_revision=3)
              for p in ("nested/q", "other")]
    first = datetime(2026, 1, 1, tzinfo=timezone.utc)
    second, third = first + timedelta(minutes=1), first + timedelta(minutes=2)
    body = '{"nested":{"q":0},"other":10}'
    records = [
        ModelSnapshotRecord(model, first, body, [], 0, 4),
        ModelSnapshotRecord(model, second, body, [], 0, 4),
        ModelSnapshotRecord(model, third, body, [], 0, 4),  # excluded upper bound
        ModelSnapshotRecord(model, second + timedelta(seconds=1), body, [], 0, 5),
        ModelSnapshotRecord(uuid4(), second + timedelta(seconds=2), body, [], 0, 4),
    ]
    ring = AsyncMock(return_value=records)
    monkeypatch.setattr(history, "get_model_snapshot_provider", lambda: SimpleNamespace(list_snapshots=ring))

    async def receipts(_session, sql, params):
        assert "FROM integration_model_receipts" in sql
        assert params == dict(tenant=tenant, model=model, epoch=4, revision=3, times=[first, second],
                              paths=["nested/q", "other"])
        return [dict(sampled_at=first, body_digest=sha256(body.encode()).digest(), qualities=["GOOD", "BAD"]),
                dict(sampled_at=second, body_digest=sha256((body + " ").encode()).digest(), qualities=["GOOD", "GOOD"])]

    read = AsyncMock(side_effect=receipts)
    monkeypatch.setattr(history, "fetch_all", read)
    ctx = history._SeriesContext(None, tenant, "db", 4, "operational", "raw", 100, None, None)
    results = {}
    await history._snapshot_windows(object(), ctx, fields, [(first, second), (second, third)], results)
    ring.assert_awaited_once_with(tenant, model, limit=500, active_epoch=4)
    read.assert_awaited_once()
    for n, field in enumerate(fields):
        earlier, = results[f"{field.key}|{first.isoformat()}"]["points"]
        later, = results[f"{field.key}|{second.isoformat()}"]["points"]
        assert earlier["quality"] == ["GOOD", "BAD"][n]
        assert later["quality"] is None
        assert "body_digest" not in earlier


@pytest.mark.asyncio
async def test_snapshot_ring_failure_never_turns_into_verified_values_or_reopens_finished_page(monkeypatch):
    model = uuid4()
    ring = AsyncMock(side_effect=TDEngineError("OFFLINE", "internal detail"))
    monkeypatch.setattr(history, "get_model_snapshot_provider", lambda: SimpleNamespace(list_snapshots=ring))
    read = AsyncMock()
    monkeypatch.setattr(history, "fetch_all", read)
    first = datetime(2026, 1, 1, tzinfo=timezone.utc)
    second = first + timedelta(minutes=1)
    fields = [SeriesSource("model_field", f"mod:{model}:{p}", model_id=model, field_path=p,
                           snapshot_group=model, model_revision=2) for p in ("q", "other")]
    ctx = history._SeriesContext(None, uuid4(), "db", 4, "operational", "raw", 100, None, None)
    finished = f"{fields[0].key}|{first.isoformat()}"
    results = {finished: {"status": "NO_DATA"}}
    await history._snapshot_windows(object(), ctx, fields, [(first, second)], results)
    read.assert_not_awaited()
    assert results[finished] == {"status": "NO_DATA"}
    error = results[f"{fields[1].key}|{first.isoformat()}"]
    assert error["status"] == "ERROR" and error["points"] == []
    assert "internal detail" not in str(results)


def test_model_units_are_explicit_never_guessed_and_strict_aggregates_keep_priority():
    fields = [dict(type="field", key="quantity", unit="m³/h"), dict(type="field", key="rpm"),
              dict(type="field", key="other", unit=" "), dict(type="field", key="invalid", unit=42)]
    for spec in ({"fields": fields}, {"root": {"type": "object", "children": fields}}):
        assert [x.get("unit") for x in history.SB.model_leaf_fields(spec)] == ["m³/h", None, None, None]
    spec = {"root": {"type": "object", "children": [dict(type="field", key="total_power", unit="W")]},
            "strict": {"mode": "multi_edge_summary", "power_unit": "MW"}}
    assert history.SB.model_leaf_fields(spec)[0]["unit"] == "MW"
