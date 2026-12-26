from uuid import uuid4
from unittest.mock import AsyncMock

import pytest

from factorix.application.replication import catalog_export, external_export as ee
from factorix.platform.errors import AppError


def ctx():
    return dict(trust=uuid4(), recipient=uuid4(), origin=uuid4(), key_version=2,
                scope={"mode": "ALL"}, epoch=3, policy_revision=4, scope_revision=5,
                default_mode="LATEST", rules_json=[])


def signal(c):
    return {"origin_id": str(uuid4()), "status": "ACTIVE",
            "external_export": {"version": 1, "recipient": str(c["recipient"]), "key_version": 2,
                                "epoch": 3, "policy_revision": 4, "scope_revision": 5}}


@pytest.mark.parametrize(("field", "bad"), [("recipient", "other"), ("key_version", 1), ("scope_revision", 4),
                                         ("version", True), ("epoch", True), ("policy_revision", 0)])
def test_recipient_generation_and_numeric_types_are_mandatory(field, bad):
    c = ctx()
    s = signal(c)
    s["external_export"][field] = bad
    ids, fence = ee._claims([s], recipient=c["recipient"], key_version=2, scope_revision=5)
    assert not ids and fence is None


def test_missing_markers_and_mixed_fences_are_safe():
    c = ctx()
    a, b = signal(c), signal(c)
    def claims(items):
        return ee._claims(items, recipient=c["recipient"], key_version=2, scope_revision=5)
    assert claims([{"origin_id": a["origin_id"], "status": "ACTIVE"}]) == (set(), None)
    assert claims([a, b])[1] == (3, 4)
    b["external_export"]["epoch"] = 7
    assert claims([a, b]) == (set(), None)


def test_old_heartbeat_never_proves_new_export_consent():
    peer = {"peer_trust_id": uuid4(), "key_version": 7}
    assert ee.received_export_proof({"pushed_catalog_rev": 10}, peer) is None
    marker = {"version": 1, "revision": 10, "scope_revision": 4, "epoch": 2, "policy_revision": 3,
              "trust_id": str(uuid4()), "key_version": 900}
    assert ee.received_export_proof({"external_export": marker}, peer) == {
        **marker, "trust_id": str(peer["peer_trust_id"]), "key_version": 7,
    }
    marker["revision"] = True
    assert ee.received_export_proof({"external_export": marker}, peer) is None


@pytest.mark.asyncio
async def test_sender_marks_only_current_authorization_and_visible_active_sources(monkeypatch):
    c = ctx()
    sid = uuid4()
    visible = [{"origin_id": str(sid), "status": "ACTIVE"}, {"origin_id": str(uuid4()), "status": "ACTIVE"}]
    monkeypatch.setattr(ee, "_owner_context", AsyncMock(return_value=c))
    monkeypatch.setattr(ee, "fetch_all", AsyncMock(return_value=[{"source_kind": "signal", "source_id": sid}]))
    await ee.mark_exportable_sources(None, uuid4(), c["origin"], uuid4(), 8, visible, [])
    assert not any("external_export" in s for s in visible)
    ee.fetch_all.assert_not_awaited()
    await ee.mark_exportable_sources(None, uuid4(), c["origin"], c["trust"], 8, visible, [])
    assert "external_export" in visible[0] and "external_export" not in visible[1]
    assert ee._claims(visible, recipient=c["recipient"], key_version=2, scope_revision=5) == ({sid}, (3, 4))


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["expected_peer_installation_id", "expected_origin_epoch", "expected_policy_revision"])
async def test_owner_cannot_apply_stale_confirmation(monkeypatch, changed):
    c = ctx()
    monkeypatch.setattr(ee, "_owner_context", AsyncMock(return_value=c))
    record = AsyncMock()
    monkeypatch.setattr(catalog_export, "record_catalog_change", record)
    expected = dict(expected_peer_installation_id=c["recipient"], expected_origin_epoch=3, expected_policy_revision=4)
    expected[changed] = uuid4() if changed == "expected_peer_installation_id" else 7
    with pytest.raises(AppError) as error:
        await ee.set_owner_grant(None, tenant_id=uuid4(), signal_id=uuid4(), enabled=True, **expected)
    assert error.value.status == 409
    record.assert_not_awaited()


@pytest.mark.asyncio
async def test_permission_change_schedules_snapshot_in_same_transaction(monkeypatch):
    c, sid, session = ctx(), uuid4(), object()
    row = {"enabled": False, "id": sid, "ancestry": [uuid4()]}
    monkeypatch.setattr(ee, "_owner_context", AsyncMock(return_value=c))
    monkeypatch.setattr(ee, "_sources", AsyncMock(return_value=[row]))
    monkeypatch.setattr(ee, "execute", AsyncMock())
    record = AsyncMock(return_value=19)
    monkeypatch.setattr(catalog_export, "record_catalog_change", record)
    kw = dict(tenant_id=uuid4(), signal_id=sid, enabled=True, expected_origin_epoch=3,
              expected_policy_revision=4, expected_peer_installation_id=c["recipient"])
    result = await ee.set_owner_grant(session, **kw)
    assert result["catalog_revision"] == 19 and result["enabled"] is True
    assert record.await_args.args[0] is session and record.await_args.kwargs["entity_kind"] == "catalog_snapshot"
    assert catalog_export._requires_snapshot({"mode": "ALL"}, [dict(entity_kind="catalog_snapshot")])
    assert ee.execute.await_count == 2
    row["enabled"] = True
    assert (await ee.set_owner_grant(session, **kw))["catalog_revision"] is None
    assert record.await_count == 1
    c["scope"]["denied_signal_ids"] = [str(sid)]
    with pytest.raises(AppError):
        await ee.set_owner_grant(session, **kw)


def test_withdrawal_scope_is_bounded_and_preserves_single_item_compatibility():
    from factorix.application.replication.export_withdrawal import Withdrawal

    sid, other = uuid4(), uuid4()
    body = dict(source_id=sid, origin_epoch=3, catalog_revision=4)
    single = Withdrawal(source_kind="signal", **body)
    assert "additional_signal_ids" not in single.model_dump(exclude_defaults=True)
    assert Withdrawal(source_kind="signal", additional_signal_ids=[other], **body).source_id == sid
    for kind, ids in (("signal", [sid]), ("asset", [other]), ("signal", [uuid4() for _ in range(100)])):
        with pytest.raises(ValueError):
            Withdrawal(source_kind=kind, additional_signal_ids=ids, **body)
