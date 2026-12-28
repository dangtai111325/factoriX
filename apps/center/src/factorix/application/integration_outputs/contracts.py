"""Admin input and public-safe output projections. Application keys never serve as destination credentials."""

from __future__ import annotations

from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from factorix.application.data_api.contracts_v1 import Timestamp
from factorix.application.integration_access import Scope
from factorix.modules.protocols import validate_mqtt_topic

from .transport import parse_endpoint


class OutputInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    name: str = Field(min_length=1, max_length=160)
    kind: Literal["mqtt", "webhook"]
    endpoint: str = Field(min_length=1, max_length=512)
    topic: str | None = Field(default=None, max_length=255)
    username: str | None = Field(default=None, max_length=256, repr=False)
    password: SecretStr | None = Field(default=None, max_length=4096, repr=False)
    scope: dict
    point_ids: list[UUID] = Field(max_length=50)
    trigger: Literal["periodic", "change", "alarm", "report"]
    interval_ms: int = Field(ge=1000, le=3600000, strict=True)
    qos: int | None = Field(default=None, ge=0, le=1, strict=True, description="MQTT only. Defaults to 1.")
    deadband: float | None = Field(default=None, gt=0, strict=True, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_input(self) -> Self:
        if not self.name.strip() or not self.name.isprintable() or len(set(self.point_ids)) != len(self.point_ids):
            raise ValueError("Use a name and distinct point identifiers.")
        if self.deadband is not None and self.trigger != "change":
            raise ValueError("A deadband requires an on-change output.")
        if self.kind == "mqtt":
            if self.qos == 0 and self.trigger not in {"periodic", "change"}:
                raise ValueError("Alarm and report deliveries require MQTT QoS 1.")
            if (
                not self.topic
                or validate_mqtt_topic(self.topic)
                or any(c in self.topic for c in "+#")
                or not self.topic.isprintable()
            ):
                raise ValueError("Use a concrete MQTT topic without wildcards.")
            if bool(self.username) != bool(self.password and self.password.get_secret_value()):
                raise ValueError("Provide both broker credentials or neither.")
        elif self.qos is not None:
            raise ValueError("QoS applies to MQTT only.")
        elif any(item is not None for item in (self.topic, self.username, self.password)):
            raise ValueError("Webhook uses its own signing secret.")
        return self

    def validated_scope(self, installation_id: UUID) -> Scope | dict:
        from factorix.platform.errors import AppError

        parse_endpoint(self.kind, self.endpoint)
        if self.kind == "mqtt" and not self.topic.startswith(f"factorix/{installation_id}/"):
            raise AppError(422, "INVALID_OUTPUT_TOPIC", "Use the dedicated installation output namespace.")
        if self.trigger in {"alarm", "report"}:
            field = "rule_ids" if self.trigger == "alarm" else "report_ids"
            ids = self.scope.get(field)
            if (
                self.point_ids
                or set(self.scope) != {field}
                or not isinstance(ids, list)
                or not 1 <= len(ids) <= 50
                or any(not isinstance(item, str) for item in ids)
            ):
                raise AppError(422, "INVALID_OUTPUT_SCOPE", "Choose explicit event sources without point IDs.")
            try:
                normalized = [str(UUID(item)) for item in ids]
            except ValueError:
                raise AppError(422, "INVALID_OUTPUT_SCOPE", "Invalid event source identifier.") from None
            if len(set(normalized)) != len(ids):
                raise AppError(422, "INVALID_OUTPUT_SCOPE", "Choose each event source only once.")
            return {field: normalized}
        if not self.point_ids:
            raise AppError(422, "INVALID_OUTPUT_SCOPE", "Choose at least one point.")
        scope = Scope.from_dict(self.scope)
        scope.validate_for(installation_id)
        if scope.permissions != {"values.read"} or any(
            g.source_kind not in {"signal", "model_field"} for g in scope.grants
        ):
            raise AppError(422, "INVALID_OUTPUT_SCOPE", "Choose explicit points with values.read.")
        return scope


class RotateSecret(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1, strict=True)


class OutputState(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: Literal["ACTIVE", "PAUSED", "REVOKED"]
    revision: int = Field(ge=1, strict=True)


class Output(BaseModel):
    id: UUID
    name: str
    kind: Literal["mqtt", "webhook"]
    endpoint: str
    topic: str | None
    scope: dict
    point_ids: list[UUID]
    trigger: Literal["periodic", "change", "alarm", "report"]
    interval_ms: int
    qos: Literal[0, 1] | None
    deadband: float | None
    revision: int
    state: Literal["DRAFT", "ACTIVE", "PAUSED", "REVOKED"]
    created_at: Timestamp
    updated_at: Timestamp
    last_success_at: Timestamp | None
    last_error: str | None
    pending: int
    failed: int
    # Derived from retained delivery metadata, excluding tests and manual replays.
    live_pending: int = 0
    live_failed: int = 0
    last_live_success_at: Timestamp | None = None
    last_live_failure_at: Timestamp | None = None
    next_read_at: Timestamp | None = None


class Attempt(BaseModel):
    id: UUID
    started_at: Timestamp
    finished_at: Timestamp | None
    status: str
    reason: str | None
    http_status: int | None
    payload_bytes: int


class Delivery(BaseModel):
    id: UUID
    event_id: UUID
    output_id: UUID
    revision: int
    expires_at: Timestamp
    attempt_history: list[Attempt] = Field(default_factory=list)
    status: Literal["PENDING", "SENDING", "SUCCESS", "FAILED", "CANCELLED"]
    created_at: Timestamp
    updated_at: Timestamp
    next_attempt_at: Timestamp | None
    attempts: int
    last_error: str | None
    test: bool
    replay: bool
    # Presence alone never authorizes replay. No encrypted body is returned.
    body_retained: bool | None = None
