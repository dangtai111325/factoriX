"""Durable page boundaries for Edge-created history requests."""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.replication import delivery
from factorix.modules import history_repository as history


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("size", "capacity", "interruption"),
    [(499, 500, None), (500, 500, None), (501, 500, None), (501, 0, None),
     (501, 221, None), (501, 500, "policy"), (501, 500, "catalog"), (501, 500, "reparent")],
)
async def test_resume_local_job(monkeypatch, size, capacity, interruption):
    tenant, origin, signal, resource, job_id = (uuid4() for _ in range(5))
    stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
    job = dict(id=job_id, origin_installation_id=origin, status="QUEUED", history_mode="signal_operational",
               from_ts=stamp, to_ts=stamp + timedelta(hours=1), cursor_json={}, produced_count=0, known_count=0,
               coverage_json={"_edge_local": True}, error_message=None)
    trust = dict(id=uuid4(), tenant_id=tenant, export_scope_json={"mode": "ALL"}, encrypted_token=b"fixture",
                 peer_endpoint="https://center.invalid", peer_tls_fingerprint="fixture")
    policy = {"revision": 1}
    ancestors = {}
    if interruption == "reparent":
        root = str(uuid4())
        trust["export_scope_json"] = {"mode": "SELECTED", "resource_ids": [root]}
        ancestors[str(resource)] = [root]
    sources = [{"id": signal, "resource_id": resource}]
    keys = [f"event-{i:03d}" for i in range(size)]
    accepted = []

    async def one(_session, sql, args):
        if "peer_trust" in sql:
            return trust
        if "sync_policies" in sql:
            return policy
        assert "replication_backfill_jobs" in sql
        if "SKIP LOCKED" in sql:
            assert "_edge_local" in sql and "FOR UPDATE" in sql
            assert args == {"tid": tenant, "oid": origin}
            return {"id": job_id}
        return dict(job)

    async def rows(_session, sql, args):
        if "FROM signal_definitions" in sql:
            return sources
        assert "FROM observations" in sql
        if "last_dt" in args:
            assert args["last_dt"] == stamp
            assert "o.event_uid > :last_ek" in sql
        return [
            dict(signal_id=signal, resource_id=resource, event_time=stamp, event_uid=key, value_json={"v": 2})
            for key in keys if key > args.get("last_ek", "")
        ][:args["lim"]]

    async def update(_session, sql, args):
        if "cursor_json" not in sql:
            assert "PARTIAL" in sql
            job.update(status="PARTIAL", error_message=args["err"])
            return
        job.update(status=args["st"], error_message=args["message"], cursor_json=json.loads(args["cjson"]),
                   produced_count=job["produced_count"] + args["pcount"],
                   known_count=job["known_count"] + args["kcount"], coverage_json=json.loads(args["coverage"]))

    async def capture(_session, *, records, backfill, **kwargs):
        assert backfill
        admitted = min(capacity, len(records))
        accepted.extend(row["event_key"] for row in records[:admitted])
        return {"captured": admitted, "deferred": len(records) - admitted}

    monkeypatch.setattr(history, "get_history_provider", lambda: None)
    monkeypatch.setattr(history, "get_model_snapshot_provider", lambda: None)
    monkeypatch.setattr(history, "_active_epoch_for", AsyncMock(return_value=1))
    monkeypatch.setattr(delivery, "get_profile", AsyncMock(return_value={"installation_id": origin, "role": "EDGE"}))
    monkeypatch.setattr(delivery, "_is_postgres", lambda session: True)
    monkeypatch.setattr(delivery, "load_resource_ancestors", AsyncMock(return_value=ancestors))
    applied = AsyncMock()
    monkeypatch.setattr(delivery, "_record_edge_applied_checkpoints", applied)
    monkeypatch.setattr(delivery, "fetch_one", one)
    monkeypatch.setattr(delivery, "fetch_all", rows)
    monkeypatch.setattr(delivery, "execute", update)
    monkeypatch.setattr(delivery, "capture_records", capture)
    monkeypatch.setattr(delivery, "decrypt_secret", lambda *_: "fixture")
    monkeypatch.setattr(delivery, "get_settings", lambda: SimpleNamespace(data_key=b"fixture"))

    first = await delivery.run_backfill_job_on_edge(SimpleNamespace(), tenant_id=tenant, job_id=job_id)
    assert first["produced_count"] == first["known_count"] == min(size, capacity)
    assert first["status"] == ("COMPLETE" if size <= capacity else "RUNNING")
    assert not any(key.startswith("_") for key in first["coverage_json"])
    assert job["coverage_json"]["_edge_local"] and job["coverage_json"]["_selection"]
    if size <= capacity:
        assert accepted == keys
        return
    if capacity < 500:
        assert "capacity" in first["error_message"] and first["coverage_json"]["deferred"] == 500 - capacity
    assert first["cursor_json"].get("last_event_key") == (keys[capacity - 1] if capacity else None)

    if interruption == "policy":
        policy["revision"] += 1
    if interruption == "catalog":
        sources.clear()
    if interruption == "reparent":
        ancestors[str(resource)] = [str(uuid4())]
    capacity = 500
    # New worker sessions have only persisted job data. Local progress commits before remote I/O.
    for _ in range(2):
        session = SimpleNamespace(commit=AsyncMock())

        async def offline(*args, **kwargs):
            session.commit.assert_awaited_once()
            return 503, None, ""

        monkeypatch.setattr(delivery, "fetch_peer_json", offline)
        assert await delivery.poll_and_run_backfill_jobs_on_edge(session) == 1
        if job["status"] != "RUNNING":
            break
    if interruption:
        assert job["status"] == "PARTIAL" and job["cursor_json"] == first["cursor_json"]
        assert len(accepted) == 500
    else:
        assert job["status"] == "COMPLETE" and job["known_count"] == job["produced_count"] == size
        assert accepted == keys and job["coverage_json"]["deferred"] == 0
        # COMPLETE is local production even with a 503 from Center. The same
        # deferred rows can be read twice, but do not advance applied coverage.
        assert job["coverage_json"]["rows_read"] == size + first["coverage_json"]["deferred"]
        applied.assert_not_awaited()
