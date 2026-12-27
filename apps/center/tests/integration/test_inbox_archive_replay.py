"""PostgreSQL receiver semantics with a cold inbox payload. The TD confirmation is simulated."""

import gzip
import hashlib
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from apps.center.tests.integration.test_edge_review_integration import (
    _map_signal, _pg, _seed_replica_peer, _seed_tenant, _sql,
)
from factorix.application.replication.backfill_preview import center_backfill_preview
from factorix.application.replication.catalog_export import canonical_hash, canonical_json
from factorix.application.replication.delivery import (
    ingest_replication_batch, query_ingest_acks, run_center_materializer_cycle,
)


class ConfirmedTD:
    def __init__(self):
        self.writes = 0

    async def write_replica_records(self, tid, items):
        self.writes += len(items)
        return SimpleNamespace(succeeded_ids=[item["inbox_id"] for item in items], failures=[])


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["signal_operational", "signal_recorded"])
async def test_lost_ack_and_conflicts_after_external_archive(kind):
    tid, origin, otid, source, mapped, gen = (uuid4() for _ in range(6))
    peer = dict(tenant_id=tid, origin_installation_id=origin, origin_tenant_id=otid)
    payload = dict(event_time=datetime.now(timezone.utc).isoformat(), protocol_version=1,
                   value=45.75, quality="GOOD", data_type="float64", context="sample-only" * 45)
    event = dict(seq=1, stream_kind=kind, stream_generation=str(gen), event_key="fixture-key",
                 source_kind="signal", origin_source_id=str(source), payload=payload, content_hash=canonical_hash(payload))
    td = ConfirmedTD()
    async with _pg() as db:
        await _seed_tenant(db, tid, materializer=True)
        await _map_signal(db, tid, origin, otid, source, mapped)
        await _seed_replica_peer(db, tid=tid, origin=origin, origin_tenant=otid)

        async def replay(events, remote=peer):
            reply = await ingest_replication_batch(db, peer=remote, body={"events": events})
            return [item["status"] for item in reply["results"]]

        async def ack():
            reply = await query_ingest_acks(db, peer=peer, keys=f"{kind}|fixture-key")
            return [e["status"] for e in reply["statuses"]]

        async def checkpoint():
            return tuple((await _sql(db, """SELECT contiguous_received,contiguous_applied
                FROM replication_checkpoints WHERE tenant_id=:tid""", tid=tid)).one())

        async def current():
            return (await _sql(db, """SELECT id, to_jsonb(i)-'payload_json' AS metadata,
                                  payload_json::text AS body, pg_column_size(payload_json) AS size
                                  FROM replication_inbox i WHERE tenant_id=:tid""", tid=tid)).one()

        assert await replay([event]) == ["RECEIVED"]
        await db.commit()
        assert await checkpoint() == (1, 0)
        assert (await run_center_materializer_cycle(db, td_client=td))["applied"] == 1
        await db.commit()
        assert await checkpoint() == (1, 1)
        old = await current()
        assert old.metadata["state"] == "APPLIED" and old.metadata["content_hash"] == event["content_hash"]
        assert td.writes == 1 and old.metadata["td_applied"]
        history = (await _sql(db, "SELECT * FROM replica_history_records WHERE tenant_id=:tid", tid=tid)).all()
        assert len(history) == 1 and history[0].content_hash == event["content_hash"] and history[0].mapped_source_id == mapped

        async def preview():
            stamp = datetime.fromisoformat(payload["event_time"])
            return await center_backfill_preview(
                db, tenant_id=tid, origin_installation_id=origin, history_mode=kind,
                selector={"signal_ids": [str(source)]}, from_ts=stamp, to_ts=stamp + timedelta(minutes=1),
            )

        before = await preview()
        assert before["already_replicated_range"] == {"from": payload["event_time"], "to": payload["event_time"]}
        # Store the exact PostgreSQL representation, not a reserialized approximation.
        archive = gzip.compress(old.body.encode("utf-8"), mtime=0)
        assert gzip.decompress(archive).decode() == old.body
        assert canonical_hash(json.loads(old.body)) == event["content_hash"]
        marker = canonical_json({"_factorix_archive_v1": hashlib.sha256(archive).hexdigest()})

        async def replace(current_text, new_text):
            changed = await _sql(db, """UPDATE public.replication_inbox
                                  SET payload_json=CAST(:new AS jsonb)
                                  WHERE tenant_id=:tid AND id=:id AND state='APPLIED' AND content_hash=:digest
                                    AND payload_json=CAST(:old AS jsonb) RETURNING id""",
                                 tid=tid, id=old.id, digest=event["content_hash"], old=current_text, new=new_text)
            ok = changed.scalar_one_or_none() == old.id
            return ok

        assert await replace(old.body, marker)
        assert not await replace(old.body, marker)
        await db.commit()
        compact = await current()
        assert compact.metadata == old.metadata and compact.size < old.size
        assert canonical_hash(json.loads(compact.body)) != event["content_hash"]
        # First original receipt and eventual confirmation were lost. Query and retry independently.
        assert await ack() == ["APPLIED"]
        assert await query_ingest_acks(db, peer={**peer, "origin_tenant_id": uuid4()},
                                       keys=f"{kind}|fixture-key") == {"statuses": []}
        altered = dict(payload, value=46.5)
        cases = [event, dict(event, origin_source_id=str(uuid4())), dict(event, source_epoch=2),
                 dict(event, event_key="same-seq"), dict(event, payload=altered, content_hash=canonical_hash(altered)),
                 dict(event, payload=altered), dict(event, source_kind="model")]
        expected_statuses = ["DUPLICATE_APPLIED", "IDENTITY_CONFLICT", "IDENTITY_CONFLICT", "IDENTITY_CONFLICT",
                             "IDENTITY_CONFLICT", "REJECTED", "IDENTITY_CONFLICT"]
        assert await replay(cases) == expected_statuses
        assert await replay([event], {**peer, "origin_tenant_id": uuid4()}) == ["IDENTITY_CONFLICT"]
        assert (await run_center_materializer_cycle(db, td_client=td))["applied"] == 0
        assert await checkpoint() == (1, 1)
        assert await current() == compact and td.writes == 1
        assert (await _sql(db, "SELECT * FROM replica_history_records WHERE tenant_id=:tid", tid=tid)).all() == history
        assert await preview() == before
        restored = gzip.decompress(archive).decode("utf-8")
        assert await replace(marker, restored)
        await db.commit()
        assert await current() == old and await preview() == before
        assert await replay(cases) == expected_statuses
        assert await ack() == ["APPLIED"]

        # A mixed backup can lose checkpoint data while retaining the
        # inbox. Retry does not rebuild that checkpoint in either representation.
        # Restore the coupled records together, then allow replay.
        for shrunk in (False, True):
            async with db.begin_nested() as savepoint:
                if shrunk:
                    assert await replace(old.body, marker)
                await _sql(db, """UPDATE replication_checkpoints SET contiguous_received=0, contiguous_applied=0
                                  WHERE tenant_id=:tid""", tid=tid)
                assert await replay([event]) == ["DUPLICATE_APPLIED"]
                assert await checkpoint() == (0, 0)
                await savepoint.rollback()
            assert await checkpoint() == (1, 1)
