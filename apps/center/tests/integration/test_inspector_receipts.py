"""Exercise verified coalesce history through the real catalog and PostgreSQL receipts."""
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from apps.center.tests.integration.test_edge_review_integration import (
    _map_signal, _pg, _seed_replica_peer, _seed_tenant, _sql,
)
from factorix.application import model_evidence as evidence
from factorix.application.data_api.model_history import model_snapshot_points
from factorix.application.data_sources import inspect_source
from factorix.application.replication import capture
from factorix.domain import body as B, rules as R
from factorix.modules import models_engine as engine
from factorix.platform.permissions import METADATA_READ


@pytest.mark.asyncio
async def test_inspector_receipts_keep_decisions_private_and_recheck_history_scope(monkeypatch):
    tid, origin, otid, source, mapped, model, node = (uuid4() for _ in range(7))
    sid = str(mapped)
    spec = {"version": 2, "root": {"type": "object", "children": [
        {"type": "field", "mode": "calculated", "key": "reading", "value_type": "number", "id": "stable",
         "expr": "coalesce({{sig:" + sid + "}}, 0)"}
    ]}}
    async with _pg() as session:
        await _seed_tenant(session, tid)
        await _seed_replica_peer(session, tid=tid, origin=origin, origin_tenant=otid)
        await _map_signal(session, tid, origin, otid, source, mapped)
        await _sql(session, """INSERT INTO output_groups (id,tenant_id,key,display_name,topic_template,projection_policy_json,
            version,status,kind,emit_policy_json,spec_json,sample_ms,state,created_at,updated_at)
            VALUES (:id,:tid,'summary','Summary','','{}'::jsonb,1,'ACTIVE','STATE','{}'::jsonb,
                    CAST(:spec AS jsonb),1000,'RUNNING',now(),now())""", id=model, tid=tid, spec=json.dumps(spec))
        point = (await _sql(session, "SELECT point_id FROM integration_model_fields WHERE model_id=:id",
                            id=model)).scalar_one()
        catalog = await engine.load_catalog(session, tid, [mapped])
        rows = []
        start = datetime.now(timezone.utc) - timedelta(seconds=10)
        for index in range(8):
            now = start + timedelta(seconds=index)
            sample = R.Sample(None if index % 2 else 0, source_time=now, origin_epoch=1)
            samples = {sid: sample}
            result = B.evaluate_detailed(spec, samples, B.BodyContext(catalog=catalog, capture_coalesce=True), now)
            assert result.body == {"reading": 0}
            row = dict(tenant_id=tid, group_id=model, model_revision=1, evaluation_epoch=1, evaluation_id=uuid4(),
                       body=result.text, sampled_at=now, errors_json="[]", error_count=0,
                       field_outcomes={"reading": {"quality": "GOOD"}},
                       input_metadata=evidence.latest_input_metadata(result.coalesce_traces, samples, {}, catalog))
            if index != 4:
                row["receipt_outcomes"] = evidence.receipt_outcomes(row, result.body, catalog, samples)
            rows.append(row)
        await engine.write_samples(session, rows)
        assert (await _sql(session, """SELECT count(*) FROM integration_model_receipts
            WHERE model_id=:id AND body_digest=sha256(convert_to(:body, 'UTF8'))""",
            id=model, body=rows[-1]["body"])).scalar_one() == 8
        assert (await _sql(session, """SELECT field_outcomes FROM model_state WHERE group_id=:id""",
                           id=model)).scalar_one() == evidence.latest_outcomes(rows[-1])

        # Integration API and both replication streams must be independent of private evidence.
        exported = []

        async def collect(_session, *, tenant_id, records, confirm_ready):
            assert tenant_id == tid
            exported.extend(records)

        monkeypatch.setattr(capture, "capture_records", collect)
        await capture.capture_model_samples_safely(session, rows)
        assert len(exported) == 16
        assert {item["stream_kind"] for item in exported} == {"latest_model", "model_snapshot"}
        assert all(item["value"] == rows[0]["body"] for item in exported)
        assert all("inspector_v1" not in str(item) and sid not in str(item) for item in exported)

        class Snapshots:
            async def snapshots_at(self, tenant, group, timestamps, *, epoch):
                assert tenant == tid and group == model and epoch == 1
                return [SimpleNamespace(sampled_at=r["sampled_at"], data_epoch=epoch, body=r["body"],
                                        group_id=group) for r in rows if r["sampled_at"] in timestamps]

        async def public_history():
            target = dict(replica=False, valid_from=start, model_id=model, epoch=1, schema_revision=1,
                          field_path="reading", unit=None)
            points = await model_snapshot_points(Snapshots(), tid, target, start, start + timedelta(seconds=9),
                                                 10, session=session)
            return [p.model_dump(mode="json") for p in points]

        first = await public_history()
        assert len(first) == 8 and all(point["value"] == 0 for point in first)
        assert "inspector_v1" not in str(first) and sid not in str(first)
        transaction = await session.begin_nested()
        try:
            await _sql(session, """UPDATE integration_model_receipts SET field_outcomes=
                field_outcomes #- '{reading,inspector_v1}' WHERE tenant_id=:t""", t=tid)
            assert await public_history() == first
        finally:
            await transaction.rollback()

        async def recent(permissions=(METADATA_READ,)):
            item = await inspect_source(session, tid, node, point, node_label="Center", permissions=permissions)
            return item["calculation"].get("recent", [])

        history = await recent()
        assert [r["evaluation_id"] for r in history] == [rows[i]["evaluation_id"] for i in (6, 5, 3, 2)]
        assert [r["decisions"]["fallbacks"] for r in history] == [0, 1, 1, 0]
        assert all(r["zero"] and "value" not in r["observations"][0] for r in history)
        assert await recent(()) == []
        for change in (
            "UPDATE peer_trust SET state='REVOKED' WHERE tenant_id=:t",
            "UPDATE replica_signals SET version=version+1 WHERE tenant_id=:t",
            "UPDATE integration_model_receipts SET evaluation_epoch=2 WHERE tenant_id=:t",
            "UPDATE integration_model_receipts SET schema_revision=2 WHERE tenant_id=:t",
            """INSERT INTO replica_origin_epochs (tenant_id,origin_installation_id,origin_tenant_id,current_epoch,
                cutoff_at,transition_reason,updated_at) SELECT tenant_id,origin_installation_id,origin_tenant_id,
                2,now(),'RESET',now() FROM fleet_installations WHERE tenant_id=:t""",
        ):
            transaction = await session.begin_nested()
            try:
                await _sql(session, change, t=tid)
                assert await recent() == [], change
            finally:
                await transaction.rollback()
