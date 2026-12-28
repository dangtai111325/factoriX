"""Unit tests for Phase 5 Center replica adapters across Dashboards, Live Latest, Historian, Overview & Duplicate."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.dashboards import sources as dash_sources
from factorix.application.replication.read_access import ReadGrant
from factorix.application.replication import adapters


class _DummySession:
    """Minimal sentinel session for monkeypatched adapter tests."""


@pytest.mark.asyncio
async def test_cross_edge_dashboard_sources_resolve_colliding_keys_with_distinct_provenance(monkeypatch):
    tenant_id = uuid4()
    edge_a = uuid4()
    edge_b = uuid4()
    res_a = uuid4()
    res_b = uuid4()
    sig_a = uuid4()
    sig_b = uuid4()

    async def fake_res_index(session, tid):
        return {
            str(res_a): {"id": str(res_a), "parent_id": None, "name": "CNC-01 (Plant A)", "code": "CNC-01", "type_key": "machine", "archived": False},
            str(res_b): {"id": str(res_b), "parent_id": None, "name": "CNC-01 (Plant B)", "code": "CNC-01", "type_key": "machine", "archived": False},
        }

    async def fake_resolve_rep_sigs(session, tid, ids):
        return {
            str(sig_a): {
                "id": sig_a,
                "key": "temp",
                "display_name": "Spindle Temp",
                "data_type": "float64",
                "unit": "C",
                "status": "ACTIVE",
                "resource_id": res_a,
                "origin_installation_id": edge_a,
                "origin_label": "Plant A",
                "link_status": "ONLINE",
                "read_only": True,
                "provenance": {"owner_kind": "EDGE_MIRROR", "origin_installation_id": str(edge_a), "origin_label": "Plant A"},
                "replica_capabilities": adapters.replica_capabilities_for(effective_mode="FULL_HISTORY", fidelity="operational_full", link_status="ONLINE"),
            },
            str(sig_b): {
                "id": sig_b,
                "key": "temp",
                "display_name": "Spindle Temp",
                "data_type": "float64",
                "unit": "C",
                "status": "ACTIVE",
                "resource_id": res_b,
                "origin_installation_id": edge_b,
                "origin_label": "Plant B",
                "link_status": "ONLINE",
                "read_only": True,
                "provenance": {"owner_kind": "EDGE_MIRROR", "origin_installation_id": str(edge_b), "origin_label": "Plant B"},
                "replica_capabilities": adapters.replica_capabilities_for(effective_mode="LATEST", fidelity="latest_only", link_status="ONLINE"),
            },
        }

    async def fake_empty(*args, **kwargs):
        return {}

    async def fake_empty_set(*args, **kwargs):
        return set()

    monkeypatch.setattr(dash_sources, "load_replica_resource_index", fake_res_index)
    monkeypatch.setattr(dash_sources, "_signals_by_id", fake_empty)
    monkeypatch.setattr(dash_sources, "_signals_by_key", fake_empty)
    monkeypatch.setattr(dash_sources, "_models", fake_empty)
    monkeypatch.setattr(dash_sources, "_signal_meta", fake_empty)
    monkeypatch.setattr(dash_sources, "_recorded_signals", fake_empty_set)
    monkeypatch.setattr(dash_sources, "_bound_fields", fake_empty_set)
    monkeypatch.setattr(dash_sources, "fetch_all", lambda *a, **k: fake_empty_list())
    monkeypatch.setattr(dash_sources, "resolve_replica_signals_by_id", fake_resolve_rep_sigs)

    async def fake_empty_list():
        return []

    resources = await fake_res_index(_DummySession(), tenant_id)
    out = await dash_sources.resolve_sources(
        _DummySession(),
        tenant_id,
        None,
        [{"kind": "signal", "signal_id": str(sig_a)}, {"kind": "signal", "signal_id": str(sig_b)}],
        resources=resources,
    )
    assert len(out) == 2
    assert out[0]["ok"] and out[1]["ok"]
    assert out[0]["provenance"]["origin_label"] == "Plant A"
    assert out[0]["capabilities"]["historical"] is True
    assert out[1]["provenance"]["origin_label"] == "Plant B"
    assert out[1]["capabilities"]["historical"] is False


@pytest.mark.asyncio
async def test_replica_latest_preserves_good_quality_and_last_value_during_wan_offline(monkeypatch):
    tenant_id = uuid4()
    sig_id = uuid4()
    edge_id = uuid4()
    now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    last_ev = now - timedelta(minutes=3)

    async def fake_safe_all(session, sql, params):
        return [
            {
                "signal_id": sig_id,
                "resource_id": uuid4(),
                "key": "temp",
                "display_name": "Temperature",
                "data_type": "float64",
                "unit": "C",
                "expected_interval_ms": 1000,
                "origin_installation_id": edge_id,
                "fleet_installation_id": uuid4(),
                "origin_label": "Plant A",
                "link_status": "OFFLINE",
                "value_type": "float64",
                "value_json": {"v": 42.5},
                "latest_unit": "C",
                "source_quality": "GOOD",
                "event_time": last_ev,
                "source_time": last_ev,
                "edge_received_time": last_ev,
                "center_received_at": last_ev + timedelta(seconds=1),
                "center_applied_at": last_ev + timedelta(seconds=1),
                "origin_epoch": 1,
            }
        ]

    monkeypatch.setattr(adapters, "_safe_all", fake_safe_all)
    monkeypatch.setattr(adapters, "replica_grants", AsyncMock(return_value={sig_id: ReadGrant(edge_id, "signal")}))
    rows = await adapters.load_replica_latest_states(_DummySession(), tenant_id, [sig_id], now=now)
    assert len(rows) == 1
    row = rows[0]
    assert row["value"] == 42.5
    assert row["source_quality"] == "GOOD"
    assert row["raw_quality"] == "GOOD"
    assert row["freshness"] == "STALE"
    assert row["effective_status"] == "STALE"
    assert row["reason_code"] == "EDGE_OFFLINE"


@pytest.mark.asyncio
@pytest.mark.parametrize("verified", [False, True])
async def test_query_replica_history_surfaces_only_verified_gaps_without_interpolation(monkeypatch, verified):
    tenant_id = uuid4()
    sig_id = uuid4()
    edge_id = uuid4()
    start_dt = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
    end_dt = datetime(2026, 12, 1, 11, 0, 0, tzinfo=timezone.utc)

    sender, source, generation = uuid4(), uuid4(), uuid4()

    async def fake_safe_one(session, sql, params):
        return {"current_epoch": 2, "source_id": source, "origin_tenant_id": sender}

    async def fake_safe_all(session, sql, params):
        if "FROM replication_inbox" in sql:
            import json

            scope, = json.loads(params["permitted"])
            assert scope["otid"] == str(sender) and scope["source"] == str(source)
            assert params["fts"] == start_dt and params["tts"] == end_dt
            return [{"stream": "signal_operational", "stream_generation": generation if verified else uuid4(),
                     "epoch": 2, "exceeded": False}]
        if "FROM replication_backfill_jobs" in sql:
            return []
        if "FROM replica_history_records" in sql:
            return [
                {"event_key": "witness", "event_time": start_dt + timedelta(minutes=5), "source_time": None, "value_json": {"v": 10.1}, "source_quality": "GOOD", "stream_kind": "signal_operational"},
                {"event_time": start_dt + timedelta(minutes=50), "source_time": None, "value_json": {"v": 12.3}, "source_quality": "GOOD", "stream_kind": "signal_operational"},
            ]
        return [
            {
                "id": uuid4(),
                "stream_kind": "signal_operational",
                "mapped_source_id": sig_id,
                "stream_generation": generation,
                "from_ts": start_dt + timedelta(minutes=15),
                "to_ts": start_dt + timedelta(minutes=40),
                "reason": "EDGE_OUTAGE_RETENTION_EXPIRED",
                "estimated_count": 150,
                "resolution": "UNRESOLVED",
            }
        ]

    monkeypatch.setattr(adapters, "_safe_one", fake_safe_one)
    monkeypatch.setattr(adapters, "_optional_rows", fake_safe_all)

    meta = {
        "kind": "signal",
        "mapped_source_id": sig_id,
        "origin_installation_id": edge_id,
        "provenance": {"owner_kind": "EDGE_MIRROR", "effective_mode": "FULL_HISTORY", "fidelity": "operational_full"},
        "field_path": None,
    }
    monkeypatch.setattr(adapters, "replica_grants", AsyncMock(return_value={sig_id: ReadGrant(edge_id, "signal")}))
    res = await adapters.query_replica_history(_DummySession(), tenant_id, object(), meta, start_dt, end_dt, 500)
    assert len(res["points"]) == 2  # Never interpolates fake points inside the 25-minute gap
    assert res["coverage"] == "PARTIAL"
    if verified:
        assert len(res["gap_ranges"]) == 1
        assert res["gap_ranges"][0]["reason"] == "EDGE_OUTAGE_RETENTION_EXPIRED"
    else:
        assert res["gap_ranges"] == []
        assert "Coverage UNKNOWN" in res["notes"][0] and "stream generation" in res["notes"][0]


@pytest.mark.asyncio
async def test_center_fleet_overview_aggregates_counts(monkeypatch):
    tenant_id = uuid4()

    async def fake_safe_all(session, sql, params):
        return [
            {"id": uuid4(), "origin_installation_id": uuid4(), "label": "Plant A", "link_status": "ONLINE", "sync_state": "UP_TO_DATE", "runtime_health": "HEALTHY", "health_summary_json": {"axes": {"sync_health": {"pending_outbox": 0, "pending_bytes": 0}}}},
            {"id": uuid4(), "origin_installation_id": uuid4(), "label": "Plant B", "link_status": "OFFLINE", "sync_state": "CATCHING_UP", "runtime_health": "DEGRADED"},
        ]

    async def fake_safe_one(session, sql, params):
        if "replica_resources" in sql:
            return {"cnt": 4}
        if "replica_signals" in sql:
            return {"cnt": 12}
        if "replica_connections" in sql:
            return {"cnt": 2}
        return {"cnt": 7}

    monkeypatch.setattr(adapters, "_safe_all", fake_safe_all)
    monkeypatch.setattr(adapters, "_safe_one", fake_safe_one)

    overview = await adapters.center_fleet_overview(_DummySession(), tenant_id)
    assert overview["total"] == 2
    assert overview["online"] == 1
    assert overview["offline"] == 1
    assert overview["catching_up"] == 1
    assert overview["mirrored_resources"] == 4
    assert overview["mirrored_signals"] == 12
    assert overview["pending_inbox"] == 7


@pytest.mark.asyncio
async def test_duplicate_edge_dashboard_to_center_rewrites_origin_uuids(monkeypatch):
    tenant_id = uuid4()
    actor_id = uuid4()
    fleet_id = uuid4()
    oiid = uuid4()
    orig_sig = uuid4()
    mapped_sig = uuid4()
    center_dash_id = uuid4()

    async def fake_safe_one(session, sql, params):
        return {
            "center_id": center_dash_id,
            "origin_id": uuid4(),
            "origin_installation_id": oiid,
            "name": "Line 1 View",
            "description": "Copied",
            "document_json": {
                "schema_version": 1,
                "widgets": [
                    {
                        "id": "w1",
                        "type": "kpi",
                        "title": "Temp",
                        "layout": {"x": 0, "y": 0, "w": 4, "h": 2},
                        "sources": [{"kind": "signal", "signal_id": str(orig_sig)}],
                    }
                ],
            },
            "origin_label": "Plant A",
        }

    async def fake_safe_all(session, sql, params):
        return [{"origin_id": orig_sig, "center_id": mapped_sig}]

    stored_docs = {}

    async def fake_insert_dashboard(session, **kwargs):
        stored_docs[kwargs["dashboard_id"]] = kwargs

    async def fake_get_dashboard(session, tid, did):
        d = stored_docs[did]
        return {"id": did, "name": d["name"], "description": d["description"], "version": 1}

    async def fake_audit(*args, **kwargs):
        return None

    from factorix.application.dashboards import store as dashboard_store

    monkeypatch.setattr(adapters, "_safe_one", fake_safe_one)
    monkeypatch.setattr(adapters, "_safe_all", fake_safe_all)
    monkeypatch.setattr(dashboard_store, "insert_dashboard", fake_insert_dashboard)
    monkeypatch.setattr(dashboard_store, "get_dashboard", fake_get_dashboard)
    monkeypatch.setattr(adapters, "audit", fake_audit)

    out = await adapters.duplicate_edge_dashboard_to_center(
        _DummySession(),
        tenant_id=tenant_id,
        actor_id=actor_id,
        fleet_id=fleet_id,
        center_dashboard_id=center_dash_id,
    )
    assert out["name"] == "Line 1 View (Plant A)"
    doc = out["document"]
    assert doc["widgets"][0]["sources"][0]["signal_id"] == str(mapped_sig)


@pytest.mark.asyncio
async def test_resource_index_uses_nested_mount_projection_without_moving_sibling(monkeypatch):
    from factorix.application.replication import mounts
    from unittest.mock import AsyncMock

    tenant, origin, other, parent, root, child, sibling, outside, wrong = (uuid4() for _ in range(9))
    def row(cid, oid, pid):
        return dict(center_id=cid, origin_id=uuid4(), mapped_parent_id=pid, origin_installation_id=oid,
                    type_key='machine', code='EQ-7', name='EQ-7', status='ACTIVE')
    technical = [row(root, origin, parent), row(child, origin, root), row(sibling, origin, parent),
                 row(parent, origin, None), row(outside, other, None), row(wrong, other, root)]
    monkeypatch.setattr(adapters, '_safe_all', AsyncMock(return_value=technical))
    monkeypatch.setattr(mounts, 'load_mounted_resource_rows', AsyncMock(return_value=[
        dict(id=str(root), parent_id=str(outside), path_code='GROUP/PLANT-A'),
        dict(id=str(child), parent_id=str(root), path_code='GROUP/PLANT-A/EQ-7')]))
    projected = await adapters.load_replica_resource_index(_DummySession(), tenant)
    assert projected[str(root)]['parent_id'] == str(outside)
    assert projected[str(child)]['parent_id'] == str(root)
    assert projected[str(sibling)]['parent_id'] == str(parent)
    assert projected[str(wrong)]['parent_id'] is None
    assert projected[str(root)]['business_mounted'] and not projected[str(sibling)]['business_mounted']
    assert all(item['status'] == 'ACTIVE' for item in projected.values())


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,stream", [("operational", "signal_operational"), ("recorded", "signal_recorded")])
async def test_mirror_auto_reads_the_full_numeric_window_but_raw_preserves_events(monkeypatch, mode, stream):
    from types import SimpleNamespace
    from factorix.modules import history_repository

    tenant, source, origin = uuid4(), uuid4(), uuid4()
    start = datetime(2026, 12, 21, 10, 0, 5, tzinfo=timezone.utc)
    end = start + timedelta(hours=6)
    raw = [{"event_time": start, "value": 2, "stream_kind": stream, "source_quality": "GOOD"}]
    result = [
        {"bucket": stamp, "mean_v": 2, "low_v": 1, "high_v": 3, "last_v": 3, "num_v": 59,
         "first_v": 1, "first_quality": "GOOD", "last_quality": "UNCERTAIN",
         "first_ts": max(start, stamp) + timedelta(microseconds=7),
         "last_ts": stamp + timedelta(seconds=4, microseconds=12345)}
        for stamp in (start - timedelta(seconds=5), end - timedelta(seconds=5))
    ]
    client = SimpleNamespace(config=SimpleNamespace(db_prefix="fx"), query_rows=AsyncMock(return_value=result))
    repo = history_repository.TDengineHistoryRepository(client)
    async def typed_rows(*args, **kwargs):
        return ([], False) if kwargs["value_type"] == "json" else (raw, True)

    monkeypatch.setattr(repo, "query_replica_history", AsyncMock(side_effect=typed_rows))
    monkeypatch.setattr(history_repository, "get_history_provider", lambda: repo)
    monkeypatch.setattr(adapters, "_safe_one", AsyncMock(return_value={
        "current_epoch": 3, "effective_mode": "FULL_HISTORY", "replicated_from": start, "replicated_to": end,
    }))
    monkeypatch.setattr(adapters, "_optional_rows", AsyncMock(return_value=[]))
    monkeypatch.setattr(adapters, "replica_grants", AsyncMock(return_value={source: ReadGrant(origin, "signal")}))
    meta = {"kind": "signal", "mapped_source_id": source, "origin_installation_id": origin, "provenance": {}}
    args = (_DummySession(), tenant, SimpleNamespace(value_type="float64"), meta, start, end, 600)
    data = await adapters.query_replica_history(*args, mode=mode, resolution="auto")
    assert data["times"] == [start, end - timedelta(seconds=5)]
    assert data["downsampled"] and not data["truncated"] and data["total"] == 118
    assert data["bucket_ms"] == 60_000
    assert data["points"][0]["record_kind"] == "AGGREGATE"
    assert data["points"][0]["stream_kind"] == stream
    assert data["points"][-1]["value"] == 2
    assert data["points"][-1]["last"] == 3
    assert data["points"][0]["first_ts"] == "2026-12-21T10:00:05.000007Z"
    assert data["points"][-1]["last_ts"] == "2026-12-21T16:00:04.012345Z"
    assert data["points"][0]["quality"] is None
    assert data["points"][0]["first_quality"] == "GOOD"
    assert data["points"][-1]["last_quality"] == "UNCERTAIN"
    sql = client.query_rows.await_args.args[0]
    assert "FIRST(raw_quality) AS first_quality" in sql and "LAST(raw_quality) AS last_quality" in sql
    assert "origin_epoch = 3" in sql and "INTERVAL(60000a) FILL(NONE)" in sql
    assert repo.query_replica_history.await_args.kwargs["strict_epoch"] is True
    assert data["coverage"] == "PARTIAL" and "unverified" in data["notes"][0]
    assert "raw_quality IN ('GOOD', 'UNCERTAIN')" in sql and "LIMIT 601" in sql
    export = await adapters.query_replica_history(*args, mode=mode, resolution="raw")
    assert not export["downsampled"] and export["truncated"]
    assert export["points"][0]["quality"] == "GOOD"
    assert data["endpoint_policy"] == export["endpoint_policy"] == "numeric_contributors"
    if mode == "recorded":
        wrapped = [{**raw[0], "value": {"column": 2}, "source_quality": "BAD"}]
        monkeypatch.setattr(adapters, "read_wrapped_recordings", AsyncMock(return_value=(wrapped, False)))
        mixed = await adapters.query_replica_history(*args, mode=mode, resolution="bucket")
        assert not mixed["downsampled"] and "endpoint_policy" not in mixed
        assert mixed["points"][0]["quality"] == "BAD" and mixed["points"][0]["value"] == 2
    client.query_rows.assert_awaited_once()


@pytest.mark.asyncio
async def test_replica_endpoints_follow_composite_order_without_hiding_raw_diagnostics(monkeypatch):
    from types import SimpleNamespace
    from factorix.modules import historian_service, historian_sources, history_repository

    tenant, source, origin = uuid4(), uuid4(), uuid4()
    start = datetime(2026, 12, 21, tzinfo=timezone.utc)
    stamp, end = start + timedelta(microseconds=7), start + timedelta(minutes=1)
    stream = "signal_operational"

    async def query(sql):
        if "INTERVAL(" in sql:
            assert "val IS NOT NULL" in sql and "raw_quality IN ('GOOD', 'UNCERTAIN')" in sql
            return [{"bucket": start, "mean_v": 50, "low_v": 10, "high_v": 90, "num_v": 2,
                     "first_v": 10, "last_v": 90, "first_ts": stamp, "last_ts": stamp,
                     "first_quality": "UNCERTAIN", "last_quality": "GOOD"}]
        assert "ORDER BY `ts` ASC, `event_key` ASC" in sql
        # Deliberately shuffled to exercise the repository merge by (time, key).
        return [{"ts": stamp, "event_key": k, "val": val, "raw_quality": quality}
                for k, val, quality in [("c", 90, "GOOD"), ("b", 10, "UNCERTAIN"),
                                        ("a", None, "GOOD"), ("d", 200, "BAD")]]

    client = SimpleNamespace(config=SimpleNamespace(db_prefix="fx"), query_rows=query)
    repo = history_repository.TDengineHistoryRepository(client)
    monkeypatch.setattr(history_repository, "get_history_provider", lambda: repo)
    monkeypatch.setattr(adapters, "_safe_one", AsyncMock(return_value={
        "current_epoch": 1, "effective_mode": "FULL_HISTORY",
    }))
    monkeypatch.setattr(adapters, "_optional_rows", AsyncMock(return_value=[]))
    monkeypatch.setattr(adapters, "replica_grants", AsyncMock(return_value={source: ReadGrant(origin, "signal")}))
    meta = {"kind": "signal", "mapped_source_id": source, "origin_installation_id": origin, "provenance": {}}
    src = historian_sources.SeriesSource("signal", "intake", signal_id=source, value_type="int64")
    args = (_DummySession(), tenant, src, meta, start, end, 10)
    raw = await adapters.query_replica_history(*args, mode="operational", resolution="raw")
    grouped = await adapters.query_replica_history(*args, mode="operational", resolution="bucket")
    assert [p["value"] for p in raw["points"]] == [None, 10, 90, 200]
    assert all(p["stream_kind"] == stream for p in raw["points"])
    assert grouped["points"][0]["quality"] is None
    assert grouped["points"][0]["value"] == 50
    for info in (raw, grouped):
        stats = historian_service._series_result(src, info, start, end, "operational", None)["stats"]
        assert (stats["first"], stats["first_quality"], stats["last"], stats["last_quality"]) == (
            10, "UNCERTAIN", 90, "GOOD",
        )
        assert stats["first_ts"] == stats["last_ts"] == "2026-12-21T00:00:00.000007Z"
    selected = historian_service._series_result(src, raw, start, end, "operational", "BAD")["stats"]
    assert selected["endpoint_policy"] == "selected_rows" and selected["last"] == 200
