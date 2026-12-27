"""An interrupted batch must not acknowledge partial PostgreSQL effects."""

import asyncio
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from apps.center.tests.integration.test_edge_review_integration import (
    _RecordingWriter, _map_signal, _pg, _seed_replica_peer, _seed_tenant, _sql, _td,
)
from factorix.application.replication import delivery
from factorix.application.replication.catalog_export import canonical_hash
from factorix.modules.history_repository import TDengineHistoryRepository


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["checkpoint", "td_checkpoint", "td_partial"])
async def test_replay_after_remote_confirmation_before_checkpoint(monkeypatch, failure):
    tid, origin, otid, source, mapped, generation = (uuid4() for _ in range(6))
    peer = dict(tenant_id=tid, origin_installation_id=origin, origin_tenant_id=otid)
    start = datetime.now(timezone.utc).replace(microsecond=0)
    events = []
    for seq in (2, 1):
        value = dict(protocol_version=1, event_time=start.isoformat(),
                     value=seq, quality="GOOD", data_type="float64")
        events.append(dict(seq=seq, stream_generation=str(generation), stream_kind="signal_operational",
                           source_kind="signal", origin_source_id=str(source), event_key=f"reading-{seq}",
                           payload=value, content_hash=canonical_hash(value)))

    # Keep the PG-only case for test runs without a TDengine server. Real TD cases
    # use two distinct event keys at precisely the same timestamp.
    async with _pg() as db, (_td(tid) if failure != "checkpoint" else nullcontext()) as td:
        await _seed_tenant(db, tid, materializer=True)
        await _map_signal(db, tid, origin, otid, source, mapped)
        await _seed_replica_peer(db, tid=tid, origin=origin, origin_tenant=otid)

        async def send(batch):
            receipt = await delivery.ingest_replication_batch(db, peer=peer, body={"events": batch})
            return [r["status"] for r in receipt["results"]]

        async def check(state, applied):
            assert (await _sql(db, """
                SELECT contiguous_received, contiguous_applied FROM replication_checkpoints WHERE tenant_id=:tid
            """, tid=tid)).one() == (2, applied)
            assert (await _sql(db, """
                SELECT state, count(*) FROM replication_inbox WHERE tenant_id=:tid GROUP BY state
            """, tid=tid)).one() == (state, 2)
            assert (await _sql(db, """
                SELECT count(*) FROM replica_history_records WHERE tenant_id=:tid
            """, tid=tid)).scalar_one() == applied

        assert await send(events) == ["RECEIVED"] * 2
        await db.commit()
        class RemoteWriter(_RecordingWriter):
            async def write_replica_records(self, tenant_id, items):
                receipt = await super().write_replica_records(tenant_id, items)
                if td is None:
                    return receipt
                partial = failure == "td_partial" and len(self.calls) == 1
                result = await td.write_replica_records(tenant_id, items[:1] if partial else items)
                assert not result.failures
                if partial:
                    raise asyncio.CancelledError
                return result

        writer = RemoteWriter()

        async def verify_remote(expected):
            if td is not None:
                rows, truncated = await TDengineHistoryRepository(td).query_replica_history(
                    tid, mapped_source_id=mapped, stream_kinds=("signal_operational",),
                    value_type="float64", active_epoch=1, start_dt=start,
                    end_dt=start + timedelta(seconds=1), max_points=10,
                )
                assert not truncated and sorted(r["value"] for r in rows) == sorted(expected)

        execute = delivery.execute

        async def interrupt(session, sql, params):
            if "UPDATE replication_checkpoints" in sql:
                assert len(writer.calls) == 1
                assert (await _sql(db, """
                    SELECT count(*) FROM replica_history_records WHERE tenant_id=:tid
                """, tid=tid)).scalar_one() == 2
                raise RuntimeError("simulated checkpoint failure")
            return await execute(session, sql, params)

        with monkeypatch.context() as patch:
            patch.setattr(delivery, "execute", interrupt)
            if failure == "td_partial":
                with pytest.raises(asyncio.CancelledError):
                    await delivery.run_center_materializer_cycle(db, td_client=writer)
            else:
                with pytest.raises(RuntimeError, match="simulated checkpoint failure"):
                    await delivery.run_center_materializer_cycle(db, td_client=writer)
        await db.rollback()
        await check("RECEIVED", 0)
        await verify_remote([writer.calls[0][1][0]["value"]] if failure == "td_partial" else [1, 2])
        assert await send(events[::-1]) == ["DUPLICATE_RECEIVED"] * 2
        assert (await delivery.run_center_materializer_cycle(db, td_client=writer))["applied"] == 2
        await check("APPLIED", 2)
        assert await send(events) == ["DUPLICATE_APPLIED"] * 2
        assert (await delivery.run_center_materializer_cycle(db, td_client=writer))["applied"] == 0
        assert len(writer.calls) == 2
        # At least once remotely. Idempotence depends on retrying the same key and timestamp.
        assert writer.calls[0] == writer.calls[1]
        await verify_remote([1, 2])
