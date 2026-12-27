"""Transactional administration and independent output authorization."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from uuid import UUID, uuid4

from paho.mqtt.client import topic_matches_sub
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.data_api.contracts_v1 import LatestBatchRequest
from factorix.application.data_api.model_reader import ModelReader
from factorix.application.data_api.points import PointReader
from factorix.application.data_api.signal_reader import SignalReader
from factorix.application.integration_access import Application, Scope
from factorix.modules.common import execute, fetch_all, fetch_one, jsonb
from factorix.platform.errors import AppError
from factorix.platform.security import decrypt_secret, encrypt_secret, new_token
from factorix.platform.settings import get_settings

from . import events
from .contracts import Delivery, Output, OutputInput, OutputState
from .transport import MAX_BODY, parse_endpoint, resolve

_FIELDS = """
o.id,o.name,o.kind,o.endpoint,o.topic,o.scope_json AS scope,o.point_ids,o.trigger,o.interval_ms,o.qos,o.deadband,
o.state,o.revision,o.created_at,o.updated_at,o.last_success_at,o.last_error,
CASE WHEN o.state='ACTIVE' AND o.trigger IN ('periodic','change') THEN o.next_read_at END AS next_read_at,
stats.pending,stats.failed,stats.live_pending,stats.live_failed,stats.last_live_success_at,stats.last_live_failure_at
FROM integration_outputs o
CROSS JOIN LATERAL (
    SELECT count(*) FILTER (WHERE d.status IN ('PENDING','SENDING')) AS pending,
           count(*) FILTER (WHERE d.status='FAILED') AS failed,
           count(*) FILTER (WHERE NOT d.test AND NOT d.replay AND d.status IN ('PENDING','SENDING')) AS live_pending,
           count(*) FILTER (WHERE NOT d.test AND NOT d.replay AND d.status='FAILED'
                              AND d.updated_at>=now()-interval '7 days') AS live_failed,
           max(d.updated_at) FILTER (WHERE NOT d.test AND NOT d.replay AND d.status='SUCCESS'
                              AND d.updated_at>=now()-interval '7 days') AS last_live_success_at,
           max(d.updated_at) FILTER (WHERE NOT d.test AND NOT d.replay AND d.status='FAILED'
                              AND d.updated_at>=now()-interval '7 days') AS last_live_failure_at
      FROM integration_deliveries d
     WHERE d.tenant_id=o.tenant_id AND d.output_id=o.id AND d.status IN ('PENDING','SENDING','FAILED','SUCCESS')
) stats
"""
_DELIVERY = (
    "id,event_id,output_id,revision,expires_at,status,created_at,updated_at,next_attempt_at,"
    "attempts,last_error,test,replay,(envelope IS NOT NULL) AS body_retained"
)


def _conflict() -> AppError:
    return AppError(409, "OUTPUT_CONFLICT", "The output changed. Refresh before retrying.")


def _missing() -> AppError:
    return AppError(404, "NOT_AVAILABLE", "The requested output is unavailable.")


async def check_topic(session: AsyncSession, tenant_id: UUID, topic: str) -> None:
    """Reserve the output namespace even when an input broker is reachable by several DNS aliases."""
    filters = await fetch_all(
        session,
        """
        SELECT config_json->>'topic_filter' AS topic FROM connections
         WHERE tenant_id=:tenant AND protocol='mqtt' AND status='ACTIVE'
        UNION
        SELECT jsonb_array_elements_text(config_json->'topics') AS topic FROM connections
         WHERE tenant_id=:tenant AND protocol='mqtt' AND status='ACTIVE'
        UNION
        SELECT f.address_json->>'topic' AS topic FROM connections c
          JOIN acquisition_jobs j ON j.connection_id=c.id
          JOIN source_fields f ON f.acquisition_job_id=j.id
          JOIN signal_bindings b ON b.source_field_id=f.id AND b.valid_to IS NULL AND b.enabled
         WHERE c.tenant_id=:tenant AND c.protocol='mqtt' AND c.status='ACTIVE'
    """,
        {"tenant": tenant_id},
    )
    if any(row["topic"] and topic_matches_sub(row["topic"], topic) for row in filters):
        raise AppError(409, "OUTPUT_TOPIC_CONFLICT", "The topic overlaps an active MQTT input subscription.")


class OutputAccess:
    """A destination holds its own grants. No application key or human session authorizes delivery."""

    def __init__(self, session: AsyncSession, row: dict):
        self.session = session
        self.tenant_id = row["tenant_id"]
        self.installation_id = row["installation_id"]
        self.id = row["id"]
        self.revision = row["revision"]
        self.scope = Scope.from_dict(row["scope_json"])

    async def revalidate(self, principal):
        current = await fetch_one(
            self.session,
            """
            SELECT state,revision,scope_json FROM integration_outputs
             WHERE tenant_id=:tenant AND installation_id=:installation AND id=:id
        """,
            {"tenant": self.tenant_id, "installation": self.installation_id, "id": self.id},
        )
        if (
            principal is not self
            or not current
            or current["state"] != "ACTIVE"
            or current["revision"] != self.revision
            or Scope.from_dict(current["scope_json"]) != self.scope
        ):
            raise _conflict()
        return self


async def read_points(session: AsyncSession, row: dict):
    access = OutputAccess(session, row)
    result = await PointReader(session, access).latest(
        access,
        LatestBatchRequest(point_ids=[str(item) for item in row["point_ids"]]),
    )
    if any(item.status != "OK" for item in result.items):
        raise AppError(403, "OUTPUT_SCOPE_CHANGED", "Output source permission is no longer available.")
    return result.items


class OutputService:
    def __init__(self, session: AsyncSession, tenant_id: UUID, installation_id: UUID):
        self.session = session
        self.tenant_id = tenant_id
        self.installation_id = installation_id

    def _params(self, **values) -> dict:
        return {"tenant": self.tenant_id, "installation": self.installation_id, **values}

    async def list_outputs(self) -> list[Output]:
        rows = await fetch_all(
            self.session,
            f"""
            SELECT {_FIELDS}
             WHERE o.tenant_id=:tenant AND o.installation_id=:installation ORDER BY o.created_at DESC,o.id
        """,
            self._params(),
        )
        return [Output(**row) for row in rows]

    async def get(self, output_id: UUID) -> Output:
        row = await fetch_one(
            self.session,
            f"""
            SELECT {_FIELDS}
             WHERE o.tenant_id=:tenant AND o.installation_id=:installation AND o.id=:id
        """,
            self._params(id=output_id),
        )
        if not row:
            raise _missing()
        return Output(**row)

    async def lock(self, output_id: UUID) -> dict:
        row = await fetch_one(
            self.session,
            """
            SELECT * FROM integration_outputs WHERE tenant_id=:tenant AND installation_id=:installation
              AND id=:id FOR UPDATE
        """,
            self._params(id=output_id),
        )
        if not row:
            raise _missing()
        return row

    async def _validate(self, scope: Scope, ids: list[UUID]) -> None:
        # Each selected point is bound to one exact owner identity; no wildcard or implicit future children.
        signal = SignalReader(self.session, self)
        model = ModelReader(self.session, self)
        from factorix.application.data_api.signal_reader import _grant
        from factorix.application.data_api.model_reader import _scope

        signals = [grant for grant in scope.grants if grant.source_kind == "signal"]
        models = [grant for grant in scope.grants if grant.source_kind == "model_field"]
        resolved = {}
        if signals:
            rows = await signal._rows(None, "values.read", ids=ids, exact=frozenset(signals), count=len(ids))
            resolved.update({row["id"]: _grant(row) for row in rows})
        if models:
            authority = Application(uuid4(), self.tenant_id, self.installation_id, "", "", True, 1, scope)
            rows = await model._read(authority, "values.read", points=ids, count=len(ids))
            for row in rows:
                if row["point_id"] in resolved:
                    raise AppError(409, "POINT_ID_CONFLICT", "Ambiguous point identifier.")
                resolved[row["point_id"]] = _scope(row, "model_field")
        if set(ids) != set(resolved) or set(resolved.values()) != scope.grants:
            raise AppError(422, "INVALID_OUTPUT_SCOPE", "Select only currently available, explicitly granted points.")

    async def create(self, body: OutputInput) -> tuple[Output, str | None]:
        scope = body.validated_scope(self.installation_id)
        if isinstance(scope, Scope):
            await self._validate(scope, body.point_ids)
            scope = scope.to_dict()
        else:
            await events.validate_scope(self.session, self.tenant_id, self.installation_id, body.trigger, scope)
        output_id = uuid4()
        secret = new_token() if body.kind == "webhook" else None
        credential = (
            {"secret": secret}
            if secret
            else ({"username": body.username, "password": body.password.get_secret_value()} if body.password else {})
        )
        cipher = encrypt_secret(get_settings().data_key, json.dumps(credential)) if credential else None
        await execute(
            self.session,
            """
            INSERT INTO integration_outputs(id,tenant_id,installation_id,name,kind,endpoint,topic,credential_ciphertext,
                scope_json,point_ids,trigger,interval_ms,qos,deadband,state)
            VALUES (:id,:tenant,:installation,:name,:kind,:endpoint,:topic,:credential,
                CAST(:scope AS jsonb),:ids,:trigger,:interval,:qos,:deadband,'DRAFT')
        """,
            self._params(
                id=output_id,
                name=body.name.strip(),
                kind=body.kind,
                endpoint=body.endpoint,
                topic=body.topic,
                credential=cipher,
                scope=jsonb(scope),
                ids=body.point_ids,
                trigger=body.trigger,
                interval=body.interval_ms,
                qos=1 if body.kind == "mqtt" and body.qos is None else body.qos,
                deadband=body.deadband,
            ),
        )
        return await self.get(output_id), secret

    async def duplicate(self, output_id: UUID) -> tuple[Output, str | None]:
        original = await self.get(output_id)
        if original.state == "REVOKED":
            raise _conflict()
        fields = original.model_dump(
            include={"kind", "endpoint", "topic", "scope", "point_ids", "trigger", "interval_ms", "qos", "deadband"}
        )
        return await self.create(OutputInput(name=original.name[:153] + " (copy)", **fields))

    async def rotate_secret(self, output_id: UUID, revision: int) -> tuple[Output, str]:
        row = await self.lock(output_id)
        if row["kind"] != "webhook" or row["state"] not in {"DRAFT", "PAUSED"} or row["revision"] != revision:
            raise _conflict()
        params = self._params(id=output_id, revision=revision)
        busy = await fetch_one(
            self.session,
            """
            SELECT id FROM integration_deliveries WHERE tenant_id=:tenant AND output_id=:id
               AND (status='SENDING' OR (test AND status='PENDING')) LIMIT 1
            """,
            params,
        )
        if busy:
            raise _conflict()
        secret = new_token()
        cipher = encrypt_secret(get_settings().data_key, json.dumps({"secret": secret}))
        await execute(
            self.session,
            """
            UPDATE integration_outputs SET credential_ciphertext=:cipher,revision=revision+1,
                last_error=NULL,last_success_at=NULL,last_baseline=NULL,last_fingerprint=NULL,updated_at=now()
              WHERE tenant_id=:tenant AND installation_id=:installation AND id=:id AND revision=:revision
            """,
            {**params, "cipher": cipher},
        )
        # Paused event routes retain only their previously eligible backlog. No endpoint or grant changes.
        if row["trigger"] in {"alarm", "report"}:
            await execute(
                self.session,
                """
                UPDATE integration_deliveries SET revision=revision+1,updated_at=now()
                  WHERE tenant_id=:tenant AND output_id=:id AND revision=:revision AND NOT test
                    AND status IN ('PENDING','FAILED') AND envelope IS NOT NULL
                    AND expires_at>now() AND attempts<20
                """,
                params,
            )
        return await self.get(output_id), secret

    async def set_state(self, output_id: UUID, change: OutputState) -> Output:
        row = await self.lock(output_id)
        if row["revision"] != change.revision or row["state"] == "REVOKED":
            raise _conflict()
        if row["state"] == change.state:
            return await self.get(output_id)
        if change.state == "ACTIVE":
            if row["trigger"] in {"alarm", "report"}:
                await events.validate_scope(
                    self.session, self.tenant_id, self.installation_id, row["trigger"], row["scope_json"]
                )
            else:
                await self._validate(Scope.from_dict(row["scope_json"]), row["point_ids"])
            if row["kind"] == "mqtt":
                await check_topic(self.session, self.tenant_id, row["topic"])
            await resolve(parse_endpoint(row["kind"], row["endpoint"]))
        await execute(
            self.session,
            """
            UPDATE integration_outputs SET state=:state,revision=revision+1,updated_at=now(),next_read_at=now(),
                last_fingerprint=NULL,last_baseline=NULL,last_error=NULL WHERE id=:id
        """,
            {"state": change.state, "id": output_id},
        )
        # Only pause/resume of an unchanged event route carries an unexpired backlog forward.
        preserve = row["trigger"] in {"alarm", "report"} and change.state != "REVOKED"
        await execute(
            self.session,
            """
            UPDATE integration_delivery_attempts SET finished_at=now(),status='CANCELLED',reason='STATE_CHANGED'
              WHERE delivery_id IN (SELECT id FROM integration_deliveries WHERE output_id=:id) AND status='SENDING'
        """,
            {"id": output_id},
        )
        if preserve:
            await execute(
                self.session,
                """
                UPDATE integration_deliveries SET revision=:revision,updated_at=now(),
                    status=CASE WHEN status='SENDING' THEN 'PENDING' ELSE status END,
                    lease_id=NULL,lease_until=NULL,
                    next_attempt_at=CASE WHEN status='SENDING' THEN now() ELSE next_attempt_at END
                  WHERE output_id=:id AND NOT test AND status IN ('PENDING','SENDING','FAILED')
                    AND envelope IS NOT NULL AND expires_at>now() AND attempts<20
            """,
                {"id": output_id, "revision": row["revision"] + 1},
            )
        await execute(
            self.session,
            """
            -- Discard replay data for terminal failures without rewriting their outcome or retention clock.
            UPDATE integration_deliveries SET
                status=CASE WHEN status='FAILED' THEN status ELSE 'CANCELLED' END,
                updated_at=CASE WHEN status='FAILED' THEN updated_at ELSE now() END,
                last_error=CASE WHEN status='FAILED' THEN last_error ELSE 'STATE_CHANGED' END,
                envelope=NULL,lease_id=NULL,lease_until=NULL,next_attempt_at=NULL
              WHERE output_id=:id AND status IN ('PENDING','SENDING','FAILED') AND revision=:revision
                AND (status<>'FAILED' OR envelope IS NOT NULL)
        """,
            {"id": output_id, "revision": row["revision"]},
        )
        if change.state == "REVOKED":
            await execute(
                self.session,
                "UPDATE integration_outputs SET credential_ciphertext=NULL WHERE id=:id",
                {"id": output_id},
            )
        return await self.get(output_id)

    async def test(self, output_id: UUID) -> Delivery:
        row = await self.lock(output_id)
        if row["state"] == "REVOKED":
            raise _conflict()
        if row["kind"] == "mqtt":
            await check_topic(self.session, self.tenant_id, row["topic"])
        await resolve(parse_endpoint(row["kind"], row["endpoint"]))
        existing = await fetch_one(
            self.session,
            """
            SELECT id FROM integration_deliveries WHERE output_id=:id AND test AND status IN ('PENDING','SENDING')
        """,
            {"id": output_id},
        )
        if existing:
            raise _conflict()
        return await enqueue(self.session, row, {"event": "integration.test", "test": True})

    async def replay(self, output_id: UUID, delivery_id: UUID) -> Delivery:
        row = await self.lock(output_id)
        if row["state"] != "ACTIVE" or row["qos"] == 0:
            raise _conflict()
        if row["trigger"] in {"alarm", "report"}:
            previous = await fetch_one(
                self.session,
                """
                SELECT envelope FROM integration_deliveries WHERE tenant_id=:tenant AND output_id=:id
                    AND id=:delivery AND revision=:revision AND NOT test AND status='FAILED'
                    AND expires_at>now() AND attempts<20 AND envelope IS NOT NULL
            """,
                self._params(id=output_id, delivery=delivery_id, revision=row["revision"]),
            )
            if not previous:
                raise _conflict()
            await events.revalidate(
                self.session, row, json.loads(decrypt_secret(get_settings().data_key, previous["envelope"]))
            )
        else:
            await read_points(self.session, row)
        delivery = await fetch_one(
            self.session,
            f"""
            UPDATE integration_deliveries SET status='PENDING',replay=true,next_attempt_at=now(),
                updated_at=now(),last_error=NULL
             WHERE tenant_id=:tenant AND output_id=:id AND id=:delivery AND revision=:revision AND status='FAILED'
               AND NOT test AND envelope IS NOT NULL AND expires_at>now() AND attempts<20
            RETURNING {_DELIVERY}
        """,
            self._params(id=output_id, delivery=delivery_id, revision=row["revision"]),
        )
        if not delivery:
            raise _conflict()
        return Delivery(**delivery)

    async def deliveries(
        self, output_id: UUID, *, limit: int, after: UUID | None,
        status: str | None = None, trace_id: UUID | None = None,
    ) -> tuple[list[Delivery], UUID | None]:
        await self.get(output_id)
        filters = []
        params = self._params(id=output_id, after=after, limit=limit + 1)
        if status is not None:
            filters.append("status=:status")
            params["status"] = status
        if trace_id is not None:
            filters.append("(event_id=:trace OR id=:trace)")
            params["trace"] = trace_id
        extra = "".join(" AND " + clause for clause in filters)
        rows = await fetch_all(
            self.session,
            f"""
            SELECT {_DELIVERY} FROM integration_deliveries
            WHERE tenant_id=:tenant AND output_id=:id{extra} AND (
                CAST(:after AS uuid) IS NULL OR (created_at,id) < (
                    SELECT created_at,id FROM integration_deliveries
                    WHERE tenant_id=:tenant AND output_id=:id AND id=:after
                )
            )
            ORDER BY created_at DESC,id DESC LIMIT :limit
        """,
            params,
        )
        page = rows[:limit]
        by_id = {row["id"]: [] for row in page}
        if page:
            attempts = await fetch_all(
                self.session,
                """
                SELECT delivery_id,id,started_at,finished_at,status,reason,http_status,payload_bytes
                FROM integration_delivery_attempts WHERE delivery_id=ANY(:ids) ORDER BY started_at,id
            """,
                {"ids": list(by_id)},
            )
            for attempt in attempts:
                by_id[attempt["delivery_id"]].append(attempt)
        return [Delivery(**row, attempt_history=by_id[row["id"]]) for row in page], (
            page[-1]["id"] if len(rows) > limit else None
        )


async def enqueue(session: AsyncSession, output: dict, event: dict) -> Delivery:
    delivery_id, event_id = uuid4(), uuid4()
    raw = json.dumps(
        {
            "schema_version": 1,
            "event_id": str(event_id),
            "origin_id": str(output["installation_id"]),
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "replay": False,
            "test": False,
            **event,
        },
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    if len(raw.encode("utf-8")) > MAX_BODY:
        raise AppError(422, "OUTPUT_TOO_LARGE", "Reduce the point count to keep messages below 128 KiB.")
    cipher = encrypt_secret(get_settings().data_key, raw)
    row = await fetch_one(
        session,
        f"""
        INSERT INTO integration_deliveries(id,tenant_id,output_id,revision,event_id,envelope,test,status,
            next_attempt_at,expires_at)
        VALUES (:id,:tenant,:output,:revision,:event,:envelope,:test,'PENDING',now(),now()+interval '24 hours')
        RETURNING {_DELIVERY}
    """,
        {
            "id": delivery_id,
            "tenant": output["tenant_id"],
            "output": output["id"],
            "revision": output["revision"],
            "event": event_id,
            "envelope": cipher,
            "test": bool(event.get("test")),
        },
    )
    return Delivery(**row)
