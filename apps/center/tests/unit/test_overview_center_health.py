"""Overview uses current authenticated fleet counts and local Center historian reachability."""
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.transport.http.routers import overview as O


def mirror(origin, health="UNKNOWN", status="ACTIVE"):
    return {"origin_installation_id": origin, "mirrored": True, "status": status,
            "effective_health": health}


def edge(origin, total, healthy, degraded, link="ONLINE"):
    return {"origin_installation_id": origin, "link_status": link,
            "health_summary": {"axes": {"ot_connection_health": {
                "total": total, "healthy": healthy, "degraded": degraded}}}}


def test_center_online_counts_follow_current_heartbeat_not_stale_catalog():
    items = [mirror("a", "HEALTHY")] * 3 + [mirror("a")]
    items += [mirror("b", "HEALTHY")] * 4 + [mirror("b")] * 2
    fleet = {"edges": [edge("a", 4, 4, 0), edge("b", 6, 6, 0)]}
    assert Counter(O._overview_connection_states(items, fleet)) == {"HEALTHY": 10}

    # A subsequent genuine OT failure is counted, even when the catalog still says healthy.
    fleet["edges"][1] = edge("b", 6, 4, 2)
    assert Counter(O._overview_connection_states(items, fleet)) == {"HEALTHY": 8, "DEGRADED": 2}
    assert not O._degraded_connections([mirror("b", "DEGRADED")])


@pytest.mark.parametrize("fleet", [
    {"edges": [edge("a", 3, 3, 0)]},  # part of origin not visible
    {"edges": [edge("a", 2, 2, 0, link="OFFLINE")]},
    {"edges": [edge("a", 2, 2, 1)]},  # malformed counts
    {"edges": [{"origin_installation_id": "a", "link_status": "ONLINE"}]},
    None,
])
def test_unmeasured_or_partial_origin_never_invents_online_health(fleet):
    items = [mirror("a", "HEALTHY"), mirror("a", "HEALTHY")]
    assert Counter(O._overview_connection_states(items, fleet)) == {"UNKNOWN": 2}


def test_local_and_inactive_connections_keep_their_effective_status():
    items = [{"effective_health": "DEGRADED"}, mirror("a", "UNKNOWN", "PAUSED"),
             mirror("a", "IDLE"), mirror("a", "UNKNOWN"),
             mirror("a", "HEALTHY", "ARCHIVED")]
    fleet = {"edges": [edge("a", 3, 1, 0)]}
    assert Counter(O._overview_connection_states(items, fleet)) == {
        "DEGRADED": 1, "PAUSED": 1, "IDLE": 1, "HEALTHY": 1, "ARCHIVED": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("probe_result, expected", [(True, True), (False, False),
                                                   (RuntimeError("unreachable"), False)])
async def test_center_storage_health_uses_actual_read_only_probe(monkeypatch, probe_result, expected):
    ping = AsyncMock(side_effect=probe_result if isinstance(probe_result, Exception) else None,
                     return_value=probe_result)
    monkeypatch.setattr(O, "get_history_provider", lambda: SimpleNamespace(client=SimpleNamespace(ping=ping)))
    assert await O._center_storage_health(False) is None
    ping.assert_not_awaited()
    assert await O._center_storage_health(True) is expected
    ping.assert_awaited_once()


@pytest.mark.asyncio
async def test_configured_historian_unavailable_is_degraded(monkeypatch):
    monkeypatch.setattr(O, "get_history_provider", lambda: None)
    assert await O._center_storage_health(True) is False


class Session:
    def begin_nested(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


@pytest.mark.asyncio
@pytest.mark.parametrize("available, expected", [(True, "HEALTHY"), (False, "DEGRADED")])
async def test_center_overview_without_ingestion_workers(monkeypatch, available, expected):
    monkeypatch.setattr(O, "AsyncSession", Session)
    monkeypatch.setattr(O, "_settings", lambda: SimpleNamespace(collector_mode="acquisition", tdengine_dsn="configured"))
    monkeypatch.setattr(O, "get_profile", AsyncMock(return_value={"role": "CENTER"}))
    monkeypatch.setattr(O, "get_history_provider", lambda: SimpleNamespace(client=SimpleNamespace(ping=AsyncMock(return_value=available))))
    monkeypatch.setattr(O, "fetch_all", AsyncMock(return_value=[]))
    monkeypatch.setattr(O, "fetch_one", AsyncMock(return_value={}))
    monkeypatch.setattr(O.collect, "list_connections", AsyncMock(return_value=[]))
    monkeypatch.setattr(O, "list_replica_connections", AsyncMock(return_value=[mirror("a")] * 4 + [mirror("b")] * 6))
    monkeypatch.setattr(O, "center_fleet_overview", AsyncMock(return_value={
        "total": 2, "online": 2, "mirrored_resources": 0,
        "edges": [edge("a", 4, 4, 0), edge("b", 6, 6, 0)],
    }))
    monkeypatch.setattr(O.telemetry, "storage_overview", AsyncMock(return_value={"ingest_per_minute": 0}))
    result = await O.overview(principal={"tenant_id": str(uuid4()), "admin_id": str(uuid4())}, session=Session())
    assert result["collector_status"] == "NONE"
    assert result["storage_health"] == result["infrastructure_health"]["storage_health"] == expected
    assert result["connections_online"] == result["connections_total"] == 10
    assert result["data_collection_status"] == "HEALTHY"
