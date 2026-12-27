"""A source-wide span never proves a stream, epoch, field or interval complete."""

from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from apps.center.tests.integration.test_edge_review_integration import _map_signal, _pg, _seed_tenant, _sql
from factorix.application.replication import adapters
from factorix.application.replication.read_access import ReadGrant
from factorix.modules import history_repository


@pytest.mark.asyncio
@pytest.mark.parametrize("model", [False, True])
async def test_replica_coverage_respects_origin_epoch_stream_source_and_field(monkeypatch, model):
    tenant, edge, sender, source, mapped, unrelated = (uuid4() for _ in range(6))
    start = datetime(2026, 12, 28, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)
    stream = "model_recorded" if model else "signal_recorded"
    other = "model_snapshot" if model else "signal_operational"
    key = "model_ids" if model else "signal_ids"
    kind = "model" if model else "signal"
    params = dict(tid=tenant, edge=edge, otid=sender, source=source, mapped=mapped,
                  start=start, end=end, stream=stream, other=other)
    monkeypatch.setattr(history_repository, "get_history_provider", lambda: None)

    async with _pg() as db:
        await _seed_tenant(db, tenant)
        if model:
            await _sql(db, """
                INSERT INTO replica_identity_map
                    (id, tenant_id, origin_installation_id, origin_tenant_id, kind, origin_id, center_id)
                VALUES (gen_random_uuid(), :tid, :edge, :otid, 'model', :source, :mapped)
            """, **params)
        else:
            await _map_signal(db, tenant, edge, sender, source, mapped)
        await _sql(db, """
            INSERT INTO replica_origin_epochs
                (tenant_id, origin_installation_id, origin_tenant_id, current_epoch, updated_at)
            VALUES (:tid, :edge, :otid, 2, now()), (:tid, :edge, gen_random_uuid(), 9, now() + interval '1 s')
        """, **params)
        await _sql(db, """
            INSERT INTO replica_source_capabilities
                (tenant_id, mapped_source_id, effective_mode, coverage_start, coverage_end)
            VALUES (:tid, :mapped, 'FULL_HISTORY', :start, :end)
        """, **params)
        await _sql(db, """
            INSERT INTO replica_history_records (tenant_id, mapped_source_id, origin_installation_id, origin_epoch,
                stream_kind, event_key, event_time, value_type, content_hash)
            VALUES (:tid, :mapped, :edge, 1, :stream, 'old', :start, 'json', 'fixture'),
                   (:tid, :mapped, :edge, 3, :stream, 'future', :start, 'json', 'fixture'),
                   (:tid, :mapped, :edge, 2, :other, 'other-mode', :start, 'json', 'fixture'),
                   (:tid, :mapped, :edge, 2, :stream, 'excluded-right', :end, 'json', 'fixture')
        """, **params)

        async def query():
            meta = dict(mapped_source_id=mapped, origin_installation_id=edge, provenance={},
                        kind="model_field" if model else "signal", field_path="rpm" if model else None)
            return await adapters.query_replica_history(
                db, tenant, SimpleNamespace(value_type="float64"), meta, start, end, 20, mode="recorded",
                _request_grants={mapped: ReadGrant(edge, kind, frozenset({"rpm"}))},
            )

        async def backfill(selector, mode=stream, finish=end):
            await _sql(db, """
                INSERT INTO replication_backfill_jobs
                    (id, tenant_id, origin_installation_id, client_request_id, selector_json,
                     history_mode, from_ts, to_ts, status)
                VALUES (gen_random_uuid(), :tid, :edge, :request, CAST(:selector AS jsonb), :mode,
                        :begin, :finish, 'RUNNING')
            """, **params, request=str(uuid4()), selector=json.dumps(selector),
                mode=mode, begin=start - timedelta(minutes=1), finish=finish)

        async def gap(epoch, mode, target, stamp=start, generation=None):
            gap_id = uuid4()
            await _sql(db, """
                INSERT INTO replication_gap_ranges
                    (id, tenant_id, origin_installation_id, stream_kind, mapped_source_id, source_epoch, reason,
                     from_ts, to_ts, stream_generation, estimated_count)
                VALUES (:gap, :tid, :edge, :mode, :target, :epoch, 'CAPTURE_FAILED', :stamp, :stamp, :generation, 1)
            """, **params, mode=mode, target=target, epoch=epoch, stamp=stamp, generation=generation, gap=gap_id)
            return str(gap_id)

        await gap(1, stream, mapped)
        await gap(2, other, mapped)
        await gap(2, stream, unrelated)
        await gap(2, stream, mapped, end)
        await backfill({}, mode=other)
        await backfill({}, finish=start)
        await backfill({key: [str(unrelated)]})
        if model:
            await backfill({"model_fields": [{"model_id": str(source), "field_path": "temperature"}]})
            await _sql(db, """
                INSERT INTO replica_history_records (tenant_id, mapped_source_id, origin_installation_id, origin_epoch,
                    stream_kind, event_key, event_time, value_type, value_json, content_hash)
                VALUES (:tid, :mapped, :edge, 2, :stream, 'not-rpm', :start, 'json', CAST(:payload AS jsonb), 'fixture')
            """, **params, payload=json.dumps({"v": {"temperature": 35}}))
        else:
            await backfill({"signal_ids": [str(source)], "resource_ids": [str(unrelated)]})

        # No samples is valid for on-change recording, even within broad source bounds.
        empty = await query()
        assert empty["status"] == "NO_DATA" and empty["coverage"] == "UNAVAILABLE"
        assert empty["gap_ranges"] == [] and "UNKNOWN" in empty["notes"][0]
        assert not any("backfill" in note for note in empty["notes"])

        await _sql(db, """
            INSERT INTO replica_history_records (tenant_id, mapped_source_id, origin_installation_id, origin_epoch,
                stream_kind, event_key, event_time, value_type, value_json, source_quality, content_hash)
            VALUES (:tid, :mapped, :edge, 2, :stream, 'kept', :start, 'json', CAST(:payload AS jsonb), 'BAD', 'fixture')
        """, **params, payload=json.dumps({"v": {"rpm": None} if model else 6.5}))
        if model:
            missing = await query()
            assert not missing["points"] and any("UNKNOWN" in n for n in missing["notes"])
        generation = uuid4()
        await _sql(db, """
            INSERT INTO replication_inbox (id, tenant_id, origin_installation_id, origin_tenant_id, stream_kind,
                stream_generation, seq, event_key, source_kind, origin_source_id, source_epoch, payload_json,
                content_hash, state)
            VALUES (gen_random_uuid(), :tid, :edge, :otid, :stream, :generation, 1, 'kept', :kind, :source, 2,
                    CAST(:payload AS jsonb), 'fixture', 'APPLIED')
        """, **params, generation=generation, kind=kind,
            payload=json.dumps({"source": {"field_path": "rpm"}} if model else {}))
        one = await query()
        assert one["coverage"] == "PARTIAL" and "UNKNOWN" in one["notes"][0]
        assert one["total"] == 1 and one["points"][0]["quality"] == "BAD"
        assert one["points"][0]["value"] == (None if model else 6.5)

        if model:
            await backfill({"model_fields": [{"model_id": str(source), "field_path": "rpm"}]})
        else:
            resource = (await _sql(db, """
                SELECT origin_id FROM replica_identity_map WHERE tenant_id=:tid AND kind='resource'
            """, **params)).scalar_one()
            await backfill({"signal_ids": [str(source)], "resource_ids": [str(resource)]})
        assert any("backfill" in note for note in (await query())["notes"])
        # A stream-level, legacy or different-generation entry is not evidence
        # for the selected series. A model gap cannot identify its field.
        await gap(2, stream, mapped)
        await gap(2, stream, None, generation=generation)
        await gap(2, stream, mapped, generation=uuid4())
        scoped = await query()
        assert not scoped["gap_ranges"] and any("Coverage UNKNOWN" in note for note in scoped["notes"])
        exact = await gap(2, stream, mapped, generation=generation)
        scoped = await query()
        assert [g["id"] for g in scoped["gap_ranges"]] == ([] if model else [exact])
        assert any("Coverage UNKNOWN" in note for note in scoped["notes"])
        assert scoped["points"] == one["points"]
        for column, value in (("state", "RECEIVED"), ("origin_tenant_id", uuid4()),
                              ("origin_source_id", uuid4()), ("source_epoch", 3), ("event_key", "absent")):
            async with db.begin_nested() as transaction:
                await _sql(db, f"UPDATE replication_inbox SET {column}=:value WHERE tenant_id=:tid",
                           value=value, tid=tenant)
                changed = await query()
                assert changed["gap_ranges"] == []
                if model:
                    assert not changed["points"]
                await transaction.rollback()

        from factorix.application.replication import backfill_preview

        async def grants(*_):
            return {mapped: ReadGrant(edge, kind, frozenset({"rpm"}))}

        monkeypatch.setattr(backfill_preview, "replica_grants", grants)

        async def estimate():
            result = await backfill_preview.center_backfill_preview(
                db, tenant_id=tenant, origin_installation_id=edge, history_mode=stream,
                selector={}, from_ts=start, to_ts=end,
            )
            return result["estimated_missing_records"]

        assert await estimate() is None  # Do not count the other generations.
        await _sql(db, """
            UPDATE replication_gap_ranges SET resolution='RECOVERED' WHERE tenant_id=:tid AND id<>:gap
        """, tid=tenant, gap=exact)
        assert await estimate() == (None if model else 1)
        await _sql(db, "UPDATE replication_inbox SET stream_generation=gen_random_uuid() WHERE tenant_id=:tid",
                   tid=tenant)
        assert await estimate() is None
        # A failed optional read must be reported as unknown and leave the session usable.
        read = adapters._optional_rows

        async def failing_ledger(session, sql, values):
            if "FROM replication_gap_ranges" in sql:
                sql = "SELECT * FROM missing_fixture_ledger"
            return await read(session, sql, values)

        monkeypatch.setattr(adapters, "_optional_rows", failing_ledger)
        degraded = await query()
        assert degraded["coverage"] == "PARTIAL" and degraded["total"] == 1
        assert any("could not be read" in note for note in degraded["notes"])
        assert (await _sql(db, "SELECT 1")).scalar_one() == 1


@pytest.mark.asyncio
async def test_recorded_signal_mixes_native_and_backfill_tables_without_dropping_ties(monkeypatch):
    from apps.center.tests.integration.test_edge_review_integration import _td

    tenant, origin, sender, source, mapped = (uuid4() for _ in range(5))
    start = datetime.now(timezone.utc) - timedelta(seconds=5)
    end = start + timedelta(seconds=1)
    args = dict(kind="signal", mapped_source_id=mapped, origin_installation_id=origin,
                provenance={"effective_mode": "FULL_HISTORY"})
    async with _pg() as db, _td(tenant) as td:
        await _seed_tenant(db, tenant)
        await _map_signal(db, tenant, origin, sender, source, mapped)
        await td.ensure_replica_schema(tenant, keep_days=30, cache_mb=16)
        monkeypatch.setattr(history_repository, "get_history_provider",
                            lambda: history_repository.TDengineHistoryRepository(td))

        def row(key, val, vt="float64", stream="signal_recorded", epoch=1, quality="GOOD"):
            return dict(inbox_id=str(uuid4()), mapped_id=mapped, origin_inst_id=origin, stream_kind=stream,
                        event_key=key, event_time=start, value_type=vt, value=val,
                        source_quality=quality, origin_epoch=epoch, content_hash="a" * 64)

        data = [
            row("z", 42), row("b", {"reading": 2}, "json", quality="BAD"),
            row("a", 1), row("c", {"reading": None}, "json"),
            row("wrong_epoch", {"reading": 77}, "json", epoch=2),
            row("wrong_mode", 99, stream="signal_operational"),
        ]
        assert not (await td.write_replica_records(tenant, data)).failures

        async def query(limit, after=None, offset=0, resolution="raw"):
            return await adapters.query_replica_history(
                db, tenant, SimpleNamespace(value_type="float64"), args, start, end, limit, mode="recorded",
                _request_grants={mapped: ReadGrant(origin, "signal")}, resolution=resolution,
                after=after, at_offset=offset,
            )

        full = await query(4)
        assert [(p["value"], p["quality"]) for p in full["points"]] == [
            (1, "GOOD"), (2, "BAD"), (None, "GOOD"), (42, "GOOD"),
        ]
        assert "UNKNOWN" in full["notes"][0] and full["coverage"] == "PARTIAL"
        # The wrapped BAD event came from a different physical subtable than
        # the first scalar. A matching receipt, not quality, identifies its generation.
        generation, incident = uuid4(), uuid4()
        await _sql(db, """
            INSERT INTO replication_inbox (id, tenant_id, origin_installation_id, origin_tenant_id, stream_kind,
                stream_generation, seq, event_key, source_kind, origin_source_id, source_epoch, payload_json,
                content_hash, state)
            VALUES (gen_random_uuid(), :tid, :origin, :sender, 'signal_recorded', :generation, 1, 'b', 'signal',
                    :source, 1, '{}'::jsonb, :digest, 'APPLIED')
        """, tid=tenant, origin=origin, sender=sender, generation=generation, source=source, digest="a" * 64)
        await _sql(db, """
            INSERT INTO replica_history_records (tenant_id, mapped_source_id, origin_installation_id, origin_epoch,
                stream_kind, event_key, event_time, value_type, content_hash)
            VALUES (:tid, :mapped, :origin, 1, 'signal_recorded', 'b', :at, 'json', :digest)
        """, tid=tenant, mapped=mapped, origin=origin, at=start, digest="a" * 64)
        await _sql(db, """
            INSERT INTO replication_gap_ranges (id, tenant_id, origin_installation_id, mapped_source_id,
                stream_kind, source_epoch, reason, from_ts, to_ts, stream_generation)
            VALUES (:id, :tid, :origin, :mapped, 'signal_recorded', 1, 'CAPTURE_FAILED', :at, :at, gen_random_uuid())
        """, id=incident, tid=tenant, origin=origin, mapped=mapped, at=start)
        unrelated = await query(4)
        assert unrelated["points"] == full["points"] and not unrelated["gap_ranges"]
        assert any("Coverage UNKNOWN" in note for note in unrelated["notes"])
        await _sql(db, "UPDATE replication_gap_ranges SET stream_generation=:generation WHERE id=:id",
                   generation=generation, id=incident)
        assert [g["id"] for g in (await query(4))["gap_ranges"]] == [str(incident)]

        pages = []
        for offset in range(4):
            page = await query(1, start if offset else None, offset)
            pages.extend(page["points"])
            # Same window, same evidence, including pages without the witness.
            assert [g["id"] for g in page["gap_ranges"]] == [str(incident)]
            cursor = page["next_cursor"]
            if offset < 3:
                assert cursor.endswith(f"#{offset + 1}")
            else:
                assert cursor is None
        assert pages == full["points"]
        for resolution in ("auto", "bucket"):
            partial = await query(2, resolution=resolution)
            assert partial["truncated"] and not partial["downsampled"]
            assert "raw events" in partial["notes"][0]
            assert partial["points"] == full["points"][:2]


@pytest.mark.asyncio
async def test_field_evidence_uses_full_window_receipts_not_neighbors_or_first_page(monkeypatch):
    from factorix.application.replication import backfill_preview
    from factorix.modules.history_budget import MAX_ROWS

    tid, origin, sender, source, mapped, generation, another = (uuid4() for _ in range(7))
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)
    path = "axis/0/a~1b"
    field = {"axis": [{"a/b": 0}]}
    meta = dict(mapped_source_id=mapped, origin_installation_id=origin, provenance={"effective_mode": "FULL_HISTORY"},
                kind="model_field", field_path=path)
    allowed = {mapped: ReadGrant(origin, "model", frozenset({path}))}

    async def grants(*_):
        return allowed

    monkeypatch.setattr(backfill_preview, "replica_grants", grants)
    monkeypatch.setattr(history_repository, "get_history_provider", lambda: None)
    async with _pg() as db:
        params = dict(tid=tid, origin=origin, sender=sender, source=source, mapped=mapped)
        await _seed_tenant(db, tid)
        await _sql(db, """
            INSERT INTO replica_identity_map (id, tenant_id, origin_installation_id, origin_tenant_id, kind,
                                              origin_id, center_id)
            VALUES (gen_random_uuid(), :tid, :origin, :sender, 'model', :source, :mapped)
        """, **params)

        async def query(mode="recorded", *, limit=100, after=None, offset=0, left=start, right=end):
            return await adapters.query_replica_history(
                db, tid, SimpleNamespace(value_type="float64"), meta, left, right, limit, mode=mode, after=after,
                at_offset=offset, _request_grants=allowed,
            )

        async def preview(stream):
            return (await backfill_preview.center_backfill_preview(
                db, tenant_id=tid, origin_installation_id=origin, history_mode=stream,
                selector={}, from_ts=start, to_ts=end,
            ))["already_replicated_range"]

        async def event(seq, data, *, stream="model_recorded", key=path, gen=generation, corrupt=False):
            stamp = start + timedelta(seconds=seq)
            body = dict(source={"field_path": key}, value=data)
            args = dict(**params, seq=seq, stamp=stamp, stream=stream, key=f"m-{seq}",
                        gen=gen, inbox=json.dumps(body), data=json.dumps({"v": data}))
            await _sql(db, """
                INSERT INTO replica_history_records
                    (tenant_id, mapped_source_id, origin_installation_id, origin_epoch, stream_kind, event_key,
                     event_time, value_type, value_json, source_quality, content_hash)
                VALUES (:tid,:mapped,:origin,1,:stream,:key,:stamp,'json',CAST(:data AS jsonb),'BAD','fixture')
            """, **args)
            await _sql(db, """
                INSERT INTO replication_inbox
                    (id, tenant_id, origin_installation_id, origin_tenant_id, stream_kind, stream_generation, seq,
                     event_key, source_kind, origin_source_id, source_epoch, payload_json, content_hash, state)
                VALUES (gen_random_uuid(),:tid,:origin,:sender,:stream,:gen,:seq,:key,'model',:source,1,
                        CAST(:inbox AS jsonb),:digest,'APPLIED')
            """, **args, digest="different" if corrupt else "fixture")
            return stamp.isoformat()

        # The recorder may use the same column name on two physical targets.
        await event(1, field, key="other")
        await event(2, {"axis": [{"a/b": 9}], "model_field_path": "other"})
        first = await event(3, {"column": None})
        last = await event(4, {"column": 14}, gen=another)
        await event(5, {"column": 15}, corrupt=True)
        await event(3600, field)
        assert await preview("model_recorded") == {"from": first, "to": last}
        snapshot = await event(6, json.dumps(field), stream="model_snapshot", key=None)
        snapshot_null = await event(7, {"axis": [{"a/b": None}]}, stream="model_snapshot", key=None)
        await event(8, {"axis": [{"sibling": 32}]}, stream="model_snapshot", key=None)
        await event(9, "invalid JSON", stream="model_snapshot", key=None)
        assert await preview("model_snapshot") == {"from": snapshot, "to": snapshot_null}

        observed = await query()
        assert [(p["value"], p["quality"]) for p in observed["points"]] == [(None, "BAD"), (14, "BAD")]
        assert any("2 across 2 stream" in note for note in observed["notes"])
        assert any("UNKNOWN" in note for note in observed["notes"])
        other = await query("operational")
        assert [p["value"] for p in other["points"]] == [0, None]
        assert any("2 across 1 stream" in note for note in other["notes"])
        first_page = await query(limit=1)
        assert first_page["points"] == [] and first_page["next_cursor"]
        assert any("2 across 2 stream" in note for note in first_page["notes"])
        empty = await query(left=start + timedelta(minutes=2))
        assert empty["coverage"] == "UNAVAILABLE" and any("UNKNOWN" in n for n in empty["notes"])

        # A physical column can match another field by name even after its
        # receipt disappeared. Both absent and archived receipts fail closed.
        for statement in (
            "DELETE FROM replication_inbox WHERE tenant_id=:tid AND event_key='m-1'",
            """UPDATE replication_inbox SET payload_json=jsonb_build_object('_factorix_archive_v1',repeat('a',64))
               WHERE tenant_id=:tid AND event_key='m-1'""",
        ):
            async with db.begin_nested() as transaction:
                await _sql(db, statement, tid=tid)
                unmatched = await query()
                assert unmatched["points"] == observed["points"]
                assert any("UNKNOWN" in n for n in unmatched["notes"])
                await transaction.rollback()

        # Empty scope lookup and a missing table have different causes but
        # neither may authorize a physical column. Savepoints isolate SQL errors.
        original = adapters._optional_rows

        async def unavailable(session, sql, values):
            if sql == adapters.RECORDED_SCOPE:
                return [] if not broken else await original(session, "SELECT * FROM missing_fixture_receipts", {})
            return await original(session, sql, values)

        with monkeypatch.context() as context:
            context.setattr(adapters, "_optional_rows", unavailable)
            for broken in (False, True):
                result = await query()
                assert not result["points"] and any("UNKNOWN" in n for n in result["notes"])
                assert (await _sql(db, "SELECT 1")).scalar_one() == 1

        # Window evidence must not depend on the page or sample a prefix when over budget.
        await _sql(db, """
            INSERT INTO replica_history_records (tenant_id, mapped_source_id, origin_installation_id, origin_epoch,
                stream_kind, event_key, event_time, value_type, content_hash)
            SELECT :tid,:mapped,:origin,1,'model_recorded','extra-'||n,:at,'json','test'
            FROM generate_series(1,CAST(:n AS int)) n
        """, **params, at=start + timedelta(minutes=1), n=MAX_ROWS)
        assert any("shorter window" in n for n in (await query(limit=1))["notes"])
        assert await preview("model_recorded") == {"from": None, "to": None}
        assert await preview("model_snapshot") == {"from": snapshot, "to": snapshot_null}
