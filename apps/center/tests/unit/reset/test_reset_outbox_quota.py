"""Epoch fencing releases pending replication bytes exactly once per peer."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from factorix.application.reset import telemetry_reset as reset


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["EDGE", "CENTER"])
async def test_reset_only_releases_bytes_for_fenced_pending_edge_rows(monkeypatch, role):
    run = reset.ResetRun(
        tid=uuid4(), aid=uuid4(), now=datetime.now(timezone.utc), previous_epoch=1, new_epoch=2,
        preserved_before={}, pg_before={}, op_subs_before=[], managed_subs_before=[],
        fingerprint_before="", manifest_hash="", operation_id=uuid4(), trace_id="fixture",
        stages_completed=[], stage_details={},
    )
    statements = AsyncMock()
    monkeypatch.setattr(reset, "execute", statements)
    monkeypatch.setattr(reset, "fetch_one", AsyncMock(return_value=dict(role=role, installation_id=uuid4())))
    monkeypatch.setattr(reset, "audit", AsyncMock())
    monkeypatch.setattr(reset, "queue_stream_event", Mock())
    await reset.stage_r5_resume_and_audit(object(), run, None)
    calls = [call.args for call in statements.await_args_list]
    fences = [args for args in calls if "UPDATE replication_outbox" in args[1]]
    if role == "CENTER":
        assert not fences
        return
    assert len(fences) == 1
    _, sql, params = fences[0]
    assert params["tid"] == run.tid and params["new_ep"] == 2
    assert "pg_advisory_xact_lock(74200401)" in calls[calls.index(fences[0]) - 1][1]
    assert "source_epoch < :new_ep" in sql and "lease_token = NULL" in sql
    assert "state IN ('PREPARED', 'READY', 'IN_FLIGHT', 'RECEIPTED')" in sql
    assert "RETURNING peer_trust_id" in sql and "GROUP BY peer_trust_id" in sql
    assert "peer.pending_outbox_bytes, 0) - released.total_bytes" in sql
    assert "peer.id = released.peer_trust_id" in sql and "peer.tenant_id = CAST(:tid AS uuid)" in sql
