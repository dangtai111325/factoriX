"""Pure regression tests for Center unified catalog projection, read paths, latency/quarantine evidence and stream mirror validation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from factorix.application.replication import adapters
from factorix.application.replication import catalog_export as ce
from factorix.application.replication import catalog_import as ci
from factorix.application.replication import mounts as mnt
from factorix.modules.common import iso_ms
from factorix.transport.http.routers import overview as overview_router
from factorix.transport.ws import stream as stream_mod


class _Nested:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_args: Any) -> bool:
        return False


class _Session:
    def begin_nested(self) -> _Nested:
        return _Nested()


def _ts(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


@pytest.mark.asyncio
async def test_mounted_resource_rows_hierarchy_origin_and_effective_link(monkeypatch: pytest.MonkeyPatch) -> None:
    tenant_id = uuid4()
    mount_id = uuid4()
    fleet_id = uuid4()
    origin_inst = uuid4()
    center_parent = uuid4()
    origin_root = uuid4()
    r1_id, c1_id, r2_id = uuid4(), uuid4(), uuid4()
    type_id = uuid4()
    now = datetime.now(timezone.utc)

    async def fake_fetch_all(_s: Any, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        assert params == {"tid": tenant_id}
        if "FROM edge_mounts em" in sql:
            return [
                {
                    "mount_id": mount_id,
                    "fleet_installation_id": fleet_id,
                    "origin_installation_id": origin_inst,
                    "origin_root_id": origin_root,
                    "center_parent_id": center_parent,
                    "mount_alias": "Line A mirror",
                    "edge_label": "Edge 1",
                    "link_status": "ONLINE",
                    "last_seen_at": now - timedelta(seconds=120),
                    "center_parent_exists": center_parent,
                    "center_parent_site_id": uuid4(),
                    "center_parent_path_code": "PLANT",
                    "center_parent_name": "Plant",
                }
            ]
        if "FROM replica_resources rr" in sql:
            return [
                # origin root in a non-root branch; only this subtree must be projected
                {"center_id": r1_id, "origin_id": origin_root, "mapped_parent_id": None, "mapped_type_id": type_id, "type_key": "machine", "code": "B1", "name": "Machine B1", "description": "", "status": "ACTIVE", "revision": 2, "origin_installation_id": origin_inst, "fleet_installation_id": fleet_id, "edge_label": "Edge 1", "link_status": "ONLINE", "last_seen_at": now - timedelta(seconds=120)},
                {"center_id": c1_id, "origin_id": uuid4(), "mapped_parent_id": r1_id, "mapped_type_id": type_id, "type_key": "machine", "code": "A1", "name": "Child A1", "description": "", "status": "ACTIVE", "revision": 1, "origin_installation_id": origin_inst, "fleet_installation_id": fleet_id, "edge_label": "Edge 1", "link_status": "ONLINE", "last_seen_at": now - timedelta(seconds=120)},
                {"center_id": r2_id, "origin_id": uuid4(), "mapped_parent_id": None, "mapped_type_id": type_id, "type_key": "machine", "code": "Z9", "name": "Outside Z9", "description": "", "status": "ACTIVE", "revision": 1, "origin_installation_id": origin_inst, "fleet_installation_id": fleet_id, "edge_label": "Edge 1", "link_status": "ONLINE", "last_seen_at": now - timedelta(seconds=120)},
            ]
        if "FROM replica_types" in sql:
            return [{"center_id": type_id, "origin_id": uuid4(), "origin_installation_id": origin_inst, "key": "machine", "name": "Machine", "category": "ASSET"}]
        return []

    monkeypatch.setattr(mnt, "fetch_all", fake_fetch_all)
    rows = await mnt.load_mounted_resource_rows(SimpleNamespace(), tenant_id)  # type: ignore[arg-type]

    assert [row["id"] for row in rows] == [str(c1_id), str(r1_id)]
    by_id = {row["id"]: row for row in rows}
    assert by_id[str(r1_id)]["parent_id"] == str(center_parent)
    assert by_id[str(c1_id)]["parent_id"] == str(r1_id)
    assert by_id[str(c1_id)]["path_code"] == "PLANT/B1/A1"
    assert by_id[str(r1_id)]["is_mount_root"] is True
    assert by_id[str(c1_id)]["is_mount_root"] is False
    assert by_id[str(r1_id)]["read_only"] is True
    assert by_id[str(r1_id)]["mirrored"] is True
    assert by_id[str(r1_id)]["owner_kind"] == "EDGE_MIRROR"
    assert by_id[str(r1_id)]["origin_id"] == str(origin_root)
    assert by_id[str(r1_id)]["origin_installation_id"] == str(origin_inst)
    assert by_id[str(r1_id)]["fleet_installation_id"] == str(fleet_id)
    assert by_id[str(r1_id)]["mount_alias"] == "Line A mirror"
    # stale heartbeat overrides stored ONLINE to OFFLINE
    assert by_id[str(r1_id)]["link_status"] == "OFFLINE"
    assert by_id[str(r1_id)]["type_name"] == "Machine"
    assert by_id[str(r1_id)]["type_category"] == "ASSET"


@pytest.mark.asyncio
async def test_map_replica_signals_and_connections_origin_attribution() -> None:
    now = datetime.now(timezone.utc)
    sid, cid, fid, oiid, rid = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    origin_signal = uuid4()
    sig = adapters._map_replica_signal_row(
        {
            "origin_id": origin_signal,
            "id": sid,
            "mapped_resource_id": rid,
            "resource_name": "Machine",
            "resource_code": "M1",
            "key": "temp",
            "display_name": "Temperature",
            "data_type": "bool",
            "unit": "C",
            "expected_interval_ms": 1000,
            "status": "ACTIVE",
            "version": 2,
            "updated_at": now,
            "origin_installation_id": oiid,
            "origin_label": "Edge 1",
            "link_status": "ONLINE",
            "last_seen_at": now,
            "fleet_installation_id": fid,
            "value_json": {"v": True},
            "source_quality": "GOOD",
            "event_time": now,
            "connection_id": cid,
            "connection_name": "PLC-1",
            "connection_protocol": "modbus_tcp",
            "connection_status": "ACTIVE",
        },
        now=now,
    )
    assert sig["id"] == sig["signal_id"] == str(sid)
    assert sig["origin_id"] == str(origin_signal)
    assert sig["data_type"] == "boolean"
    assert sig["value"] is True
    assert sig["read_only"] is True and sig["mirrored"] is True
    assert sig["owner_kind"] == "EDGE_MIRROR" and sig["origin_kind"] == "EDGE"
    assert sig["origin_installation_id"] == str(oiid)
    assert sig["fleet_installation_id"] == str(fid)
    assert sig["link_status"] == "ONLINE"
    assert sig["source"]["connection_id"] == str(cid)
    assert sig["source"]["edge_id"] == str(fid)
    assert sig["source"]["connection_name"] == "PLC-1"

    conn = adapters._map_replica_connection_row(
        {
            "id": cid,
            "origin_installation_id": oiid,
            "origin_id": uuid4(),
            "name": "PLC-1",
            "protocol": "modbus_tcp",
            "status": "ACTIVE",
            "health": "HEALTHY",
            "last_success_at": now,
            "version": 3,
            "fleet_installation_id": fid,
            "origin_label": "Edge 1",
            "link_status": "ONLINE",
            "last_seen_at": now,
            "signal_count": 450,
        },
        now=now,
    )
    assert conn["id"] == str(cid)
    assert conn["signal_count"] == 450 and conn["signals_count"] == 450
    assert conn["endpoint_redacted"] == "edge://Edge 1"
    assert conn["edge_id"] == str(fid) and conn["fleet_installation_id"] == str(fid)
    assert conn["read_only"] is True and conn["mirrored"] is True
    assert conn["origin_installation_id"] == str(oiid)
    assert conn["link_status"] == "ONLINE"


@pytest.mark.asyncio
async def test_unified_connections_pagination_merges_local_first_and_attributes_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    tid = uuid4()
    local_rows = [
        {"id": "l1", "name": "Local PLC", "protocol": "modbus", "status": "ACTIVE", "health": "HEALTHY", "signal_count": 3},
        {"id": "l2", "name": "Local MQTT", "protocol": "mqtt", "status": "ACTIVE", "health": "HEALTHY", "signal_count": 2},
    ]
    replica_rows = [
        {"id": "r1", "name": "Edge PLC", "protocol": "modbus", "status": "ACTIVE", "health": "HEALTHY", "signal_count": 5, "read_only": True, "mirrored": True, "owner_kind": "EDGE_MIRROR", "origin_kind": "EDGE", "origin_installation_id": str(uuid4()), "origin_label": "Edge 1", "link_status": "ONLINE"},
        {"id": "r2", "name": "Edge MQTT", "protocol": "mqtt", "status": "ACTIVE", "health": "HEALTHY", "signal_count": 1, "read_only": True, "mirrored": True, "owner_kind": "EDGE_MIRROR", "origin_kind": "EDGE", "origin_installation_id": str(uuid4()), "origin_label": "Edge 2", "link_status": "ONLINE"},
    ]

    async def fake_count(_s: Any, _t: Any, *, query: str | None = None, **_k: Any) -> int:
        return 1 if query else 2

    async def fake_page(_s: Any, _t: Any, *, limit: int | None, offset: int, query: str | None = None, **_k: Any):
        chosen = replica_rows
        if query:
            chosen = [row for row in chosen if query.lower() in row["name"].lower()]
        total = len(chosen)
        if limit is None:
            return chosen, total
        return chosen[offset : offset + limit], total

    monkeypatch.setattr(adapters, "_count_replica_connections", fake_count)
    monkeypatch.setattr(adapters, "_query_replica_connections_page", fake_page)

    first = await adapters.list_unified_connections(
        _Session(), tid, local_items=local_rows, query="plc", limit=2
    )
    assert [item["id"] for item in first["items"]] == ["l1", "r1"]
    assert first["total"] == 2
    assert first["next_cursor"] is None
    assert first["items"][0]["read_only"] is False
    assert first["items"][0]["owner_kind"] == "CENTER" and first["items"][0]["origin_kind"] == "CENTER"
    assert first["items"][1]["read_only"] is True and first["items"][1]["owner_kind"] == "EDGE_MIRROR"

    # Pagination across local-first boundary (no query filter).
    page1 = await adapters.list_unified_connections(_Session(), tid, local_items=local_rows, limit=2)
    assert [item["id"] for item in page1["items"]] == ["l1", "l2"]
    assert page1["next_cursor"] == "2"
    assert page1["total"] == 4
    page2 = await adapters.list_unified_connections(_Session(), tid, local_items=local_rows, limit=2, cursor="2")
    assert [item["id"] for item in page2["items"]] == ["r1", "r2"]
    assert page2["next_cursor"] is None

    no_replica = await adapters.list_unified_connections(
        _Session(), tid, local_items=local_rows, include_replica=False, limit=10
    )
    assert no_replica["total"] == 2 and [item["id"] for item in no_replica["items"]] == ["l1", "l2"]


@pytest.mark.asyncio
async def test_unified_signals_pagination_merges_local_and_replica_with_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    tid = uuid4()
    local_items = [
        {"id": "ls1", "key": "l1", "read_only": False, "mirrored": False, "owner_kind": "CENTER"},
        {"id": "ls2", "key": "l2", "read_only": False, "mirrored": False, "owner_kind": "CENTER"},
    ]
    replica_items = [
        {"id": "rs1", "key": "r1", "read_only": True, "mirrored": True, "owner_kind": "EDGE_MIRROR", "origin_label": "Edge 1"},
        {"id": "rs2", "key": "r2", "read_only": True, "mirrored": True, "owner_kind": "EDGE_MIRROR", "origin_label": "Edge 2"},
    ]

    calls = []

    async def fake_local_page(_s: Any, _t: Any, *, limit: int, offset: int, **_k: Any):
        calls.append("local")
        return local_items[offset : offset + limit], len(local_items)

    async def fake_replica_page(_s: Any, _t: Any, *, limit: int, offset: int, **_k: Any):
        calls.append("mirror")
        return replica_items[offset : offset + limit], len(replica_items)

    async def unexpected_count(*args, **kwargs):
        pytest.fail("Use the total returned by each page instead of counting twice")

    monkeypatch.setattr(adapters, "fetch_one", unexpected_count)
    monkeypatch.setattr(adapters, "_list_local_signals_page", fake_local_page)
    monkeypatch.setattr(adapters, "_query_replica_signals_page", fake_replica_page)

    first = await adapters.list_unified_signals(_Session(), tid, limit=2)
    assert [item["id"] for item in first["items"]] == ["ls1", "ls2"]
    assert first["total"] == 4
    assert first["next_cursor"] == "2"

    second = await adapters.list_unified_signals(_Session(), tid, limit=2, cursor="2")
    assert [item["id"] for item in second["items"]] == ["rs1", "rs2"]
    assert second["total"] == 4
    assert second["next_cursor"] is None
    mixed = await adapters.list_unified_signals(_Session(), tid, limit=2, cursor="1")
    assert [item["id"] for item in mixed["items"]] == ["ls2", "rs1"]
    assert mixed["next_cursor"] == "3"
    beyond = await adapters.list_unified_signals(_Session(), tid, limit=2, cursor="4")
    assert beyond == {"items": [], "total": 4, "next_cursor": None}
    assert calls == ["local", "mirror"] * 4
    calls.clear()
    page = await adapters.list_unified_signals(_Session(), tid, origin_installation_id=str(uuid4()), limit=1)
    assert calls == ["mirror"] and page["next_cursor"] == "1" and page["total"] == 2



@pytest.mark.asyncio
async def test_center_fleet_overview_uses_health_summary_and_desired_paused(monkeypatch: pytest.MonkeyPatch) -> None:
    tid = uuid4()
    now = datetime.now(timezone.utc)
    edge_rows = [
        {"id": uuid4(), "origin_installation_id": uuid4(), "label": "Edge A", "link_status": "ONLINE", "sync_state": "UP_TO_DATE", "runtime_health": "HEALTHY", "desired_paused": True, "health_summary_json": {"axes": {"sync_health": {"pending_outbox": 0}}}, "last_seen_at": now, "last_successful_sync_at": now},
        {"id": uuid4(), "origin_installation_id": uuid4(), "label": "Edge B", "link_status": "ONLINE", "sync_state": "UP_TO_DATE", "runtime_health": "HEALTHY", "desired_paused": False, "health_summary_json": '{"axes":{"sync_health":{"pending_outbox":600}}}', "last_seen_at": now, "last_successful_sync_at": now},
        {"id": uuid4(), "origin_installation_id": uuid4(), "label": "Edge C", "link_status": "ONLINE", "sync_state": "UP_TO_DATE", "runtime_health": "HEALTHY", "desired_paused": False, "health_summary_json": {"axes": {"sync_health": {"oldest_pending_s": 20}}}, "last_seen_at": now, "last_successful_sync_at": now},
    ]
    seen_rows: list[dict[str, Any]] = []

    async def fake_safe_all(_s: Any, sql: str, _p: Any) -> list[dict[str, Any]]:
        assert "desired_paused" in sql and "health_summary_json" in sql
        return edge_rows

    async def fake_safe_one(_s: Any, _sql: str, _p: Any) -> dict[str, Any]:
        return {"cnt": 1}

    def fake_sync_state(row: dict[str, Any]) -> str:
        seen_rows.append(row)
        if row.get("desired_paused"):
            return "PAUSED"
        summary = row.get("health_summary_json") or {}
        sync = ((summary.get("axes") or {}).get("sync_health") or {}) if isinstance(summary, dict) else {}
        if (sync.get("pending_outbox") or 0) > 500 or (sync.get("oldest_pending_s") or 0) > 12:
            return "CATCHING_UP"
        return str(row.get("sync_state") or "IDLE")

    import factorix.application.fleet.service as fleet_service

    monkeypatch.setattr(adapters, "_safe_all", fake_safe_all)
    monkeypatch.setattr(adapters, "_safe_one", fake_safe_one)
    monkeypatch.setattr(fleet_service, "_fleet_sync_state", fake_sync_state)
    result = await adapters.center_fleet_overview(_Session(), tid)  # type: ignore[arg-type]
    assert result["total"] == 3
    assert result["online"] == 3
    assert result["catching_up"] == 2
    by_label = {edge["label"]: edge for edge in result["edges"]}
    assert by_label["Edge A"]["sync_state"] == "PAUSED"
    assert by_label["Edge A"]["desired_paused"] is True
    assert by_label["Edge B"]["sync_state"] == "CATCHING_UP"
    assert by_label["Edge B"]["health_summary"]["axes"]["sync_health"]["pending_outbox"] == 600
    assert by_label["Edge C"]["sync_state"] == "CATCHING_UP"
    assert all(isinstance(row.get("health_summary_json"), dict) for row in seen_rows)


@pytest.mark.asyncio
async def test_quarantine_diagnostics_categories_and_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    tid = uuid4()
    now = datetime.now(timezone.utc)
    latest = now - timedelta(minutes=5)
    rows = [
        {"category": "TDENGINE_REJECTED", "total": 4, "last_24h": 3, "latest_at": now - timedelta(hours=1)},
        {"category": "MANAGED_TDENGINE_REJECTED", "total": 2, "last_24h": 2, "latest_at": latest},
        {"category": "OWNERSHIP_SCOPE_MISMATCH", "total": 1, "last_24h": 0, "latest_at": now - timedelta(days=2)},
        {"category": "UNEXPECTED_VALUE", "total": 1, "last_24h": 1, "latest_at": now - timedelta(days=3)},
    ]

    async def fake_fetch_all(_s: Any, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        assert "observation_quarantine" in sql
        assert params["tenant_id"] == tid
        assert params["window_start"] < params["day_ago"] <= now
        return rows

    monkeypatch.setattr(overview_router, "fetch_all", fake_fetch_all)
    result = await overview_router._quarantine_diagnostics(_Session(), tid, now)
    assert result["available"] is True
    assert result["total"] == 8
    assert result["last_24h"] == 6
    assert result["latest_at"] == iso_ms(latest)
    assert set(result["category_order"]) == {
        "TDENGINE_REJECTED",
        "MANAGED_TDENGINE_REJECTED",
        "OWNERSHIP_SCOPE_MISMATCH",
        "EPOCH",
        "INVALID_PAYLOAD",
        "OTHER",
    }
    assert "UNEXPECTED_VALUE" not in result["categories"]
    # Unknown rows fold into OTHER; raw reason text never appears in the payload.
    assert result["categories"]["OTHER"]["total"] == 1
    assert "reason" not in result and "payload" not in result

    async def failing_fetch_all(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        raise RuntimeError("quarantine table unavailable")

    monkeypatch.setattr(overview_router, "fetch_all", failing_fetch_all)
    unavailable = await overview_router._quarantine_diagnostics(_Session(), tid, now)
    assert unavailable["available"] is False
    assert unavailable["total"] is None and unavailable["last_24h"] is None and unavailable["latest_at"] is None
    assert all(row["total"] is None for row in unavailable["categories"].values())


@pytest.mark.asyncio
async def test_reliability_failed_writes_counts_only_historian_quarantine_rejects(monkeypatch: pytest.MonkeyPatch) -> None:
    tid = uuid4()
    now = datetime.now(timezone.utc)
    audit_sql: list[str] = []

    async def fake_fetch_one(_s: Any, sql: str, _p: Any) -> dict[str, Any]:
        audit_sql.append(sql)
        return {"disconnects_24h": 1, "disconnects_7d": 2, "recoveries_24h": 3}

    async def fake_fetch_all(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        return []

    monkeypatch.setattr(overview_router, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(overview_router, "fetch_all", fake_fetch_all)
    diag = {
        "available": True,
        "categories": {
            "TDENGINE_REJECTED": {"last_24h": 3},
            "MANAGED_TDENGINE_REJECTED": {"last_24h": 2},
            "OTHER": {"last_24h": 9},
        },
    }
    summary = await overview_router._reliability_summary(_Session(), tid, [], now, quarantine_diagnostics=diag)
    assert summary["failed_writes_24h"] == 5
    assert summary["disconnects_24h"] == 1
    assert all("failed_writes_24h" not in sql for sql in audit_sql)

    unavailable = await overview_router._reliability_summary(
        _Session(), tid, [], now, quarantine_diagnostics={"available": False, "categories": {}}
    )
    assert unavailable["failed_writes_24h"] is None


@pytest.mark.asyncio
async def test_overview_latency_evidence_center_and_local_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    tid = uuid4()
    now = datetime.now(timezone.utc)
    sql_seen: list[str] = []

    async def fake_replica_fetch_one(_s: Any, sql: str, params: dict[str, Any]) -> dict[str, Any]:
        sql_seen.append(sql)
        assert "replica_latest" in sql and "percentile_cont" in sql
        assert params["tid"] == tid and params["now"] == now
        return {
            "sample_count": 12,
            "source_time_count": 10,
            "event_fallback_count": 2,
            "edge_received_time_count": 8,
            "age_count": 12,
            "applied_from_source_p50_ms": 50.123,
            "applied_from_source_p95_ms": 150.456,
            "applied_from_event_fallback_p50_ms": 80,
            "applied_from_event_fallback_p95_ms": 200,
            "edge_to_applied_p50_ms": 25,
            "edge_to_applied_p95_ms": 75,
            "age_p50_ms": 1000,
            "age_p95_ms": 5000,
            "age_max_ms": 9000,
            "latest_center_applied_at": now,
            "latest_source_time": now,
            "latest_event_time": now,
            "latest_edge_received_time": now,
            "latest_updated_at": now,
        }

    monkeypatch.setattr(overview_router, "fetch_one", fake_replica_fetch_one)
    replica = await overview_router._replica_latency_evidence(_Session(), tid, now)
    assert replica["available"] is True
    assert replica["sample_count"] == 12 and replica["sample_limit"] == 5000
    assert replica["sampled_at"] == iso_ms(now)
    assert replica["source_basis"]["applied_from_source"]["count"] == 10
    assert replica["source_basis"]["applied_from_source"]["p50_ms"] == 50.12
    assert replica["source_basis"]["applied_from_event_fallback"]["count"] == 2
    assert replica["edge_received_to_center_applied"]["count"] == 8
    assert replica["age_now_to_source_or_event"]["p50_ms"] == 1000.0
    assert "not an end-to-end UI P95" in replica["note"]

    local_calls: list[str] = []

    async def fake_local_fetch_one(_s: Any, sql: str, _params: dict[str, Any]) -> dict[str, Any] | None:
        local_calls.append(sql)
        if len(local_calls) == 1:
            raise RuntimeError("ingested_at column not present on this schema")
        assert "ingested_at" not in sql
        return {
            "sample_count": 4,
            "source_time_count": 3,
            "event_fallback_count": 1,
            "acquired_count": 4,
            "age_count": 4,
            "received_from_source_p50_ms": 10,
            "received_from_source_p95_ms": 20,
            "received_from_event_fallback_p50_ms": 30,
            "received_from_event_fallback_p95_ms": 40,
            "acquired_to_received_p50_ms": 5,
            "acquired_to_received_p95_ms": 8,
            "age_p50_ms": 500,
            "age_p95_ms": 1500,
            "age_max_ms": 2000,
            "latest_received_time": now,
            "latest_source_time": now,
            "latest_event_time": now,
            "latest_last_acquired_at": now,
        }

    monkeypatch.setattr(overview_router, "fetch_one", fake_local_fetch_one)
    local = await overview_router._local_latency_evidence(_Session(), tid, now)
    assert local["available"] is True
    assert local["ingested_at_available"] is False
    assert local["sample_count"] == 4
    assert local["source_basis"]["received_from_source"]["count"] == 3
    assert local["source_basis"]["received_from_event_fallback"]["count"] == 1
    assert local["acquired_to_received"]["p50_ms"] == 5.0
    assert local["received_to_persisted"]["count"] is None
    assert len(local_calls) == 2


@pytest.mark.asyncio
async def test_catalog_export_emits_scoped_collected_via_and_used_in_relations(monkeypatch: pytest.MonkeyPatch) -> None:
    tid, oiid = uuid4(), uuid4()
    rt_id, res_id, conn_id = uuid4(), uuid4(), uuid4()
    sig_ok, sig_denied, model_id = uuid4(), uuid4(), uuid4()
    binding_ok, binding_denied = uuid4(), uuid4()

    async def fake_fetch_one(_s: Any, sql: str, _p: Any) -> dict[str, Any]:
        if "high_water" in sql:
            return {"high_water": 2}
        return {"current_revision": 2}

    async def fake_fetch_all(_s: Any, sql: str, _p: Any) -> list[dict[str, Any]]:
        if "FROM resource_types" in sql:
            return [{"id": rt_id, "key": "machine", "name": "Machine", "category": "ASSET", "schema_json": {}, "revision": 1}]
        if "FROM resources" in sql:
            return [{"id": res_id, "type_id": rt_id, "code": "M1", "name": "Machine 1", "description": "ok", "status": "ACTIVE", "version": 1}]
        if "FROM resource_relations" in sql:
            return []
        if "FROM connections" in sql:
            return [{"id": conn_id, "name": "PLC-1", "protocol": "modbus", "status": "ACTIVE", "health": "HEALTHY", "last_success_at": None, "version": 1}]
        if "FROM signal_definitions" in sql:
            return [
                {"id": sig_ok, "resource_id": res_id, "key": "temp", "display_name": "Temp", "data_type": "float64", "unit": "C", "expected_interval_ms": 1000, "status": "ACTIVE", "version": 1},
                {"id": sig_denied, "resource_id": res_id, "key": "secret", "display_name": "Secret", "data_type": "float64", "unit": None, "expected_interval_ms": 1000, "status": "ACTIVE", "version": 1},
            ]
        if "FROM output_groups" in sql:
            return [{"id": model_id, "resource_id": res_id, "name": "Model", "status": "ACTIVE", "version": 1, "spec_json": {"fields": [{"path": "temp", "data_type": "float64"}]}}]
        if "FROM signal_bindings" in sql:
            return [
                {"origin_id": binding_ok, "signal_id": sig_ok, "connection_id": conn_id},
                {"origin_id": binding_denied, "signal_id": sig_denied, "connection_id": conn_id},
            ]
        if "FROM model_refs" in sql:
            return [
                {"model_id": model_id, "signal_id": sig_ok},
                {"model_id": model_id, "signal_id": sig_denied},
            ]
        return []

    monkeypatch.setattr(ce, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(ce, "fetch_all", fake_fetch_all)
    snap = await ce.build_catalog_snapshot(
        SimpleNamespace(),  # type: ignore[arg-type]
        tenant_id=tid,
        origin_installation_id=oiid,
        export_scope={"mode": "ALL", "denied_resource_ids": [], "denied_signal_ids": [str(sig_denied)], "denied_field_paths": []},
    )
    relations = [rel for chunk in snap["chunks"] for rel in chunk["payload"]["relations"]]
    codes = [rel["relation_code"] for rel in relations]
    assert codes == ["COLLECTED_VIA", "USED_IN"]
    assert snap["manifest"]["counts_by_kind"]["relations"] == 2
    collected = relations[0]
    assert collected["from_kind"] == "signal" and collected["to_kind"] == "connection"
    assert collected["from_origin_id"] == str(sig_ok) and collected["to_origin_id"] == str(conn_id)
    used = relations[1]
    assert used["from_kind"] == "signal" and used["to_kind"] == "model"
    assert used["from_origin_id"] == str(sig_ok) and used["to_origin_id"] == str(model_id)
    raw = ce.canonical_json(snap)
    assert str(sig_denied) not in raw and "Secret" not in raw


@pytest.mark.asyncio
async def test_snapshot_mixed_relations_preserve_identity_and_same_revision_reactivation(monkeypatch: pytest.MonkeyPatch) -> None:
    tid, oiid, otid = uuid4(), uuid4(), uuid4()
    res_id, res2_id, sig_id, conn_id, model_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    rel_res_id, rel_bind_id, rel_model_id = uuid4(), uuid4(), uuid4()
    existing_sig_cid = uuid4()
    identity: dict[tuple[str, str], Any] = {("signal", str(sig_id)): existing_sig_cid}
    relation_inserts: list[dict[str, Any]] = []
    deletes: list[str] = []

    async def fake_fetch_one(_s: Any, sql: str, params: dict[str, Any]) -> dict[str, Any] | None:
        if "FROM replica_identity_map" in sql:
            cid = identity.get((str(params["kind"]), str(params["oid"])))
            return {"center_id": cid} if cid else None
        return None

    async def fake_execute(_s: Any, sql: str, params: dict[str, Any]) -> None:
        if "INSERT INTO replica_identity_map" in sql and "oids" not in params:
            identity[(str(params["kind"]), str(params["oid"]))] = params["cid"]
        elif "INSERT INTO replica_relations" in sql:
            relation_inserts.append({"sql": sql, **params})
        elif sql.startswith("DELETE FROM replica_"):
            deletes.append(sql)

    async def empty_retirement(_s, sql, params):
        assert "JOIN replica_catalog_changes" in sql and params["tid"] == tid
        assert params["oiid"] == oiid and params["otid"] == otid
        return []
    monkeypatch.setattr(ci,"fetch_all",empty_retirement)
    monkeypatch.setattr(ci, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(ci, "execute", fake_execute)
    monkeypatch.setattr(ci, "_is_postgres", lambda _s: False)

    payload = {
        "resource_types": [],
        "resources": [
            {"origin_id": str(res_id), "type_key": "machine", "code": "M1", "name": "Machine 1", "revision": 1},
            {"origin_id": str(res2_id), "type_key": "machine", "code": "M2", "name": "Machine 2", "revision": 1},
        ],
        "relations": [
            {"origin_id": str(rel_res_id), "from_kind": "resource", "to_kind": "resource", "from_origin_id": str(res_id), "to_origin_id": str(res2_id), "relation_code": "CONTAINS"},
            {"origin_id": str(rel_bind_id), "from_kind": "signal", "to_kind": "connection", "from_origin_id": str(sig_id), "to_origin_id": str(conn_id), "relation_code": "COLLECTED_VIA"},
            {"origin_id": str(rel_model_id), "from_kind": "signal", "to_kind": "model", "from_origin_id": str(sig_id), "to_origin_id": str(model_id), "relation_code": "USED_IN"},
        ],
        "connections": [{"origin_id": str(conn_id), "name": "PLC-1", "protocol": "modbus", "status": "ACTIVE", "health": "HEALTHY", "version": 2}],
        "signals": [
            {"origin_id": str(sig_id), "origin_resource_id": str(res_id), "key": "temp", "display_name": "Temp", "data_type": "float64", "expected_interval_ms": 1000, "status": "ACTIVE", "version": 4, "history_capable": False}
        ],
        "models": [{"origin_id": str(model_id), "origin_resource_id": str(res_id), "name": "Model", "status": "ACTIVE", "schema_version": 2, "revision": 1}],
        "dashboards": [],
        "storage_inventory": [],
    }
    manifest = {"snapshot_id": str(uuid4()), "catalog_revision": 3, "content_hash": "hash", "counts_by_kind": {}}
    session = _Session()
    first = await ci._activate_staged_snapshot(
        session, tenant_id=tid, origin_installation_id=oiid, origin_tenant_id=otid,
        manifest=manifest, chunks=[{"chunk_index": 0, "payload_json": payload}],
    )
    assert first["status"] == "APPLIED" and first["applied_revision"] == 3
    assert identity[("signal", str(sig_id))] == existing_sig_cid
    # Same revision re-activation reapplies projection without touching immutable identity mappings.
    identity_before = dict(identity)
    second = await ci._activate_staged_snapshot(
        session, tenant_id=tid, origin_installation_id=oiid, origin_tenant_id=otid,
        manifest=manifest, chunks=[{"chunk_index": 0, "payload_json": payload}],
    )
    assert second["status"] == "APPLIED"
    assert identity == identity_before
    assert len(relation_inserts) == 6
    by_origin = {str(row["oid"]): row for row in relation_inserts[:3]}
    bind_rel = by_origin[str(rel_bind_id)]
    assert bind_rel["code"] == "COLLECTED_VIA"
    assert bind_rel["fcid"] == existing_sig_cid
    assert bind_rel["tcid"] == identity[("connection", str(conn_id))]
    model_rel = by_origin[str(rel_model_id)]
    assert model_rel["code"] == "USED_IN" and model_rel["tcid"] == identity[("model", str(model_id))]
    resource_rel = by_origin[str(rel_res_id)]
    assert resource_rel["fcid"] == identity[("resource", str(res_id))]
    assert len([item for item in deletes if "staging" not in item]) == 16


@pytest.mark.asyncio
async def test_catalog_delta_refreshes_existing_rows_and_mixed_relations(monkeypatch: pytest.MonkeyPatch) -> None:
    tid, oiid, otid = uuid4(), uuid4(), uuid4()
    type_id, res_id, res_parent_id, sig_id, conn_id, model_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    rel_id, dead_rel_id = uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    identity: dict[tuple[str, str], Any] = {}
    statements: list[tuple[str, dict[str, Any]]] = []

    async def fake_fetch_one(_s: Any, sql: str, params: dict[str, Any]) -> dict[str, Any] | None:
        if "FROM replica_catalog_state" in sql:
            return {"applied_revision": 1}
        if "FROM replica_identity_map" in sql:
            cid = identity.get((str(params["kind"]), str(params["oid"])))
            return {"center_id": cid} if cid else None
        return None

    async def fake_execute(_s: Any, sql: str, params: dict[str, Any]) -> None:
        statements.append((sql, params))
        if "INSERT INTO replica_identity_map" in sql and "oids" not in params:
            identity[(str(params["kind"]), str(params["oid"]))] = params["cid"]

    async def empty_retirement(_s, sql, params):
        assert "JOIN replica_catalog_changes" in sql and params["tid"] == tid
        return []
    monkeypatch.setattr(ci,"fetch_all",empty_retirement)
    monkeypatch.setattr(ci, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(ci, "execute", fake_execute)
    monkeypatch.setattr(ci, "_is_postgres", lambda _s: False)

    result = await ci.ingest_catalog_deltas(
        _Session(),
        peer={"tenant_id": tid, "origin_installation_id": oiid, "origin_tenant_id": otid},
        body={
            "from_revision": 2,
            "to_revision": 2,
            "changes": [
                {"revision": 2, "entity_kind": "resource", "entity_id": str(res_id), "operation": "UPSERT", "payload": {"origin_parent_id": str(res_parent_id), "origin_type_id": str(type_id), "type_key": "machine", "code": "M1", "name": "Renamed", "status": "ACTIVE"}},
                {"revision": 2, "entity_kind": "connection", "entity_id": str(conn_id), "operation": "UPSERT", "payload": {"name": "PLC-1", "protocol": "modbus", "status": "ACTIVE", "health": "HEALTHY", "version": 3, "last_success_at": _ts(now)}},
                {"revision": 2, "entity_kind": "signal", "entity_id": str(sig_id), "operation": "UPSERT", "payload": {"origin_resource_id": str(res_id), "key": "temp", "display_name": "Temp", "data_type": "float64", "version": 4, "history_capable": False}},
                {"revision": 2, "entity_kind": "model", "entity_id": str(model_id), "operation": "UPSERT", "payload": {"origin_resource_id": str(res_id), "name": "Model", "status": "ACTIVE", "schema_version": 2, "fields": [], "revision": 2}},
                {"revision": 2, "entity_kind": "relation", "entity_id": str(rel_id), "operation": "UPSERT", "payload": {"from_kind": "signal", "to_kind": "connection", "from_origin_id": str(sig_id), "to_origin_id": str(conn_id), "relation_code": "COLLECTED_VIA"}},
                {"revision": 2, "entity_kind": "relation", "entity_id": str(dead_rel_id), "operation": "TOMBSTONE", "payload": {}},
            ],
        },
    )
    assert result["applied_revision"] == 2

    sql_by_prefix = [(sql, params) for sql, params in statements]
    resource_sql = next(sql for sql, _ in sql_by_prefix if "INSERT INTO replica_resources" in sql)
    assert "mapped_type_id = COALESCE" in resource_sql and "type_key = EXCLUDED.type_key" in resource_sql
    connection_sql = next(sql for sql, _ in sql_by_prefix if "INSERT INTO replica_connections" in sql)
    assert "last_success_at = EXCLUDED.last_success_at" in connection_sql
    assert "version = EXCLUDED.version" in connection_sql
    signal_sql = next(sql for sql, _ in sql_by_prefix if "INSERT INTO replica_signals" in sql)
    assert "history_capable = EXCLUDED.history_capable" in signal_sql
    model_sql, model_params = next((sql, p) for sql, p in sql_by_prefix if "INSERT INTO replica_models" in sql)
    assert "schema_version = EXCLUDED.schema_version" in model_sql
    assert "mapped_resource_id = EXCLUDED.mapped_resource_id" in model_sql
    assert model_params["rcid"] == identity[("resource", str(res_id))]

    relation_insert = next(
        (sql, params) for sql, params in sql_by_prefix if "INSERT INTO replica_relations" in sql
    )
    assert "ON CONFLICT (center_id) DO UPDATE" in relation_insert[0]
    assert relation_insert[1]["code"] == "COLLECTED_VIA"
    assert relation_insert[1]["fcid"] == identity[("signal", str(sig_id))]
    assert relation_insert[1]["tcid"] == identity[("connection", str(conn_id))]
    assert relation_insert[1]["tid"] == tid
    tombstone = next((sql, params) for sql, params in sql_by_prefix if "UPDATE replica_relations SET valid_to" in sql)
    assert tombstone[1]["tid"] == tid and tombstone[1]["cid"] == identity[("relation", str(dead_rel_id))]


@pytest.mark.asyncio
async def test_stream_subscription_accepts_active_mirrors_and_drops_revoked_on_resubscribe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant_id = uuid4()
    local_sig, mirror_sig, revoked_sig = uuid4(), uuid4(), uuid4()
    active_mirrors = {mirror_sig}

    class _Ctx:
        async def __aenter__(self) -> Any:
            return SimpleNamespace()

        async def __aexit__(self, *_args: Any) -> bool:
            return False

    async def fake_fetch_all(_s: Any, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        if "FROM signal_definitions" in sql:
            return [{"id": str(item)} for item in params["ids"] if item == local_sig]
        if "FROM replica_signals" in sql:
            return [{"id": str(item)} for item in params["ids"] if item in active_mirrors]
        return []

    snapshot_calls: list[list[str]] = []

    async def fake_latest_states(_s: Any, _tid: Any, ids: list[Any], *, include_trace: bool) -> list[dict[str, Any]]:
        assert include_trace is True
        snapshot_calls.append([str(item) for item in ids])
        return [
            {
                "signal_id": str(item),
                "value": 1.0,
                "raw_quality": "GOOD",
                "effective_status": "GOOD",
                "reason_code": None,
                "received_time": None,
                "source_time": None,
            }
            for item in ids
        ]

    monkeypatch.setattr(stream_mod, "session_factory", lambda: (lambda: _Ctx()))
    monkeypatch.setattr(stream_mod, "fetch_all", fake_fetch_all)
    monkeypatch.setattr(stream_mod.telemetry, "latest_states", fake_latest_states)

    channel = stream_mod.Channel(lambda _m: None, str(tenant_id))
    count, rejected = await stream_mod._stream_subscribe_signals(
        channel,
        tenant_id,
        {"signal_ids": [str(local_sig), str(mirror_sig), str(revoked_sig)]},
        principal=None,
    )
    assert count == 2
    assert rejected == [str(revoked_sig)]
    assert channel.signals == {str(local_sig), str(mirror_sig)}
    assert snapshot_calls == [[str(local_sig), str(mirror_sig)]]

    # After a fleet revoke, resubscribe drops the mirror from live fanout and rejects it.
    active_mirrors.clear()
    count2, rejected2 = await stream_mod._stream_subscribe_signals(
        channel,
        tenant_id,
        {"signal_ids": [str(local_sig), str(mirror_sig)]},
        principal=None,
    )
    assert count2 == 1
    assert str(mirror_sig) in rejected2
    assert channel.signals == {str(local_sig)}
    assert snapshot_calls[-1] == [str(local_sig)]


@pytest.mark.asyncio
async def test_retirement_fence_scopes_existing_origin(monkeypatch):
    from unittest.mock import AsyncMock
    from factorix.platform.errors import AppError
    tid,oiid,otid,oid=uuid4(),uuid4(),uuid4(),uuid4()
    fetch=AsyncMock(return_value=[{"origin_id":oid}])
    monkeypatch.setattr(ci,"fetch_all",fetch)
    with pytest.raises(AppError) as exc:
        await ci._assert_not_retired(_Session(),tid,oiid,otid,[("resource",oid)])
    assert exc.value.code == "RETIRED_IDENTITY"
    assert fetch.await_args.args[2]=={"tid":tid,"oiid":oiid,"otid":otid,"ids":[oid],"kinds":["resource"]}
    fetch.return_value=[]
    await ci._assert_not_retired(_Session(),tid,uuid4(),otid,[("resource",oid)])
