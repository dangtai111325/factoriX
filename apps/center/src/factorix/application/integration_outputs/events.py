"""Durable event routes: explicit owner rules/templates, stable IDs and no operator notes or report files."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.modules.common import fetch_all, fetch_one
from factorix.platform.errors import AppError
from factorix.platform.security import encrypt_secret
from factorix.platform.settings import get_settings

from .transport import MAX_BODY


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
    value: bool | int | float | str | None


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


def _unavailable() -> AppError:
    return AppError(409, "OUTPUT_SCOPE_CHANGED", "The event destination or owner authorization is unavailable.")


async def available_triggers(session: AsyncSession) -> list[str]:
    row = await fetch_one(
        session,
        """
        SELECT EXISTS (
            SELECT 1 FROM pg_attribute WHERE attrelid='integration_deliveries'::regclass
              AND attname='event_sequence' AND NOT attisdropped
        ) AND to_regclass('alarm_rules') IS NOT NULL AS alarms,
        to_regclass('report_templates') IS NOT NULL AND to_regclass('report_runs') IS NOT NULL AS reports
    """,
        {},
    )
    kinds = ["periodic", "change"]
    if row["alarms"]:
        kinds.append("alarm")
        if row["reports"]:
            kinds.append("report")
    return kinds


async def validate_scope(session: AsyncSession, tenant: UUID, installation: UUID, trigger: str, scope: dict) -> None:
    if trigger not in await available_triggers(session):
        raise _unavailable()
    if trigger == "alarm":
        rows = await fetch_all(
            session,
            """
            SELECT id FROM alarm_rules WHERE tenant_id=:tenant AND origin_id=:installation AND id=ANY(:ids)
        """,
            {"tenant": tenant, "installation": installation, "ids": [UUID(item) for item in scope["rule_ids"]]},
        )
        count = len(scope["rule_ids"])
    else:
        rows = await fetch_all(
            session,
            """
            SELECT id FROM report_templates WHERE tenant_id=:tenant AND id=ANY(:ids)
        """,
            {"tenant": tenant, "ids": [UUID(item) for item in scope["report_ids"]]},
        )
        count = len(scope["report_ids"])
    if len(rows) != count:
        raise _unavailable()


async def _enqueue(
    session: AsyncSession,
    tenant: UUID,
    destinations: list[UUID],
    trigger: str,
    source_id: UUID,
    event_id: UUID,
    envelope: dict,
    sequence: int | None,
) -> int:
    if not destinations:
        return 0
    outputs = await fetch_all(
        session,
        """
        SELECT id,installation_id,revision FROM integration_outputs
         WHERE tenant_id=:tenant AND id=ANY(:ids) AND trigger=:trigger AND state IN ('ACTIVE','PAUSED')
           AND (scope_json->CAST(:source_kind AS text)) ? :source
         ORDER BY id FOR UPDATE
    """,
        {
            "tenant": tenant,
            "ids": destinations,
            "trigger": trigger,
            "source": str(source_id),
            "source_kind": "rule_ids" if trigger == "alarm" else "report_ids",
        },
    )
    inserted = 0
    for output in outputs:
        origin = str(output["installation_id"])
        if envelope.get("origin_id", origin) != origin:
            continue
        payload = {
            "schema_version": 1,
            "test": False,
            "replay": False,
            "origin_id": origin,
            "event_id": str(event_id),
            **envelope,
        }
        raw = json.dumps(payload, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
        if len(raw.encode()) > MAX_BODY:
            raise AppError(422, "OUTPUT_TOO_LARGE", "The event exceeds the delivery size limit.")
        row = await fetch_one(
            session,
            """
            INSERT INTO integration_deliveries(id,tenant_id,output_id,revision,event_id,envelope,event_sequence,
                test,status,next_attempt_at,expires_at)
            VALUES (:id,:tenant,:output,:revision,:event,:envelope,:sequence,false,'PENDING',now(),now()+interval '24 hours')
            ON CONFLICT (tenant_id,output_id,event_id) DO NOTHING RETURNING id
        """,
            {
                "id": uuid4(),
                "tenant": tenant,
                "output": output["id"],
                "revision": output["revision"],
                "event": event_id,
                "envelope": encrypt_secret(get_settings().data_key, raw),
                "sequence": sequence,
            },
        )
        inserted += int(row is not None)
    return inserted


async def enqueue_event(session: AsyncSession, tenant: UUID, destination_ids: list[UUID], event_envelope: dict) -> int:
    event = AlarmEvent.model_validate(event_envelope)
    return await _enqueue(
        session,
        tenant,
        destination_ids,
        "alarm",
        event.rule_id,
        event.event_id,
        event.model_dump(mode="json"),
        event.sequence,
    )


async def enqueue_report(session: AsyncSession, tenant: UUID, destination_ids: list[UUID], event: dict) -> int:
    report = ReportEvent.model_validate(event)
    payload = {"occurred_at": datetime.now(timezone.utc).isoformat(), **report.model_dump(mode="json")}
    return await _enqueue(session, tenant, destination_ids, "report", report.template_id, report.run_id, payload, None)


async def revalidate(session: AsyncSession, output: dict, payload: dict) -> None:
    """Recheck the committed owner record and route immediately before transmission or replay."""
    if payload.get("origin_id") != str(output["installation_id"]):
        raise _unavailable()
    params = {"tenant": output["tenant_id"], "installation": output["installation_id"], "output": output["id"]}
    if output["trigger"] == "alarm":
        if payload["rule_id"] not in output["scope_json"]["rule_ids"]:
            raise _unavailable()
        row = await fetch_one(
            session,
            """
            SELECT r.source_kind,r.source_id,p.role
              FROM alarm_rules r
              JOIN installation_profile p ON p.installation_id=r.origin_id
              JOIN alarm_transitions t ON t.tenant_id=r.tenant_id AND t.origin_id=r.origin_id
              JOIN alarm_incidents i ON i.id=t.incident_id AND i.rule_id=r.id AND NOT i.replica
              JOIN alarm_delivery_intents d ON d.tenant_id=t.tenant_id AND d.transition_id=t.id
              LEFT JOIN telemetry_generations g ON g.tenant_id=r.tenant_id
             WHERE r.tenant_id=:tenant AND r.origin_id=:installation AND r.id=:rule
               AND r.revision=:revision AND r.source_kind=:kind AND r.source_id=:source
               AND t.id=:event AND t.origin_epoch=:epoch AND t.origin_epoch=COALESCE(g.active_epoch,1)
               AND d.output_id=:output AND (r.spec->'destination_ids') ? CAST(:output AS text)
        """,
            {
                **params,
                "rule": UUID(payload["rule_id"]),
                "revision": payload["rule_revision"],
                "kind": payload["source_kind"],
                "source": UUID(payload["source_id"]),
                "event": UUID(payload["event_id"]),
                "epoch": payload["origin_epoch"],
            },
        )
        if row:
            from factorix.application.alarms.sources import catalog

            sources = await catalog(
                session,
                output["tenant_id"],
                output["installation_id"],
                row["role"],
                kind=row["source_kind"],
                source_id=row["source_id"],
                limit=1,
            )
            if sources:
                return
    else:
        if payload["template_id"] not in output["scope_json"]["report_ids"]:
            raise _unavailable()
        row = await fetch_one(
            session,
            """
            SELECT r.id FROM report_runs r JOIN report_templates t
              ON t.tenant_id=r.tenant_id AND t.id=r.template_id
             WHERE r.tenant_id=:tenant AND r.id=:run AND r.template_id=:template AND r.status=:status
               AND r.version=:version AND r.template_revision=t.revision
               AND CAST(:output AS uuid)=ANY(t.destination_ids) AND CAST(:output AS uuid)=ANY(r.destination_ids)
        """,
            {
                **params,
                "run": UUID(payload["run_id"]),
                "template": UUID(payload["template_id"]),
                "status": payload["status"],
                "version": payload["version"],
            },
        )
        if row:
            return
    raise _unavailable()
