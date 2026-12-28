"""Real TDengine round trips for ordered model JSON, error markers and read surfaces."""
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

import pytest

from factorix.modules.historian_sources import snapshot_points
from factorix.modules.history_repository import TDengineModelSnapshotProvider
from factorix.modules.providers import ModelSnapshotRecord
from factorix.platform.tdengine import TDEngineError
from apps.center.tests.integration.test_edge_review_integration import _pg, _seed_tenant, _sql, _td


@pytest.mark.asyncio
async def test_snapshot_bytes_and_errors_on_all_td_reads():
    tenant, model = uuid4(), uuid4()
    start = datetime.now(timezone.utc) - timedelta(seconds=10)
    times = [start + timedelta(seconds=i) for i in range(4)]
    end = times[-1] + timedelta(seconds=1)
    prefix = json.dumps({"v": 0, "label": "Áp lực 📏 ' \\ \n"}, ensure_ascii=False)
    exact = prefix[:-2] + "x" * (47_000 - len(prefix.encode("utf-8"))) + '"}'
    overflow = exact[:-2] + 'a"}'
    assert len(exact.encode("utf-8")) == 47_000
    errors = [{"path": "/v", "code": "ERR", "message": "Độ lệch 🧭" * 30} for _ in range(50)]
    rows = [ModelSnapshotRecord(group_id=model, sampled_at=ts, body=body, errors=diagnostics,
                                error_count=len(diagnostics), data_epoch=3)
            for ts, body, diagnostics in zip(times, [exact, overflow, '{"v":7,', '{"v":8}'],
                                              [[], errors, [], errors], strict=True)]
    async with _td(tenant) as client:
        await client.ensure_operational_schema(tenant)
        provider = TDengineModelSnapshotProvider(client)
        await provider.append_snapshots_batch(tenant, rows)
        result = await provider.list_snapshots_window(tenant, model, from_ts=start, to_ts=end, active_epoch=3)
        assert [row.sampled_at for row in result] == times
        assert [row.body for row in result] == [exact, "{}", "{}", '{"v":8}']
        assert [row.error_count for row in result] == [0, 51, 1, 50]
        assert result[1].errors[0]["code"] == "SNAPSHOT_BODY_TOO_LARGE"
        assert result[1].errors[-1]["code"] == "TRUNCATED"
        assert result[2].errors[0]["code"] == "SNAPSHOT_BODY_INVALID"
        assert result[3].errors[0] == errors[0]
        assert result[3].errors[-1]["code"] == "TRUNCATED"
        assert await provider.snapshots_at(tenant, model, times, epoch=3) == result
        assert await provider.list_snapshots(tenant, model, active_epoch=3) == result[::-1]
        assert snapshot_points(result, "v", start, end) == [
            {"ts": times[0], "value": 0, "quality": None},
            {"ts": times[-1], "value": 8, "quality": "BAD"},
        ]


async def _seed_model(session, tenant, model):
    await _seed_tenant(session, tenant)
    spec = {"version": 2, "root": {"type": "object", "children": [
        {"type": "field", "key": "v", "id": "v", "value_type": "number", "mode": "rule", "expr": "1"}]}}
    await _sql(session, """INSERT INTO output_groups(id,tenant_id,key,display_name,topic_template,projection_policy_json,
        version,status,kind,emit_policy_json,created_at,updated_at,spec_json,sample_ms,state,description)
        VALUES(:model,:tenant,'m','Test','','{}',1,'ACTIVE','STATE','{}',now(),now(),
               CAST(:spec AS jsonb),1000,'RUNNING','')""", tenant=tenant, model=model, spec=json.dumps(spec))


@pytest.mark.asyncio
async def test_large_snapshot_is_not_an_attested_field_or_a_broken_live_model(monkeypatch):
    from hashlib import sha256

    from factorix.application.data_api.model_history import model_snapshot_points
    from factorix.modules import data_models, history_repository
    from factorix.modules.models_engine import write_samples
    from factorix.platform.errors import AppError

    tenant, model = uuid4(), uuid4()
    start = datetime.now(timezone.utc) - timedelta(seconds=5)
    middle, end = start + timedelta(seconds=1), start + timedelta(seconds=2)
    over = json.dumps({"v": 9, "label": "📏" * 12_000}, ensure_ascii=False)
    target = dict(model_id=model, replica=False, schema_revision=1, field_path="v", epoch=1,
                  valid_from=start, unit=None)
    async with _pg() as session, _td(tenant) as client:
        await _seed_model(session, tenant, model)
        async def sql(statement, **values):
            return await _sql(session, statement, tenant=tenant, model=model, **values)

        await client.ensure_operational_schema(tenant)
        provider = TDengineModelSnapshotProvider(client)
        monkeypatch.setattr(history_repository, "get_model_snapshot_provider", lambda: provider)
        await write_samples(session, [
            dict(tenant_id=tenant, group_id=model, sampled_at=stamp, body=body, errors_json="[]",
                 error_count=0, evaluation_id=uuid4(), model_revision=1, evaluation_epoch=1,
                 field_outcomes={"v": {"quality": "GOOD"}})
            for stamp, body in [(start, '{"v":0}'), (middle, over)]
        ])
        assert (await sql("SELECT body_text FROM model_state WHERE group_id=:model")).scalar_one() == over
        digest = (await sql("SELECT body_digest FROM integration_model_receipts "
                            "WHERE model_id=:model AND sampled_at=:ts", ts=middle)).scalar_one()
        assert bytes(digest) == sha256(over.encode()).digest()
        missing, good = await data_models.snapshots(session, tenant, model)
        assert missing["body"] == "{}" and missing["error_count"] == 1
        assert missing["errors"][0]["code"] == "SNAPSHOT_BODY_TOO_LARGE"
        assert good["body"] == '{"v":0}' and good["error_count"] == 0
        point, = await model_snapshot_points(provider, tenant, target, start, middle, 2, session=session)
        assert point.value == 0 and point.quality.value == "GOOD"
        with pytest.raises(AppError) as failed:
            await model_snapshot_points(provider, tenant, target, middle, end, 2, session=session)
        assert (failed.value.status, failed.value.code) == (503, "HISTORY_UNAVAILABLE")


@pytest.mark.asyncio
async def test_snapshot_migration_stops_before_lossy_chunk_without_advancing_pg_cursor():
    from factorix.modules.telemetry_migrator import TelemetryMigrator

    tenant, model = uuid4(), uuid4()
    start = datetime.now(timezone.utc).replace(microsecond=123456) - timedelta(seconds=5)
    stamps = [start + timedelta(seconds=n) for n in range(4)]
    over = json.dumps({"label": "📏" * 12_000}, ensure_ascii=False)
    async with _pg() as session, _td(tenant) as client:
        await _seed_model(session, tenant, model)
        for n, stamp in enumerate(stamps):
            await _sql(session, """INSERT INTO model_snapshots(tenant_id,group_id,sampled_at,body_text)
                    VALUES(:tenant,:model,:ts,:body)""", tenant=tenant, model=model, ts=stamp,
                       body=over if n == 3 else json.dumps({"v": n}))
        migrator = TelemetryMigrator(client, chunk_size=2)
        with pytest.raises(TDEngineError) as exc:
            await migrator.migrate_tenant(session, tenant, idempotency_key="snap")
        assert exc.value.code == "SNAPSHOT_BODY_TOO_LARGE"
        state = (await _sql(session, """SELECT status, error_code, step_state_json FROM storage_operations
                          WHERE tenant_id=:tenant AND idempotency_key='snap'""", tenant=tenant)).one()
        assert state.status == "PAUSED_RETRYABLE" and state.error_code == exc.value.code
        assert state.step_state_json["model_snapshots_migrated"] == 2
        assert state.step_state_json["last_snapshot_cursor"]["sampled_at_exact"] == stamps[1].isoformat()
        before = (await _sql(session, "SELECT body_text FROM model_snapshots WHERE group_id=:model ORDER BY id",
                             model=model)).scalars().all()
        assert len(before) == 4 and before[-1] == over
        provider = TDengineModelSnapshotProvider(client)
        assert [s.sampled_at for s in await provider.list_snapshots(tenant, model)] == stamps[1::-1]
        # A second attempt without remediation must neither count nor store anything extra.
        with pytest.raises(TDEngineError) as again:
            await migrator.migrate_tenant(session, tenant, idempotency_key="snap")
        assert again.value.code == exc.value.code
        assert [s.sampled_at for s in await provider.list_snapshots(tenant, model)] == stamps[1::-1]
        await _sql(session, "UPDATE model_snapshots SET body_text=:body WHERE group_id=:model AND sampled_at=:stamp",
                   model=model, stamp=stamps[-1], body='{"v":3}')
        completed = await migrator.migrate_tenant(session, tenant, idempotency_key="snap")
        assert completed.model_snapshots_migrated == 4 and completed.parity.parity_ok
        assert [s.sampled_at for s in await provider.list_snapshots(tenant, model)] == stamps[::-1]
