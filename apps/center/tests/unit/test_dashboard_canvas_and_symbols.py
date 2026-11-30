"""Tests for Schema v2 Coordinate Canvas, Connectors, Groups, Security & Industrial Symbol Manifests."""

from __future__ import annotations

from httpx import ASGITransport, AsyncClient
from types import SimpleNamespace
import pytest

from _dashboard_fakes import ACTOR, SIG_SPEED_1, TENANT, CatalogDB, DashboardStore, install_catalog, install_store
from factorix.application.dashboards import symbols as SY
from factorix.application.dashboards.documents import completeness_issues, validate_structure


def test_all_symbol_manifests_valid_safe_and_complete() -> None:
    assert len(SY.SYMBOL_TYPES) >= 50
    cats = {m.category for m in SY.SYMBOL_TYPES.values()}
    assert len(cats) == 11
    for sid, m in SY.SYMBOL_TYPES.items():
        d = m.to_dict()
        assert d["id"] == sid and d["version"] == 1
        assert len(d["view_box"]) == 4 and d["view_box"][2] > 0 and d["view_box"][3] > 0
        assert d["default_size"]["w"] > 0 and d["default_size"]["h"] > 0
        assert d["license"] == "FactoriX-MIT-Native"
        port_ids = [p["id"] for p in d["ports"]]
        assert len(port_ids) == len(set(port_ids))
        raw = str(d).lower()
        for bad in ("<script", "foreignobject", "http://", "https://", "javascript:"):
            assert bad not in raw


def test_v2_canvas_document_validation_and_cycles() -> None:
    valid_v2 = {
        "schema_version": 2,
        "settings": {"layout_mode": "canvas", "canvas": {"width": 1600, "height": 900, "scale_mode": "fit", "grid_size": 10, "snap": True}},
        "widgets": [],
        "objects": [
            {
                "id": "o_tank",
                "kind": "symbol",
                "symbol_ref": {"id": "vessel_vertical", "version": 1},
                "geometry": {"x": 100, "y": 100, "w": 120, "h": 180, "rotation": 0, "z_index": 2},
                "bindings": [{"id": "b_lvl", "role": "level", "source": {"kind": "signal", "signal_id": SIG_SPEED_1}}],
                "property_bindings": [{
                    "id": "pb_lvl", "target": "symbol.fill_fraction", "binding_id": "b_lvl", "mode": "linear_scale",
                    "linear_scale": {"input_min": 0, "input_max": 100, "output_min": 0, "output_max": 1, "clamp": True},
                }],
            },
            {
                "id": "o_pump",
                "kind": "symbol",
                "symbol_ref": {"id": "pump_centrifugal", "version": 1},
                "geometry": {"x": 360, "y": 200, "w": 110, "h": 100, "rotation": 0, "z_index": 2},
                "bindings": [],
            },
            {
                "id": "o_pipe",
                "kind": "connector",
                "from": {"object_id": "o_tank", "port_id": "right"},
                "to": {"object_id": "o_pump", "port_id": "inlet"},
                "route": "orthogonal",
            },
        ],
    }
    norm, issues = validate_structure(valid_v2)
    assert norm is not None and issues == []
    assert completeness_issues(norm) == []

    # Dangling connector warns on draft, blocks publish
    dangling = {**valid_v2, "objects": [valid_v2["objects"][0], valid_v2["objects"][2]]}
    norm_d, issues_d = validate_structure(dangling)
    assert norm_d is not None and any(i["code"] == "DANGLING_CONNECTOR" and i["severity"] == "warning" for i in issues_d)
    assert any(i["code"] == "DANGLING_CONNECTOR" and i["severity"] == "error" for i in completeness_issues(norm_d))

    # Cyclic parent group rejected structurally
    cyc = {
        "schema_version": 2,
        "settings": {"layout_mode": "canvas"},
        "widgets": [],
        "objects": [
            {"id": "o_g1", "kind": "group", "parent_id": "o_g2"},
            {"id": "o_g2", "kind": "group", "parent_id": "o_g1"},
        ],
    }
    norm_c, issues_c = validate_structure(cyc)
    assert norm_c is None and any(i["code"] == "TEMPLATE_CYCLE" for i in issues_c)


async def test_symbol_types_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    from factorix.transport import app as A

    async def no_db():
        yield SimpleNamespace()

    async def principal():
        return {"tenant_id": str(TENANT), "admin_id": str(ACTOR), "role": "admin"}

    monkeypatch.setitem(A.app.dependency_overrides, A.db_session, no_db)
    monkeypatch.setitem(A.app.dependency_overrides, A.admin, principal)
    install_store(monkeypatch, DashboardStore())
    install_catalog(monkeypatch, CatalogDB())
    async with AsyncClient(transport=ASGITransport(app=A.app), base_url="http://test") as client:
        resp = await client.get("/api/v1/dashboards/symbol-types")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["categories"]) == 11 and len(body["symbol_types"]) == len(SY.SYMBOL_TYPES)
