"""Queue, immutable run snapshots, artifact authorization and idempotent scheduling."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from uuid import uuid4

from factorix.application.alarms.replication import visible_mirrors
from factorix.modules.common import execute, fetch_all, fetch_one, jsonb
from factorix.platform.errors import AppError
from .catalog import access, fingerprint, resolve, unavailable
from .contracts import Period, Template, Schedule
from .definitions import changed, check_manage, get, note, preview_schedule


async def authorization(session, ctx, draft):
    sources = await resolve(session, ctx, draft)
    proof = fingerprint(sources)
    if any(r["kind"] == "alarm_journal" for r in sources.values()):
        visible = json.loads(await visible_mirrors(session, ctx.tenant))
        origins = {str(identifier) for identifier in draft.scope.origin_ids}
        selected = [item for item in visible if not origins or item["origin"] in origins]
        proof["alarm_scope"] = sorted(json.dumps(row, sort_keys=True) for row in selected)
        _pin_journal(sources, proof)
    return sources, proof


def _pin_journal(sources, proof):
    # A new mirror becoming visible while queued must not expand an existing artifact.
    for row in sources.values():
        if row["kind"] == "alarm_journal":
            row["journal_visibility"] = json.dumps([json.loads(entry) for entry in proof.get("alarm_scope", [])])


async def authorize_run(session, ctx, row):
    snapshot = row["snapshot"]
    draft = Template.model_validate(snapshot["template"])
    sources, current = await authorization(session, ctx, draft)
    previous = snapshot["proof"]
    if "alarm_scope" in current:
        captured = previous.get("alarm_scope")
        if not isinstance(captured, list) or any(not isinstance(item, str) for item in captured):
            raise unavailable()
    current_alarms = set(current.pop("alarm_scope", []))
    if not set(previous.get("alarm_scope", [])) <= current_alarms or current != {
        k: v for k, v in previous.items() if k != "alarm_scope"
    }:
        raise unavailable()
    _pin_journal(sources, previous)
    return draft, sources


async def find(session, ctx, rid, *, lock=False):
    row = await fetch_one(
        session,
        "SELECT * FROM report_runs WHERE tenant_id=:tenant AND id=:id" + (" FOR UPDATE" if lock else ""),
        dict(tenant=ctx.tenant, id=rid),
    )
    if not row:
        raise unavailable()
    return row


async def enqueue(session, ctx, template, period, *, scope=None, schedule=None, prior=None, request_key=None):
    check_manage(ctx)
    if period.end > datetime.now(UTC):
        raise AppError(422, "OPEN_REPORT_WINDOW", "The report window must have closed.")
    draft = Template.model_validate(template["spec"])
    if draft.destination_ids and not ctx.metrics:
        raise unavailable()
    try:
        draft.scope = draft.scope.narrow(scope)
    except ValueError as exc:
        raise unavailable() from exc
    sources, proof = await authorization(session, ctx, draft)
    if not sources:
        raise AppError(422, "NO_REPORT_SOURCES", "Add a data source to this template.")
    snapshot = dict(template=draft.payload(), range=period.payload(), proof=proof)
    if draft.shift_id:
        shift = await get(session, ctx.tenant, "shifts", draft.shift_id)
        snapshot["shift"] = dict(shift["spec"], revision=shift["revision"])
    start, end = period.start.astimezone(UTC), period.end.astimezone(UTC)
    run_id = uuid4()
    ticket = f"manual:{ctx.actor}:{request_key or run_id}"
    if schedule:
        ticket = f"scheduled:{schedule['id']}:{start.isoformat()}:{end.isoformat()}"
        snapshot["schedule"] = schedule["spec"]
    elif prior:
        ticket = f"regenerate:{prior['id']}"
    params = dict(
        id=run_id,
        tenant=ctx.tenant,
        actor=ctx.actor,
        template=template["id"],
        revision=template["revision"],
        name=template["name"],
        destinations=draft.destination_ids,
        schedule=schedule["id"] if schedule else None,
        schedule_revision=schedule["revision"] if schedule else None,
        previous=prior["id"] if prior else None,
        version=prior["version"] + 1 if prior else 1,
        start=start,
        end=end,
        snapshot=jsonb(snapshot),
        ticket=ticket,
    )
    await execute(
        session, "SELECT pg_advisory_xact_lock(hashtextextended(:key,0))", {"key": "reports:" + str(ctx.tenant)}
    )
    existing = await fetch_one(
        session, "SELECT * FROM report_runs WHERE tenant_id=:tenant AND dedup_key=:ticket", params
    )
    if existing:
        if (
            existing["template_id"] != template["id"]
            or existing["window_start"] != start
            or existing["window_end"] != end
            or (not schedule and existing["snapshot"] != snapshot)
        ):
            raise changed()
        return existing
    queue = await fetch_one(
        session,
        """SELECT count(*) AS pending FROM report_runs WHERE tenant_id=:tenant
        AND status IN ('QUEUED','GENERATING')""",
        params,
    )
    if queue["pending"] >= 32:
        raise AppError(
            429,
            "REPORT_QUEUE_FULL",
            "Retry after current jobs finish.",
            retryable=True,
            extra={"retry_after_seconds": 30},
        )
    run = await fetch_one(
        session,
        """INSERT INTO report_runs(id,tenant_id,actor_id,template_id,template_revision,
        template_name,destination_ids,schedule_id,schedule_revision,previous_run_id,version,window_start,window_end,
        snapshot,dedup_key,status)
        VALUES(:id,:tenant,:actor,:template,:revision,:name,:destinations,:schedule,:schedule_revision,:previous,:version,
        :start,:end,CAST(:snapshot AS jsonb),:ticket,'QUEUED') RETURNING *""",
        params,
    )
    await note(session, ctx, "run", run_id, "QUEUED", version=run["version"])
    return run


async def describe(session, ctx, row, *, verify=True):
    if verify:
        await authorize_run(session, ctx, row)
    params = dict(tenant=ctx.tenant, id=row["id"])
    artifacts = await fetch_all(
        session,
        """SELECT format,octet_length(content) AS bytes,sha256,expires_at>now() AS available
         FROM report_artifacts WHERE tenant_id=:tenant AND run_id=:id ORDER BY format""",
        params,
    )
    active = row["status"] in ("QUEUED", "GENERATING")
    writable = ctx.manage and (not row["destination_ids"] or ctx.metrics)
    return {
        k: row[k]
        for k in (
            "id",
            "template_id",
            "template_name",
            "template_revision",
            "version",
            "created_at",
            "finished_at",
            "progress",
            "coverage",
            "issues",
            "previous_run_id",
        )
    } | dict(
        state=row["status"],
        range=row["snapshot"]["range"],
        scope=row["snapshot"]["template"]["scope"],
        artifacts=artifacts,
        can_cancel=writable and active,
        can_regenerate=writable and not active,
        can_download=any(a["available"] for a in artifacts),
    )


async def listing(session, ctx, after, limit):
    cutoff = await find(session, ctx, after) if after else None
    rows = await fetch_all(
        session,
        """SELECT * FROM report_runs WHERE tenant_id=:tenant
        AND (CAST(:after AS uuid) IS NULL OR (created_at,id)<(:created,:after))
        ORDER BY created_at DESC,id DESC LIMIT :limit""",
        dict(tenant=ctx.tenant, after=after, created=cutoff["created_at"] if cutoff else None, limit=limit + 1),
    )
    items = []
    for row in rows[:limit]:
        try:
            items.append(await describe(session, ctx, row))
        except AppError as exc:
            if exc.status not in (404, 409):
                raise
    return dict(items=items, next_cursor=rows[limit - 1]["id"] if len(rows) > limit else None)


async def cancel(session, ctx, run_id):
    check_manage(ctx)
    row = await find(session, ctx, run_id, lock=True)
    await authorize_run(session, ctx, row)
    if row["destination_ids"] and not ctx.metrics:
        raise unavailable()
    if row["status"] not in ("QUEUED", "GENERATING", "CANCELLED"):
        raise changed()
    if row["status"] != "CANCELLED":
        await execute(
            session,
            """UPDATE report_runs SET status='CANCELLED',lease_id=NULL,lease_until=NULL,
            finished_at=now() WHERE id=:id AND tenant_id=:tenant""",
            dict(id=run_id, tenant=ctx.tenant),
        )
        await note(session, ctx, "run", run_id, "CANCELLED", version=row["version"])
    return await describe(session, ctx, await find(session, ctx, run_id), verify=False)


async def download(session, ctx, run_id, fmt, *, revalidate_session=None):
    row = await find(session, ctx, run_id)
    if row["status"] not in ("PARTIAL", "COMPLETED") or fmt not in ("pdf", "csv"):
        raise unavailable()
    await authorize_run(session, ctx, row)
    artifact = await fetch_one(
        session,
        """SELECT content,sha256 FROM report_artifacts
        WHERE tenant_id=:tenant AND run_id=:run AND format=:format AND expires_at>now()""",
        dict(tenant=ctx.tenant, run=run_id, format=fmt),
    )
    if not artifact:
        raise unavailable()
    content = bytes(artifact["content"])
    if hashlib.sha256(content).hexdigest() != artifact["sha256"]:
        raise AppError(503, "ARTIFACT_DAMAGED", "Generate a replacement for this file.")
    # The artifact read can outlast the account, source grants or console session.
    current = await access(session, ctx.tenant, ctx.actor)
    await authorize_run(session, current, row)
    if revalidate_session is not None:
        await revalidate_session()
    await note(session, current, "run", run_id, "DOWNLOADED", format=fmt, version=row["version"])
    return content


async def run_due(session, now):
    row = await fetch_one(
        session,
        """SELECT * FROM report_schedules WHERE enabled AND next_run_at<=:now
        ORDER BY next_run_at,id LIMIT 1 FOR UPDATE SKIP LOCKED""",
        dict(now=now),
    )
    if not row:
        return False
    try:
        async with session.begin_nested():
            ctx = await access(session, row["tenant_id"], row["owner_id"])
            schedule = Schedule.model_validate(row["spec"])
            due = await preview_schedule(session, ctx, schedule, now, previous=True)
            missed = (now - row["next_run_at"]).total_seconds() >= 60
            if due["next"] and (schedule.missed_policy == "catch_up_one" or not missed):
                period = Period.model_validate(due["next"][0]["range"])
                template = await get(session, ctx.tenant, "templates", schedule.template_id)
                scheduled = await enqueue(session, ctx, template, period, schedule=row)
                if missed:
                    await note(session, ctx, "schedule", row["id"], "SCHEDULE_CAUGHT_UP",
                               first_due=row["next_run_at"].isoformat(), period=period.payload(),
                               run_id=str(scheduled["id"]), revision=row["revision"])
            elif missed:
                await note(session, ctx, "schedule", row["id"], "SCHEDULE_SKIPPED",
                           first_due=row["next_run_at"].isoformat(), at=now.isoformat(),
                           reason="MISSED_POLICY_SKIP", revision=row["revision"])
            plan = await preview_schedule(session, ctx, schedule, now)
            next_at = datetime.fromisoformat(plan["next"][0]["scheduled_at"]) if plan["next"] else None
    except AppError as exc:
        if exc.retryable:
            raise
        await execute(
            session,
            """UPDATE report_schedules SET enabled=false,next_run_at=NULL,
            spec=jsonb_set(spec,'{enabled}','false'::jsonb) WHERE id=:id""",
            {"id": row["id"]},
        )
        return True
    await execute(
        session, "UPDATE report_schedules SET next_run_at=:next WHERE id=:id", {"next": next_at, "id": row["id"]}
    )
    return True
