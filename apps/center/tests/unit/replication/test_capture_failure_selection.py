"""Recovery must honor the capture decision made before the failed transaction rolled back."""
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.ingestion.pg_store import PgIngestionStore
from factorix.application.replication import capture


class Fixture:
    def __init__(self):
        self.tenant, self.site, self.peer = uuid4(), uuid4(), uuid4()
        self.transport = "WSS_V1"
        self.policy = {"default_mode": "LATEST", "rules_json": []}
        self.scope = {}
        self.recovering = False
        self.statements = []
        self.gaps = []
        self.existing = []

    @asynccontextmanager
    async def acquire(self):
        yield self

    @asynccontextmanager
    async def transaction(self):
        yield self

    async def fetchrow(self, sql, *args):
        assert not self.recovering, "Do not recalculate the policy during recovery"
        if "installation_profile" in sql:
            return {"role": "EDGE", "installation_id": self.site}
        if "peer_trust" in sql:
            return {"id": self.peer, "live_transport": self.transport,
                    "export_scope_json": self.scope, "pending_outbox_bytes": 0}
        assert "sync_policies" in sql
        return self.policy

    async def fetchval(self, sql, *args):
        assert "installation_profile" in sql
        return self.site

    async def fetch(self, sql, *args):
        if "FROM resources" in sql:
            return []
        assert "replication_outbox" in sql and args[:2] == (self.tenant, self.peer)
        if not self.recovering:
            raise RuntimeError("failed after authorization")
        assert "state <> 'PREPARED'" in sql
        return self.existing

    async def execute(self, sql, *args):
        self.statements.append((sql, args))

    async def executemany(self, sql, args):
        assert "INSERT INTO replication_gap_ranges" in sql and self.recovering
        self.gaps.extend(args)


def observation():
    return dict(signal_id=uuid4(), event_uid=str(uuid4()), event_time=datetime.now(timezone.utc), value=10)


@pytest.mark.asyncio
async def test_latest_only_cannot_produce_capture_failed_groups_from_raw_candidates():
    db = Fixture()
    batch = [observation() for _ in range(214)]
    decision = capture.CaptureDecision()
    result = await capture.capture_ingestion_batch_in_conn(
        db, tenant_id=db.tenant, latest_rows=batch, td_records=batch, decision=decision,
    )
    assert result == {"captured": 0, "skipped_policy": 214, "quota_gaps": 0}
    assert decision.authorized == []
    # An error in subsequent intent cleanup must not reintroduce all 428 groups.
    db.recovering = True
    assert await capture.record_capture_failed_gaps_in_pool(db, tenant_id=db.tenant, decision=decision) == 0
    assert db.gaps == []


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["WSS_V1", "LEGACY"])
async def test_fallback_remembers_opt_in_excludes_denied_and_existing_even_after_policy_change(transport):
    db = Fixture()
    db.transport = transport
    allowed, denied, local, durable = batch = [observation() for _ in range(4)]
    db.policy["rules_json"] = [
        dict(selector_kind="signal", selector_id=str(item["signal_id"]), mode="FULL_HISTORY")
        for item in (allowed, denied, durable)
    ]
    db.scope = {"denied_signal_ids": [str(denied["signal_id"])]}
    store = PgIngestionStore("postgresql://localhost/test")
    store._pool = db
    with pytest.raises(capture.OutboxCapturePermanentError) as caught:
        await store.commit_batch_metadata(
            tenant_id=db.tenant, latest_rows=[], prior_rows={}, connection_sample_times={}, stream_events=[],
            shadow_pg_rows=[], now=datetime.now(timezone.utc), outbox_capture={"latest_rows": batch, "td_records": batch},
        )
    db.recovering = True
    db.policy["rules_json"].clear()
    db.scope.clear()
    db.existing = [dict(stream_kind="signal_operational", event_key=durable["event_uid"])]
    owned = [("signal_operational", item["event_uid"]) for item in batch]
    groups = await capture.record_capture_failed_gaps_in_pool(
        db, tenant_id=db.tenant, decision=caught.value.decision,
        owned_keys=owned, owner_id="fixture", batch_id=uuid4(),
    )
    expected = {(allowed["signal_id"], "signal_operational")}
    if transport == "LEGACY":
        expected.update((item["signal_id"], "latest_signal") for item in (allowed, local, durable))
    assert groups == len(expected)
    assert {(g[3], g[4]) for g in db.gaps} == expected
    assert all(g[1] == db.tenant and g[2] == db.site and g[8] == "CAPTURE_FAILED" for g in db.gaps)
    gapped, cleared = db.statements[-2:]
    assert "GAPPED" in gapped[0] and gapped[1][-1] == [allowed["event_uid"]]
    assert "DELETE FROM replication_capture_intents" in cleared[0]
    assert cleared[1][-1] == [item["event_uid"] for item in (denied, local, durable)]


@pytest.mark.asyncio
async def test_unknown_eligibility_cannot_be_mistaken_for_success_or_recorded_loss():
    db = Fixture()
    with pytest.raises(capture.CaptureGapUnpersistedError, match="eligibility"):
        await capture.record_capture_failed_gaps_in_pool(
            db, tenant_id=db.tenant, decision=capture.CaptureDecision(),
        )
    assert not db.gaps and not db.statements


@pytest.mark.asyncio
async def test_failed_capture_refuses_a_different_installation():
    db = Fixture()
    decision = capture.CaptureDecision(uuid4(), db.peer, [{"stream_kind": "latest_signal", "event_key": "x"}])
    with pytest.raises(capture.CaptureGapUnpersistedError, match="installation"):
        await capture.record_capture_failed_gaps_in_pool(db, tenant_id=db.tenant, decision=decision)
    assert not db.gaps


@pytest.mark.asyncio
@pytest.mark.parametrize("interested", [False, True])
async def test_alarm_evidence_restores_sync_commit_even_when_outbox_is_not_requested(monkeypatch, interested):
    from factorix.application.ingestion import latest_state

    db = Fixture()
    store = PgIngestionStore("postgresql://localhost/test")
    store._pool = db
    store.async_latest_commit = True
    stamp = datetime.now(timezone.utc)
    sid = uuid4()
    db.fetch = AsyncMock(return_value=[{"source_id": sid}] if interested else [])
    monkeypatch.setattr(latest_state, "_commit_latest", AsyncMock(return_value={sid: {}}))
    row = {"signal_id": sid, "origin": "LIVE", "event_uid": "measurement",
           "event_time": stamp, "received_time": stamp, "data_epoch": 1,
           "quality": "GOOD", "value": 5}
    await store.commit_batch_metadata(
        tenant_id=db.tenant, latest_rows=[row], connection_sample_times={}, stream_events=[],
        shadow_pg_rows=[], now=stamp, outbox_capture=None,
    )
    statements = [sql for sql, args in db.statements]
    assert statements[0] == "SET LOCAL synchronous_commit = off"
    if interested:
        assert statements[1] == "SET LOCAL synchronous_commit = on"
        assert "INSERT INTO alarm_pending_samples" in statements[2]
    else:
        assert "SET LOCAL synchronous_commit = on" not in statements
