from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.replication import delivery
from factorix.modules import history_repository as history
from factorix.platform.tdengine import to_td_timestamp_us


class _PagedRecordedTD:
    """Fake TDengine client: one probe, then EventKey-ordered pages over rows sharing a timestamp."""

    def __init__(self, rows):
        self.rows = rows
        self.queries: list[str] = []

    async def query_rows(self, sql: str):
        self.queries.append(sql)
        if "WHERE" not in sql:
            return [dict(self.rows[0])] if self.rows else []
        if "`event_key` > 'b'" in sql:
            return [dict(r) for r in self.rows[2:]]
        return [dict(r) for r in self.rows[:3]]


@pytest.mark.asyncio
async def test_recorded_backfill_keeps_identity_quality_and_pages_tied_timestamps(monkeypatch):
    tenant, job_id, origin, resource, source = [uuid4() for _ in range(5)]
    start = datetime(2026, 1, 1, tzinfo=UTC)
    start += timedelta(microseconds=654321)
    ts = start + timedelta(minutes=5, microseconds=3)
    job = {
        "id": job_id,
        "origin_installation_id": origin,
        "status": "QUEUED",
        "history_mode": "signal_recorded",
        "selector_json": {"resource_ids": [str(resource)]},
        "from_ts": start,
        "to_ts": start + timedelta(hours=1),
        "cursor_json": {},
    }
    binding = {
        "source_id": source,
        "resource_id": resource,
        "physical_db": "managed_db",
        "physical_subtable": "records",
        "target_column": "power",
        "field_path": None,
    }
    rows = [
        {
            "ts": ts, "event_key": "a", "power": 1.5, "quality": "BAD", "quality_reason": "sensor fault",
            "data_epoch": 7, "source_timestamp": ts - timedelta(seconds=30),
            "publish_timestamp": ts - timedelta(seconds=1), "is_null": False,
        },
        {"ts": ts, "event_key": "b", "power": None, "quality": "GOOD", "is_null": True, "data_epoch": 7},
        {"ts": ts, "event_key": "c", "power": 3.0, "quality": "UNCERTAIN", "data_epoch": 7},
    ]
    td = _PagedRecordedTD(rows)
    execute = AsyncMock()
    captured: list[list[dict]] = []

    async def capture(_session, *, tenant_id, records, confirm_ready=True, backfill=False):
        assert backfill
        captured.append(list(records))
        return {"captured": len(records), "skipped_policy": 0, "quota_gaps": 0}

    monkeypatch.setattr(delivery, "execute", execute)
    monkeypatch.setattr(delivery, "capture_records", capture)
    monkeypatch.setattr(delivery, "fetch_all", AsyncMock(return_value=[binding]))
    monkeypatch.setattr(delivery, "get_profile", AsyncMock(return_value=None))
    monkeypatch.setattr(delivery, "load_resource_ancestors", AsyncMock(return_value={}))
    monkeypatch.setattr(history, "get_history_provider", lambda: SimpleNamespace(client=td))
    monkeypatch.setattr(history, "get_model_snapshot_provider", lambda: None)
    monkeypatch.setattr(history, "_active_epoch_for", AsyncMock(return_value=1))

    # One job run produces exactly one page; a second run resumes from the persisted composite cursor.
    monkeypatch.setattr(delivery, "fetch_one", AsyncMock(side_effect=[job, None, job]))
    await delivery.run_backfill_job_on_edge(object(), tenant_id=tenant, job_id=job_id, page_limit=2)
    cursor_updates = [c.args[2] for c in execute.await_args_list if "cursor_json" in str(c.args[1])]
    assert '"last_event_key":"b"' in cursor_updates[-1]["cjson"]

    resumed = {**job, "status": "RUNNING",
               "cursor_json": {"source_index": 0, "last_ts_us": to_td_timestamp_us(ts), "last_event_key": "b"}}
    monkeypatch.setattr(delivery, "fetch_one", AsyncMock(side_effect=[resumed, None, resumed]))
    await delivery.run_backfill_job_on_edge(object(), tenant_id=tenant, job_id=job_id, page_limit=2)

    delivered = [record for page in captured for record in page]
    assert [r["event_key"] for r in delivered] == ["a", "b", "c"]
    first, second, third = delivered
    assert first["quality"] == "BAD" and first["quality_reason"] == "sensor fault"
    assert first["source_epoch"] == 7
    assert first["source_time"] == ts - timedelta(seconds=30)
    assert first["edge_received_time"] == ts - timedelta(seconds=1)
    assert second["value"] == {"power": None} and second["is_null"] is True
    assert third["value"] == {"power": 3.0}
    # The second run must resume from the last delivered event at the shared timestamp.
    page_sql = [q for q in td.queries if "WHERE" in q]
    for query in page_sql:
        assert f"`ts` >= '{start.isoformat(timespec='microseconds')}'" in query
        assert f"`ts` < '{job['to_ts'].isoformat(timespec='microseconds')}'" in query
        assert "`data_epoch` >= 1" in query
    assert ts.isoformat(timespec="microseconds") in page_sql[1]
    assert "`event_key` > 'b'" in page_sql[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("known", [None, 0, 27])
async def test_backfill_progress_separates_scanned_and_produced(monkeypatch, known):
    job = uuid4()
    peer = {"tenant_id": uuid4(), "origin_installation_id": uuid4()}
    produced = 2 if known else 0
    query = AsyncMock(return_value={"id": job, "status": "COMPLETE", "produced_count": produced})
    monkeypatch.setattr(delivery, "fetch_one", query)
    body = {"status": "COMPLETE", "produced_count": produced}
    if known is not None:
        body["known_count"] = known
    await delivery.report_backfill_progress_from_edge(object(), peer=peer, job_id=job, body=body)
    _, sql, params = query.await_args.args
    assert "COALESCE(CAST(:known AS bigint), known_count)" in sql
    assert params["known"] == known and params["pcount"] == produced
    assert params["oiid"] == peer["origin_installation_id"]
