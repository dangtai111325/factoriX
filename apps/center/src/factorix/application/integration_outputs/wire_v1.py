"""Outbound v1 JSON bodies. No destination settings, credentials or I/O."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from factorix.application.data_api.contracts_v1 import LatestValue, wire_value

MAX_BODY = 128 * 1024


class AlarmEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    type: Literal["alarm.transition"]
    event_id: UUID
    origin_id: UUID
    origin_epoch: int = Field(ge=1, strict=True)
    rule_id: UUID
    rule_revision: int = Field(ge=1, strict=True)
    incident_id: UUID
    sequence: int = Field(ge=1, strict=True)
    transition: Literal["ACTIVATE", "ACK", "CLEAR", "ADMIN_CLOSE"]
    occurred_at: AwareDatetime
    severity: Literal["INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"]
    quality: str = Field(max_length=32)
    source_kind: Literal["signal", "model_field", "connection", "edge", "system"]
    source_id: UUID
    # Match Latest on new messages. The journal and queued delivery bytes stay unchanged.
    value: Annotated[bool | int | float | str | None, BeforeValidator(wire_value)] = Field(
        description="Measurement. Integers outside the JavaScript safe range use decimal strings.",
    )


class ReportEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event: Literal["report.completed", "report.partial"]
    run_id: UUID
    template_id: UUID
    status: Literal["COMPLETED", "PARTIAL"]
    version: int = Field(ge=1, strict=True)

    @model_validator(mode="after")
    def status_matches(self):
        if self.event != "report." + self.status.lower():
            raise ValueError("Report notification does not match its status.")
        return self


class Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    schema_version: Literal[1]
    event_id: UUID
    origin_id: UUID
    occurred_at: AwareDatetime
    replay: bool


class Probe(Envelope):
    event: Literal["integration.test"]
    test: Literal[True]
    replay: Literal[False]


class Snapshot(Envelope):
    event: Literal["latest"]
    test: Literal[False]
    items: list[LatestValue] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def distinct_points(self):
        if len({point.point_id for point in self.items}) != len(self.items):
            raise ValueError("Duplicate point in snapshot.")
        return self


class Transition(AlarmEvent, Envelope):
    test: Literal[False]


class Notification(ReportEvent, Envelope):
    test: Literal[False]

    @model_validator(mode="after")
    def same_run(self):
        if self.event_id != self.run_id:
            raise ValueError("Report event ID must match the run ID.")
        return self


Message = Probe | Snapshot | Transition | Notification
