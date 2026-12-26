"""Alarm configuration and reproducible preview contracts."""

from __future__ import annotations

from math import isfinite
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, model_validator


SourceKind = Literal["signal", "model_field", "connection", "edge", "system"]
Condition = Literal[
    "HIGH",
    "HIGH_HIGH",
    "LOW",
    "LOW_LOW",
    "BOOLEAN",
    "STATE",
    "BAD_QUALITY",
    "STALE",
    "CONNECTION_LOST",
    "EDGE_OFFLINE",
    "MODEL_INVALID",
]
Severity = Literal["INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"]
Scalar = bool | int | float | str | None


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class RuleDraft(Contract):
    name: str = Field(min_length=1, max_length=160)
    source_kind: SourceKind
    source_id: UUID
    condition: Condition
    threshold: Scalar = None
    clear_threshold: float | None = None
    deadband: float | None = Field(default=None, ge=0)
    activation_delay_ms: int = Field(default=0, ge=0, le=86_400_000, strict=True)
    clear_delay_ms: int = Field(default=0, ge=0, le=86_400_000, strict=True)
    severity: Severity = "MEDIUM"
    group: str = Field(default="", max_length=100)
    group_mode: Literal["ALL", "HIGHEST"] = "ALL"
    enabled: StrictBool = False
    quality_policy: Literal["HOLD_UNKNOWN"] = "HOLD_UNKNOWN"
    destination_ids: list[UUID] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def compatible(self):
        if not self.name.strip() or not self.name.isprintable() or (self.group and not self.group.isprintable()):
            raise ValueError("Use a printable name and group")
        if len(set(self.destination_ids)) != len(self.destination_ids):
            raise ValueError("Choose each destination once")
        if self.condition in {"HIGH", "HIGH_HIGH", "LOW", "LOW_LOW"}:
            if type(self.threshold) not in {int, float} or not isfinite(self.threshold):
                raise ValueError("A finite numeric threshold is required")
            if self.clear_threshold is not None and self.deadband is not None:
                raise ValueError("Choose a clear threshold or deadband")
            high = self.condition.startswith("HIGH")
            if self.clear_threshold is not None and (
                (high and self.clear_threshold > self.threshold) or (not high and self.clear_threshold < self.threshold)
            ):
                raise ValueError("The clear threshold is on the wrong side")
        else:
            if self.deadband is not None or self.clear_threshold is not None:
                raise ValueError("Hysteresis requires a numeric condition")
            if self.condition == "BOOLEAN" and type(self.threshold) is not bool:
                raise ValueError("A boolean threshold is required")
            if self.condition == "STATE" and (
                not isinstance(self.threshold, str) or not 1 <= len(self.threshold) <= 128
            ):
                raise ValueError("A state string is required")
            if self.condition not in {"BOOLEAN", "STATE"} and self.threshold is not None:
                raise ValueError("Health conditions do not take a threshold")
        if self.condition == "EDGE_OFFLINE" and self.source_kind != "edge":
            raise ValueError("Choose an Edge")
        if self.condition == "CONNECTION_LOST" and self.source_kind != "connection":
            raise ValueError("Choose a connection")
        if self.condition == "MODEL_INVALID" and self.source_kind != "model_field":
            raise ValueError("Choose a model field")
        return self


class RuleEdit(RuleDraft):
    expected_revision: int = Field(ge=1, strict=True)
    change_reason: str | None = Field(default=None, min_length=1, max_length=300)


class Revision(Contract):
    expected_revision: int = Field(ge=1, strict=True)


class Acknowledge(Revision):
    note: str = Field(default="", max_length=500)


class Sample(Contract):
    at: AwareDatetime
    cause_id: UUID | None = None
    cause_label: str | None = Field(default=None,max_length=512)
    source_event_id: str | None = Field(default=None, max_length=256)
    source_at: AwareDatetime | None = None
    value: Scalar = None
    quality: Literal["GOOD", "UNCERTAIN", "BAD", "STALE", "UNKNOWN"] = "UNKNOWN"
    freshness: Literal["FRESH", "DELAYED", "STALE", "UNKNOWN", "NO_DATA"] = "UNKNOWN"


class Preview(Contract):
    rule: RuleDraft
    samples: list[Sample] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def ordered(self):
        if any(a.at >= b.at for a, b in zip(self.samples, self.samples[1:])):
            raise ValueError("Sample times must increase")
        return self
