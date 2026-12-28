"""Guard the lightweight poll, explicit ledger read and legacy endpoint separately."""
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.replication import delivery
from factorix.transport.http.routers import sync


@pytest.fixture(params=["EDGE", "CENTER"])
def role(request, monkeypatch):
    monkeypatch.setattr(delivery, "get_profile", AsyncMock(return_value={"role": request.param}))
    return request.param


@pytest.mark.asyncio
async def test_active_view_reads_only_dispatch_index_states(monkeypatch, role):
    reader = AsyncMock(return_value=[])
    monkeypatch.setattr(delivery, "fetch_all", reader)
    tenant = uuid4()
    output = await sync.sync_progress(view="active", session=None, principal={"tenant_id": tenant, "admin_id": uuid4()})
    assert output["view"] == "active" and output["checkpoints"] == [] and output["sampled_at"]
    reader.assert_awaited_once()
    _, sql, args = reader.await_args.args
    assert args == {"tid": tenant}
    states = "('READY', 'IN_FLIGHT', 'RECEIPTED')" if role == "EDGE" else "('RECEIVED', 'WAITING_METADATA', 'APPLYING')"
    assert f"state IN {states}" in sql and "oldest_at" in sql
    assert "stream_generation" in sql and "source_epoch" in sql and "payload_json" not in sql


@pytest.mark.asyncio
async def test_ledger_reads_state_history_and_bounded_checkpoint_columns(monkeypatch, role):
    reader = AsyncMock(return_value=[])
    monkeypatch.setattr(delivery, "fetch_all", reader)
    output = await delivery.list_sync_progress(None, tenant_id=uuid4(), view="ledger")
    assert output["view"] == "ledger" and output["role"] == role
    counts, checkpoints = (c.args[1] for c in reader.await_args_list)
    assert "state IN" not in counts and "GROUP BY" in counts
    assert "SELECT *" not in checkpoints
    assert "jsonb_array_elements" in checkpoints and "first_applied_after_break" in checkpoints


@pytest.mark.asyncio
async def test_unqualified_request_retains_original_shape(monkeypatch, role):
    peer, generation = uuid4(), uuid4()
    reader = AsyncMock(side_effect=[[], [{"peer_installation_id": peer, "stream_generation": generation,
                                        "applied_ranges_json": [[4, 8]]}]])
    monkeypatch.setattr(delivery, "fetch_all", reader)
    output = await sync.sync_progress(session=None, principal={"tenant_id": uuid4(), "admin_id": uuid4()})
    assert output == {"role": role, "stream_counts": [], "checkpoints": [
        {"peer_installation_id": str(peer), "stream_generation": str(generation), "applied_ranges_json": [[4, 8]]},
    ]}
