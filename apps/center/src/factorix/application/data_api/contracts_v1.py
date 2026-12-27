"""External Data API v1 wire models. Resolve permissions before constructing a projection."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Generic, Literal, Self, TypeVar

from pydantic import (
    AfterValidator, AwareDatetime, BaseModel, BeforeValidator, ConfigDict,
    Field, JsonValue, model_validator,
)

from factorix.domain.quality import Freshness, Quality, ensure_utc
from factorix.domain.signal_state import SignalEvaluationResult
from factorix.domain.strict_model import StrictSummaryResult


Id = Annotated[str, Field(min_length=1)]
Timestamp = Annotated[AwareDatetime, AfterValidator(ensure_utc)]
HistoryMode = Literal["operational", "recorded", "snapshot", "reconstructed"]
FieldStatus = Literal["VALID", "INCOMPLETE"]
Item = TypeVar("Item")


def wire_value(value: object) -> object:
    """Retain JSON types, representing integers outside IEEE-754 safe range as decimal strings."""
    if type(value) is int and abs(value) > 2**53 - 1:
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("non-finite measurement")
    if isinstance(value, dict):
        return {key: wire_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [wire_value(item) for item in value]
    return value


Value = Annotated[
    JsonValue, BeforeValidator(wire_value),
    Field(description="JSON value. Integers outside the JavaScript safe integer range use decimal strings."),
]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class PointCapabilities(Contract):
    latest: bool
    history_modes: list[HistoryMode]
    history: bool

    @model_validator(mode="after")
    def validate_modes(self) -> Self:
        if self.history != bool(self.history_modes) or len(set(self.history_modes)) != len(self.history_modes):
            raise ValueError("history availability must match the distinct history modes")
        return self


@dataclass(frozen=True, slots=True)
class SourceIdentity:
    """Internal canonical key, independent of serving installation, mount, alias and labels."""

    tenant_id: str
    origin_id: str
    source_type: Literal["signal", "model_field"]
    source_id: str
    field_id: str | None


class PointMetadata(Contract):
    """Public ID is scoped to the serving installation. Source identity belongs to the origin."""

    id: Id
    origin_id: Id
    source_type: Literal["signal", "model_field"]
    source_id: Id
    field_id: Id | None = None
    code: str
    name: str
    description: str | None = None
    asset_id: Id | None = None
    data_type: str
    unit: str | None = None
    expected_interval_ms: int | None = Field(default=None, gt=0)
    schema_revision: int = Field(ge=0)
    capabilities: PointCapabilities

    def source_identity(self, tenant_id: str) -> SourceIdentity:
        if not tenant_id:
            raise ValueError("tenant_id is required")
        return SourceIdentity(tenant_id, self.origin_id, self.source_type, self.source_id, self.field_id)

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        if (self.source_type == "model_field") != (self.field_id is not None):
            raise ValueError("only model fields require an immutable field_id")
        return self


class LatestValue(Contract):
    point_id: Id
    origin_id: Id
    sample_id: Id | None = None
    epoch: int | None = Field(default=None, ge=0)
    version: int | None = Field(default=None, ge=0)
    evaluation_id: Id | None = None
    value: Value
    unit: str | None
    quality: Quality
    freshness: Freshness
    source_time: Timestamp | None = None
    acquired_at: Timestamp | None
    last_change_at: Timestamp | None = None
    committed_at: Timestamp | None = None
    served_at: Timestamp
    clock_error_ms: int | None = Field(default=None, ge=0)
    age_basis: Literal["acquired_at"] | None
    age_ms: int | None = Field(ge=0)
    usable: bool
    reason: str | None

    @classmethod
    def from_observation(
        cls, *, point_id: str, origin_id: str, value: JsonValue, unit: str | None,
        state: SignalEvaluationResult, acquired_at: datetime | None, served_at: datetime,
        clock_comparable: bool, source_time: datetime | None = None, last_change_at: datetime | None = None,
        committed_at: datetime | None = None, sample_id: str | None = None, epoch: int | None = None,
        version: int | None = None, evaluation_id: str | None = None,
    ) -> Self:
        """Use a canonical state evaluated at serving time with actual acquisition evidence."""
        served_at = ensure_utc(served_at)
        acquired_at = ensure_utc(acquired_at) if acquired_at is not None else None
        freshness = Freshness(state.freshness)
        reason = state.reason_code
        age_ms = None
        if acquired_at is not None and clock_comparable and acquired_at <= served_at:
            age_ms = (served_at - acquired_at) // timedelta(milliseconds=1)
            if freshness == Freshness.FRESH and age_ms > state.stale_after_ms:
                freshness = Freshness.STALE
                reason = "NO_FRESH_ACQUISITION"
        elif freshness != Freshness.NO_DATA:
            freshness = Freshness.UNKNOWN
            reason = "CLOCK_MISSING" if acquired_at is None else "CLOCK_INCOMPARABLE"
            if acquired_at is not None and clock_comparable:
                reason = "CLOCK_FUTURE"
        usable = (freshness == Freshness.FRESH and state.effective_status == "GOOD"
                  and state.source_quality == "GOOD" and value is not None)
        return cls(
            point_id=point_id, origin_id=origin_id, value=value, unit=unit, quality=state.source_quality,
            freshness=freshness, source_time=source_time, acquired_at=acquired_at, served_at=served_at,
            last_change_at=last_change_at, committed_at=committed_at, age_ms=age_ms,
            age_basis="acquired_at" if age_ms is not None else None,
            reason=reason, usable=usable, sample_id=sample_id, epoch=epoch, version=version,
            evaluation_id=evaluation_id,
        )


class LatestBatchRequest(Contract):
    point_ids: list[Id] = Field(min_length=1, max_length=200)


class AvailableItem(LatestValue):
    status: Literal["OK"]


class UnavailableItem(Contract):
    point_id: Id
    status: Literal["NOT_AVAILABLE"]


class LatestBatch(Contract):
    items: list[Annotated[AvailableItem | UnavailableItem, Field(discriminator="status")]]

    @classmethod
    def from_visible(cls, request: LatestBatchRequest, visible: Mapping[str, LatestValue]) -> Self:
        """Expand an already authorized, successfully resolved lookup in request order."""
        items = []
        for point_id in request.point_ids:
            sample = visible.get(point_id)
            if sample is None:
                items.append(UnavailableItem(point_id=point_id, status="NOT_AVAILABLE"))
            elif sample.point_id != point_id:
                raise ValueError("resolved sample has a different point_id")
            else:
                items.append(AvailableItem(status="OK", **sample.model_dump(exclude={"status"})))
        return cls(items=items)


class Page(Contract, Generic[Item]):
    items: list[Item]
    next_cursor: Id | None


class Coverage(Contract):
    available: int = Field(ge=0)
    required: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_coverage(self) -> Self:
        if self.available > self.required:
            raise ValueError("available sources exceed required sources")
        return self


class ModelLatest(Contract):
    model_id: Id
    revision: int = Field(ge=0)
    evaluation_id: Id
    evaluated_at: Timestamp
    status: FieldStatus
    coverage: Coverage
    data: dict[str, Value]
    field_status: dict[str, FieldStatus]
    reason: str | None

    @model_validator(mode="after")
    def validate_fields(self) -> Self:
        if self.data.keys() != self.field_status.keys():
            raise ValueError("field status and data keys must match")
        if any(self.data[key] is not None for key, status in self.field_status.items() if status == "INCOMPLETE"):
            raise ValueError("incomplete field requires a null value")
        return self

    @classmethod
    def from_strict(
        cls, result: StrictSummaryResult, *, model_id: str, revision: int, evaluation_id: str,
        field_names: Iterable[str],
    ) -> Self:
        """Project an authorized strict summary once, omitting input identities and unselected fields."""
        fields = result.to_body()["fields"]
        selected = {name: fields[name] for name in field_names}
        failed = next((field for field in selected.values() if field["status"] != "VALID"), None)
        reason = failed["reason"] if failed else None
        return cls(
            model_id=model_id, revision=revision, evaluation_id=evaluation_id, evaluated_at=result.evaluated_at,
            status="INCOMPLETE" if failed else "VALID",
            coverage=Coverage(available=result.valid_factories, required=result.required_factories),
            data={name: field["value"] for name, field in selected.items()},
            field_status={name: field["status"] for name, field in selected.items()},
            reason="MISSING_REQUIRED_SOURCE" if reason in {"MISSING", "UNAUTHORIZED"} else reason,
        )


class ErrorDetail(Contract):
    code: Id
    message: str
    field: str | None = None
    limit: int | None = Field(default=None, ge=0)
    retryable: bool


class ErrorResponse(Contract):
    error: ErrorDetail
    request_id: Id
