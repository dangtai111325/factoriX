"""Policy exchange from implicit R1 through committed ACK and WSS reauthorization."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.fleet import service
from factorix.application.replication import live_apply, policy
from factorix.application.replication.catalog_export import canonical_hash
from factorix.platform.errors import AppError


@pytest.mark.asyncio
async def test_save_advances_implicit_r1_and_fences_second_editor(monkeypatch):
    tid, oid, otid, fid, sid = (uuid4() for _ in range(5))
    first = dict(id=None, revision=None, desired_policy_revision=1, applied_policy_revision=1,
                 rules_json=None, origin_tenant_id=otid)
    fleet = dict(origin_installation_id=oid)
    monkeypatch.setattr(policy, "fetch_one", AsyncMock(side_effect=[
        fleet, first, fleet, dict(first, id=uuid4(), revision=2, desired_policy_revision=2),
    ]))
    find = AsyncMock(return_value=[dict(origin_id=sid, history_capable=True)])
    write = AsyncMock()
    monkeypatch.setattr(policy, "fetch_all", find)
    monkeypatch.setattr(policy, "execute", write)
    monkeypatch.setattr(policy, "audit", AsyncMock())
    monkeypatch.setattr(policy, "get_edge_policy", AsyncMock(return_value={"revision": 2}))
    args = dict(tenant_id=tid, actor_id=uuid4(), fleet_id=fid, expected_revision=1, default_mode="LATEST",
                rules=[dict(selector_kind="signal", selector_id=str(sid), mode="FULL_HISTORY")])
    await policy.save_desired_policy(None, **args)
    assert find.await_args.args[2] == dict(tid=tid, oid=oid, otid=otid, ids=[sid], kind="signal")
    assert "m.origin_tenant_id=:otid" in find.await_args.args[1]
    assert "r.accessible AND r.status='ACTIVE'" in find.await_args.args[1]
    assert [c.args[2]["rev"] for c in write.await_args_list] == [2, 2, 2]
    assert write.await_args_list[1].args[2]["applied"] == 1
    with pytest.raises(AppError) as exc:
        await policy.save_desired_policy(None, **args)
    assert exc.value.code == "VERSION_CONFLICT" and write.await_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["malformed", "another-edge", "missing", "unknown-field", "wrong-stream", "disabled"])
async def test_selector_scope_and_history_validation(case, monkeypatch):
    source = uuid4()
    kind = {"another-edge": "edge", "unknown-field": "field"}.get(case, "signal")
    rule = dict(selector_kind=kind, selector_id="bad" if case == "malformed" else str(source),
                field_path="nested.missing" if kind == "field" else None, mode="FULL_HISTORY")
    if case == "wrong-stream":
        rule["history_modes"] = ["model_recorded"]
    _, rules, _ = policy.validate_policy_payload(default_mode="LATEST", rules=[rule])
    rows = [] if case == "missing" else [dict(origin_id=source, history_capable=case != "disabled", fields_json=[])]
    monkeypatch.setattr(policy, "fetch_all", AsyncMock(return_value=rows))
    args = dict(tenant_id=uuid4(), origin=uuid4(), origin_tenant=uuid4(), rules=rules)
    with pytest.raises(AppError) as exc:
        await policy._validate_changed_selectors(None, **args, previous=[])
    assert exc.value.status == 422
    if case == "missing":
        await policy._validate_changed_selectors(None, **args, previous=rules)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["install", "retry", "failed-commit", "stale", "other-origin", "legacy-r1"])
async def test_heartbeat_only_acks_committed_versions(monkeypatch, case):
    oid = uuid4()
    desired = 1 if case == "legacy-r1" else 2
    payload = dict(default_mode="FULL_HISTORY", rules=[])
    digest = canonical_hash(payload)
    body = dict(payload, policy_hash=digest, revision=1 if case == "stale" else desired,
                origin_installation_id=str(uuid4() if case == "other-origin" else oid))
    local = dict(revision=2, policy_hash=digest) if case == "retry" else dict(revision=1, policy_hash="")
    reads = AsyncMock(side_effect=[local, {"revision": desired}])
    monkeypatch.setattr(service, "fetch_one", reads)
    ledger = []

    async def commit():
        if case == "failed-commit":
            raise RuntimeError("rollback")
        ledger.append("commit")

    async def request(endpoint, path, **kwargs):
        ledger.append(kwargs["method"])
        if kwargs["method"] == "POST":
            assert kwargs["json_body"]["applied_revision"] == desired
            assert kwargs["json_body"]["policy_hash"] == digest
        return 200, body, None

    monkeypatch.setattr(service, "fetch_peer_json", request)
    action = service._sync_heartbeat_policy(
        SimpleNamespace(commit=commit), local_tenant=uuid4(), origin=oid,
        trust=dict(peer_endpoint="https://fixture.invalid", peer_tls_fingerprint="test"), token="test",
        heartbeat=dict(desired_policy_revision=desired, applied_policy_revision=1, desired_policy_hash=digest),
    )
    if case in ("failed-commit", "stale", "other-origin"):
        with pytest.raises(RuntimeError if case == "failed-commit" else AppError):
            await action
        assert ledger == ["GET"]
    else:
        await action
        assert ledger == (["commit", "POST"] if case == "retry" else ["GET", "commit", "POST"])
        if case != "retry":
            assert "sync_policies.revision < EXCLUDED.revision" in reads.await_args.args[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("revision, rejected", [(1, False), (3, False), (2, True), (2, False)])
async def test_center_ack_fence(monkeypatch, revision, rejected):
    peer = dict(tenant_id=uuid4(), origin_installation_id=uuid4(), fleet_installation_id=uuid4())
    monkeypatch.setattr(policy, "fetch_one", AsyncMock(return_value=dict(desired_policy_revision=2, applied_policy_revision=1)))
    write = AsyncMock()
    monkeypatch.setattr(policy, "execute", write)
    action = policy.apply_policy_ack_from_edge(
        None, peer=peer, body=dict(applied_revision=revision, rejected_rules=["bad"] if rejected else []))
    if revision != 2:
        with pytest.raises(AppError):
            await action
        write.assert_not_awaited()
    else:
        result = await action
        assert result["applied_revision"] == (1 if rejected else 2)
        assert write.await_count == (1 if rejected else 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("unbound_model", [False, True])
async def test_fenced_snapshot_updates_policy_without_inventing_coverage(monkeypatch, unbound_model):
    source, mapped, origin, resource = (uuid4() for _ in range(4))
    model = dict(origin_id=uuid4(), center_id=uuid4(), mapped_resource_id=None, data_type="json", unit=None)
    peer = dict(origin_installation_id=origin, origin_tenant_id=uuid4(), tenant_id=uuid4(),
                peer_trust_id=uuid4(), key_version=1)
    state = dict(desired_policy_revision=2, applied_policy_revision=2, applied_revision=7, export_scope_json={})
    rule = dict(selector_kind="edge", selector_id=str(origin), mode="LATEST")
    active = dict(revision=2, origin_installation_id=origin, default_mode="FULL_HISTORY", rules_json=[rule])
    find = AsyncMock(side_effect=[state, active, {"current_epoch": 1}])
    monkeypatch.setattr(live_apply, "fetch_one", find)
    monkeypatch.setattr(live_apply, "fetch_all", AsyncMock(side_effect=[
        [dict(origin_id=source, center_id=mapped, mapped_resource_id=resource, data_type="float64", unit=None)],
        [model] if unbound_model else [], [dict(center_id=resource, mapped_parent_id=None, origin_id=uuid4())],
    ]))
    write = AsyncMock()
    monkeypatch.setattr(live_apply, "execute", write)
    sample = SimpleNamespace(source_id=str(source), source_kind="signal", field_path=None, source_epoch=1)
    cp = dict(active_epoch=1, catalog_rev=7, policy_rev=2, schema="factorix.live.snapshot.checkpoint.v1",
              coverage="FULL_AUTHORIZED_SCOPE", present_source_ids={"signal": [str(source)], "model": []},
              missing_source_ids={"signal": [], "model": []})
    cp["source_id_metadata"] = {
        side: {kind: dict(count=len(ids), sha256=canonical_hash(ids), truncated=False)
               for kind, ids in cp[side + "_source_ids"].items()} for side in ["present", "missing"]
    }
    await live_apply.authorize_live_samples(None, peer=peer, catalog_rev=7, policy_rev=2, samples=[sample], checkpoint=cp)
    assert "origin_installation_id FROM sync_policies" in find.await_args_list[1].args[1]
    sql, params = write.await_args.args[1:]
    assert "coverage_start" not in sql and "coverage_end" not in sql
    expected = [{"id": str(mapped), "mode": "LATEST", "streams": []}]
    if unbound_model:
        expected.append({"id": str(model["center_id"]), "mode": "LOCAL_ONLY", "streams": []})
    assert json.loads(params["caps"]) == expected
