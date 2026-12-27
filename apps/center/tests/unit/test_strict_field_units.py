"""Strict units are model scoped. Do not create fields in an export or override nested names."""

from factorix.application.replication.adapters import _extract_model_leaves
from factorix.modules.storage_bindings import model_leaf_fields


def test_aggregate_scope_respects_nested_paths_and_replica_visibility():
    field = dict(type="field", mode="calculated", value_type="float", key="total_power", expr="1")
    root = {"type": "object", "children": [field, {"type": "object", "key": "group", "children": [field]}]}
    spec = {"root": root, "strict": {"mode": "multi_edge_summary", "power_unit": "MW",
                                     "production_unit": "m³/h", "specific_energy_unit": "MWh/m³"}}
    shared = model_leaf_fields(spec)
    assert {f["path"]: f.get("unit") for f in shared} == {"total_power": "MW", "group/total_power": None}
    assert _extract_model_leaves({"safe_spec_json": spec}) == shared
    local = model_leaf_fields(spec, include_generated=True)
    assert {f["path"]: f.get("unit") for f in local} == {
        "total_power": "MW", "group/total_power": None, "total_production_rate": "m³/h",
        "specific_energy_rate": "MWh/m³",
    }
    ordinary = model_leaf_fields({"root": root}, include_generated=True)
    assert len(ordinary) == 2 and all(f.get("unit") is None for f in ordinary)
    replica = _extract_model_leaves({"fields_json": [{"path": "total_power"}, {"path": "ratio", "unit": "Wh/kg"}]})
    assert {r["path"]: r.get("unit") for r in replica} == {"total_power": None, "ratio": "Wh/kg"}
