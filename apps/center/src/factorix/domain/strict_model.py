"""Strict multi-Edge numeric KPI validation for Center summary models.

Pure domain helper: no framework, database or network imports. A caller supplies one
validated reading per required source from canonical Center state (quality, permission,
unit and verified acquisition time -- never Center frame receive time). Any source that
is missing, unauthorized, inactive, not GOOD, in the wrong unit, non-finite, lacks a
comparable clock, is older than 5000 ms or is skewed by more than 2000 ms makes the
aggregate values null with an explicit reason and factory coverage instead of reusing
stale last-known values.

ModelEngine strict evaluation
reads the canonical catalog/replica latest states and builds StrictFactory entries from
each required source, then calls evaluate_strict_summary once per 1-second tick and
stores its body/quality.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Sequence

from factorix.domain.quality import Quality, ensure_utc
from factorix.domain.rules import fmt_ts

# With one rate and one power value per origin, the generated OR expression
# has at most 32 operands, leaving room inside the 64-level rule depth budget.
# Keep in sync with the web editor's strict summary controls.
STRICT_MIN_ORIGINS = 2
STRICT_MAX_ORIGINS = 16
STRICT_MAX_AGE_MS = 5000
STRICT_MAX_SKEW_MS = 2000
STRICT_ACCEPTED_QUALITY = Quality.GOOD.value
STRICT_STATUS_VALID = "VALID"
STRICT_STATUS_INCOMPLETE = "INCOMPLETE"

REASON_MISSING = "MISSING"
REASON_UNAUTHORIZED = "UNAUTHORIZED"
REASON_INACTIVE = "INACTIVE"
REASON_QUALITY = "QUALITY_NOT_GOOD"
REASON_UNIT = "UNIT_MISMATCH"
REASON_VALUE = "INVALID_VALUE"
REASON_CLOCK_MISSING = "CLOCK_MISSING"
REASON_CLOCK_INCOMPARABLE = "CLOCK_INCOMPARABLE"
REASON_CLOCK_FUTURE = "CLOCK_FUTURE"
REASON_AGE = "AGE_EXCEEDED"
REASON_SKEW = "TIME_SKEW"
REASON_DENOMINATOR = "INVALID_DENOMINATOR"

# Defaults retained for callers of the original pure Python helper only.
# Persisted summaries must declare all units explicitly.
PRODUCTION_RATE_UNIT = "t/h"
POWER_UNIT = "kW"
SPECIFIC_ENERGY_UNIT = "kWh/t"

_MAX_AGE = timedelta(milliseconds=STRICT_MAX_AGE_MS)
_MAX_SKEW = timedelta(milliseconds=STRICT_MAX_SKEW_MS)


@dataclass(frozen=True, slots=True)
class StrictReading:
    """One required source reading from canonical Center state.

    ``observed_at`` is the verified acquisition timestamp used for age/skew checks;
    Center frame receive time is intentionally not part of this contract.
    """

    key: str
    value: Any = None
    quality: str | None = None
    unit: str | None = None
    observed_at: datetime | None = None
    authorized: bool = True
    active: bool = True
    origin_installation_id: str | None = None
    origin_confirmed: bool = False


@dataclass(frozen=True, slots=True)
class StrictInputStatus:
    key: str
    valid: bool
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class StrictKpiField:
    status: str
    value: float | int | None
    unit: str
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class StrictFactory:
    key: str
    production_rate: StrictReading | None = None
    power: StrictReading | None = None


@dataclass(frozen=True, slots=True)
class StrictSummaryResult:
    status: str
    reason: str | None
    evaluated_at: datetime
    coverage: str
    valid_factories: int
    required_factories: int
    inputs: tuple[StrictInputStatus, ...]
    total_production_rate: StrictKpiField
    total_power: StrictKpiField
    specific_energy_rate: StrictKpiField

    def to_body(self) -> dict[str, Any]:
        def field_body(item: StrictKpiField) -> dict[str, Any]:
            return {"status": item.status, "value": item.value, "unit": item.unit, "reason": item.reason}

        return {
            "status": self.status,
            "reason": self.reason,
            "evaluated_at": fmt_ts(self.evaluated_at),
            "coverage": self.coverage,
            "fields": {
                "total_production_rate": field_body(self.total_production_rate),
                "total_power": field_body(self.total_power),
                "specific_energy_rate": field_body(self.specific_energy_rate),
            },
            "inputs": [
                {"key": item.key, "valid": item.valid, "reason": item.reason}
                for item in self.inputs
            ],
        }


@dataclass(frozen=True, slots=True)
class _Checked:
    key: str
    visible: bool
    valid: bool
    reason: str | None
    value: Any = None
    observed_at: datetime | None = None


def _utc(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    try:
        return ensure_utc(value)
    except ValueError:
        return None


def _finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, ValueError):
        return False


def _check_reading(reading: StrictReading | None, fallback_key: str, *, expected_unit: str, now: datetime) -> _Checked:
    if reading is None:
        return _Checked(fallback_key, True, False, REASON_MISSING)
    key = reading.key or fallback_key
    if not reading.authorized:
        # Do not expose a field outside the caller's permissions, not even its status.
        return _Checked(key, False, False, REASON_UNAUTHORIZED)
    if not reading.active:
        return _Checked(key, True, False, REASON_INACTIVE)
    if str(reading.quality or "").strip().upper() != STRICT_ACCEPTED_QUALITY:
        return _Checked(key, True, False, REASON_QUALITY)
    # Exact unit match: domain.units.same_dimension would accept kW/W without conversion.
    if reading.unit != expected_unit:
        return _Checked(key, True, False, REASON_UNIT)
    value = reading.value
    if not _finite_number(value):
        return _Checked(key, True, False, REASON_VALUE)
    if reading.observed_at is None:
        return _Checked(key, True, False, REASON_CLOCK_MISSING)
    observed_at = _utc(reading.observed_at)
    if observed_at is None:
        return _Checked(key, True, False, REASON_CLOCK_INCOMPARABLE)
    if observed_at > now:
        return _Checked(key, True, False, REASON_CLOCK_FUTURE)
    if now - observed_at > _MAX_AGE:
        return _Checked(key, True, False, REASON_AGE)
    return _Checked(key, True, True, None, value, observed_at)


def _field(status: str, value: float | int | None, unit: str, reason: str | None) -> StrictKpiField:
    return StrictKpiField(status=status, value=value, unit=unit, reason=reason)


def evaluate_strict_summary(
    factories: Sequence[StrictFactory],
    *,
    now: datetime,
    production_unit: str = PRODUCTION_RATE_UNIT,
    power_unit: str = POWER_UNIT,
    ratio_unit: str = SPECIFIC_ENERGY_UNIT,
) -> StrictSummaryResult:
    """Evaluate the strict multi-Edge summary with one shared evaluation clock.

    Age and skew are inclusive (``<= 5000 ms`` and ``<= 2000 ms``). Any invalid required
    source yields null aggregate fields with its reason and ``valid/required`` factory
    coverage; a non-positive total production denominator nulls only the specific-energy
    ratio with ``INVALID_DENOMINATOR`` while valid totals remain available.
    """
    now_utc = _utc(now)
    if now_utc is None:
        raise ValueError("now must be a timezone-aware datetime")

    inputs: list[StrictInputStatus] = []
    first_reason: str | None = None
    valid_factories = 0
    production_values: list[float | int] = []
    power_values: list[float | int] = []
    observed_times: list[datetime] = []

    for factory in factories:
        prod = _check_reading(
            factory.production_rate,
            f"{factory.key}.production_rate",
            expected_unit=production_unit,
            now=now_utc,
        )
        power = _check_reading(
            factory.power,
            f"{factory.key}.power",
            expected_unit=power_unit,
            now=now_utc,
        )
        for check in (prod, power):
            if check.visible:
                inputs.append(StrictInputStatus(check.key, check.valid, check.reason))
            if not check.valid and first_reason is None:
                first_reason = check.reason
        if (
            prod.valid
            and power.valid
            and prod.value is not None
            and power.value is not None
            and prod.observed_at is not None
            and power.observed_at is not None
        ):
            valid_factories += 1
            production_values.append(prod.value)
            power_values.append(power.value)
            observed_times.extend((prod.observed_at, power.observed_at))

    required_factories = len(factories)
    coverage = f"{valid_factories}/{required_factories}"
    if required_factories == 0 and first_reason is None:
        first_reason = REASON_MISSING

    if first_reason is None and max(observed_times) - min(observed_times) > _MAX_SKEW:
        first_reason = REASON_SKEW

    if first_reason is not None:
        return StrictSummaryResult(
            status=STRICT_STATUS_INCOMPLETE,
            reason=first_reason,
            evaluated_at=now_utc,
            coverage=coverage,
            valid_factories=valid_factories,
            required_factories=required_factories,
            inputs=tuple(inputs),
            total_production_rate=_field(STRICT_STATUS_INCOMPLETE, None, production_unit, first_reason),
            total_power=_field(STRICT_STATUS_INCOMPLETE, None, power_unit, first_reason),
            specific_energy_rate=_field(STRICT_STATUS_INCOMPLETE, None, ratio_unit, first_reason),
        )

    production_total = sum(production_values)
    power_total = sum(power_values)
    if not (_finite_number(production_total) and _finite_number(power_total)):
        return StrictSummaryResult(
            status=STRICT_STATUS_INCOMPLETE,
            reason=REASON_VALUE,
            evaluated_at=now_utc,
            coverage=coverage,
            valid_factories=valid_factories,
            required_factories=required_factories,
            inputs=tuple(inputs),
            total_production_rate=_field(STRICT_STATUS_INCOMPLETE, None, production_unit, REASON_VALUE),
            total_power=_field(STRICT_STATUS_INCOMPLETE, None, power_unit, REASON_VALUE),
            specific_energy_rate=_field(STRICT_STATUS_INCOMPLETE, None, ratio_unit, REASON_VALUE),
        )

    production_field = _field(STRICT_STATUS_VALID, production_total, production_unit, None)
    power_field = _field(STRICT_STATUS_VALID, power_total, power_unit, None)
    if float(production_total) > 0:
        try:
            ratio_value = power_total / production_total
        except (OverflowError, ZeroDivisionError):
            ratio_value = None
        if ratio_value is not None and _finite_number(ratio_value):
            ratio_field = _field(STRICT_STATUS_VALID, ratio_value, ratio_unit, None)
        else:
            ratio_field = _field(STRICT_STATUS_INCOMPLETE, None, ratio_unit, REASON_VALUE)
    else:
        ratio_field = _field(STRICT_STATUS_INCOMPLETE, None, ratio_unit, REASON_DENOMINATOR)

    ratio_valid = ratio_field.status == STRICT_STATUS_VALID
    return StrictSummaryResult(
        status=STRICT_STATUS_VALID if ratio_valid else STRICT_STATUS_INCOMPLETE,
        reason=None if ratio_valid else ratio_field.reason,
        evaluated_at=now_utc,
        coverage=coverage,
        valid_factories=valid_factories,
        required_factories=required_factories,
        inputs=tuple(inputs),
        total_production_rate=production_field,
        total_power=power_field,
        specific_energy_rate=ratio_field,
    )
