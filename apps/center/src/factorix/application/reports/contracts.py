"""Closed, size-bounded report input contracts. A template cannot supply SQL or file paths."""

from __future__ import annotations
from datetime import date, timedelta
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator


def zone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("Choose an IANA timezone") from exc
    return value


Timezone = Annotated[str, Field(min_length=1, max_length=80), AfterValidator(zone)]
LocalTime = Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]
Label = Annotated[str, Field(min_length=1, max_length=160)]
Identifiers = Annotated[list[UUID], Field(max_length=50)]
SourceKind = Literal["signal", "model_field", "alarm_journal", "operational_metric"]
TemplateKind = Literal[
    "blank", "production", "energy", "equipment_downtime", "alarm_event", "data_quality_connectivity", "integration"
]
MAX_BLOCKS = 32
MAX_SOURCES = 32
MAX_DAYS = 92
PREVIEW_ROWS = 100


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)

    def payload(self):
        return self.model_dump(mode="json", by_alias=True)


class Revision(Input):
    expected_revision: int = Field(strict=True, ge=1)


class Period(Input):
    start: AwareDatetime = Field(alias="from")
    end: AwareDatetime = Field(alias="to")
    timezone: Timezone

    @model_validator(mode="after")
    def ordered(self):
        if not timedelta(0) < self.end - self.start <= timedelta(days=MAX_DAYS):
            raise ValueError("Invalid historical period")
        return self


class Scope(Input):
    origin_ids: Identifiers = []
    factory_ids: Identifiers = []
    area_ids: Identifiers = []
    line_ids: Identifiers = []
    equipment_ids: Identifiers = []
    model_ids: Identifiers = []

    def narrow(self, override):
        if override is None:
            return self
        selected = {}
        for key in type(self).model_fields:
            fixed = getattr(self, key)
            requested = getattr(override, key)
            if fixed and not set(requested) <= set(fixed):
                raise ValueError("Requested selection exceeds fixed scope")
            selected[key] = requested or fixed
        return Scope(**selected)


class Binding(Input):
    source_id: UUID
    kind: SourceKind
    origin_id: UUID
    schema_revision: int | None = None
    mode: Literal["operational", "recorded", "snapshot"] | None = None
    unit: str | None = Field(default=None, max_length=120)
    quality_policy: Literal["valid_only", "include_uncertain"] = "valid_only"
    method: Literal[
        "min",
        "max",
        "sample_mean",
        "time_mean",
        "integral",
        "counter_delta",
        "batch_sum",
        "state_duration",
        "alarm_summary",
        "metric_summary",
        "quality_summary",
    ]
    interpolation: Literal["none", "step", "linear"] = "none"
    max_gap_ms: int | None = Field(default=None, gt=0, le=86400000)
    reset_policy: Literal["none", "declared_reset", "declared_rollover"] = "none"
    rollover_value: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def compatible(self):
        if self.reset_policy == "declared_rollover" and self.rollover_value is None:
            raise ValueError("A rollover modulus is required")
        if self.kind in ("alarm_journal", "operational_metric"):
            if self.mode or self.method != ("alarm_summary" if self.kind == "alarm_journal" else "metric_summary"):
                raise ValueError("Choose a matching summary")
        elif not self.mode or self.method in ("alarm_summary", "metric_summary"):
            raise ValueError("Choose an available history mode")
        return self


class Block(Input):
    id: UUID
    title: Label


class Header(Block):
    kind: Literal["header"]
    company: str = Field(max_length=160)
    logo_id: UUID | None = None


class Text(Block):
    kind: Literal["text"]
    text: str = Field(max_length=4096)


class Sources(Block):
    bindings: list[Binding] = Field(min_length=1, max_length=MAX_SOURCES)


class Numeric(Sources):
    decimals: int = Field(ge=0, le=8, strict=True)


class Kpi(Numeric):
    kind: Literal["kpi"]
    calculation: Literal["value", "ratio"]

    @model_validator(mode="after")
    def ratio(self):
        if self.calculation == "ratio":
            if len(self.bindings) % 2:
                raise ValueError("Choose complete numerator and denominator pairs")
            if len(self.bindings) > 2 and len({b.source_id for b in self.bindings}) != len(self.bindings):
                raise ValueError("Do not count the same source twice in a combined ratio")
        return self


class Chart(Numeric):
    kind: Literal["trend", "bar"]


class Table(Numeric):
    kind: Literal["table"]
    sort: Literal["time_asc", "time_desc"]


class AlarmTable(Sources):
    kind: Literal["alarm_table"]
    severity: list[Literal["INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"]] = Field(max_length=5)


class Footer(Block):
    kind: Literal["footer"]
    show_revision: bool
    show_page: bool


Content = Annotated[Header | Text | Kpi | Chart | Table | AlarmTable | Footer, Field(discriminator="kind")]


class Template(Input):
    name: Label
    description: str = Field(default="", max_length=1024)
    template_kind: TemplateKind
    scope: Scope
    timezone: Timezone
    shift_id: UUID | None = None
    destination_ids: Identifiers = []
    blocks: list[Content] = Field(min_length=1, max_length=MAX_BLOCKS)

    def bindings(self):
        return [b for block in self.blocks if isinstance(block, Sources) for b in block.bindings]

    @model_validator(mode="after")
    def unique(self):
        if len({b.id for b in self.blocks}) != len(self.blocks) or len(self.bindings()) > MAX_SOURCES:
            raise ValueError("Use distinct block IDs and respect the source limit")
        if len(set(self.destination_ids)) != len(self.destination_ids):
            raise ValueError("Select each destination once")
        return self


class TemplateEdit(Template, Revision):
    pass


class Preview(Input):
    template: Template
    range: Period


class Generate(Revision):
    template_id: UUID
    range: Period
    scope: Scope | None = None


class ShiftPeriod(Input):
    name: Label
    start_local: LocalTime
    end_local: LocalTime


class Shift(Input):
    name: Label
    factory_id: UUID | None = None
    timezone: Timezone
    periods: list[ShiftPeriod] = Field(min_length=1, max_length=24)


class ShiftEdit(Shift, Revision):
    pass


class ShiftPreview(Input):
    shift: Shift
    date: date


class Schedule(Input):
    name: Label
    template_id: UUID
    frequency: Literal["manual", "daily", "weekly", "monthly", "shift"]
    timezone: Timezone
    local_time: LocalTime
    weekdays: list[Annotated[int, Field(ge=1, le=7, strict=True)]] = Field(max_length=7)
    month_day: int | None = Field(default=None, ge=1, le=31)
    shift_id: UUID | None = None
    grace_minutes: int = Field(ge=0, le=1440, strict=True)
    missed_policy: Literal["skip", "catch_up_one"]
    enabled: bool

    @model_validator(mode="after")
    def complete(self):
        if (
            (self.frequency == "weekly" and not self.weekdays)
            or (self.frequency == "monthly" and not self.month_day)
            or (self.frequency == "shift" and not self.shift_id)
        ):
            raise ValueError("Missing scheduling parameters")
        return self


class ScheduleEdit(Schedule, Revision):
    pass


class SchedulePreview(Input):
    schedule: Schedule
