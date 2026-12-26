"""Latest reads preserve local precedence and resolve only missing IDs at Center."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from factorix.application.live import latest_api


@pytest.mark.asyncio
async def test_batch_resolves_missing_ids_once_in_request_order(monkeypatch):
    tenant = uuid4()
    local = [uuid4() for _ in range(196)]
    first, second = uuid4(), uuid4()
    request = [second, *local, first, second, local[0]]
    now = datetime.now(timezone.utc)

    async def fetch(session, sql, params):
        return [
            dict(signal_id=sid, value_json={"v": 0}, quality="GOOD", event_time=now,
                 received_time=now, source_time=now, updated_at=now, expected_interval_ms=1000)
            for sid in local
        ]

    fallback = []

    async def replica(session, tid, ids, *, now, include_trace):
        assert include_trace is False
        assert tid == tenant
        fallback.append(ids)
        # Only the first ID is shared. Never fabricate the missing second row.
        return [{"signal_id": first, "read_only": True}]

    conversions = 0
    normalize = latest_api.as_uuid

    def count_ids(value):
        nonlocal conversions
        conversions += 1
        return normalize(value)

    monkeypatch.setattr(latest_api, "fetch_all", fetch)
    monkeypatch.setattr(latest_api, "load_replica_latest_states", replica)
    monkeypatch.setattr(latest_api, "as_uuid", count_ids)
    rows = await latest_api.latest_states(None, tenant, request)
    assert fallback == [[second, first, second]]
    assert [row["signal_id"] for row in rows] == [*local, first]
    assert conversions <= 4 * len(request)

def test_live_projection_never_reuses_a_different_pg_observation_id():
    from types import SimpleNamespace
    now = datetime.now(timezone.utc)
    old_id, new_id = uuid4(), uuid4()
    row = dict(observation_id=old_id, value="old")
    record = SimpleNamespace(observation_id=new_id, value=12, raw_quality="GOOD", event_time=now,
                             last_acquired_at=now, source_time=now, last_value_changed_at=now,
                             data_epoch=2, last_good_value=12, last_good_at=now, updated_at=now)
    latest_api._project_live_record(row, record)
    assert row["observation_id"] == new_id and row["value"] == 12
    record.observation_id = None
    latest_api._project_live_record(row, record)
    assert row["observation_id"] is None
