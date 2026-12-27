"""Leader-owned sampling and transactional delivery leases. Network work runs outside SQL transactions."""

from __future__ import annotations

import asyncio
import json
import logging
import random
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.integration_metrics import metrics
from factorix.modules.common import execute, fetch_all, fetch_one
from factorix.platform.db import session_factory
from factorix.platform.errors import AppError
from factorix.platform.security import decrypt_secret, hash_token
from factorix.platform.settings import get_settings

from . import events
from .service import check_topic, enqueue, read_points
from .transport import Result, deliver

logger = logging.getLogger(__name__)
_MAX_ATTEMPTS = 20
# An old failure only loses its replay body. Its error and retention clock are immutable.
_EXPIRED = """
    (status='PENDING' OR (status='FAILED' AND envelope IS NOT NULL))
    AND (expires_at<=now() OR attempts>=:max_attempts)
"""
_EXPIRE_FIELDS = """
    status='FAILED',envelope=NULL,next_attempt_at=NULL,
    updated_at=CASE WHEN status='FAILED' THEN updated_at ELSE now() END,
    last_error=CASE WHEN status='FAILED' THEN last_error
                    WHEN attempts>=:max_attempts THEN COALESCE(last_error,'ATTEMPTS_EXHAUSTED')
                    ELSE 'EXPIRED' END
"""
_MAX_WORKERS = 8
_MAX_PENDING = 128
# Synthetic tests have a separate head. Only a ready test gets priority.
# Never let a test in backoff block live traffic or skip the first live event.
_LIVE_ORDER = "d.event_sequence,d.created_at,d.id"
_LEASE_SECONDS = 30
_RESYNC_DELAY = timedelta(minutes=5)
_CONFIG_WAIT_SECONDS = 300
_CONFIGURATION_ERRORS = frozenset({
    "BROKER_REJECTED", "TLS_REJECTED", "ENDPOINT_DENIED", "OUTPUT_TOPIC_CONFLICT", "INVALID_CONFIGURATION",
})
_TRANSIENT_ERRORS = frozenset({
    "HTTP_RETRY", "DNS_UNAVAILABLE", "TRANSPORT_UNAVAILABLE",
    "BROKER_UNAVAILABLE", "BROKER_TIMEOUT", "PUBACK_TIMEOUT",
})
_POLL_SECONDS = 0.5
_MIN_POLL_SECONDS = 0.01
_BACKOFF = (2, 5, 15, 30, 60, 120, 300)


def retry_delay(attempt: int, minimum: int | None = None) -> float:
    base = _BACKOFF[min(max(attempt - 1, 0), len(_BACKOFF) - 1)]
    return min(300.0, max(minimum or 0, base * random.uniform(0.85, 1.15)))


_CHANGE_FIELDS = ("point_id", "origin_id", "epoch", "quality", "freshness", "usable", "reason", "value", "unit")


def _payload(points) -> tuple[dict, str]:
    items = [item.model_dump(mode="json", exclude={"status"}) for item in points]
    stable = [{key: item[key] for key in _CHANGE_FIELDS} for item in items]
    return {"event": "latest", "items": items}, hash_token(json.dumps(stable, sort_keys=True, allow_nan=False))


def _outside_deadband(current: list[dict], baseline: list[dict], threshold: float) -> bool:
    if len(current) != len(baseline):
        return True
    limit = Decimal(str(threshold))
    for item, previous in zip(current, baseline):
        if any(item[key] != previous[key] for key in _CHANGE_FIELDS if key != "value"):
            return True
        value, old = item["value"], previous["value"]
        if type(value) is not type(old):
            return True
        if type(value) in (float, int):
            if abs(Decimal(str(value)) - Decimal(str(old))) > limit:
                return True
        elif value != old:
            return True
    return False


def _changed(output: dict, event: dict) -> bool:
    if not output.get("last_baseline"):
        return True
    baseline = json.loads(decrypt_secret(get_settings().data_key, output["last_baseline"]))
    return _outside_deadband(event["items"], baseline["items"], output["deadband"])


def _next_read_at(deadline: datetime, sampled_at: datetime, interval_ms: int) -> datetime:
    """Preserve the schedule under normal jitter. Never backfill missed samples after a stall."""
    interval = timedelta(milliseconds=interval_ms)
    following = deadline + interval
    if following - sampled_at <= interval / 2:
        return sampled_at + interval
    return following


def _resync_due(output: dict, sampled_at: datetime) -> bool:
    """After exhausted transport retries, sample current state once the cooldown elapses."""
    failed_at = output.get("exhausted_at")
    return (
        failed_at is not None
        and output.get("exhausted_reason") in _TRANSIENT_ERRORS
        and sampled_at >= failed_at + _RESYNC_DELAY
    )


async def _sample(session: AsyncSession, output: dict) -> None:
    """Single bounded Latest backlog per destination. Coalesce a pending sample, never an in-flight attempt."""
    sampled_at = datetime.now(timezone.utc)
    if output["next_read_at"] > sampled_at:
        return
    await execute(
        session,
        "UPDATE integration_outputs SET next_read_at=:deadline WHERE id=:id",
        {"id": output["id"], "deadline": _next_read_at(output["next_read_at"], sampled_at, output["interval_ms"])},
    )
    try:
        points = await read_points(session, output)
        event, fingerprint = _payload(points)
        unchanged = output["trigger"] == "change" and fingerprint == output["last_fingerprint"]
        if unchanged and not _resync_due(output, sampled_at):
            return
        # MQTT Latest is a state projection. A newer sample supersedes an old retry, but
        # inherits its due time so outages do not turn the sampling interval into a retry loop.
        coalesce_retry = output["kind"] == "mqtt" and output["trigger"] in {"periodic", "change"}
        queued = await fetch_one(
            session,
            """
            SELECT count(*) AS pending,
                   max(next_attempt_at) FILTER (WHERE status='PENDING' AND NOT replay) AS due,
                   bool_or(status='PENDING' AND NOT replay) AS unsent
              FROM integration_deliveries
             WHERE output_id=:id AND status IN ('PENDING','SENDING') AND NOT test
        """,
            {"id": output["id"]},
        )
        if unchanged and queued["pending"]:
            return  # Resynchronization never supersedes a live, in-flight or replay delivery.
        if output["trigger"] == "change" and not _changed(output, event):
            # A transient MQTT sample may already have reached the broker without its PUBACK.
            # Restore the current value at the existing retry deadline, even inside the deadband.
            if not (coalesce_retry and queued["unsent"]):
                return
        if queued["pending"]:
            await execute(
                session,
                """
                UPDATE integration_deliveries SET status='CANCELLED',last_error='SUPERSEDED',
                       envelope=NULL,next_attempt_at=NULL,updated_at=now()
                 WHERE output_id=:id AND status='PENDING' AND NOT test AND NOT replay
                   AND (attempts=0 OR :coalesce_retry)
            """,
                {"id": output["id"], "coalesce_retry": coalesce_retry},
            )
        pending = await fetch_one(
            session,
            """
            SELECT count(*) AS count FROM (
                SELECT 1 FROM integration_deliveries WHERE tenant_id=:tenant AND output_id=:id
                  AND status IN ('PENDING','SENDING','FAILED') AND envelope IS NOT NULL
                  AND created_at>=now()-interval '24 hours' AND expires_at>now()
                LIMIT :capacity
            ) retained
        """,
            {"id": output["id"], "tenant": output["tenant_id"], "capacity": _MAX_PENDING},
        )
        if pending["count"] >= _MAX_PENDING:
            raise AppError(409, "OUTPUT_QUOTA", "Delivery quota reached.")
        delivery = await enqueue(session, output, event)
        if coalesce_retry and queued["due"] and queued["due"] > sampled_at:
            await execute(
                session,
                "UPDATE integration_deliveries SET next_attempt_at=:due WHERE id=:id",
                {"id": delivery.id, "due": queued["due"]},
            )
            # This replacement already represents the waiting Latest state. For
            # short cadences, resample when the retry is due instead of creating
            # one cancelled delivery per tick during a sustained MQTT outage.
            await execute(
                session,
                "UPDATE integration_outputs SET next_read_at=GREATEST(next_read_at,:due) WHERE id=:id",
                {"id": output["id"], "due": queued["due"]},
            )
        await execute(
            session,
            """
            UPDATE integration_outputs SET last_fingerprint=:digest WHERE id=:id
        """,
            {"id": output["id"], "digest": fingerprint},
        )
    except AppError as exc:
        await execute(
            session,
            """
            UPDATE integration_outputs SET last_error=:reason,last_fingerprint=NULL,last_baseline=NULL WHERE id=:id
        """,
            {"reason": exc.code, "id": output["id"]},
        )
        if exc.code == "OUTPUT_SCOPE_CHANGED":
            await execute(
                session,
                """
                UPDATE integration_deliveries SET status='CANCELLED',last_error='ACCESS_CHANGED',
                    envelope=NULL,updated_at=now(),next_attempt_at=NULL
                 WHERE output_id=:id AND NOT test AND status IN ('PENDING','FAILED') AND envelope IS NOT NULL
            """,
                {"id": output["id"]},
            )


async def _claim(session: AsyncSession, output: dict) -> dict | None:
    """All mutations for a destination lock the output row before touching deliveries."""
    params = {"id": output["id"], "revision": output["revision"], "best_effort": output.get("qos") == 0}
    await execute(
        session,
        """
        UPDATE integration_delivery_attempts SET status=CASE WHEN :best_effort THEN 'FAILED' ELSE 'RETRY' END,
            reason='LEASE_EXPIRED',finished_at=now()
          WHERE id IN (SELECT lease_id FROM integration_deliveries WHERE output_id=:id
                       AND status='SENDING' AND lease_until<=now())
    """,
        params,
    )
    await execute(
        session,
        """
        UPDATE integration_deliveries SET status=CASE WHEN :best_effort THEN 'FAILED' ELSE 'PENDING' END,
            lease_id=NULL,lease_until=NULL,next_attempt_at=CASE WHEN :best_effort THEN NULL ELSE now() END,
            last_error=CASE WHEN :best_effort THEN 'LEASE_EXPIRED' ELSE last_error END,
            envelope=CASE WHEN :best_effort THEN NULL ELSE envelope END
         WHERE output_id=:id AND status='SENDING' AND lease_until<=now()
    """,
        params,
    )
    await execute(
        session,
        # Cleared FAILED bodies have no effect on claims. The regular sweep handles
        # them on every route without scanning a week of receipts on each sample.
        f"""UPDATE integration_deliveries SET {_EXPIRE_FIELDS}
             WHERE output_id=:id AND status='PENDING' AND (expires_at<=now() OR attempts>=:max_attempts)""",
        {**params, "max_attempts": _MAX_ATTEMPTS},
    )
    delivery = await fetch_one(
        session,
        f"""
        SELECT d.* FROM integration_deliveries d
         WHERE d.output_id=:id AND d.revision=:revision AND d.status='PENDING' AND (d.test OR :active)
           AND NOT EXISTS (SELECT 1 FROM integration_deliveries WHERE output_id=:id AND status='SENDING')
         ORDER BY (d.test AND d.next_attempt_at<=now()) DESC,d.test,{_LIVE_ORDER}
         LIMIT 1 FOR UPDATE SKIP LOCKED
    """,
        {**params, "active": output["state"] == "ACTIVE"},
    )
    if not delivery or delivery["next_attempt_at"] > datetime.now(timezone.utc):
        return None
    attempt = uuid4()
    await execute(
        session,
        """
        UPDATE integration_deliveries SET status='SENDING',attempts=attempts+1,updated_at=now(),
            next_attempt_at=NULL,lease_until=now()+interval '1 second' * :duration,lease_id=:attempt
         WHERE id=:id
    """,
        {"id": delivery["id"], "attempt": attempt, "duration": _LEASE_SECONDS},
    )
    await execute(
        session,
        """
        INSERT INTO integration_delivery_attempts(id,delivery_id,status,payload_bytes)
        VALUES (:attempt,:id,'SENDING',0)
    """,
        {"id": delivery["id"], "attempt": attempt},
    )
    return {**delivery, "lease_id": attempt, "attempts": delivery["attempts"] + 1}


async def _prepare(session: AsyncSession, output: dict, delivery: dict) -> tuple[bytes, dict]:
    current = await fetch_one(
        session,
        """
        SELECT o.state,o.revision,d.lease_id,d.expires_at,o.credential_ciphertext AS ciphertext
          FROM integration_outputs o JOIN integration_deliveries d ON d.output_id=o.id AND d.tenant_id=o.tenant_id
         WHERE o.id=:id AND o.tenant_id=:tenant AND o.installation_id=:installation AND d.id=:delivery
           AND d.status='SENDING' AND d.lease_until>now() AND d.expires_at>now()
    """,
        {
            "id": output["id"],
            "tenant": output["tenant_id"],
            "installation": output["installation_id"],
            "delivery": delivery["id"],
        },
    )
    if (
        not current
        or current["state"] == "REVOKED"
        or current["revision"] != delivery["revision"]
        or current["lease_id"] != delivery["lease_id"]
    ):
        raise AppError(409, "OUTPUT_CONFLICT", "Delivery is no longer current.")
    if output["kind"] == "mqtt":
        await check_topic(session, output["tenant_id"], output["topic"])
    is_event = output["trigger"] in {"alarm", "report"} and not delivery["test"]
    points = None if delivery["test"] or is_event else await read_points(session, output)
    key = get_settings().data_key
    raw = decrypt_secret(key, delivery["envelope"]).encode()
    if is_event:
        payload = json.loads(raw)
        await events.revalidate(session, output, payload)
    elif points is not None:
        payload = json.loads(raw)
        previous = [(item["point_id"], item["origin_id"], item["epoch"]) for item in payload["items"]]
        if previous != [(item.point_id, item.origin_id, item.epoch) for item in points]:
            raise AppError(409, "OUTPUT_SCOPE_CHANGED", "The point identity or origin epoch changed.")
    if delivery["replay"]:
        payload["replay"] = True
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    await execute(
        session,
        """
        UPDATE integration_delivery_attempts SET payload_bytes=:size WHERE id=:id AND status='SENDING'
    """,
        {"id": delivery["lease_id"], "size": len(raw)},
    )
    credential = json.loads(decrypt_secret(key, current["ciphertext"])) if current["ciphertext"] else {}
    return raw, credential


async def _record_late_success(session: AsyncSession, delivery: dict, result: Result) -> None:
    """A pause cannot retract bytes already on the wire. Preserve the receipt, never the old policy."""
    # The caller holds the output lock. Only a state transition may have closed this exact
    # prepared attempt. An expired lease, replacement worker or replay owns its own outcome.
    await execute(
        session,
        """
        WITH receipt AS (
            UPDATE integration_delivery_attempts
               SET status='SUCCESS',reason=:reason,http_status=:http,finished_at=now()
             WHERE id=:attempt AND delivery_id=:delivery AND payload_bytes>0
               AND status='CANCELLED' AND reason='STATE_CHANGED'
            RETURNING delivery_id
        )
        UPDATE integration_deliveries d
           SET status='SUCCESS',updated_at=now(),last_error=NULL,next_attempt_at=NULL,envelope=NULL
          FROM receipt r
         WHERE d.id=r.delivery_id AND d.output_id=:output AND d.attempts=:attempts
           AND d.lease_id IS NULL AND (d.status='PENDING'
               OR (d.status='CANCELLED' AND d.last_error='STATE_CHANGED'))
        """,
        {
            "output": delivery["output_id"], "delivery": delivery["id"], "attempt": delivery["lease_id"],
            "attempts": delivery["attempts"], "reason": result.reason, "http": result.http_status,
        },
    )


async def _mqtt_retry_step(session: AsyncSession, delivery: dict) -> int:
    """Carry backoff across replaced MQTT snapshots, without moving attempts between events."""
    step = delivery["attempts"]
    if step >= len(_BACKOFF):
        return step
    rows = await fetch_all(
        session,
        """
        SELECT status,last_error,attempts FROM integration_deliveries
         WHERE tenant_id=:tenant AND output_id=:output AND revision=:revision AND id<>:current
           AND NOT test AND NOT replay AND attempts>0
         ORDER BY created_at DESC,id LIMIT :prior
        """,
        {
            "tenant": delivery["tenant_id"], "output": delivery["output_id"], "revision": delivery["revision"],
            "current": delivery["id"], "prior": len(_BACKOFF) - step,
        },
    )
    for row in rows:
        if row["status"] != "CANCELLED" or row["last_error"] != "SUPERSEDED":
            break
        step += row["attempts"]
    return step


def _configuration_failure(reason: str | None, http_status: int | None) -> bool:
    return reason in _CONFIGURATION_ERRORS or (reason == "HTTP_REJECTED" and http_status in (401, 403))


async def _release_configuration_wait(session: AsyncSession, delivery: dict, current: dict) -> bool:
    """Only a successful manual check may short-circuit a configuration delay.

    PostgreSQL now() gives the same transaction timestamp to the failed attempt
    and its sampling deadline. Match that pair, even if the failure subsequently
    became a replay. A normal long interval must never become an immediate read.
    """
    if current["interval_ms"] >= _CONFIG_WAIT_SECONDS * 1000:
        return False
    row = await fetch_one(
        session,
        """
        SELECT a.reason,a.http_status
          FROM integration_deliveries d JOIN integration_delivery_attempts a ON a.delivery_id=d.id
         WHERE d.tenant_id=:tenant AND d.output_id=:output AND d.revision=:revision AND NOT d.test
           AND (d.status='FAILED' OR d.id=:delivery) AND a.status='FAILED'
           AND a.finished_at=CAST(:deadline AS timestamptz)-interval '1 second' * :wait
           AND a.finished_at>now()-interval '1 second' * :wait
         LIMIT 1
        """,
        {
            "tenant": delivery["tenant_id"], "output": delivery["output_id"], "revision": delivery["revision"],
            "delivery": delivery["id"], "deadline": current["next_read_at"], "wait": _CONFIG_WAIT_SECONDS,
        },
    )
    return bool(row and _configuration_failure(row["reason"], row["http_status"]))


async def _finish(session: AsyncSession, delivery: dict, result: Result) -> None:
    params = {"id": delivery["output_id"], "delivery": delivery["id"], "attempt": delivery["lease_id"]}
    current = await fetch_one(
        session,
        """
        SELECT revision,qos,deadband,trigger,state,interval_ms,next_read_at
          FROM integration_outputs WHERE id=:id FOR UPDATE
    """,
        params,
    )
    if not current:
        return
    if current["revision"] != delivery["revision"]:
        if result.status == "SUCCESS":
            await _record_late_success(session, delivery, result)
        return
    state = result.status
    if current["qos"] == 0 and state == "RETRY":
        state = "FAILED"
    retry = None
    now = datetime.now(timezone.utc)
    if state == "RETRY":
        step = delivery["attempts"]
        if (
            current["qos"] == 1 and current["trigger"] in {"periodic", "change"}
            and not delivery["test"] and not delivery["replay"]
        ):
            step = await _mqtt_retry_step(session, delivery)
        retry = now + timedelta(seconds=retry_delay(step, result.retry_after))
        if delivery["attempts"] >= _MAX_ATTEMPTS or retry >= delivery["expires_at"]:
            state, retry = "FAILED", None
    params.update(
        status="PENDING" if state == "RETRY" else state,
        attempt_status=state,
        best_effort=current["qos"] == 0,
        max_attempts=_MAX_ATTEMPTS,
        reason=result.reason,
        next_time=retry,
        http=result.http_status,
    )
    changed = await fetch_one(
        session,
        """
        UPDATE integration_deliveries SET status=:status,updated_at=now(),next_attempt_at=:next_time,
            last_error=CASE WHEN :status='SUCCESS' THEN NULL ELSE :reason END,
            lease_id=NULL,lease_until=NULL,
            envelope=CASE WHEN :best_effort OR :status IN ('SUCCESS','CANCELLED')
                                OR attempts>=:max_attempts OR expires_at<=now() THEN NULL ELSE envelope END
         WHERE output_id=:id AND id=:delivery AND lease_id=:attempt AND status='SENDING'
        RETURNING id
    """,
        params,
    )
    if not changed:
        return
    await execute(
        session,
        """
        UPDATE integration_delivery_attempts SET status=:attempt_status,reason=:reason,http_status=:http,finished_at=now()
         WHERE id=:attempt AND status='SENDING'
    """,
        params,
    )
    active_snapshot = current["state"] == "ACTIVE" and current["trigger"] in {"periodic", "change"}
    manual = delivery["test"] or delivery["replay"]
    params["hold"] = (
        active_snapshot and not manual and state == "FAILED"
        and _configuration_failure(result.reason, result.http_status)
    )
    params["wait"] = _CONFIG_WAIT_SECONDS
    params["release"] = (
        active_snapshot and manual and state == "SUCCESS"
        and await _release_configuration_wait(session, delivery, current)
    )
    # Retain only the confirmed, encrypted snapshot for change detection.
    track = current["deadband"] is not None and not manual
    params["baseline"] = delivery["envelope"] if track and state == "SUCCESS" else None
    params["clear_baseline"] = result.reason == "ACCESS_CHANGED"
    params["reset"] = (
        params["clear_baseline"] or (track and state in {"FAILED", "CANCELLED"})
        or (params["release"] and delivery["test"])
    )
    await execute(
        session,
        """
        UPDATE integration_outputs SET last_error=CASE WHEN :status='SUCCESS' THEN NULL ELSE :reason END,
            last_baseline=CASE WHEN :clear_baseline THEN NULL ELSE COALESCE(CAST(:baseline AS bytea),last_baseline) END,
            last_fingerprint=CASE WHEN :reset THEN NULL ELSE last_fingerprint END,
            next_read_at=CASE WHEN :hold THEN GREATEST(next_read_at,now()+interval '1 second' * :wait)
                              WHEN :release THEN now() ELSE next_read_at END,
            last_success_at=CASE WHEN :status='SUCCESS' THEN now() ELSE last_success_at END
         WHERE id=:id
    """,
        params,
    )


async def _work(output_id, factory) -> bool:
    """Report completed attempts only. A skipped lock or blocked queue must not immediately spin."""
    async with factory() as session, session.begin():
        output = await fetch_one(
            session,
            """
            -- Inspect only the latest non-test row via ix_integration_delivery_owner.
            -- Never select an older failure once a new sample or replay has taken its place.
            SELECT o.*,latest.updated_at AS exhausted_at,latest.last_error AS exhausted_reason
              FROM integration_outputs o
              LEFT JOIN LATERAL (
                  SELECT d.revision,d.replay,d.status,d.attempts,d.updated_at,d.last_error
                    FROM integration_deliveries d
                   WHERE d.tenant_id=o.tenant_id AND d.output_id=o.id AND NOT d.test AND o.state='ACTIVE'
                     AND o.trigger='change' AND o.qos IS DISTINCT FROM 0 AND o.deadband IS NULL
                     AND o.last_fingerprint IS NOT NULL
                   ORDER BY d.created_at DESC,d.updated_at DESC,d.id LIMIT 1
              ) latest ON latest.revision=o.revision AND NOT latest.replay
                       AND latest.status='FAILED' AND latest.attempts>=:max_attempts
             WHERE o.id=:id AND o.state<>'REVOKED' FOR UPDATE OF o SKIP LOCKED
        """,
            {"id": output_id, "max_attempts": _MAX_ATTEMPTS},
        )
        if not output:
            return False
        if output["state"] == "ACTIVE" and output["trigger"] in {"periodic", "change"}:
            await _sample(session, output)
        delivery = await _claim(session, output)
    if not delivery:
        return False
    start = monotonic()
    size = 0
    try:
        async with factory() as session, session.begin():
            raw, credentials = await _prepare(session, output, delivery)
        size = len(raw)
        result = await deliver(output, raw, credentials, delivery["event_id"], delivery["id"], delivery["lease_id"])
    except AppError as exc:
        result = (
            Result("FAILED", exc.code) if exc.code == "OUTPUT_TOPIC_CONFLICT" else Result("CANCELLED", "ACCESS_CHANGED")
        )
    except (TypeError, ValueError, RuntimeError, KeyError):
        result = Result("FAILED", "INVALID_CONFIGURATION")
    async with factory() as session, session.begin():
        await _finish(session, delivery, result)
    owner = SimpleNamespace(tenant_id=output["tenant_id"], installation_id=output["installation_id"])
    metrics.record(
        owner, output["kind"], "attempt", result.status == "SUCCESS", size,
        (monotonic() - start) * 1000, retry=delivery["attempts"] > 1,
    )
    return True


async def _purge(session: AsyncSession) -> None:
    """Expire encrypted bodies even on inactive drafts. Keep terminal diagnostics for seven days."""
    await execute(
        session,
        f"""
        UPDATE integration_deliveries SET {_EXPIRE_FIELDS} WHERE id IN (
            SELECT id FROM integration_deliveries WHERE {_EXPIRED}
            ORDER BY expires_at,id LIMIT 5000 FOR UPDATE SKIP LOCKED
        )
    """,
        {"max_attempts": _MAX_ATTEMPTS},
    )
    await execute(
        session,
        """
        DELETE FROM integration_deliveries WHERE id IN (
            SELECT id FROM integration_deliveries WHERE status IN ('SUCCESS','CANCELLED','FAILED')
              AND updated_at<now()-interval '7 days' LIMIT 5000 FOR UPDATE SKIP LOCKED
        )
    """,
        {},
    )


async def _dispatch(session: AsyncSession, active: dict, run) -> float:
    """Look ahead one poll interval, but only start due work. A pending delivery takes precedence."""
    rows = await fetch_all(
        session,
        f"""
        -- A live retry blocks later live events, never a separate synthetic test.
        -- Find the two heads before applying the horizon. A lease fences both.
        WITH heads AS (
            SELECT DISTINCT ON (d.output_id,d.test) d.output_id,d.status,
                   CASE WHEN d.status='SENDING' THEN d.lease_until ELSE d.next_attempt_at END AS due_at
              FROM integration_deliveries d
              JOIN integration_outputs route ON route.id=d.output_id
             WHERE d.status='SENDING'
                OR (d.status='PENDING' AND d.revision=route.revision AND (d.test OR route.state='ACTIVE'))
             ORDER BY d.output_id,d.test,(d.status='SENDING') DESC,{_LIVE_ORDER}
        ), eligible AS (
            SELECT output_id, COALESCE(max(due_at) FILTER (WHERE status='SENDING'), min(due_at)) AS due_at
              FROM heads GROUP BY output_id
        )
        SELECT o.id, EXTRACT(EPOCH FROM deadline.due_at - now()) AS wait_s
          FROM integration_outputs o
          LEFT JOIN eligible pending ON pending.output_id=o.id
          CROSS JOIN LATERAL (
              SELECT least(pending.due_at,
                           CASE WHEN o.state='ACTIVE' AND o.trigger IN ('change','periodic')
                                THEN o.next_read_at END) AS due_at
          ) deadline
         WHERE o.state<>'REVOKED' AND NOT (o.id=ANY(CAST(:busy AS uuid[])))
           AND deadline.due_at<=now()+interval '1 second' * :horizon
         ORDER BY wait_s,o.next_read_at,o.id LIMIT :limit
        """,
        {"busy": list(active), "limit": _MAX_WORKERS - len(active), "horizon": _POLL_SECONDS},
    )
    for row in rows:
        wait = float(row["wait_s"])
        if wait > 0:
            return max(_MIN_POLL_SECONDS, min(_POLL_SECONDS, wait))
        active[row["id"]] = asyncio.create_task(run(row["id"]))
    return _POLL_SECONDS


async def run_outputs() -> None:
    """Only the background leader starts this loop. A stalled destination holds one bounded task."""
    factory = session_factory()
    active: dict = {}
    wake = asyncio.Event()
    next_purge = 0.0
    loop = asyncio.get_running_loop()

    async def run(output_id):
        try:
            if await _work(output_id, factory):
                wake.set()
        except Exception:
            # Keep provider, credential and receiver diagnostics outside operational logs.
            logger.warning("Output delivery cycle failed for %s", output_id)
        finally:
            active.pop(output_id, None)

    try:
        while True:
            # Clear before looking at active jobs, so completion during dispatch is never lost.
            wake.clear()
            try:
                if loop.time() >= next_purge:
                    next_purge = loop.time() + 30
                    async with factory() as session, session.begin():
                        await _purge(session)
                started = loop.time()
                delay = _POLL_SECONDS
                if len(active) < _MAX_WORKERS:
                    async with factory() as session:
                        delay = await _dispatch(session, active, run)
            except Exception:
                logger.warning("Output scheduler unavailable")
                await asyncio.sleep(5)
                continue
            # The selected wait is relative to the DB transaction's clock, not the end of the query.
            remaining = max(_MIN_POLL_SECONDS, delay - (loop.time() - started))
            try:
                await asyncio.wait_for(wake.wait(), timeout=remaining)
            except TimeoutError:
                pass
    finally:
        tasks = list(active.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
