"""Pure regression tests for resource hierarchy mutations (attributes, inheritance, paths, clone filtering)."""

from __future__ import annotations

from uuid import uuid4

import pytest

from factorix.domain.catalog import RELATION_TYPES
from factorix.domain.resources import (
    ResourceInvariantError,
    assert_no_cycle,
    extract_local_attributes,
    is_sensitive_attribute_key,
    join_path_code,
    normalize_attribute_options,
    normalize_attribute_record,
    resolve_effective_attributes,
    rewrite_descendant_path,
    validate_attribute_value,
)
from factorix.modules.resources import (
    TypedAttributeIn,
    _filtered_clone_properties,
    _normalize_properties_for_write,
)


def test_reference_relation_is_catalogued_as_secondary_acyclic_edge() -> None:
    entry = next((item for item in RELATION_TYPES if item[0] == "REFERENCES"), None)
    assert entry is not None
    assert entry[1] == "Referenced by"
    assert entry[2] is True  # acyclic
    assert entry[3] is False  # non-temporal


def test_typed_attribute_preserves_number_and_boolean_types() -> None:
    power = normalize_attribute_record("rated_power_kw", "number", value=250, inherit=True, unit="kW")
    assert power["type"] == "number"
    assert power["value"] == 250
    assert isinstance(power["value"], int)
    assert power["unit"] == "kW"

    enabled = normalize_attribute_record("enabled", "boolean", value=False, inherit=False)
    assert enabled["type"] == "boolean"
    assert enabled["value"] is False
    assert enabled["inherit"] is False


def test_sensitive_keys_never_inherit_but_can_be_local() -> None:
    assert is_sensitive_attribute_key("plc_address") is True
    assert is_sensitive_attribute_key("api_key") is True
    assert is_sensitive_attribute_key("equipment_type") is False
    assert is_sensitive_attribute_key("rated_power_kw") is False

    with pytest.raises(ResourceInvariantError) as exc:
        normalize_attribute_record("plc_address", "text", value="10.0.0.5", inherit=True)
    assert exc.value.code == "NON_INHERITABLE_ATTRIBUTE"

    local = normalize_attribute_record("plc_address", "text", value="10.0.0.5", inherit=False)
    assert local["inherit"] is False
    assert local["value"] == "10.0.0.5"


def test_enum_and_date_validation() -> None:
    assert normalize_attribute_options("enum", ["grinding", " grinding ", "milling"]) == ["grinding", "milling"]
    with pytest.raises(ResourceInvariantError):
        normalize_attribute_record("mode", "enum", value="grinding", options=[])
    with pytest.raises(ResourceInvariantError):
        normalize_attribute_record("mode", "enum", value="other", options=["grinding"])
    assert validate_attribute_value("date", "2026-02-28") == "2026-02-28"
    with pytest.raises(ResourceInvariantError):
        validate_attribute_value("date", "2026-02-30")


def test_resolve_effective_attributes_along_primary_parent_chain() -> None:
    enterprise = {
        "id": str(uuid4()),
        "name": "Enterprise",
        "properties_json": {
            "_attributes": {
                "company": {"type": "text", "inherit": True, "value": "Cement Operations"},
                "plc_address": {"type": "text", "inherit": False, "value": "10.0.0.5"},
            }
        },
    }
    factory = {
        "id": str(uuid4()),
        "name": "Factory 01",
        "properties_json": {
            "_attributes": {
                "timezone": {"type": "text", "inherit": True, "value": "Asia/Ho_Chi_Minh"},
                "rated_power_kw": {"type": "number", "inherit": True, "value": 100},
                "secret_note": {"type": "text", "inherit": False, "value": "do not pass down"},
            }
        },
    }
    line = {
        "id": str(uuid4()),
        "name": "Line A",
        "properties_json": {
            "_attributes": {
                "rated_power_kw": {"type": "number", "inherit": True, "value": 200},
            }
        },
    }
    machine = {
        "id": str(uuid4()),
        "name": "Machine 01",
        "properties_json": {
            "_attributes": {
                "rated_power_kw": {"type": "number", "inherit": True, "value": 250, "unit": "kW"},
            }
        },
    }

    effective = {item["key"]: item for item in resolve_effective_attributes([machine, line, factory, enterprise])}
    assert effective["company"]["value"] == "Cement Operations"
    assert effective["company"]["inherited"] is True
    assert effective["company"]["source_resource_name"] == "Enterprise"
    assert effective["timezone"]["value"] == "Asia/Ho_Chi_Minh"
    assert effective["timezone"]["inherited"] is True
    assert effective["timezone"]["source_resource_name"] == "Factory 01"

    power = effective["rated_power_kw"]
    assert power["value"] == 250
    assert power["unit"] == "kW"
    assert power["local"] is True
    assert power["inherited"] is False
    assert power["overridden"] is True
    assert power["inherited_value"] == 200
    assert power["inherited_from_name"] == "Line A"
    assert power["source_resource_name"] == "Machine 01"

    assert "plc_address" not in effective
    assert "secret_note" not in effective


def test_reset_to_inherited_definition_falls_back_to_parent_value() -> None:
    parent = {
        "id": str(uuid4()),
        "name": "Line A",
        "properties_json": {"_attributes": {"timezone": {"type": "text", "inherit": True, "value": "Asia/Ho_Chi_Minh"}}},
    }
    child = {
        "id": str(uuid4()),
        "name": "Machine 01",
        "properties_json": {"_attributes": {"timezone": {"type": "text", "inherit": True}}},
    }
    effective = {item["key"]: item for item in resolve_effective_attributes([child, parent])}
    zone = effective["timezone"]
    assert zone["value"] == "Asia/Ho_Chi_Minh"
    assert zone["inherited"] is True
    assert zone["defined_locally"] is True
    assert zone["local"] is False
    assert zone["source_resource_name"] == "Line A"


def test_legacy_properties_are_typed_and_do_not_inherit() -> None:
    parent = {
        "id": str(uuid4()),
        "name": "Parent",
        "properties_json": {"company": "Cement Operations", "rated_power_kw": 250, "enabled": True},
    }
    child = {
        "id": str(uuid4()),
        "name": "Child",
        "properties_json": {"manufacturer": "Siemens"},
    }
    local = extract_local_attributes(parent)
    assert local["rated_power_kw"]["type"] == "number"
    assert local["enabled"]["type"] == "boolean"
    assert local["company"]["legacy"] is True
    assert local["company"]["inherit"] is False

    effective = {item["key"]: item for item in resolve_effective_attributes([child, parent])}
    assert list(effective) == ["manufacturer"]
    assert effective["manufacturer"]["inherited"] is False


def test_path_helpers_replace_exact_prefix_only() -> None:
    assert join_path_code(None, "A") == "A"
    assert join_path_code("A/B", "C") == "A/B/C"
    assert rewrite_descendant_path("A/B/C/D", "A/B/C", "X/B/C") == "X/B/C/D"
    assert rewrite_descendant_path("A/B/C", "A/B/C", "X/B/C") == "X/B/C"
    assert rewrite_descendant_path("A/B/CX/D", "A/B/C", "X/B/C") is None
    assert rewrite_descendant_path("A_1/C/D", "A_1/C", "B_1/C") == "B_1/C/D"
    assert rewrite_descendant_path("AX1/C/D", "A_1/C", "B_1/C") is None


def test_cycle_guard_still_rejects_ancestor_loop() -> None:
    a, b, c = uuid4(), uuid4(), uuid4()
    edges = [(b, a), (c, b)]  # b child of a, c child of b
    assert_no_cycle(edges, c, a)
    with pytest.raises(ResourceInvariantError) as exc:
        assert_no_cycle(edges, a, c)
    assert exc.value.code == "CYCLE"


def test_clone_and_property_normalization_strip_sensitive_and_internal_keys() -> None:
    raw = {
        "_attributes": {
            "rated_power_kw": {"type": "number", "inherit": True, "value": 250, "unit": "kW"},
            "plc_address": {"type": "text", "inherit": False, "value": "10.0.0.5"},
        },
        "manufacturer": "Siemens",
        "api_token": "secret-token",
        "_prior_archive_state": {"active_signals": ["x"]},
    }
    clean = _filtered_clone_properties(raw)
    assert clean["_attributes"] == {
        "rated_power_kw": {"type": "number", "inherit": True, "value": 250, "unit": "kW"}
    }
    assert clean["manufacturer"] == "Siemens"
    assert "api_token" not in clean
    assert "_prior_archive_state" not in clean

    attrs = [TypedAttributeIn(key="rated_power_kw", type="number", value=250, inherit=True, unit="kW")]
    props = _normalize_properties_for_write({"manufacturer": "Siemens", "rated_power_kw": 999}, attrs)
    assert "rated_power_kw" not in props
    assert props["manufacturer"] == "Siemens"
    assert props["_attributes"]["rated_power_kw"]["value"] == 250
    assert props["_attributes"]["rated_power_kw"]["type"] == "number"


def test_resource_cursor_preserves_equal_codes_across_origins():
    from factorix.modules.resources import _resource_cursor, _resource_order, _merge_resource_rows, _filter_mounted_rows
    from factorix.platform.errors import AppError
    rows = sorted([{"id": str(uuid4()), "code": "M1"} for _ in range(3)], key=_resource_order)
    cursor = None
    seen = []
    for _ in rows:
        local = [r for r in rows[:1] if not cursor or _resource_order(r) > cursor]
        mirrors = _filter_mounted_rows(rows[1:], parent_id=None, type_key=None, query=None, include_archived=False, cursor=cursor, view="all")
        page = _merge_resource_rows(local, mirrors, 1)
        seen.append(page[0])
        cursor = _resource_cursor(":".join(_resource_order(page[0])))
    assert seen == rows
    assert _resource_cursor("M1") == ("M1", "~")
    with pytest.raises(AppError):
        _resource_cursor("M1:invalid")


@pytest.mark.asyncio
async def test_permanent_delete_rechecks_impact_before_any_mutation(monkeypatch):
    from unittest.mock import AsyncMock
    from factorix.modules import resources
    from factorix.platform.errors import AppError
    tenant, actor, ident = uuid4(), uuid4(), uuid4()
    monkeypatch.setattr(resources, "fetch_all", AsyncMock(return_value=[]))
    monkeypatch.setattr(resources, "permanent_delete_impact", AsyncMock(return_value={"can_promote": True, "impact_token": "new"}))
    execute = AsyncMock()
    monkeypatch.setattr(resources,"execute",execute)
    with pytest.raises(AppError) as exc:
        await resources.promote_resource(None,tenant,actor,ident,resources.PromoteIn(version=1),"fixture",permanent=True,impact_token="old")
    assert exc.value.code == "DELETE_BLOCKED"
    execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_permanent_delete_rejects_new_dependency(monkeypatch):
    from unittest.mock import AsyncMock
    from factorix.modules import resources
    from factorix.platform.errors import AppError
    tenant, actor, ident = uuid4(), uuid4(), uuid4()
    monkeypatch.setattr(resources, "fetch_all", AsyncMock(return_value=[]))
    monkeypatch.setattr(resources, "permanent_delete_impact", AsyncMock(return_value={"can_promote": False, "impact_token": "same", "blockers": [{"code":"MODEL_REFERENCE"}]}))
    execute = AsyncMock()
    monkeypatch.setattr(resources,"execute",execute)
    with pytest.raises(AppError) as exc:
        await resources.promote_resource(None,tenant,actor,ident,resources.PromoteIn(version=1),"fixture",permanent=True,impact_token="same")
    assert exc.value.code == "DELETE_BLOCKED"
    execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_signal_permanent_delete_blocked_by_binding(monkeypatch):
    from unittest.mock import AsyncMock
    from factorix.application.collector import signals
    from factorix.platform.errors import AppError
    tenant,actor,ident=uuid4(),uuid4(),uuid4()
    async def fetch(_session,sql,params):
        if "FROM signal_definitions" in sql: return {"version":2,"status":"ACTIVE"}
        if "FROM signal_bindings" in sql: return {"found":1}
        return None
    monkeypatch.setattr(signals,"fetch_one",fetch)
    execute=AsyncMock();monkeypatch.setattr(signals,"execute",execute)
    with pytest.raises(AppError) as exc:
        await signals.delete_signal(None,tenant,actor,ident,"fixture",version=2)
    assert exc.value.code == "DELETE_BLOCKED"
    execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_factory_preview_omits_internal_binding_inventory(monkeypatch):
    from factorix.modules import resources
    async def inventory(*args):
        return {"resources":[{"archived_at":None},{"archived_at":"past"}],"signals":[{"id":"signal"}],"bindings":[{"source_field_id":"field"}],"can_apply":False,"inventory_digest":"digest","cells":[]}
    monkeypatch.setattr(resources,"_factory_restructure_inventory",inventory)
    result=await resources.factory_restructure_impact(None,uuid4(),uuid4())
    assert result == {"can_apply":False,"inventory_digest":"digest","cells":[],"signal_count":1,"binding_count":1,"archived_count":1}
