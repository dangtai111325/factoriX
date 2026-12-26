"""Revisioned templates, schedules and shifts. Mutations are optimistic, auditable and tenant-local."""

from __future__ import annotations
from datetime import UTC, datetime
from uuid import uuid4

from factorix.modules.common import audit, execute, fetch_all, fetch_one, jsonb
from factorix.platform.errors import AppError
from .calendar import upcoming, validate_shifts
from .catalog import resolve, unavailable
from .contracts import Template, Shift


TABLES = {"templates": "report_templates", "shifts": "report_shifts", "schedules": "report_schedules"}


def changed():
    return AppError(409, "REPORT_REVISION_CHANGED", "Reload the current revision and review your changes.")


def check_manage(ctx):
    if not ctx.manage:
        raise AppError(403, "REPORT_MANAGEMENT_REQUIRED", "Report management permission is required.")


async def note(session, ctx, entity, id, action, **fields):
    await audit(
        session,
        tenant_id=ctx.tenant,
        actor_id=ctx.actor,
        entity_type="report_" + entity,
        entity_id=id,
        event_type="REPORT_" + action,
        correlation_id=uuid4().hex,
        before=None,
        after=fields,
    )


async def get(session, tenant, kind, id, *, lock=False):
    row = await fetch_one(
        session,
        f"SELECT * FROM {TABLES[kind]} WHERE tenant_id=:tenant AND id=:id" + (" FOR UPDATE" if lock else ""),
        dict(tenant=tenant, id=id),
    )
    if not row:
        raise unavailable()
    return row


def view(row, ctx, kind):
    result = dict(row["spec"], id=row["id"], revision=row["revision"], can_edit=ctx.manage)
    if kind == "templates":
        result.update(updated_at=row["updated_at"], owner_id=row["owner_id"], can_generate=ctx.manage)
        if not ctx.metrics:
            result["destination_ids"] = []
    if kind == "schedules":
        result.update(next_run_at=row["next_run_at"], last_success_at=row["last_success_at"])
    return result


async def listing(session, ctx, kind, after, limit, q):
    rows = await fetch_all(
        session,
        f"""SELECT * FROM {TABLES[kind]}
        WHERE tenant_id=:tenant AND (CAST(:after AS uuid) IS NULL OR id>:after)
        AND (:q='' OR strpos(lower(name),lower(:q))>0)
        ORDER BY id LIMIT :limit""",
        dict(tenant=ctx.tenant, after=after, q=q.strip(), limit=limit + 1),
    )
    items = []
    for row in rows[:limit]:
        if kind == "templates":
            try:
                await resolve(session, ctx, Template.model_validate(row["spec"]))
            except AppError:
                if not ctx.manage:
                    continue
                items.append({**view(row, ctx, kind), "can_generate": False})
                continue
        items.append(view(row, ctx, kind))
    return dict(items=items, next_cursor=rows[limit - 1]["id"] if len(rows) > limit else None)


async def preview_schedule(session, ctx, schedule, after, *, previous=False):
    shift = None
    if schedule.frequency == "shift":
        row = await get(session, ctx.tenant, "shifts", schedule.shift_id)
        shift = Shift.model_validate(row["spec"])
    return upcoming(schedule, shift, after, previous=previous)


async def check_destinations(session, ctx, draft, ident):
    if draft.destination_ids:
        if not ctx.metrics:
            raise unavailable()
        rows = await fetch_all(
            session,
            """SELECT id FROM integration_outputs
            WHERE tenant_id=:tenant AND trigger='report' AND state IN ('ACTIVE','PAUSED')
              AND id=ANY(:ids) AND (scope_json->'report_ids') ? :template""",
            dict(tenant=ctx.tenant, ids=draft.destination_ids, template=str(ident)),
        )
        if len(rows) != len(draft.destination_ids):
            raise unavailable()


async def save(session, ctx, kind, body, ident=None):
    check_manage(ctx)
    table = TABLES[kind]
    prior = await get(session, ctx.tenant, kind, ident, lock=True) if ident else None
    if prior and body.expected_revision != prior["revision"]:
        raise changed()
    if prior and kind == "templates" and prior["destination_ids"] and not ctx.metrics:
        raise unavailable()
    ident = ident or uuid4()
    revision = prior["revision"] + 1 if prior else 1
    spec = body.payload()
    spec.pop("expected_revision", None)
    params = dict(
        id=ident, tenant=ctx.tenant, actor=ctx.actor, name=body.name, revision=revision, spec=jsonb(spec), kind=kind
    )
    extra = {}
    if kind == "shifts":
        validate_shifts(body)
        if body.factory_id and not await fetch_one(
            session,
            "SELECT id FROM resources WHERE tenant_id=:tenant AND id=:id AND archived_at IS NULL",
            dict(tenant=ctx.tenant, id=body.factory_id),
        ):
            raise unavailable()
        if prior and await fetch_one(
            session,
            "SELECT id FROM report_schedules WHERE tenant_id=:tenant AND shift_id=:id AND enabled LIMIT 1",
            params,
        ):
            raise AppError(409, "SHIFT_IN_USE", "Pause schedules using this shift before changing its boundaries.")
    elif kind == "templates":
        await resolve(session, ctx, body)
        await check_destinations(session, ctx, body, ident)
        if body.shift_id:
            await get(session, ctx.tenant, "shifts", body.shift_id)
        extra = dict(destination_ids=body.destination_ids, shift_id=body.shift_id)
    else:
        template = await get(session, ctx.tenant, "templates", body.template_id)
        if template["destination_ids"] and not ctx.metrics:
            raise unavailable()
        if body.enabled:
            await resolve(session, ctx, Template.model_validate(template["spec"]))
        plan = await preview_schedule(session, ctx, body, datetime.now(UTC))
        next_at = datetime.fromisoformat(plan["next"][0]["scheduled_at"]) if body.enabled and plan["next"] else None
        extra = dict(template_id=body.template_id, enabled=body.enabled, next_run_at=next_at, shift_id=body.shift_id)
    params.update(extra)
    # Column and table names come exclusively from the closed mapping above.
    if prior:
        sets = ["name=:name", "revision=:revision", "spec=CAST(:spec AS jsonb)", "updated_at=now()"]
        sets.extend(f"{key}=:{key}" for key in extra)
        if kind == "schedules":
            sets.append("owner_id=:actor")
        await execute(session, f"UPDATE {table} SET {','.join(sets)} WHERE tenant_id=:tenant AND id=:id", params)
    else:
        columns = ["id", "tenant_id", "owner_id", "name", "revision", "spec", *extra]
        values = [
            ":id",
            ":tenant",
            ":actor",
            ":name",
            ":revision",
            "CAST(:spec AS jsonb)",
            *(f":{key}" for key in extra),
        ]
        await execute(session, f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join(values)})", params)
    await execute(
        session,
        """INSERT INTO report_revisions(tenant_id,kind,entity_id,revision,actor_id,spec)
        VALUES(:tenant,:kind,:id,:revision,:actor,CAST(:spec AS jsonb))""",
        params,
    )
    await note(session, ctx, kind, ident, "DEFINITION_SAVED", revision=revision)
    return view(await get(session, ctx.tenant, kind, ident), ctx, kind)
