"""Focused API/contract tests for factory mount preview and expected catalog revision wiring."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from factorix.platform import permissions as P
from factorix.transport.http.routers import fleet as fleet_router


def test_mount_request_models_accept_zero_catalog_revision_and_reject_invalid() -> None:
    parent, root = str(uuid4()), str(uuid4())
    mount = fleet_router.MountIn(
        center_parent_id=parent,
        origin_root_id=root,
        alias="Plant Alpha mirror",
        expected_version=2,
        expected_catalog_revision=0,
    )
    assert mount.expected_catalog_revision == 0
    preview = fleet_router.MountPreviewIn(
        center_parent_id=parent,
        origin_root_id=root,
        expected_catalog_revision=7,
    )
    assert preview.expected_catalog_revision == 7
    with pytest.raises(ValidationError):
        fleet_router.MountIn(expected_scope_revision=0)
    with pytest.raises(ValidationError):
        fleet_router.MountIn(expected_catalog_revision=-1)
    with pytest.raises(ValidationError):
        fleet_router.MountPreviewIn(expected_catalog_revision=-1)
    with pytest.raises(ValidationError):
        fleet_router.MountIn(unexpected=True)
    with pytest.raises(ValidationError):
        fleet_router.MountPreviewIn(unexpected=True)


async def test_fleet_mount_attach_wires_ids_alias_version_and_expected_catalog_revision(monkeypatch: pytest.MonkeyPatch) -> None:
    tenant_id, actor_id, edge_id, parent_id, root_id = (uuid4() for _ in range(5))
    captured: dict[str, Any] = {}
    session = SimpleNamespace()

    async def fake_attach(_session: Any, **kwargs: Any) -> dict[str, Any]:
        assert _session is session
        captured.update(kwargs)
        return {"status": "ACTIVE", "fleet_installation_id": str(edge_id)}

    monkeypatch.setattr(fleet_router, "attach_or_move_mount", fake_attach)
    result = await fleet_router.fleet_mount_attach(
        edge_id=str(edge_id),
        body=fleet_router.MountIn(
            center_parent_id=str(parent_id),
            origin_root_id=str(root_id),
            alias="Plant Alpha mirror",
            expected_version=2,
            expected_catalog_revision=7,
            expected_scope_revision=2,
        ),
        principal={"tenant_id": str(tenant_id), "admin_id": str(actor_id)},
        session=session,  # type: ignore[arg-type]
        _cap={},
    )
    assert result["status"] == "ACTIVE"
    assert captured == {
        "tenant_id": tenant_id,
        "actor_id": actor_id,
        "fleet_id": edge_id,
        "center_parent_id": parent_id,
        "origin_root_id": root_id,
        "alias": "Plant Alpha mirror",
        "expected_version": 2,
        "expected_catalog_revision": 7,
        "expected_scope_revision": 2,
    }


async def test_fleet_mount_preview_is_read_only_and_wires_expected_catalog_revision(monkeypatch: pytest.MonkeyPatch) -> None:
    tenant_id, actor_id, edge_id, parent_id, root_id = (uuid4() for _ in range(5))
    captured: dict[str, Any] = {}
    session = SimpleNamespace()

    async def fake_preview(_session: Any, **kwargs: Any) -> dict[str, Any]:
        assert _session is session
        captured.update(kwargs)
        return {"preview": True, "origin_root_id": str(root_id), "catalog_revision": 7, "resources": []}

    async def fail_attach(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise AssertionError("preview route must not call attach_or_move_mount")

    monkeypatch.setattr(fleet_router, "preview_mount", fake_preview)
    monkeypatch.setattr(fleet_router, "attach_or_move_mount", fail_attach)
    result = await fleet_router.fleet_mount_preview(
        edge_id=str(edge_id),
        body=fleet_router.MountPreviewIn(
            center_parent_id=str(parent_id),
            origin_root_id=str(root_id),
            expected_catalog_revision=7,
        ),
        principal={"tenant_id": str(tenant_id), "admin_id": str(actor_id)},
        session=session,  # type: ignore[arg-type]
        _cap={},
    )
    assert result["preview"] is True and result["catalog_revision"] == 7
    assert captured == {
        "tenant_id": tenant_id,
        "fleet_id": edge_id,
        "center_parent_id": parent_id,
        "origin_root_id": root_id,
        "expected_catalog_revision": 7,
    }
    assert "actor_id" not in captured


def test_mount_preview_route_permission_and_openapi_contract() -> None:
    assert P.permission_for_route("POST", "/api/v1/fleet/edges/{edge_id}/mount/preview") == P.FLEET_WRITE
    assert P.permission_for_route("POST", "/api/v1/fleet/edges/{edge_id}/mount") == P.FLEET_WRITE
    assert P.authorize_request({"role": P.ADMINISTRATOR}, "POST", "/api/v1/fleet/edges/{edge_id}/mount/preview") == P.FLEET_WRITE
    from factorix.platform.errors import AppError

    with pytest.raises(AppError) as denied:
        P.authorize_request({"role": P.VIEWER}, "POST", "/api/v1/fleet/edges/{edge_id}/mount/preview")
    assert denied.value.status == 403 and denied.value.code == "FORBIDDEN"

    from factorix.transport.app import app

    schema = app.openapi()
    path = "/api/v1/fleet/edges/{edge_id}/mount/preview"
    assert "post" in schema["paths"][path]
    assert "MountPreviewIn" in schema["components"]["schemas"]
    assert "expected_catalog_revision" in schema["components"]["schemas"]["MountPreviewIn"]["properties"]
    assert "expected_catalog_revision" in schema["components"]["schemas"]["MountIn"]["properties"]
