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

        async def gap(epoch, mode, target, stamp=start):
            await _sql(db, """
                INSERT INTO replication_gap_ranges
                    (id, tenant_id, origin_installation_id, stream_kind, mapped_source_id, source_epoch, reason, from_ts)
                VALUES (gen_random_uuid(), :tid, :edge, :mode, :target, :epoch, 'CAPTURE_FAILED', :stamp)
            """, **params, mode=mode, target=target, epoch=epoch, stamp=stamp)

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
        await gap(2, stream, mapped)
        scoped = await query()
        assert len(scoped["gap_ranges"]) == 1 and scoped["gap_ranges"][0]["stream_kind"] == stream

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
        pages = []
        for offset in range(4):
            page = await query(1, start if offset else None, offset)
            pages.extend(page["points"])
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
