"""Edge delivery regressions for ordered resets and recovery from missing receipts."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.replication import delivery


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["offline", "wrong-origin", "stale", "malformed"])
async def test_epoch_failure_stops_queue_and_claim_rechecks_pending(monkeypatch, failure):
    tenant, origin, peer = uuid4(), uuid4(), uuid4()
    session = SimpleNamespace(commit=AsyncMock(), execute=AsyncMock())
    trust = dict(id=peer, tenant_id=tenant, encrypted_token=b"fixture", peer_endpoint="https://center.invalid",
                 peer_tls_fingerprint="fixture", export_scope_json={"mode": "ALL"})
    profile = {"role": "EDGE", "installation_id": origin}
    transitions = [
        dict(id=uuid4(), previous_epoch=i, new_epoch=i + 1, cutoff_at=datetime.now(timezone.utc))
        for i in [1, 2]
    ]
    history = {"id": uuid4(), "stream_kind": "signal_operational"}
    calls = []

    async def rows(_session, sql, params):
        if "ORDER BY new_epoch" in sql:
            return transitions
        if "RETURNING id" in sql:
            assert "NOT EXISTS" in sql and "replication_epoch_transitions" in sql and "state = 'PENDING'" in sql
            assert params["ids"] == [history["id"]] and params["tid"] == tenant and params["ptid"] == peer
            calls.append("lease")
            return []
        return [history] if "LIMIT 100)" in sql else []

    async def request(_base, path, **kwargs):
        assert path.endswith("/epoch-transition")
        calls.append(kwargs["json_body"]["new_epoch"])
        if failure == "offline":
            return 503, {}, ""
        if failure == "malformed":
            return 200, {}, ""
        return 200, dict(status="FENCED", current_epoch=1 if failure == "stale" else 2,
                         origin_installation_id=str(uuid4() if failure == "wrong-origin" else origin)), ""

    execute, ancestors = AsyncMock(), AsyncMock()
    monkeypatch.setattr(delivery, "_is_postgres", lambda session: True)
    monkeypatch.setattr(delivery, "get_profile", AsyncMock(return_value=profile))
    monkeypatch.setattr(delivery, "fetch_one", AsyncMock(side_effect=[trust, trust, None]))
    monkeypatch.setattr(delivery, "fetch_all", rows)
    monkeypatch.setattr(delivery, "fetch_peer_json", request)
    monkeypatch.setattr(delivery, "execute", execute)
    monkeypatch.setattr(delivery, "load_resource_ancestors", ancestors)
    monkeypatch.setattr(delivery, "decrypt_secret", lambda *_: "fixture")
    monkeypatch.setattr(delivery, "get_settings", lambda: SimpleNamespace(data_key=b"fixture"))

    assert (await delivery.run_edge_sender_cycle(session, poll_acks=False))["sent"] == 0
    assert calls == [2, "lease"]
    ancestors.assert_not_awaited()
    failed = execute.await_args_list[0]
    assert "last_error" in failed.args[1] and failed.args[2]["id"] == transitions[0]["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("code", "statuses", "should_retry"), [
    (200, [], True), (503, [], False), (200, None, False), (200, [None], False),
    (200, [{"stream_kind": "signal_operational", "event_key": "other", "status": "APPLIED"}], False),
    (200, [{"stream_kind": "signal_operational", "event_key": "known", "status": "WAITING_METADATA"}], False),
])
async def test_replay_only_missing_receipts_after_grace(monkeypatch, code, statuses, should_retry):
    tenant, peer = uuid4(), uuid4()
    session = SimpleNamespace(commit=AsyncMock(), execute=AsyncMock())
    trust = dict(peer_endpoint="https://center.invalid", peer_tls_fingerprint="fixture", peer_installation_id=uuid4())
    row = dict(id=uuid4(), stream_kind="signal_operational", event_key="known")
    request = AsyncMock(return_value=(code, {"statuses": statuses}, ""))
    execute = AsyncMock()
    monkeypatch.setattr(delivery, "_is_postgres", lambda session: True)
    monkeypatch.setattr(delivery, "fetch_all", AsyncMock(return_value=[row]))
    monkeypatch.setattr(delivery, "fetch_peer_json", request)
    monkeypatch.setattr(delivery, "execute", execute)
    assert await delivery._poll_edge_receipts(session, trust, tenant, peer, "fixture") == 0
    request.assert_awaited_once()
    if not should_retry:
        execute.assert_not_awaited()
        return
    execute.assert_awaited_once()
    _, sql, params = execute.await_args.args
    assert "state = 'READY'" in sql and "state = 'RECEIPTED'" in sql and "updated_at <= :cutoff" in sql
    assert "seq" not in sql and "event_key" not in sql
    assert params["ids"] == [row["id"]] and params["tid"] == tenant and params["ptid"] == peer
    assert params["now"] - params["cutoff"] == timedelta(seconds=60)


@pytest.mark.asyncio
@pytest.mark.parametrize("available", [99, 100])
async def test_quarantine_retry_charges_only_returned_row_within_quota(monkeypatch, available):
    peer, tenant, item_id = uuid4(), uuid4(), uuid4()
    item = {"peer_trust_id": peer, "pending_outbox_bytes": 1000, "bytes": 100}
    one = AsyncMock(side_effect=[item, {"id": item_id, "state": "READY"}])
    execute = AsyncMock()
    monkeypatch.setattr(delivery, "_is_postgres", lambda session: True)
    monkeypatch.setattr(delivery, "fetch_one", one)
    monkeypatch.setattr(delivery, "execute", execute)
    monkeypatch.setattr(delivery, "sync_quota_bytes", lambda: 1000 + available)
    if available < 100:
        with pytest.raises(delivery.AppError) as error:
            await delivery.retry_quarantine_item(object(), tenant_id=tenant, item_id=item_id)
        assert error.value.status == 409 and error.value.code == "SYNC_CAPACITY_EXCEEDED"
        one.assert_awaited_once()
        execute.assert_not_awaited()
    else:
        result = await delivery.retry_quarantine_item(object(), tenant_id=tenant, item_id=item_id)
        assert result == {"id": str(item_id), "state": "READY"}
        assert "RETURNING id, state" in one.await_args.args[1]
        execute.assert_awaited_once()
        assert execute.await_args.args[2] == {"size": 100, "tid": tenant, "ptid": peer}
    assert "FOR UPDATE OF p" in one.await_args_list[0].args[1]


@pytest.mark.asyncio
async def test_reconcile_reads_after_peer_lock_in_separate_statement(monkeypatch):
    from factorix.application.replication import capture

    peer = uuid4()
    fetch = AsyncMock(side_effect=[[{"id": peer}], [{"id": peer, "actual_bytes": 53}]])
    execute = AsyncMock()
    monkeypatch.setattr(capture, "_is_postgres", lambda session: True)
    monkeypatch.setattr(capture, "fetch_all", fetch)
    monkeypatch.setattr(capture, "execute", execute)
    assert await capture.reconcile_outbox_byte_counters(object()) == 1
    lock, aggregate = fetch.await_args_list
    assert "ORDER BY id FOR UPDATE" in lock.args[1]
    assert "SUM(" in aggregate.args[1] and aggregate.args[2] == {"ids": [peer]}
    assert execute.await_args.args[2] == {"id": peer, "b": 53}


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [
    "http", "batch", "generation", "sequence", "missing", "duplicate", "malformed", "unknown",
])
async def test_invalid_batch_reply_requeues_without_advancing_coverage(monkeypatch, failure):
    tenant, origin, peer = uuid4(), uuid4(), uuid4()
    session = SimpleNamespace(commit=AsyncMock(), execute=AsyncMock())
    trust = dict(id=peer, tenant_id=tenant, encrypted_token=b"fixture", peer_endpoint="https://center.invalid",
                 peer_tls_fingerprint="fixture", peer_installation_id=uuid4(), export_scope_json={"mode": "ALL"})
    row = dict(id=uuid4(), stream_kind="signal_operational", stream_generation=uuid4(), seq=1,
               source_kind="signal", source_id=uuid4(), source_epoch=1, event_key="known",
               metadata_revision=1, policy_revision=1, payload_json={}, content_hash="fixture", attempt_count=2)

    async def rows(_session, sql, params):
        if "LIMIT 100)" in sql:
            return [row]
        if "RETURNING id" in sql:
            return [{"id": row["id"]}]
        return []

    async def request(_base, _path, *, json_body, **kwargs):
        event = json_body["events"][0]
        result = {key: event[key] for key in ("stream_kind", "stream_generation", "seq", "event_key")}
        result["status"] = "APPLIED"
        body = {"batch_id": json_body["batch_id"], "results": [result]}
        if failure == "batch":
            body["batch_id"] = str(uuid4())
        elif failure == "generation":
            result["stream_generation"] = str(uuid4())
        elif failure == "sequence":
            result["seq"] += 1
        elif failure == "missing":
            body["results"] = []
        elif failure == "duplicate":
            body["results"].append(dict(result, status="QUARANTINED"))
        elif failure == "malformed":
            body["results"] = [None]
        elif failure == "unknown":
            result["status"] = "UNKNOWN"
        return (409 if failure == "http" else 200), body, ""

    execute, checkpoints, debit = AsyncMock(), AsyncMock(), AsyncMock()
    monkeypatch.setattr(delivery, "_is_postgres", lambda session: True)
    monkeypatch.setattr(delivery, "get_profile", AsyncMock(return_value={"role": "EDGE", "installation_id": origin}))
    monkeypatch.setattr(delivery, "fetch_one", AsyncMock(side_effect=[trust, None, row]))
    monkeypatch.setattr(delivery, "fetch_all", rows)
    monkeypatch.setattr(delivery, "fetch_peer_json", request)
    monkeypatch.setattr(delivery, "flush_pending_epoch_transitions", AsyncMock())
    monkeypatch.setattr(delivery, "execute", execute)
    monkeypatch.setattr(delivery, "_record_edge_applied_checkpoints", checkpoints)
    monkeypatch.setattr(delivery, "_decrement_pending_bytes", debit)
    monkeypatch.setattr(delivery, "decrypt_secret", lambda *_: "fixture")
    monkeypatch.setattr(delivery, "get_settings", lambda: SimpleNamespace(data_key=b"fixture"))

    stats = await delivery.run_edge_sender_cycle(session, poll_acks=False)
    assert stats == {"sent": 0, "receipted": 0, "acked": 0, "requeued": 1, "quarantined": 0}
    checkpoints.assert_not_awaited()
    debit.assert_not_awaited()
    _, sql, params = execute.await_args.args
    assert "state = 'READY'" in sql and "lease_token = :ltok" in sql and "state = 'IN_FLIGHT'" in sql
    assert params["id"] == row["id"] and params["next_at"] > params["now"]
    assert params["ecode"] == ("HTTP_409" if failure == "http" else "INVALID_BATCH_ACK")
