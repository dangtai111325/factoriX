"""Scoped Dashboard and Monitoring projections. No raw configuration or sample values."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.application.data_api import dashboards, monitoring
from factorix.application.integration_access import Application, Grant, Principal, Scope
from factorix.platform.errors import AppError

TENANT, INSTALLATION, SIGNAL, ASSET, DASHBOARD = (uuid4() for _ in range(5))
PRINCIPAL = Principal(uuid4(), uuid4(), TENANT, INSTALLATION, 1)
NOW = datetime.now(timezone.utc)
ROW = dict(id=SIGNAL, original_id=SIGNAL, origin_id=INSTALLATION, otid=TENANT, epoch=1, version=1,
           resource_id=ASSET, replica=False)


def access(permissions):
    grants = [
        Grant(INSTALLATION, "dashboard", DASHBOARD), Grant(INSTALLATION, "signal", SIGNAL),
        Grant(INSTALLATION, "asset", ASSET),
    ]
    app = Application(PRINCIPAL.application_id, TENANT, INSTALLATION, "MES", "", True, 1,
                      Scope(frozenset(permissions), frozenset(grants)))
    return SimpleNamespace(tenant_id=TENANT, installation_id=INSTALLATION, repository=SimpleNamespace(role="CENTER"),
                           revalidate=AsyncMock(return_value=app))


def document():
    return {"schema_version": 1, "widgets": [{
        "type": "kpi", "id": "w_kpi", "layout": {"lg": {"x": 0, "y": 0, "w": 4, "h": 3}},
        "bindings": [{"id": "b_1", "source": {"kind": "signal", "signal_id": str(SIGNAL)}}],
        "options": {},
    }]}


@pytest.mark.asyncio
async def test_dashboard_all_dependencies_must_be_visible(monkeypatch):
    row = {"id": DASHBOARD, "document_json": document(), "name": "Plant", "revision": 1, "published_at": NOW}
    monkeypatch.setattr(dashboards, "fetch_all", AsyncMock(return_value=[row]))
    reader = dashboards.DashboardReader(object(), access({"dashboards.read", "signals.read"}))
    reader.signals._rows = AsyncMock(return_value=[ROW])
    result = await reader.metadata(PRINCIPAL, str(DASHBOARD))
    assert result.view_url == f"/dashboards/{DASHBOARD}" and result.requires_login
    assert "document_json" not in result.model_dump()
    assert (await reader.sources(PRINCIPAL, str(DASHBOARD)))[0].point_id == str(SIGNAL)
    reader.signals._rows.return_value = []
    assert not (await reader.search(PRINCIPAL))[0]
    with pytest.raises(AppError):
        await reader.sources(PRINCIPAL, str(DASHBOARD))
    row["document_json"] = {**document(), "variables": [{"id": "machine", "type": "resource"}]}
    reader.signals._rows.return_value = [ROW]
    assert await reader.metadata(PRINCIPAL, str(DASHBOARD)) is None


def monitor():
    reader = monitoring.MonitoringReader(object(), access({
        "assets.read", "signals.read", "history.read", "values.read", "monitoring.read",
    }))
    reader.signals._rows = AsyncMock(return_value=[ROW])
    reader.assets._rows = AsyncMock(return_value=[{"id": ASSET}])
    return reader


@pytest.mark.asyncio
async def test_monitoring_freshness_and_storage_only_use_visible_sources():
    reader = monitor()
    sample = SimpleNamespace(status="OK", freshness="FRESH", usable=True)
    reader.signals.latest = AsyncMock(return_value=SimpleNamespace(items=[sample]))
    health = await reader.health(PRINCIPAL)
    assert (health.signal_count, health.status, health.usable) == (1, "HEALTHY", 1)
    reader.signals.history_sources = AsyncMock(return_value={SIGNAL: {"operational": None}})
    storage = await reader.storage(PRINCIPAL)
    assert storage.operational_sources == 1 and storage.recorded_sources == 0
    assert storage.bytes_used is None and storage.record_count is None
    reader.assets._rows.return_value = []
    assert (await reader.statistics(PRINCIPAL)).signal_count == 0
    assert (await reader.health(PRINCIPAL)).status == "UNKNOWN"


@pytest.mark.asyncio
async def test_unauthorized_or_changed_scope_withholds_monitoring_results():
    reader = monitor()
    reader.assets._rows.side_effect = [[{"id": ASSET}], []]
    with pytest.raises(AppError) as error:
        await reader.statistics(PRINCIPAL)
    assert error.value.status == 409
    reader.access = access({"signals.read", "assets.read"})
    with pytest.raises(AppError) as error:
        await reader.health(PRINCIPAL)
    assert error.value.status == 403


@pytest.mark.asyncio
async def test_connection_fields_are_sanitized_and_no_other_peers_appear(monkeypatch):
    reader = monitor()
    connection = dict(id=uuid4(), name="Controller", status="ACTIVE", health="GOOD", last_success_at=NOW,
                      endpoint="never expose", secret_ref=uuid4())
    select = AsyncMock(return_value=[connection])
    monkeypatch.setattr(monitoring, "fetch_all", select)
    items, tail = await reader.connections(PRINCIPAL)
    assert tail is None and items[0].id == str(connection["id"])
    assert "endpoint" not in items[0].model_dump() and "secret_ref" not in items[0].model_dump()
    assert select.await_args.args[2] == {"tenant": TENANT, "ids": [SIGNAL]}
    assert not (await reader.edges(PRINCIPAL))[0]
    select.assert_awaited_once()


@pytest.mark.asyncio
async def test_point_batch_rechecks_after_projection_even_when_no_samples_are_visible(monkeypatch):
    from factorix.application.data_api import signal_reader
    from factorix.application.data_api.points import LatestBatchRequest, PointReader

    auth = access({"values.read"})
    app = auth.revalidate.return_value
    auth.revalidate.side_effect = [app, AppError(401, "UNAUTHORIZED", "Revoked")]
    reader = PointReader(object(), auth)
    reader.signals._rows = AsyncMock(return_value=[])
    monkeypatch.setattr(signal_reader, "latest_states", AsyncMock(return_value=[]))
    with pytest.raises(AppError) as error:
        await reader.latest(PRINCIPAL, LatestBatchRequest(point_ids=[str(SIGNAL)]))
    assert error.value.status == 401
    assert reader.signals._rows.await_count == 2
    assert auth.revalidate.await_count == 2
