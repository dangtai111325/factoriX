"""Strict multi-Edge numeric KPI validation: boundaries, null/reason/coverage, fixture values."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from factorix.domain import strict_model as S

NOW = datetime(2026, 12, 18, 10, 0, 5, tzinfo=timezone.utc)
FRESH = NOW - timedelta(milliseconds=500)


def _reading(
    key: str,
    value: object,
    unit: str | None,
    observed_at: datetime | None = FRESH,
    *,
    quality: str | None = "GOOD",
    authorized: bool = True,
    active: bool = True,
) -> S.StrictReading:
    return S.StrictReading(
        key=key,
        value=value,
        quality=quality,
        unit=unit,
        observed_at=observed_at,
        authorized=authorized,
        active=active,
    )


def _factories(
    rate_values: tuple[object, object] = (125, 150),
    power_values: tuple[object, object] = (4500, 5200),
    *,
    rate_observeds: tuple[datetime | None, datetime | None] = (FRESH, FRESH),
    power_observeds: tuple[datetime | None, datetime | None] = (FRESH, FRESH),
) -> list[S.StrictFactory]:
    return [
        S.StrictFactory(
            "source_alpha",
            _reading("source_alpha_production_rate", rate_values[0], S.PRODUCTION_RATE_UNIT, rate_observeds[0]),
            _reading("source_alpha_power", power_values[0], "kW", power_observeds[0]),
        ),
        S.StrictFactory(
            "source_beta",
            _reading("source_beta_production_rate", rate_values[1], S.PRODUCTION_RATE_UNIT, rate_observeds[1]),
            _reading("source_beta_power", power_values[1], "kW", power_observeds[1]),
        ),
    ]


def _input(result: S.StrictSummaryResult, key: str) -> S.StrictInputStatus:
    return next(item for item in result.inputs if item.key == key)


def _assert_all_null(result: S.StrictSummaryResult, reason: str, coverage: str) -> None:
    assert result.status == S.STRICT_STATUS_INCOMPLETE
    assert result.reason == reason
    assert result.coverage == coverage
    assert result.total_production_rate.value is None
    assert result.total_power.value is None
    assert result.specific_energy_rate.value is None
    assert result.total_production_rate.reason == reason
    assert result.total_power.reason == reason
    assert result.specific_energy_rate.reason == reason


def test_fixture_valid_totals_and_full_precision_ratio() -> None:
    result = S.evaluate_strict_summary(_factories(), now=NOW)

    assert result.status == S.STRICT_STATUS_VALID
    assert result.reason is None
    assert result.evaluated_at == NOW
    assert result.coverage == "2/2"
    assert result.valid_factories == 2
    assert result.required_factories == 2
    assert all(item.valid and item.reason is None for item in result.inputs)

    assert result.total_production_rate.value == 275
    assert result.total_production_rate.unit == S.PRODUCTION_RATE_UNIT
    assert result.total_production_rate.status == S.STRICT_STATUS_VALID
    assert result.total_power.value == 9700
    assert result.total_power.unit == "kW"
    assert result.total_power.status == S.STRICT_STATUS_VALID
    # Full precision during calculation; rounding to 35.27 belongs to display only.
    assert result.specific_energy_rate.value == pytest.approx(9700 / 275)
    assert abs(result.specific_energy_rate.value - 35.27272727272727) < 1e-12
    assert result.specific_energy_rate.value != 35.27
    assert result.specific_energy_rate.unit == S.SPECIFIC_ENERGY_UNIT

    body = result.to_body()
    assert body["evaluated_at"] == "2026-12-18T10:00:05.000Z"
    assert body["coverage"] == "2/2"
    assert body["fields"]["total_production_rate"]["value"] == 275
    assert body["fields"]["total_power"]["value"] == 9700
    assert body["fields"]["specific_energy_rate"]["value"] == pytest.approx(35.27272727272727)


@pytest.mark.parametrize("age_ms", [4999, 5000])
def test_age_boundary_inclusive_5000_valid(age_ms: int) -> None:
    observed = NOW - timedelta(milliseconds=age_ms)
    factories = _factories(rate_observeds=(observed, observed), power_observeds=(observed, observed))
    result = S.evaluate_strict_summary(factories, now=NOW)
    assert result.status == S.STRICT_STATUS_VALID
    assert result.total_production_rate.value == 275


def test_age_5001_ms_is_stale_and_null() -> None:
    stale = NOW - timedelta(milliseconds=5001)
    fresh_enough = NOW - timedelta(milliseconds=5000)
    fresh_mid = NOW - timedelta(milliseconds=1000)
    # Alpha is 1 ms past the age limit; Beta stays within age and within 2 s skew.
    factories = _factories(rate_observeds=(stale, fresh_enough), power_observeds=(stale, fresh_mid))
    result = S.evaluate_strict_summary(factories, now=NOW)
    _assert_all_null(result, S.REASON_AGE, "1/2")
    assert _input(result, "source_alpha_production_rate").reason == S.REASON_AGE
    assert not _input(result, "source_alpha_production_rate").valid


@pytest.mark.parametrize("skew_ms", [1999, 2000])
def test_skew_boundary_inclusive_2000_valid(skew_ms: int) -> None:
    older = NOW - timedelta(milliseconds=skew_ms)
    factories = _factories(rate_observeds=(older, NOW), power_observeds=(older, NOW))
    result = S.evaluate_strict_summary(factories, now=NOW)
    assert result.status == S.STRICT_STATUS_VALID
    assert result.total_production_rate.value == 275


def test_skew_2001_ms_is_separate_from_stale() -> None:
    older = NOW - timedelta(milliseconds=2001)
    factories = _factories(rate_observeds=(older, NOW), power_observeds=(older, NOW))
    result = S.evaluate_strict_summary(factories, now=NOW)
    # Both ages are under 5000 ms; coverage stays 2/2 while skew makes the aggregate null.
    _assert_all_null(result, S.REASON_SKEW, "2/2")
    assert all(item.valid and item.reason is None for item in result.inputs)


def test_skew_25_seconds_is_not_good() -> None:
    now = datetime(2026, 12, 18, 10, 0, 5, tzinfo=timezone.utc)
    older = datetime(2026, 12, 18, 9, 59, 40, tzinfo=timezone.utc)
    factories = _factories(rate_observeds=(now, older), power_observeds=(now, older))
    result = S.evaluate_strict_summary(factories, now=now)
    assert result.status == S.STRICT_STATUS_INCOMPLETE
    assert result.reason == S.REASON_AGE
    assert result.coverage == "1/2"
    assert result.total_production_rate.value is None
    assert result.total_power.value is None
    assert result.specific_energy_rate.value is None


def test_clock_missing_incomparable_and_future() -> None:
    cases = [
        (None, S.REASON_CLOCK_MISSING),
        (datetime(2026, 12, 18, 10, 0, 4), S.REASON_CLOCK_INCOMPARABLE),  # naive clock
        (NOW + timedelta(milliseconds=1), S.REASON_CLOCK_FUTURE),
        ("2026-12-18T10:00:04Z", S.REASON_CLOCK_INCOMPARABLE),
    ]
    for observed, reason in cases:
        factories = _factories(rate_observeds=(observed, FRESH), power_observeds=(FRESH, FRESH))
        result = S.evaluate_strict_summary(factories, now=NOW)
        _assert_all_null(result, reason, "1/2")
        assert _input(result, "source_alpha_production_rate").reason == reason


@pytest.mark.parametrize("quality", ["UNCERTAIN", "BAD", "STALE", "DELAYED", "NO_DATA", None])
def test_rejected_quality_never_reuses_last_known_value(quality: str | None) -> None:
    factories = _factories()
    bad = factories[1].production_rate
    assert bad is not None
    factories[1] = S.StrictFactory("source_beta", _reading(bad.key, 150, S.PRODUCTION_RATE_UNIT, FRESH, quality=quality), factories[1].power)
    result = S.evaluate_strict_summary(factories, now=NOW)
    _assert_all_null(result, S.REASON_QUALITY, "1/2")
    assert _input(result, "source_beta_production_rate").reason == S.REASON_QUALITY


def test_unauthorized_source_is_rejected_without_leaking_field_status() -> None:
    factories = _factories()
    factories[1] = S.StrictFactory(
        "source_beta",
        _reading("source_beta_production_rate", 150, S.PRODUCTION_RATE_UNIT, FRESH, authorized=False),
        factories[1].power,
    )
    result = S.evaluate_strict_summary(factories, now=NOW)
    _assert_all_null(result, S.REASON_UNAUTHORIZED, "1/2")
    keys = {item.key for item in result.inputs}
    assert "source_beta_production_rate" not in keys
    assert "source_alpha_production_rate" in keys
    assert "source_beta_power" in keys


def test_inactive_source_is_rejected() -> None:
    factories = _factories()
    factories[0] = S.StrictFactory(
        "source_alpha",
        factories[0].production_rate,
        _reading("source_alpha_power", 4500, "kW", FRESH, active=False),
    )
    result = S.evaluate_strict_summary(factories, now=NOW)
    _assert_all_null(result, S.REASON_INACTIVE, "1/2")
    assert _input(result, "source_alpha_power").reason == S.REASON_INACTIVE


@pytest.mark.parametrize(
    "factory_index,field,value,unit",
    [
        (0, "production_rate", 125, "kg/h"),
        (0, "power", 4500, "W"),
        (1, "production_rate", 150, None),
        (1, "power", 5200, "kWh"),
    ],
)
def test_wrong_unit_is_rejected(factory_index: int, field: str, value: object, unit: str | None) -> None:
    factories = _factories()
    factory = factories[factory_index]
    key = f"{factory.key}_{field}"
    replacement = _reading(key, value, unit)
    if field == "production_rate":
        factories[factory_index] = S.StrictFactory(factory.key, replacement, factory.power)
    else:
        factories[factory_index] = S.StrictFactory(factory.key, factory.production_rate, replacement)
    result = S.evaluate_strict_summary(factories, now=NOW)
    _assert_all_null(result, S.REASON_UNIT, "1/2")
    assert _input(result, key).reason == S.REASON_UNIT


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf"), None, True, "125"])
def test_non_finite_or_non_numeric_value_is_rejected(value: object) -> None:
    factories = _factories(rate_values=(value, 150))
    result = S.evaluate_strict_summary(factories, now=NOW)
    _assert_all_null(result, S.REASON_VALUE, "1/2")
    assert _input(result, "source_alpha_production_rate").reason == S.REASON_VALUE


def test_coverage_null_and_recovery_transitions() -> None:
    def state(alpha: bool, beta: bool) -> list[S.StrictFactory]:
        factories = _factories()
        out: list[S.StrictFactory] = []
        for idx, (factory, active) in enumerate(zip(factories, (alpha, beta), strict=True)):
            if active:
                out.append(factory)
                continue
            prod = factory.production_rate
            power = factory.power
            assert prod is not None and power is not None
            old = NOW - timedelta(seconds=25)
            out.append(
                S.StrictFactory(
                    factory.key,
                    _reading(prod.key, prod.value, S.PRODUCTION_RATE_UNIT, old, quality="STALE"),
                    _reading(power.key, power.value, "kW", old, quality="STALE"),
                )
            )
        return out

    # Beta disconnected: only Alpha is complete; stale Beta values are never added.
    one = S.evaluate_strict_summary(state(True, False), now=NOW)
    _assert_all_null(one, S.REASON_QUALITY, "1/2")
    assert one.valid_factories == 1

    # Both disconnected: 0/2.
    zero = S.evaluate_strict_summary(state(False, False), now=NOW)
    _assert_all_null(zero, S.REASON_QUALITY, "0/2")
    assert zero.valid_factories == 0

    # Alpha recovered while Beta still disconnected: 1/2 again.
    recovered_one = S.evaluate_strict_summary(state(True, False), now=NOW)
    _assert_all_null(recovered_one, S.REASON_QUALITY, "1/2")

    # Both recovered: 2/2 and valid values.
    both = S.evaluate_strict_summary(state(True, True), now=NOW)
    assert both.status == S.STRICT_STATUS_VALID
    assert both.coverage == "2/2"
    assert both.total_production_rate.value == 275
    assert both.total_power.value == 9700
    assert both.specific_energy_rate.value == pytest.approx(9700 / 275)


@pytest.mark.parametrize(
    "rates,total_rate",
    [
        ((0, 0), 0),
        ((125, -125), 0),
        ((-25, 0), -25),
    ],
)
def test_zero_or_negative_denominator_nulls_only_ratio(
    rates: tuple[int, int], total_rate: int
) -> None:
    result = S.evaluate_strict_summary(_factories(rate_values=rates), now=NOW)

    assert result.status == S.STRICT_STATUS_INCOMPLETE
    assert result.reason == S.REASON_DENOMINATOR
    assert result.coverage == "2/2"
    assert result.total_production_rate.status == S.STRICT_STATUS_VALID
    assert result.total_production_rate.value == total_rate
    assert result.total_power.status == S.STRICT_STATUS_VALID
    assert result.total_power.value == 9700
    assert result.specific_energy_rate.status == S.STRICT_STATUS_INCOMPLETE
    assert result.specific_energy_rate.value is None
    assert result.specific_energy_rate.reason == S.REASON_DENOMINATOR
    assert result.to_body()["fields"]["specific_energy_rate"]["value"] is None


def test_empty_configuration_is_incomplete_not_zero() -> None:
    result = S.evaluate_strict_summary([], now=NOW)
    _assert_all_null(result, S.REASON_MISSING, "0/0")
    assert result.inputs == ()


def test_missing_required_reading_is_incomplete() -> None:
    factories = _factories()
    factories[1] = S.StrictFactory("source_beta", None, factories[1].power)
    result = S.evaluate_strict_summary(factories, now=NOW)
    _assert_all_null(result, S.REASON_MISSING, "1/2")
    assert _input(result, "source_beta.production_rate").reason == S.REASON_MISSING


def test_unchanged_readings_expire_on_later_tick() -> None:
    factories = _factories()  # observed at NOW - 500 ms
    at_boundary = S.evaluate_strict_summary(factories, now=NOW + timedelta(milliseconds=4500))
    assert at_boundary.status == S.STRICT_STATUS_VALID

    expired = S.evaluate_strict_summary(factories, now=NOW + timedelta(milliseconds=4501))
    _assert_all_null(expired, S.REASON_AGE, "0/2")


def test_naive_evaluation_clock_is_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        S.evaluate_strict_summary(_factories(), now=datetime(2026, 12, 18, 10, 0, 5))
