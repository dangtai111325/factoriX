"""Center regression gates for epoch ordering and late backfill reports."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.replication import delivery


@pytest.mark.asyncio
async def test_old_and_equal_epoch_replays_leave_cutoff_and_reason_intact(monkeypatch):
    tenant, origin, origin_tenant = uuid4(), uuid4(), uuid4()
    peer = dict(tenant_id=tenant, origin_installation_id=origin, origin_tenant_id=origin_tenant)
    stored = {}

    async def advance(_session, sql, args):
        assert (args["tid"], args["oiid"], args["otid"]) == (tenant, origin, origin_tenant)
        if "INSERT INTO replica_origin_epochs" in sql:
            assert "WHERE replica_origin_epochs.current_epoch < EXCLUDED.current_epoch" in sql
            assert "cutoff_at = EXCLUDED.cutoff_at" in sql and "transition_reason = EXCLUDED.transition_reason" in sql
            if args["ep"] <= stored.get("current_epoch", 1):
                return None
            stored.update(current_epoch=args["ep"], cutoff=args["cut"], reason=args["reason"])
        else:
            assert "SELECT current_epoch" in sql and "origin_tenant_id = :otid" in sql
        return dict(stored)

    update = AsyncMock()
    monkeypatch.setattr(delivery, "fetch_one", advance)
    monkeypatch.setattr(delivery, "execute", update)
    monkeypatch.setattr(delivery, "lock_replica_peer", AsyncMock())
    for epoch, reason in [(3, "newest"), (2, "stale"), (3, "duplicate")]:
        response = await delivery.handle_epoch_transition(
            object(), peer=peer,
            body={"new_epoch": epoch, "reason": reason, "cutoff_at": f"2026-12-0{epoch}T07:00:00+07:00"},
        )
        assert response == {"status": "FENCED", "current_epoch": 3, "origin_installation_id": str(origin)}
    assert stored == dict(current_epoch=3, reason="newest", cutoff=datetime(2026, 12, 3, tzinfo=timezone.utc))
    update.assert_awaited_once()
    assert "origin_tenant_id = :otid" in update.await_args.args[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {}, {"new_epoch": True}, {"new_epoch": 0}, {"new_epoch": 2**63},
    {"new_epoch": 3, "cutoff_at": "invalid"},
])
async def test_invalid_epoch_never_takes_peer_lock(monkeypatch, body):
    lock = AsyncMock()
    monkeypatch.setattr(delivery, "lock_replica_peer", lock)
    with pytest.raises(delivery.AppError) as exc:
        await delivery.handle_epoch_transition(object(), peer={}, body=body)
    assert exc.value.status == 422
    lock.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["COMPLETE", "PARTIAL", "CANCELED", "FAILED"])
async def test_late_cancel_and_progress_preserve_terminal_state(monkeypatch, terminal):
    tenant, origin, job = uuid4(), uuid4(), uuid4()
    saved = dict(id=job, origin_installation_id=origin, status=terminal, produced_count=500)
    peer = dict(tenant_id=tenant, origin_installation_id=origin)
    fetch = AsyncMock(side_effect=[None, saved, None, saved, None, saved])
    monkeypatch.setattr(delivery, "fetch_one", fetch)
    result = await delivery.cancel_backfill_job(object(), tenant_id=tenant, job_id=job)
    assert result["status"] == terminal
    cancel, lookup = fetch.await_args_list
    assert "status IN ('QUEUED', 'RUNNING', 'PAUSED')" in cancel.args[1]
    assert lookup.args[2] == {"id": job, "tid": tenant}
    for status in ["RUNNING", "COMPLETE"]:
        result = await delivery.report_backfill_progress_from_edge(
            object(), peer=peer, job_id=job,
            body=dict(status=status, produced_count=499, known_count=499, cursor={"last_event_key": "late"}),
        )
        assert result == {"id": str(job), "status": terminal, "produced_count": 500}
        update, lookup = fetch.await_args_list[-2:]
        sql = update.args[1]
        assert "status IN ('QUEUED', 'RUNNING')" in sql and "produced_count <= :pcount" in sql
        assert "known_count <= CAST(:known AS bigint)" in sql and "IS DISTINCT FROM" in sql
        assert "origin_installation_id = :oiid" in sql and "origin_installation_id = :oiid" in lookup.args[1]
        assert lookup.args[2] == {"id": job, "tid": tenant, "oiid": origin}


@pytest.mark.asyncio
async def test_progress_cannot_read_other_origins_job(monkeypatch):
    fetch = AsyncMock(return_value=None)
    monkeypatch.setattr(delivery, "fetch_one", fetch)
    with pytest.raises(delivery.AppError) as error:
        await delivery.report_backfill_progress_from_edge(
            object(), peer={"tenant_id": uuid4(), "origin_installation_id": uuid4()}, job_id=uuid4(), body={},
        )
    assert error.value.status == 404
    assert fetch.await_count == 2
    for call in fetch.await_args_list:
        assert "tenant_id = :tid AND origin_installation_id = :oiid" in call.args[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"produced_count": True}, {"known_count": 2**63}, {"known_count": -1},
    {"status": "CANCELED"}, {"cursor": ["invalid"]},
])
async def test_invalid_progress_never_mutates_job(monkeypatch, body):
    fetch = AsyncMock()
    monkeypatch.setattr(delivery, "fetch_one", fetch)
    with pytest.raises(delivery.AppError) as error:
        await delivery.report_backfill_progress_from_edge(object(), peer={}, job_id=uuid4(), body=body)
    assert error.value.status == 422
    fetch.assert_not_awaited()
