from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from factorix.application.data_api.contracts_v1 import (
    Coverage, LatestBatch, LatestBatchRequest, LatestValue, ModelLatest, Page,
    PointCapabilities, PointMetadata,
)
from factorix.domain.signal_state import evaluate_signal_state
from factorix.domain.strict_model import StrictFactory, StrictReading, evaluate_strict_summary

NOW = datetime(2026, 12, 24, 3, tzinfo=timezone.utc)


def sample(value, *, age=1, comparable=True):
    acquired = NOW - timedelta(seconds=age)
    state = evaluate_signal_state(has_observation=True, raw_quality="GOOD", raw_value=value,
                                  event_time=acquired, now=NOW, null_allowed=True)
    return LatestValue.from_observation(point_id="p1", origin_id="e1", value=value, unit=None,
                                        state=state, acquired_at=acquired, served_at=NOW,
                                        clock_comparable=comparable)


@pytest.mark.parametrize("value", [0, False, "", None, {"a": [False, 0]}])
def test_json_types_survive_wire_roundtrip(value):
    result = LatestValue.model_validate_json(sample(value).model_dump_json())
    assert result.value == value and type(result.value) is type(value)
    assert result.age_ms == 1000 and result.age_basis == "acquired_at"
    assert result.usable == (value is not None)


def test_stale_keeps_last_value_without_refreshing_on_read():
    result = sample(False, age=85)
    assert (result.value, result.quality, result.freshness, result.usable) == (False, "GOOD", "STALE", False)
    assert result.age_ms == 85000


@pytest.mark.parametrize(("age", "comparable"), [(-1, True), (0, False)])
def test_bad_clock_cannot_create_freshness(age, comparable):
    result = sample(1, age=age, comparable=comparable)
    assert result.age_ms is None and result.freshness == "UNKNOWN" and not result.usable


def test_nested_nonfinite_numbers_cannot_be_serialized_as_null():
    with pytest.raises(ValueError):
        sample({"v": [float("nan")]})
    assert sample({"counter": 2**63}).value == {"counter": str(2**63)}


def test_hidden_and_unknown_batch_items_are_indistinguishable():
    req = LatestBatchRequest(point_ids=["hidden", "p1", "p1", "absent"])
    result = LatestBatch.from_visible(req, {"p1": sample(False)}).model_dump(mode="json")
    assert [row["point_id"] for row in result["items"]] == req.point_ids
    assert result["items"][0] == {"point_id": "hidden", "status": "NOT_AVAILABLE"}
    assert result["items"][1] == result["items"][2] and result["items"][1]["value"] is False
    assert result["items"][3] == {"point_id": "absent", "status": "NOT_AVAILABLE"}
    with pytest.raises(ValidationError):
        LatestBatchRequest(point_ids=["p1"] * 201)


def test_point_field_id_and_history_capabilities():
    info = dict(id="p", origin_id="e1", source_type="model_field", source_id="m",
                code="power", name="Power", data_type="float64", schema_revision=2,
                capabilities=PointCapabilities(latest=True, history=True, history_modes=["recorded"]))
    with pytest.raises(ValidationError):
        PointMetadata(**info)
    point = PointMetadata(field_id="f1", **info)
    assert point.capabilities.history
    assert Page[PointMetadata](items=[point], next_cursor=None).model_dump()["next_cursor"] is None


def test_coverage_must_be_possible():
    with pytest.raises(ValidationError):
        Coverage(available=3, required=2)


def test_partial_model_only_discloses_projected_fields():
    factory = StrictFactory("f1")
    summary = evaluate_strict_summary([factory], now=NOW)
    model = ModelLatest.from_strict(summary, model_id="m", revision=3, evaluation_id="e",
                                    field_names=["total_power"])
    assert model.data == {"total_power": None}
    assert model.field_status == {"total_power": "INCOMPLETE"}
    assert model.coverage == Coverage(available=0, required=1)
    assert "inputs" not in model.model_dump()


def test_invalid_denominator_preserves_good_fields_in_same_evaluation():
    def reading(key, value, unit):
        return StrictReading(key, value, "GOOD", unit, NOW, origin_installation_id="e1", origin_confirmed=True)

    source = StrictFactory("source", reading("rate", 0, "units/h"), reading("power", 4500, "kW"))
    result = evaluate_strict_summary([source], now=NOW, production_unit="units/h", ratio_unit="kWh/unit")
    model = ModelLatest.from_strict(result, model_id="m", revision=1, evaluation_id="ev",
                                    field_names=["total_power", "specific_energy_rate"])
    assert model.data == {"total_power": 4500, "specific_energy_rate": None}
    assert model.field_status == {"total_power": "VALID", "specific_energy_rate": "INCOMPLETE"}


def test_source_identity_survives_rename_and_replica_remap():
    info = PointMetadata(id="p1", origin_id="node-a", source_type="signal", source_id="sig1",
                         name="EQ-7", code="EQ-7", data_type="bool", schema_revision=1,
                         capabilities=PointCapabilities(latest=True, history=False, history_modes=[]))
    replica = info.model_copy(update={"id": "center-map", "name": "renamed", "asset_id": "new-parent"})
    assert info.source_identity("tenant") == replica.source_identity("tenant")
    assert info.source_identity("tenant") != info.model_copy(update={"origin_id": "node-b"}).source_identity("tenant")
    assert info.source_identity("tenant") != info.source_identity("other")
    assert PointMetadata.model_validate_json(info.model_dump_json()) == info


def test_cached_fresh_evaluation_does_not_keep_old_reading_fresh():
    state = evaluate_signal_state(has_observation=True, raw_quality="GOOD", raw_value=1,
                                  event_time=NOW, now=NOW)
    result = LatestValue.from_observation(point_id="p", origin_id="e", value=1, unit=None, state=state,
                                          acquired_at=NOW, served_at=NOW + timedelta(days=1),
                                          clock_comparable=True)
    assert result.freshness == "STALE" and not result.usable
