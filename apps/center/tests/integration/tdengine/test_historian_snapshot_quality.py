"""The same local evaluation receipt governs the historian's GOOD-only statistics."""
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from apps.center.tests.integration.test_edge_review_integration import _pg, _seed_tenant, _sql, _td
from factorix.modules import historian_service as hs
from factorix.modules import history_repository as hr
from factorix.modules.models_engine import write_samples


@pytest.mark.asyncio
async def test_historian_model_verdicts_are_per_field_and_exact_per_evaluation(monkeypatch):
    tenant, model = uuid4(), uuid4()
    start = datetime.now(timezone.utc).replace(microsecond=123001) - timedelta(minutes=1)
    # The first two samples share a millisecond. Identity is the exact PG instant.
    times = [start + timedelta(microseconds=n) for n in range(9)]
    end = start + timedelta(seconds=1)
    fields = ["quantity", "ratio", "unattested"]
    spec = {"version": 2, "root": {"type": "object", "children": [
        dict(type="field", key=key, id=key, value_type="number", mode="rule", expr="1",
             **({"unit": "units/h"} if key == "quantity" else {})) for key in fields]}}
    async with _pg() as session, _td(tenant) as client:
        await _seed_tenant(session, tenant)
        await _sql(session, """INSERT INTO output_groups(id,tenant_id,key,display_name,topic_template,
            projection_policy_json,version,status,kind,emit_policy_json,created_at,updated_at,spec_json,
            sample_ms,state,description) VALUES(:model,:tenant,'m','Test','','{}',2,'ACTIVE','STATE','{}',
            now(),now(),CAST(:spec AS jsonb),1000,'RUNNING','')""", tenant=tenant, model=model,
                   spec=json.dumps(spec))
        await client.ensure_operational_schema(tenant)
        provider = hr.TDengineModelSnapshotProvider(client)
        monkeypatch.setattr(hr, "get_model_snapshot_provider", lambda: provider)
        monkeypatch.setattr(hs, "get_model_snapshot_provider", lambda: provider)
        records = []
        for n, stamp in enumerate(times):
            errors = [{"path": "/quantity", "code": "INVALID"}] if n == 7 else []
            records.append(dict(
                tenant_id=tenant, group_id=model, sampled_at=stamp, evaluation_id=uuid4() if n != 4 else None,
                model_revision=1 if n == 2 else 2, evaluation_epoch=1,
                body=json.dumps({"quantity": None if n == 6 else n, "ratio": n + 10, "unattested": 1}),
                errors_json=json.dumps(errors), error_count=len(errors),
                field_outcomes={
                    "quantity": {"quality": "UNCERTAIN" if n == 1 else "GOOD"},
                    "ratio": {"quality": {0: "BAD", 1: "STALE", 6: "OTHER"}.get(n, "GOOD")},
                },
            ))
        await write_samples(session, records)
        await _sql(session, """UPDATE integration_model_receipts SET body_digest=sha256('wrong'::bytea)
                   WHERE model_id=:model AND sampled_at=:ts""", model=model, ts=times[3])
        await _sql(session, """UPDATE integration_model_receipts SET evaluation_epoch=2
                   WHERE model_id=:model AND sampled_at=:ts""", model=model, ts=times[5])
        ring = AsyncMock(wraps=provider.list_snapshots)
        monkeypatch.setattr(provider, "list_snapshots", ring)
        payload = dict(sources=[f"mod:{model}:{key}" for key in fields],
                       start=start.isoformat(), end=end.isoformat(), resolution="raw")
        history = hr.TDengineHistoryRepository(client)
        result = await hs.query_historian(session, tenant, payload, history_provider=history)
        ring.assert_awaited_once()
        quantity, ratio, unknown = result["series_list"]
        assert [p["quality"] for p in quantity["points"]] == [
            "GOOD", "UNCERTAIN", None, None, None, None, "BAD", "BAD", "GOOD"]
        assert [p["quality"] for p in ratio["points"]] == [
            "BAD", "STALE", None, None, None, None, None, "GOOD", "GOOD"]
        assert [p["quality"] for p in unknown["points"]] == [None] * len(times)
        assert quantity["stats"]["verified_numeric_count"] == 2 and quantity["stats"]["verified_avg"] == 4
        assert quantity["unit"] == "units/h" and ratio["unit"] is None
        assert unknown["stats"]["verified_avg"] is None and unknown["fidelity"] == "model_snapshots"
        assert all(p["record_kind"] == "MODEL_SAMPLE" for p in quantity["points"])
        filtered = await hs.query_historian(session, tenant, dict(payload, quality="GOOD"), history_provider=history)
        assert [[p["value"] for p in s["points"]] for s in filtered["series_list"]] == [[0, 8], [17, 18], []]
        assert "body_digest" not in json.dumps(filtered) and "field_outcomes" not in json.dumps(filtered)
        assert unknown["quality_segments"] == []
        # Neither unknown quality nor a filtered-out UNCERTAIN sample extends a GOOD interval.
        assert quantity["quality_segments"][1]["end"] == hs.HSRC.sample_timestamp(times[2])
        assert filtered["series_list"][0]["quality_segments"][0]["end"] == hs.HSRC.sample_timestamp(times[1])
