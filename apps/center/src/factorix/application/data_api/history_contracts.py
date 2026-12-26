"""Bounded, read-only signal event windows; each series owns its continuation."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BeforeValidator, Field, model_validator

from factorix.application.data_api.contracts_v1 import Contract, Timestamp, Value
from factorix.domain.quality import Quality

MAX_SERIES = 20
MAX_LIMIT = 1000
MAX_ROWS = 5000
MAX_WINDOW = timedelta(days=31)
MAX_BYTES = 1_048_576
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
    value: Value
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
    status: Literal["VALID", "INCOMPLETE", "EMPTY"]
    sample_count: int
    good_count: int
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
