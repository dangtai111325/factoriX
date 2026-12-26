from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from factorix.application.data_api import signal_reader as sr
from factorix.application.data_api.contracts_v1 import LatestBatchRequest
from factorix.application.integration_access.contracts import Application, Grant, Scope
from factorix.application.replication.read_access import ReadGrant
from factorix.platform.errors import AppError


def uid(n):
    return UUID(int=n)


def row(index, *, replica=False):
    return dict(id=uid(index), original_id=uid(index+1000) if replica else uid(index),
                origin_id=uid(4 if replica else 2), otid=uid(5 if replica else 1),
                replica=replica, epoch=2, ancestors=[uid(6)], labels=["Factory", "Line"],
                resource_id=uid(6), key="temp", display_name="KF-301", data_type="float64",
                unit="C", version=3, expected_interval_ms=1000, origin_name="E01", history_modes=[])


def reader(monkeypatch, rows, grants=None, *, permissions=("values.read", "signals.read")):
    app = Application(uid(3), uid(1), uid(2), "MES", "", True, 1,
                      Scope(frozenset(permissions), frozenset(grants or [sr._grant(r) for r in rows])))
    access = SimpleNamespace(revalidate=AsyncMock(return_value=app), tenant_id=app.tenant_id,
                             installation_id=app.installation_id)

    async def lookup(session, tenant, installation, **opts):
        return [r for r in sorted(rows, key=lambda r: r["id"])
                if (opts["ids"] is None or r["id"] in opts["ids"])
                and (opts["after"] is None or r["id"] > opts["after"])][:opts["limit"]]

    monkeypatch.setattr(sr, "candidates", AsyncMock(side_effect=lookup))
    monkeypatch.setattr(sr, "history_state", lambda: {"history": True, "pg_fallback": False})
    monkeypatch.setattr(sr, "replica_grants", AsyncMock(return_value={
        r["id"]: ReadGrant(r["origin_id"], "signal") for r in rows if r["replica"]}))
    monkeypatch.setattr(sr, "latest_states", AsyncMock(return_value=[]))
    monkeypatch.setattr(sr, "_replica_samples", AsyncMock(return_value=[]))
    return sr.SignalReader(object(), access)


def test_canonical_public_uuid_excludes_aliases():
    assert sr._uuid(str(uid(17))) == uid(17)
    assert sr._uuid(uid(17).hex) is None
    assert sr._uuid("KF-301") is None


@pytest.mark.asyncio
async def test_metadata_original_and_serving_ids_differ(monkeypatch):
    a, b = row(15), row(16, replica=True)
    service = reader(monkeypatch, [a, b])
    points, after = await service.search(object(), limit=1)
    assert len(points) == 1 and points[0].id == str(a["id"]) and after == a["id"]
    points, after = await service.search(object(), after=after, limit=1)
    assert after is None and points[0].id == str(b["id"])
    assert points[0].source_id == str(b["original_id"]) and points[0].origin_id == str(b["origin_id"])
    assert points[0].name == "KF-301" and not points[0].capabilities.history


@pytest.mark.asyncio
async def test_duplicate_names_and_source_id_never_cross_scope(monkeypatch):
    a, b = row(15), row(16, replica=True)
    b["original_id"] = a["original_id"]
    service = reader(monkeypatch, [a, b], grants=[sr._grant(a)])
    req = LatestBatchRequest(point_ids=[str(b["id"]), str(a["id"]), str(a["id"]), "hidden"])
    result = await service.latest(object(), req)
    assert [r.status for r in result.items] == ["NOT_AVAILABLE", "OK", "OK", "NOT_AVAILABLE"]
    assert result.items[1].freshness == "NO_DATA"
    assert result.items[1].point_id == result.items[2].point_id
    assert sr.latest_states.await_args.args[2] == [a["id"]]
    assert sr._replica_samples.await_args.args[2] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["epoch", "origin_tenant", "sharing", "origin"])
async def test_replica_scope_is_intersected_before_reads(monkeypatch, change):
    r = row(10, replica=True)
    g = sr._grant(r)
    if change == "epoch":
        r["epoch"] += 1
    if change == "origin_tenant":
        r["otid"] = uid(28)
    if change == "origin":
        r["origin_id"] = uid(30)
    service = reader(monkeypatch, [r], grants=[g])
    if change == "sharing":
        sr.replica_grants.return_value = {r["id"]: None}
    assert await service.metadata(object(), str(r["id"])) is None
    assert (await service.latest(object(), LatestBatchRequest(point_ids=[str(r["id"])]))).items[0].status == "NOT_AVAILABLE"
    assert sr._replica_samples.await_args.args[2] == []


@pytest.mark.asyncio
async def test_subtree_grants_use_original_asset_ids(monkeypatch):
    r = row(77, replica=True)
    local_tree = Grant(uid(2), "asset", uid(6), include_descendants=True)
    service = reader(monkeypatch, [r], grants=[local_tree])
    assert await service.metadata(object(), str(r["id"])) is None
    granted_tree = Grant(r["origin_id"], "asset", uid(6), include_descendants=True,
                         origin_tenant_id=r["otid"], origin_epoch=r["epoch"])
    service = reader(monkeypatch, [r], grants=[granted_tree])
    assert (await service.metadata(object(), str(r["id"]))).id == str(r["id"])


@pytest.mark.asyncio
async def test_revocation_during_batch_hides_loaded_value(monkeypatch):
    r = row(22, replica=True)
    service = reader(monkeypatch, [r])
    sr.replica_grants.side_effect = [{r["id"]: ReadGrant(r["origin_id"], "signal")}, {r["id"]: None}]
    result = await service.latest(object(), LatestBatchRequest(point_ids=[str(r["id"])]))
    assert result.items[0].status == "NOT_AVAILABLE"


@pytest.mark.asyncio
async def test_provider_failure_propagates(monkeypatch):
    r = row(23)
    service = reader(monkeypatch, [r])
    sr.latest_states.side_effect = RuntimeError("provider unavailable")
    with pytest.raises(RuntimeError):
        await service.latest(object(), LatestBatchRequest(point_ids=[str(r["id"])]))


@pytest.mark.asyncio
async def test_old_epoch_and_foreign_sample_never_appear(monkeypatch):
    r = row(24, replica=True)
    service = reader(monkeypatch, [r])
    req = LatestBatchRequest(point_ids=[str(r["id"])])
    for oi, ot, epoch in ((r["origin_id"], r["otid"], 1), (uid(999), r["otid"], 2), (r["origin_id"], uid(999), 2)):
        sr._replica_samples.return_value = [dict(id=r["id"], origin_installation_id=oi, origin_tenant_id=ot,
                                                 origin_epoch=epoch, value_json={"v": 100000})]
        result = await service.latest(object(), req)
        assert result.items[0].value is None and result.items[0].freshness == "NO_DATA"


def test_replica_value_clock_and_offline_are_explicit():
    now = datetime.now(timezone.utc)
    r = row(55, replica=True)
    latest = dict(value_json={"v": False}, source_evidence_json={"live_version": 1, "source_sequence": 12,
                  "event_uid": "sample-42"}, event_time=now, edge_received_time=now, source_time=None,
                  unit=None, origin_epoch=2, link_status="ONLINE", last_seen_at=now, source_quality="GOOD")
    sample = sr._replica_value(r, latest, now)
    assert sample.value is False and sample.sample_id == "sample-42" and sample.version == 12
    assert sample.age_ms is None and sample.freshness == "UNKNOWN" and not sample.usable
    latest["link_status"] = "OFFLINE"
    sample = sr._replica_value(r, latest, now)
    assert sample.freshness == "STALE" and sample.reason == "EDGE_OFFLINE" and sample.quality == "GOOD"


@pytest.mark.asyncio
async def test_metadata_permission_required_and_denied_rows_do_not_consume_page(monkeypatch):
    rows = [row(i) for i in range(20, 80)]
    service = reader(monkeypatch, rows, grants=[sr._grant(rows[-1])])
    points, after = await service.search(object(), limit=1)
    assert len(points) == 1 and points[0].id == str(rows[-1]["id"]) and after is None
    assert sr.candidates.await_count == 2
    service = reader(monkeypatch, rows, permissions=("values.read",))
    with pytest.raises(AppError):
        await service.search(object(), limit=1)


@pytest.mark.asyncio
async def test_grant_candidates_hide_unauthorized_mirrors(monkeypatch):
    a, b = row(41), row(42, replica=True)
    service = reader(monkeypatch, [a, b])
    sr.replica_grants.return_value = {}
    result = await service.grant_candidates()
    assert len(result) == 1 and result[0]["grant"]["source_id"] == str(a["original_id"])
    assert result[0]["path"] == "Factory / Line / KF-301"


def test_live_replica_uses_clock_bound_and_never_refreshes_a_replay():
    from datetime import timedelta

    now = datetime.now(timezone.utc)
    r = row(55, replica=True)
    latest = dict(value_json={"v": 0}, source_evidence_json={"live_version": 1, "source_sequence": 12,
                  "event_uid": "sample-42"}, event_time=now - timedelta(seconds=1), edge_received_time=now,
                  source_time=None, unit=None, origin_epoch=2, link_status="ONLINE", last_seen_at=now,
                  source_quality="GOOD", clock_bound={"server": now.isoformat(), "error_ms": 40})
    value = sr._replica_value(r, latest, now)
    assert value.usable and value.age_ms == 1000 and value.clock_error_ms == 40
    latest["event_time"] = now - timedelta(hours=1)
    assert sr._replica_value(r, latest, now).freshness == "STALE"
    latest["event_time"] = now + timedelta(milliseconds=10)
    assert sr._replica_value(r, latest, now).freshness == "UNKNOWN"
