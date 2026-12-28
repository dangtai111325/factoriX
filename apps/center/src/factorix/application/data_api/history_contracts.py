"""Bounded, read-only signal event windows; each series owns its continuation."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BeforeValidator, Field, JsonValue, PlainSerializer, computed_field, model_validator

from factorix.application.data_api.contracts_v1 import Contract, Timestamp, Value, wire_value
from factorix.domain.quality import Quality
from factorix.modules.history_budget import MAX_BYTES as MAX_BYTES, MAX_ROWS, MAX_SERIES, MAX_WINDOW

MAX_LIMIT = 1000
Mode = Literal["operational", "recorded", "snapshot"]


def _point(value: object) -> str:
    if not isinstance(value, str) or len(value) != 36 or value != str(UUID(value)):
        raise ValueError("Expected a canonical point UUID.")
    return value


def _timestamp(value: object) -> object:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or "T" not in value or len(value) > 40:
        raise ValueError("Use an ISO 8601 timestamp with timezone.")
    return value


class SeriesInput(Contract):
    point_id: Annotated[str, BeforeValidator(_point)]
    mode: Mode
    cursor: str | None = Field(default=None, min_length=1, max_length=2048)


class HistoryQuery(Contract):
    start: Annotated[Timestamp, BeforeValidator(_timestamp)] = Field(alias="from")
    end: Annotated[Timestamp, BeforeValidator(_timestamp)] = Field(alias="to")
    mode: Mode
    limit: int = Field(default=200, ge=1, le=MAX_LIMIT)
    cursor: str | None = Field(default=None, min_length=1, max_length=2048)

    def request(self, point_id: str) -> HistoryRequest:
        return HistoryRequest.model_validate({
            "series": [{"point_id": point_id, "mode": self.mode, "cursor": self.cursor}],
            "from": self.start, "to": self.end, "limit": self.limit,
        })


class HistoryRequest(Contract):
    series: list[SeriesInput] = Field(min_length=1, max_length=MAX_SERIES)
    start: Annotated[Timestamp, BeforeValidator(_timestamp)] = Field(alias="from")
    end: Annotated[Timestamp, BeforeValidator(_timestamp)] = Field(alias="to")
    limit: int = Field(default=200, ge=1, le=MAX_LIMIT, strict=True)

    @model_validator(mode="after")
    def validate_bounds(self) -> Self:
        if not timedelta(0) < self.end - self.start <= MAX_WINDOW:
            raise ValueError("Expected a positive time range of at most 31 days.")
        if len(self.series) * self.limit > MAX_ROWS:
            raise ValueError("At most 5,000 samples per request.")
        if len({(s.point_id, s.mode) for s in self.series}) != len(self.series):
            raise ValueError("Each point and mode pair must be unique.")
        return self


class HistoryPoint(Contract):
    id: str = Field(min_length=1)
    timestamp: Timestamp
    source_time: Timestamp | None
    # Reports and aggregations consume these points in Python. Keep int64 values
    # numeric until JSON serialization, without guessing a type from text codes.
    value: Annotated[
        JsonValue,
        PlainSerializer(wire_value, return_type=JsonValue, when_used="json"),
        Field(description="JSON value. Integers outside the JavaScript safe integer range use decimal strings."),
    ]
    quality: Quality
    unit: str | None


class Gaps(Contract):
    gap_count: int | None
    longest_gap_ms: int | None
    max_silence_ms: int | None
    coverage_pct: float | None
    threshold_ms: int | None


class HistorySeries(Contract):
    point_id: str
    origin_id: str
    epoch: int
    mode: Mode
    fidelity: Literal["operational_full", "managed_recorded", "model_snapshots"]
    unit: str | None
    page_from: Timestamp
    page_to: Timestamp
    points: list[HistoryPoint]
    good_count: int
    gaps: Gaps
    next_cursor: str | None


class HistoryResponse(Contract):
    series: list[HistorySeries]


class AvailabilityMode(Contract):
    mode: Mode
    fidelity: Literal["operational_full", "managed_recorded", "model_snapshots"]
    first_sample: Timestamp | None
    last_sample: Timestamp | None


class HistoryAvailability(Contract):
    point_id: str
    origin_id: str
    epoch: int
    scanned_from: Timestamp
    scanned_to: Timestamp
    modes: list[AvailabilityMode]
    reason: Literal["NOT_REPLICATED", "PROVIDER_UNAVAILABLE", "UNSUPPORTED", "NO_SAMPLES"] | None


class AggregateRequest(HistoryRequest):
    method: Literal["min", "max", "sum", "avg", "count"]
    bucket_ms: int = Field(ge=1000, le=86_400_000, strict=True)
    limit: int = Field(default=MAX_LIMIT, ge=1, le=MAX_LIMIT, strict=True)

    @model_validator(mode="after")
    def validate_aggregate(self) -> Self:
        if any(item.cursor for item in self.series):
            raise ValueError("Aggregates require a complete window without cursors.")
        if (self.end - self.start) > timedelta(milliseconds=self.bucket_ms * (MAX_ROWS // len(self.series))):
            raise ValueError("At most 5,000 buckets per request.")
        return self


class AggregateBucket(Contract):
    start: Timestamp
    end: Timestamp
    value: Value
    quality: Quality
    status: Literal["VALID", "INCOMPLETE", "EMPTY"] = Field(
        description="VALID uses every observed sample. INCOMPLETE and EMPTY use zero and return a null value."
    )
    sample_count: int = Field(description="All observed samples, including bad quality and null values.")
    good_count: int = Field(
        description="GOOD, non-null samples. sample_count minus good_count counts ineligible observations."
    )
    gaps: Gaps


class AggregateSeries(Contract):
    point_id: str
    origin_id: str
    mode: Mode
    epoch: int
    unit: str | None
    buckets: list[AggregateBucket]


class AggregateResponse(Contract):
    method: Literal["min", "max", "sum", "avg", "count"]
    bucket_ms: int
    series: list[AggregateSeries]


class DetailedAggregateBucket(AggregateBucket):
    """Strict aggregation excludes the whole bucket when it cannot return a valid value."""

    @computed_field
    @property
    def used_count(self) -> int:
        """Observations that contributed to the returned aggregate."""
        return self.sample_count if self.status == "VALID" else 0

    @computed_field
    @property
    def excluded_count(self) -> int:
        """All observations omitted from the result, including good ones in incomplete buckets."""
        return self.sample_count - self.used_count

    @computed_field
    @property
    def ineligible_count(self) -> int:
        """Observations rejected by quality or a null value, before evaluating gaps."""
        return self.sample_count - self.good_count


class DetailedAggregateSeries(AggregateSeries):
    buckets: list[DetailedAggregateBucket]


class DetailedAggregateResponse(AggregateResponse):
    series: list[DetailedAggregateSeries]
