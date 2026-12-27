"""Atomic resource creation with an explicitly requested operational site."""
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from factorix.modules import resources
from factorix.platform.errors import AppError


def stub_resource_creation(monkeypatch, kind, parent=None, duplicate=False):
    parent = parent or {
        "id": uuid4(), "name": "Enterprise", "code": "enterprise",
        "type_key": "enterprise", "path_code": "enterprise",
    }
    site_id = uuid4()
    monkeypatch.setattr(resources, "_type_by_key", AsyncMock(return_value={"id": uuid4(), "key": kind}))
    monkeypatch.setattr(resources, "_resource", AsyncMock(return_value=parent))
    monkeypatch.setattr(resources, "_is_standard_containment", AsyncMock(return_value=True))
    monkeypatch.setattr(resources, "_assert_not_mirrored", AsyncMock())

    async def fetch(_session, sql, _params):
        if "FROM tenants" in sql:
            return {"hierarchy_mode": "strict"}
        if duplicate and "FROM resources" in sql:
            return {"id": uuid4()}
        return None

    monkeypatch.setattr(resources, "fetch_one", fetch)
    monkeypatch.setattr(resources, "assert_unique_sibling_name", AsyncMock())
    create_site = AsyncMock(return_value={"id": site_id})
    monkeypatch.setattr(resources, "create_site", create_site)
    execute = AsyncMock()
    monkeypatch.setattr(resources, "execute", execute)
    monkeypatch.setattr(resources, "_link", AsyncMock())
    monkeypatch.setattr(resources, "audit", AsyncMock())
    monkeypatch.setattr(resources, "get_resource", AsyncMock(return_value={}))
    return parent["id"], site_id, create_site, execute


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,first_only", [("area", True), ("site", False)])
async def test_create_resource_and_operational_site_use_the_same_transaction(monkeypatch, kind, first_only):
    parent_id, site_id, create_site, execute = stub_resource_creation(monkeypatch, kind)
    tenant, actor = uuid4(), uuid4()
    session = AsyncMock()
    body = resources.ResourceIn(
        type_key=kind, parent_id=str(parent_id), name="Operations", code="SEG",
        create_site_timezone="Asia/Ho_Chi_Minh",
    )
    await resources.create_resource(session, tenant, actor, body, "correlation")

    assert create_site.await_args.args[:3] == (session, tenant, actor)
    site_body = create_site.await_args.args[3]
    assert site_body.name == "Operations"
    assert site_body.code == "SEG"
    assert site_body.timezone == "Asia/Ho_Chi_Minh"
    assert create_site.await_args.kwargs == {"first_only": first_only}
    assert execute.await_count == 1
    session_arg, sql, params = execute.await_args.args
    assert session_arg is session
    assert "INSERT INTO resources" in sql
    assert params["site_id"] == site_id
    assert params["parent_id"] == parent_id
    assert params["path_code"] == "enterprise/SEG"
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_duplicate_resource_does_not_create_an_operational_site(monkeypatch):
    parent_id, _, create_site, execute = stub_resource_creation(monkeypatch, "area", duplicate=True)
    with pytest.raises(AppError) as error:
        await resources.create_resource(
            None, uuid4(), uuid4(), resources.ResourceIn(
                type_key="area", code="SEG", name="Operations",
                parent_id=str(parent_id), create_site_timezone="UTC"),
            "test",
        )
    assert error.value.code == "DUPLICATE"
    create_site.assert_not_awaited()
    execute.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,explicit_site", [("machine", False), ("area", True)])
async def test_disallow_ambiguous_or_unrelated_site_creation(monkeypatch, kind, explicit_site):
    parent_id, _, create_site, execute = stub_resource_creation(monkeypatch, kind)
    with pytest.raises(AppError) as error:
        await resources.create_resource(
            None, uuid4(), uuid4(), resources.ResourceIn(
                type_key=kind, code="SEG", name="Operations", parent_id=str(parent_id),
                create_site_timezone="UTC", site_id=str(uuid4()) if explicit_site else None),
            "test",
        )
    assert error.value.code == "INVALID_SITE_CREATION"
    create_site.assert_not_awaited()
    execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_first_site_rechecks_tenant_inventory_under_lock(monkeypatch):
    tenant, actor, existing = uuid4(), uuid4(), uuid4()
    queries = []

    async def fetch(_session, sql, params):
        queries.append((sql, params))
        return {"id": tenant if "FROM tenants" in sql else existing}

    monkeypatch.setattr(resources, "fetch_one", fetch)
    execute = AsyncMock()
    monkeypatch.setattr(resources, "execute", execute)
    with pytest.raises(AppError) as error:
        await resources.create_site(
            None, tenant, actor, resources.SiteIn(code="SEG", name="Operations", timezone="UTC"),
            "test", first_only=True,
        )
    assert error.value.code == "SITE_EXISTS"
    assert "pg_advisory_xact_lock" in queries[0][0]
    assert "FOR NO KEY UPDATE" not in queries[0][0]
    assert "FROM sites WHERE tenant_id" in queries[1][0]
    assert all(params["tenant_id"] == tenant for _, params in queries)
    execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_invalid_timezone_is_rejected_before_any_site_write(monkeypatch):
    fetch = AsyncMock()
    execute = AsyncMock()
    monkeypatch.setattr(resources, "fetch_one", fetch)
    monkeypatch.setattr(resources, "execute", execute)
    with pytest.raises(AppError) as error:
        await resources.create_site(
            None, uuid4(), uuid4(),
            resources.SiteIn(code="SEG", name="Operations", timezone="invalid/timezone"),
            "test",
        )
    assert error.value.code == "TIMEZONE"
    fetch.assert_not_awaited()
    execute.assert_not_awaited()
