from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from factorix.application.replication.live_apply import live_source_evidence, newer_live_sample
from factorix.platform.errors import AppError
from factorix_core.contracts.replication_live import LiveSample

NOW = datetime(2026, 12, 18, tzinfo=timezone.utc)
SAMPLE = LiveSample(source_kind="signal", source_id="sensor-one", source_epoch=4, sample_seq=5,
                    event_uid="event-a", source_time=NOW, received_time=NOW,
                    acquired_at=NOW - timedelta(milliseconds=20), value=12.5, quality="GOOD")


def test_canonical_live_order_and_retry_conflict():
    current = {"origin_epoch": 4, "edge_received_time": NOW, "source_evidence_json": live_source_evidence(SAMPLE)}
    assert newer_live_sample(SAMPLE, None)
    assert not newer_live_sample(SAMPLE, current)
    assert not newer_live_sample(replace(SAMPLE, received_time=NOW - timedelta(seconds=1), sample_seq=6), current)
    assert newer_live_sample(replace(SAMPLE, received_time=NOW + timedelta(seconds=1), sample_seq=1), current)
    assert newer_live_sample(replace(SAMPLE, source_epoch=5, received_time=NOW - timedelta(seconds=1)), current)
    assert newer_live_sample(replace(SAMPLE, event_uid="event-b"), current)
    with pytest.raises(AppError) as exc:
        newer_live_sample(replace(SAMPLE, value=14), current)
    assert exc.value.code == "LIVE_SAMPLE_CONFLICT"


def test_legacy_cutover_does_not_compare_durable_sequence_or_clock():
    current = {"origin_epoch": 4, "edge_received_time": NOW, "event_time": NOW + timedelta(days=1),
               "ordering_key": "4:legacy-sequence-has-no-live-meaning"}
    assert newer_live_sample(SAMPLE, current)
    assert not newer_live_sample(replace(SAMPLE, received_time=NOW - timedelta(seconds=1)), current)
    assert not newer_live_sample(replace(SAMPLE, source_epoch=3), current)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["allow", "deny", "wrong-scope", "wrong-epoch", "obsolete-catalog", "denied-model-field", "unbound-model"])
async def test_live_samples_revalidate_policy_and_replica_mapping(monkeypatch, case):
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from factorix.application.replication import live_apply

    source_id, mapped_id, resource, resource_origin, tenant, origin, origin_tenant = (uuid4() for _ in range(7))
    export = {"mode": "ALL"}
    if case == "deny":
        export["denied_signal_ids"] = [str(source_id)]
    sample = replace(SAMPLE, source_id=str(source_id))
    if case == "denied-model-field":
        sample = replace(sample, source_kind="model", value={"private": 5})
        export["denied_field_paths"] = ["private"]
    state = dict(applied_revision=17, desired_policy_revision=1, applied_policy_revision=1,
                 export_scope_json=export)
    source = dict(origin_id=source_id, center_id=mapped_id, mapped_resource_id=resource,
                  data_type="float64", unit="t/h")
    if case == "unbound-model":
        source["mapped_resource_id"] = None
        sample = replace(sample, source_kind="model", value={"measurement": 1})
    resource_row = dict(center_id=resource, origin_id=resource_origin, mapped_parent_id=None)
    fetch_one = AsyncMock(side_effect=[state, None, {"current_epoch": 5 if case == "wrong-epoch" else 4}])
    fetch_all = AsyncMock(side_effect=[[source], [resource_row]])
    monkeypatch.setattr(live_apply, "fetch_one", fetch_one)
    monkeypatch.setattr(live_apply, "fetch_all", fetch_all)
    peer = dict(tenant_id=tenant, origin_installation_id=origin, origin_tenant_id=origin_tenant,
                peer_trust_id=uuid4(), key_version=3)
    args = dict(peer=peer, catalog_rev=16 if case == "obsolete-catalog" else 17, policy_rev=1,
                samples=[sample], resource_ids=[str(uuid4() if case == "wrong-scope" else resource_origin)])
    if case == "unbound-model":
        args["resource_ids"] = []  # ALL must still reject a delta outside snapshot scope.
    if case == "allow":
        assert await live_apply.authorize_live_samples(None, **args) == [(mapped_id, sample, "float64", "t/h")]
        mapping_sql = fetch_all.await_args_list[0].args[1]
        assert mapping_sql.strip().endswith("FOR SHARE OF r")
        assert "FOR SHARE OF c, f, pt" in fetch_one.await_args_list[0].args[1]
    else:
        with pytest.raises(AppError) as exc:
            await live_apply.authorize_live_samples(None, **args)
        assert exc.value.code == {
            "unbound-model": "LIVE_SOURCE_NOT_AUTHORIZED",
            "deny": "LIVE_SOURCE_NOT_AUTHORIZED", "wrong-scope": "LIVE_SOURCE_NOT_AUTHORIZED",
            "wrong-epoch": "LIVE_EPOCH_CHANGED", "obsolete-catalog": "LIVE_CATALOG_POLICY_CHANGED",
            "denied-model-field": "LIVE_MODEL_FIELD_NOT_AUTHORIZED",
        }[case]
    assert fetch_one.await_args_list[0].args[2]["version"] == 3


def test_snapshot_coverage_uses_receiver_sets_and_counts_missing_without_writes():
    from factorix.application.replication.catalog_export import canonical_hash
    from factorix.application.replication.live_apply import verify_snapshot_coverage

    expected = {"signal": {SAMPLE.source_id, "missing"}, "model": set()}
    cp = {"schema": "factorix.live.snapshot.checkpoint.v1", "coverage": "FULL_AUTHORIZED_SCOPE",
          "present_source_ids": {"signal": [SAMPLE.source_id], "model": []},
          "missing_source_ids": {"signal": ["missing"], "model": []}}
    cp["source_id_metadata"] = {side: {kind: {"count": len(ids), "sha256": canonical_hash(ids), "truncated": False}
                                         for kind, ids in cp[side + "_source_ids"].items()} for side in ("present", "missing")}
    verify_snapshot_coverage(cp, [SAMPLE], expected)
    with pytest.raises(AppError, match="coverage differs"):
        verify_snapshot_coverage(cp, [SAMPLE], {"signal": expected["signal"] | {"undeclared"}, "model": set()})
    with pytest.raises(AppError):
        verify_snapshot_coverage(cp, [SAMPLE, SAMPLE], expected)
    cp["source_id_metadata"]["missing"]["signal"]["count"] = 0
    with pytest.raises(AppError):
        verify_snapshot_coverage(cp, [SAMPLE], expected)
