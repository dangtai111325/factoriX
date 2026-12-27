"""Focused strict multi-origin runtime tests (config, origin constraints, timestamps, storage metadata)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from factorix.application.replication import adapters as A
from factorix.domain import rules as R
from factorix.domain import body as B
from factorix.domain import strict_model as SM
from factorix.modules import models_engine as E
from factorix.modules import storage_model_recorder as SR

NOW = datetime(2026, 12, 18, 10, 0, 5, tzinfo=timezone.utc)
FRESH = NOW - timedelta(milliseconds=500)
ORIGIN_A = str(uuid4())
ORIGIN_B = str(uuid4())
IDS = [str(uuid4()) for _ in range(4)]


def strict_config(**overrides: object) -> dict[str, object]:
    cfg: dict[str, object] = {
        "mode": "multi_edge_summary",
        "production_unit": "units/h",
        "power_unit": "kW",
        "specific_energy_unit": "kWh/unit",
        "factories": [
            {"key": "source_alpha", "origin_installation_id": ORIGIN_A, "production_rate_signal_id": IDS[0], "power_signal_id": IDS[2]},
            {"key": "source_beta", "origin_installation_id": ORIGIN_B, "production_rate_signal_id": IDS[1], "power_signal_id": IDS[3]},
        ],
    }
    cfg.update(overrides)
    return cfg


def test_strict_units_must_be_explicit() -> None:
    for key in ("production_unit", "power_unit", "specific_energy_unit"):
        config = strict_config()
        del config[key]
        _, issues = B.normalize_spec({"version": 2, "root": {"type": "object", "children": []}, "strict": config})
        assert any(item["path"] == f"/strict/{key}" and item["code"] == "INVALID_STRICT_UNIT" for item in issues)


def compiled_spec():
    root = {
        "type": "object",
        "children": [
            {"type": "field", "key": "source_alpha_production_rate", "mode": "mapping", "value_type": "float", "ref": {"signal_id": IDS[0]}},
            {"type": "field", "key": "source_alpha_power", "mode": "mapping", "value_type": "float", "ref": {"signal_id": IDS[2]}},
            {"type": "field", "key": "source_beta_production_rate", "mode": "mapping", "value_type": "float", "ref": {"signal_id": IDS[1]}},
            {"type": "field", "key": "source_beta_power", "mode": "mapping", "value_type": "float", "ref": {"signal_id": IDS[3]}},
        ],
    }
    spec, issues = B.normalize_spec({"version": 2, "root": root, "strict": strict_config()})
    assert not issues, issues
    return B.compile_spec(spec)


def readings(**overrides: SM.StrictReading) -> dict[str, SM.StrictReading]:
    base = {
        IDS[0]: SM.StrictReading(key=IDS[0], value=125, quality="GOOD", unit="units/h", observed_at=FRESH, origin_installation_id=ORIGIN_A, origin_confirmed=True),
        IDS[1]: SM.StrictReading(key=IDS[1], value=150, quality="GOOD", unit="units/h", observed_at=FRESH, origin_installation_id=ORIGIN_B, origin_confirmed=True),
        IDS[2]: SM.StrictReading(key=IDS[2], value=4500, quality="GOOD", unit="kW", observed_at=FRESH, origin_installation_id=ORIGIN_A, origin_confirmed=True),
        IDS[3]: SM.StrictReading(key=IDS[3], value=5200, quality="GOOD", unit="kW", observed_at=FRESH, origin_installation_id=ORIGIN_B, origin_confirmed=True),
    }
    base.update(overrides)
    return base


def readings_with(sid: str, reading: SM.StrictReading) -> dict[str, SM.StrictReading]:
    out = readings()
    out[sid] = reading
    return out


def test_strict_config_requires_at_least_two_distinct_origin_ids_and_preserves_legacy_specs() -> None:
    legacy, issues = B.normalize_spec({"version": 2, "root": {"type": "object", "children": []}, "labels": {}})
    assert not issues and "strict" not in legacy

    spec, issues = B.normalize_spec({"version": 2, "root": {"type": "object", "children": []}, "strict": strict_config()})
    assert not issues and spec["strict"]["factories"][0]["origin_installation_id"] == ORIGIN_A

    one = strict_config(factories=strict_config()["factories"][:1])
    _spec, issues = B.normalize_spec({"version": 2, "root": {"type": "object", "children": []}, "strict": one})
    assert any(item["code"] == "STRICT_TWO_ORIGINS" for item in issues)

    dup = strict_config(
        factories=[
            strict_config()["factories"][0],
            {**strict_config()["factories"][1], "origin_installation_id": ORIGIN_A},
        ]
    )
    _spec, issues = B.normalize_spec({"version": 2, "root": {"type": "object", "children": []}, "strict": dup})
    assert any(item["code"] == "STRICT_DUPLICATE_ORIGIN" for item in issues)


def test_runtime_rejects_cross_origin_unconfirmed_and_missing_sources() -> None:
    compiled = compiled_spec()
    good = E.evaluate_strict_model(compiled, readings(), NOW)
    assert good.body["total_production_rate"] == 275
    assert good.body["total_power"] == 9700
    assert good.body["coverage"] == "2/2"
    assert good.body["status"] == SM.STRICT_STATUS_VALID
    assert good.body["reason"] is None
    assert good.body["evaluated_at"] == "2026-12-18T10:00:05.000Z"
    assert good.body["publish_timestamp"] == good.body["evaluated_at"]
    assert good.body["source_timestamp"] is not None
    assert not good.errors

    cross = E.evaluate_strict_model(
        compiled,
        readings_with(IDS[0], SM.StrictReading(key=IDS[0], value=125, quality="GOOD", unit="units/h", observed_at=FRESH, origin_installation_id=ORIGIN_B, origin_confirmed=True)),
        NOW,
    )
    assert cross.body["status"] == SM.STRICT_STATUS_INCOMPLETE
    assert cross.body["reason"] == SM.REASON_UNAUTHORIZED
    assert cross.body["coverage"] == "1/2"
    assert cross.body["total_production_rate"] is None and cross.body["total_power"] is None
    assert cross.body["source_alpha_production_rate"] is None and cross.body["source_alpha_power"] is None

    unconfirmed = E.evaluate_strict_model(
        compiled,
        readings_with(IDS[1], SM.StrictReading(key=IDS[1], value=150, quality="GOOD", unit="units/h", observed_at=FRESH, origin_installation_id=ORIGIN_B, origin_confirmed=False)),
        NOW,
    )
    assert unconfirmed.body["reason"] == SM.REASON_UNAUTHORIZED
    assert unconfirmed.body["total_production_rate"] is None

    missing = {sid: reading for sid, reading in readings().items() if sid != IDS[0]}
    local_attempt = E.evaluate_strict_model(compiled, missing, NOW)
    assert local_attempt.body["reason"] == SM.REASON_UNAUTHORIZED
    assert local_attempt.body["total_production_rate"] is None
    assert local_attempt.body["coverage"] == "1/2"


def test_runtime_unchanged_inputs_expire_and_storage_metadata_timestamps() -> None:
    compiled = compiled_spec()
    valid = readings()
    at_boundary = E.evaluate_strict_model(compiled, valid, NOW + timedelta(milliseconds=4500))
    assert at_boundary.body["status"] == SM.STRICT_STATUS_VALID

    expired = E.evaluate_strict_model(compiled, valid, NOW + timedelta(milliseconds=4501))
    assert expired.body["status"] == SM.STRICT_STATUS_INCOMPLETE
    assert expired.body["reason"] == SM.REASON_AGE
    assert expired.body["coverage"] == "0/2"
    assert expired.body["source_timestamp"] is None
    assert expired.body["total_production_rate"] is None
    assert expired.body["inputs"]

    source_times = SR.field_source_times(compiled, {}, strict_readings=valid)
    assert source_times["source_alpha_production_rate"] == FRESH
    assert source_times["source_beta_power"] == FRESH
    passed = E.evaluate_strict_model(compiled, valid, NOW)
    assert SR.field_source_times(compiled, {}, strict_readings=valid, strict_body=passed.body)["source_alpha_production_rate"] == FRESH
    assert SR.field_source_times(compiled, {}, strict_readings=valid, strict_body=expired.body) == {}

    qualities = {sid.lower(): "GOOD" for sid in IDS}
    field_quality = SR.field_quality_map(compiled, passed, qualities)
    assert field_quality["source_alpha_production_rate"] == ("GOOD", None)
    expired_quality = SR.field_quality_map(compiled, expired, qualities)
    assert expired_quality["source_alpha_production_rate"][0] == "BAD"
    assert expired_quality["source_alpha_production_rate"][1] == SM.REASON_AGE
    for evaluation, verdicts, expected in ((expired, expired_quality, "bad"), (passed, field_quality, "good")):
        message = E.body_message("model", evaluation.text, NOW, evaluation.errors, field_quality=verdicts)
        fields = {item["path"]: item for item in message["fields"]}
        assert message["body"] == evaluation.text
        assert fields["total_power"]["quality"] == expected
        assert fields["source_alpha_production_rate"]["quality"] == expected
        assert fields["coverage"]["quality"] == "good"
        assert fields["total_power"].get("reason") == (SM.REASON_AGE if expected == "bad" else None)


def test_strict_origin_issues_requires_confirmed_replica_membership(monkeypatch) -> None:
    async def fake_safe_all(_session, _sql, _params):
        return [
            {"signal_id": UUID(IDS[0]), "origin_installation_id": UUID(ORIGIN_A), "signal_status": "ACTIVE", "accessible": True, "enrollment_state": "CONFIRMED"},
            {"signal_id": UUID(IDS[2]), "origin_installation_id": UUID(ORIGIN_A), "signal_status": "ACTIVE", "accessible": True, "enrollment_state": "CONFIRMED"},
            {"signal_id": UUID(IDS[1]), "origin_installation_id": UUID(ORIGIN_B), "signal_status": "ACTIVE", "accessible": True, "enrollment_state": "CONFIRMED"},
            {"signal_id": UUID(IDS[3]), "origin_installation_id": UUID(ORIGIN_B), "signal_status": "ACTIVE", "accessible": True, "enrollment_state": "CONFIRMED"},
        ]

    monkeypatch.setattr(A, "_safe_all", fake_safe_all)
    monkeypatch.setattr(A, "replica_grants", AsyncMock(return_value={UUID(sid): True for sid in IDS}))
    assert asyncio.run(A.strict_origin_issues(None, uuid4(), strict_config())) == []

    local = strict_config(
        factories=[
            {**strict_config()["factories"][0], "production_rate_signal_id": str(uuid4())},
            strict_config()["factories"][1],
        ]
    )
    issues = asyncio.run(A.strict_origin_issues(None, uuid4(), local))
    assert any(item["code"] == "STRICT_LOCAL_ORIGIN_SOURCE" for item in issues)

    mismatch = strict_config(
        factories=[
            {**strict_config()["factories"][0], "production_rate_signal_id": IDS[1]},
            strict_config()["factories"][1],
        ]
    )
    issues = asyncio.run(A.strict_origin_issues(None, uuid4(), mismatch))
    assert any(item["code"] == "STRICT_ORIGIN_MISMATCH" for item in issues)

    async def unconfirmed(_session, _sql, _params):
        rows = await fake_safe_all(_session, _sql, _params)
        return [{**row, "enrollment_state": "REGISTERED"} for row in rows]

    monkeypatch.setattr(A, "_safe_all", unconfirmed)
    issues = asyncio.run(A.strict_origin_issues(None, uuid4(), strict_config()))
    assert any(item["code"] == "STRICT_ORIGIN_UNCONFIRMED" for item in issues)


def _origin_fixture(count: int):
    origins, fields, samples = [], [], {}
    for index in range(1, count + 1):
        oid = str(uuid4())
        config = {"key": f"source_{index}", "origin_installation_id": oid}
        for role, unit, value in (("production_rate", "units/h", index), ("power", "kW", index * 3)):
            sid = str(uuid4())
            config[f"{role}_signal_id"] = sid
            fields.append({"type": "field", "mode": "mapping", "value_type": "float", "ref": {"signal_id": sid},
                           "key": f"source_{index}_{role}"})
            samples[sid] = SM.StrictReading(key=sid, value=value, unit=unit, quality="GOOD", observed_at=FRESH,
                                           origin_installation_id=oid, origin_confirmed=True)
        origins.append(config)
    return {"version": 2, "root": {"type": "object", "children": fields},
            "strict": strict_config(factories=origins)}, samples


@pytest.mark.parametrize("count", [2, 3, 5, 16])
def test_strict_origin_count_and_final_source_loss(count, monkeypatch):
    raw, values = _origin_fixture(count)
    spec, issues = B.normalize_spec(raw)
    assert not issues
    compiled = B.compile_spec(spec)
    assert compiled.signal_ids == set(values)
    rows = [{"signal_id": UUID(sid), "origin_installation_id": UUID(value.origin_installation_id),
             "signal_status": "ACTIVE", "accessible": True, "enrollment_state": "CONFIRMED"}
            for sid, value in values.items()]
    lookup = AsyncMock(return_value=rows)
    grants = AsyncMock(return_value={row["signal_id"]: True for row in rows})
    monkeypatch.setattr(A, "_safe_all", lookup)
    monkeypatch.setattr(A, "replica_grants", grants)
    assert asyncio.run(A.strict_origin_issues(None, uuid4(), spec["strict"])) == []
    lookup.assert_awaited_once()
    grants.assert_awaited_once()

    good = E.evaluate_strict_model(compiled, values, NOW).body
    expected = sum(range(1, count + 1))
    assert good["total_production_rate"] == expected
    assert good["total_power"] == 3 * expected
    assert good["specific_energy_rate"] == 3
    assert good["coverage"] == f"{count}/{count}"
    assert len(good["inputs"]) == 2 * count
    last = spec["strict"]["factories"][-1]
    del values[last["power_signal_id"]]
    partial = E.evaluate_strict_model(compiled, values, NOW).body
    assert partial["coverage"] == f"{count-1}/{count}"
    assert partial["status"] == SM.STRICT_STATUS_INCOMPLETE
    assert partial[f"source_{count}_power"] is None
    assert partial[f"source_{count}_production_rate"] is None
    assert partial["source_1_power"] == 3
    assert all(partial[key] is None for key in ("total_power", "total_production_rate", "specific_energy_rate", "source_timestamp"))


def test_origin_limit_duplicate_and_single_source_model():
    raw, _ = _origin_fixture(17)
    assert {i["code"] for i in B.normalize_spec(raw)[1]} == {"STRICT_ORIGIN_LIMIT"}
    lookup = asyncio.run(A.strict_origin_issues(None, uuid4(), raw["strict"]))
    assert lookup[0]["code"] == "STRICT_ORIGIN_LIMIT"

    raw, _ = _origin_fixture(5)
    origins = raw["strict"]["factories"]
    origins[-1]["origin_installation_id"] = origins[0]["origin_installation_id"].upper()
    origins[-1]["power_signal_id"] = origins[-1]["production_rate_signal_id"]
    assert {i["code"] for i in B.normalize_spec(raw)[1]} == {"STRICT_DUPLICATE_ORIGIN", "STRICT_DUPLICATE_SOURCE"}

    raw, samples = _origin_fixture(1)
    assert {i["code"] for i in B.normalize_spec(raw)[1]} == {"STRICT_TWO_ORIGINS"}
    del raw["strict"]
    raw["root"]["children"].pop()
    spec, issues = B.normalize_spec(raw)
    assert not issues
    compiled = B.compile_spec(spec)
    assert compiled.strict is None
    sid = next(iter(samples))
    assert compiled.signal_ids == {sid}
    single = B.evaluate_detailed(compiled, {sid: R.Sample(3.5, source_time=FRESH)}, now=NOW)
    assert not single.errors and single.body == {"source_1_production_rate": 3.5}


def test_new_strict_prefix_cannot_shadow_the_aggregate():
    raw, _ = _origin_fixture(3)
    raw["strict"]["factories"][-1]["key"] = "total"
    assert B.compile_spec(raw).strict == raw["strict"]
    _, issues = B.resolve_spec(raw, R.Catalog([]))
    assert any(issue["code"] == "STRICT_KEY_OUTPUT_CONFLICT" and
               issue["path"] == "/strict/factories/2/key" for issue in issues)
