"""Explicit asset authorization, visible path boundaries and origin isolation."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from factorix.application.data_api import assets, signal_reader
from factorix.application.integration_access import Application, Grant, Scope
from factorix.platform.errors import AppError


def uid(n):
    return UUID(int=n)


def asset(n, *, parent=None, chain=(), remote=False):
    return {
        "id": uid(n), "original_id": uid(n - 10 if remote else n), "parent_id": uid(parent) if parent else None,
        "origin_id": uid(2 if remote else 1), "otid": uid(4 if remote else 3), "epoch": 3 if remote else None,
        "replica": remote, "name": "EQ-7", "code": "EQ-7", "type_key": "machine", "version": 1,
        "origin_name": "Node Beta" if remote else "Center", "ancestors": [uid(i) for i in chain] + [uid(n - 10 if remote else n)],
        "labels": ["Factory", "Line"], "export_scope_json": {"mode": "ALL"}, "default_mode": "LATEST", "rules_json": [],
    }


def setup(monkeypatch, rows, grants, permissions=("assets.read",)):
    app = Application(uid(5), uid(3), uid(1), "MES", "", True, 1, Scope(frozenset(permissions), frozenset(grants)))
    access = SimpleNamespace(
        tenant_id=uid(3), installation_id=uid(1), revalidate=AsyncMock(return_value=app),
        repository=SimpleNamespace(role="CENTER"),
    )

    async def select(session, sql, args):
        assert args["tenant"] == uid(3) and args["installation"] == uid(1)
        return [
            row for row in rows
            if (not args["origin"] or row["origin_id"] == args["origin"])
            and (not args["parent"] or row["parent_id"] == args["parent"])
            and (not args["after"] or row["id"] > args["after"])
            and (args["ids"] is None or row["id"] in args["ids"])
        ][:args["limit"]]

    monkeypatch.setattr(assets, "fetch_all", AsyncMock(side_effect=select))
    return assets.AssetReader(object(), access)


@pytest.mark.asyncio
async def test_assets_are_authorized_before_page_size_and_hidden_parents_are_removed(monkeypatch):
    first, second, third = asset(10), asset(11, parent=10, chain=[10]), asset(12, parent=11, chain=[10, 11])
    grants = [assets._grant(second), assets._grant(third)]
    reader = setup(monkeypatch, [first, second, third], grants)
    entries, cursor = await reader.search(object())
    assert len(entries) == 1 and cursor is None
    assert entries[0].id == str(second["id"]) and entries[0].parent_id is None
    found, cursor = await reader.search(object(), q="EQ", limit=1)
    assert found[0].id == str(second["id"]) and cursor == second["id"]
    found, cursor = await reader.search(object(), q="EQ", limit=1, after=cursor)
    assert found[0].parent_id == str(second["id"]) and cursor is None
    assert (await reader.ancestors(object(), str(third["id"]))) == entries
    assert (await reader.metadata(object(), str(first["id"]))) is None
    with pytest.raises(AppError) as error:
        await reader.search(object(), parent_id=first["id"])
    assert error.value.status == 404


@pytest.mark.asyncio
async def test_descendant_scope_does_not_cross_origin_or_hide_direct_root(monkeypatch):
    first, child = asset(10), asset(11, parent=10, chain=[10])
    other = asset(20, remote=True)
    grant = Grant(uid(1), "asset", uid(10), include_descendants=True)
    reader = setup(monkeypatch, [first, child, other], [grant])
    items, _ = await reader.search(object(), q="EQ")
    assert [item.id for item in items] == [str(uid(10)), str(uid(11))]
    assert await reader.grants_available(frozenset({grant}))
    origins, _ = await reader.origins(object())
    assert [(item.id, item.role) for item in origins] == [(str(uid(1)), "CENTER")]


@pytest.mark.asyncio
async def test_replica_requires_current_policy_and_exact_origin(monkeypatch):
    other = asset(20, remote=True)
    grant = assets._grant(other)
    reader = setup(monkeypatch, [other], [grant])
    assert (await reader.metadata(object(), str(uid(20)))).source_id == str(uid(10))
    assert await reader.grants_available(frozenset({grant}))
    for attr, value in [("epoch", 4), ("otid", uid(7)), ("default_mode", "LOCAL_ONLY"),
                        ("export_scope_json", {"mode": "SELECTED", "resource_ids": []})]:
        old = other[attr]
        other[attr] = value
        assert await reader.metadata(object(), str(uid(20))) is None
        assert not await reader.grants_available(frozenset({grant}))
        other[attr] = old


@pytest.mark.asyncio
async def test_signal_only_grant_cannot_disclose_or_filter_parent(monkeypatch):
    grant = Grant(uid(1), "signal", uid(21))
    reader = setup(monkeypatch, [asset(10)], [grant], permissions=("signals.read",))
    row = dict(id=uid(21), original_id=uid(21), origin_id=uid(1), replica=False, epoch=1, resource_id=uid(10),
               version=1, display_name="Motor", key="temp", data_type="float64", expected_interval_ms=1000, unit="C")
    signals = signal_reader.SignalReader(reader.session, reader.access)
    app = await reader.access.revalidate(object())
    assert (await signals._metadata(app, [row]))[0].asset_id is None
    with pytest.raises(AppError) as error:
        await signals.search(object(), asset_id=uid(10))
    assert error.value.status == 403
    with pytest.raises(AppError):
        await reader.search(object())



@pytest.mark.asyncio
async def test_asset_types_and_relations_only_reveal_visible_objects(monkeypatch):
    first, second, hidden = asset(10), asset(11), asset(12)
    hidden["type_key"] = "hidden_type"
    reader = setup(monkeypatch, [first, second, hidden], [assets._grant(first), assets._grant(second)])
    types, tail = await reader.types(object())
    assert [t.type_key for t in types] == ["machine"] and tail is None
    select = assets.fetch_all.side_effect
    edges = [
        dict(id=uid(50), from_id=uid(10), to_id=uid(12), relation_code="HIDDEN"),
        dict(id=uid(51), from_id=uid(10), to_id=uid(11), relation_code="FEEDS"),
    ]

    async def lookup(session, sql, args):
        if sql == assets._RELATIONS:
            return edges
        return await select(session, sql, args)

    monkeypatch.setattr(assets, "fetch_all", AsyncMock(side_effect=lookup))
    relations, tail = await reader.relations(object(), str(uid(10)))
    assert [edge.relation_code for edge in relations] == ["FEEDS"] and tail is None
    with pytest.raises(AppError):
        await reader.relations(object(), str(uid(12)))
