"""Console report routes. All downloads require fresh identity and current source permissions."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, get_args
from uuid import UUID

from fastapi import Depends, Header, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.data_api.contracts_v1 import wire_value
from factorix.application.reports import calendar, catalog, definitions, engine, jobs, worker
from factorix.application.reports import contracts as c
from factorix.platform.errors import AppError
from factorix.transport.http.deps import _ids, admin, db_session
from factorix.transport.http.routing import RouteTable

BASE = "/api/v1/reports"
router = RouteTable()


@dataclass(frozen=True)
class Context:
    session: AsyncSession
    who: catalog.Access


async def context(principal: dict = Depends(admin), session: AsyncSession = Depends(db_session, scope="function")):
    return Context(session, await catalog.access(session, *_ids(principal)))


Ctx = Annotated[Context, Depends(context, scope="function")]
Limit = Annotated[int, Query(ge=1, le=100)]
Search = Annotated[str, Query(max_length=128)]


@router.get(BASE + "/info")
async def info(ctx: Ctx):
    caps = ["reports.read", "reports.download"]
    if ctx.who.manage:
        caps.extend(["reports.manage", "reports.generate", "reports.schedule", "reports.shifts"])
    return dict(
        role=ctx.who.role,
        capabilities=caps,
        history_evidence=list(catalog.HISTORY_EVIDENCE),
        templates=list(get_args(c.TemplateKind)),
        limits=dict(
            max_blocks=c.MAX_BLOCKS,
            max_sources=c.MAX_SOURCES,
            max_window_days=c.MAX_DAYS,
            max_preview_rows=c.PREVIEW_ROWS,
        ),
    )


@router.get(BASE + "/sources")
async def sources(
    ctx: Ctx,
    kind: c.SourceKind | None = None,
    q: Search = "",
    origin_id: UUID | None = None,
    cursor: UUID | None = None,
    limit: Limit = 50,
):
    rows, tail = await catalog.sources(
        ctx.session, ctx.who, kind=kind, origin=origin_id, q=q.strip(), after=cursor, limit=limit + 1
    )
    # Keep the last scanned row, even if a policy filter removed a candidate.
    return {
        "items": [catalog.descriptor(row) for row in rows[:limit]],
        "next_cursor": rows[limit - 1]["id"] if tail and len(rows) >= limit else tail,
    }


@router.get(BASE + "/templates")
async def templates(ctx: Ctx, q: Search = "", cursor: UUID | None = None, limit: Limit = 50):
    return await definitions.listing(ctx.session, ctx.who, "templates", cursor, limit, q)


@router.post(BASE + "/templates")
async def create_template(body: c.Template, ctx: Ctx):
    catalog.require_draft_evidence(body)
    return await definitions.save(ctx.session, ctx.who, "templates", body)


@router.put(BASE + "/templates/{report_template_id}")
async def update_template(report_template_id: UUID, body: c.TemplateEdit, ctx: Ctx):
    catalog.require_draft_evidence(body)
    return await definitions.save(ctx.session, ctx.who, "templates", body, report_template_id)


@router.post(BASE + "/templates/{report_template_id}/duplicate")
async def duplicate(report_template_id: UUID, body: c.Revision, ctx: Ctx):
    original = await definitions.get(ctx.session, ctx.who.tenant, "templates", report_template_id)
    if original["revision"] != body.expected_revision:
        raise definitions.changed()
    draft = c.Template.model_validate(original["spec"])
    catalog.require_draft_evidence(draft)
    draft.name = draft.name[:150] + " (copy)"
    draft.destination_ids = []
    return await definitions.save(ctx.session, ctx.who, "templates", draft)


@router.post(BASE + "/templates/preview")
async def preview(body: c.Preview, ctx: Ctx):
    catalog.require_draft_evidence(body.template)
    rows, proof = await jobs.authorization(ctx.session, ctx.who, body.template)
    blocks = []
    left = engine.MAX_READINGS
    try:
        async with asyncio.timeout(15):
            for block in body.template.blocks:
                result, used = await engine.evaluate_block(
                    ctx.session, ctx.who, block, body.range, rows, sample=True, remaining=left
                )
                blocks.append(result)
                left -= used
    except TimeoutError as exc:
        raise AppError(503, "REPORT_PREVIEW_TIMEOUT", "Choose a smaller preview period.", retryable=True) from exc
    if proof != (await jobs.authorization(ctx.session, ctx.who, body.template))[1]:
        raise catalog.unavailable()
    return wire_value(worker.combine(blocks, body.range, sample=True))


@router.get(BASE + "/runs")
async def runs(ctx: Ctx, cursor: UUID | None = None, limit: Limit = 50):
    return await jobs.listing(ctx.session, ctx.who, cursor, limit)


@router.get(BASE + "/runs/{run_id}")
async def run(run_id: UUID, ctx: Ctx):
    return await jobs.describe(ctx.session, ctx.who, await jobs.find(ctx.session, ctx.who, run_id))


@router.post(BASE + "/runs")
async def generate(body: c.Generate, ctx: Ctx, idempotency_key: Annotated[UUID | None, Header()] = None):
    template = await definitions.get(ctx.session, ctx.who.tenant, "templates", body.template_id, lock=True)
    if template["revision"] != body.expected_revision:
        raise definitions.changed()
    row = await jobs.enqueue(ctx.session, ctx.who, template, body.range, scope=body.scope, request_key=idempotency_key)
    return await jobs.describe(ctx.session, ctx.who, row, verify=False)


@router.post(BASE + "/runs/{run_id}/cancel")
async def cancel(run_id: UUID, ctx: Ctx):
    return await jobs.cancel(ctx.session, ctx.who, run_id)


@router.post(BASE + "/runs/{run_id}/regenerate")
async def regenerate(run_id: UUID, ctx: Ctx):
    prior = await jobs.find(ctx.session, ctx.who, run_id, lock=True)
    if prior["status"] in ("QUEUED", "GENERATING"):
        raise definitions.changed()
    template = await definitions.get(ctx.session, ctx.who.tenant, "templates", prior["template_id"])
    snapshot = prior["snapshot"]
    row = await jobs.enqueue(
        ctx.session,
        ctx.who,
        template,
        c.Period.model_validate(snapshot["range"]),
        scope=c.Scope.model_validate(snapshot["template"]["scope"]),
        prior=prior,
    )
    return await jobs.describe(ctx.session, ctx.who, row, verify=False)


async def download(ctx, run_id, fmt, request):
    async def revalidate_session():
        principal = await admin(request, ctx.session)
        if _ids(principal) != (ctx.who.tenant, ctx.who.actor):
            raise catalog.unavailable()

    data = await jobs.download(ctx.session, ctx.who, run_id, fmt, revalidate_session=revalidate_session)
    return Response(
        content=data,
        media_type="application/pdf" if fmt == "pdf" else "text/csv",
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": f'attachment; filename="report-{run_id}.{fmt}"',
        },
    )


@router.get(BASE + "/runs/{run_id}/pdf")
async def pdf(run_id: UUID, ctx: Ctx, request: Request):
    return await download(ctx, run_id, "pdf", request)


@router.get(BASE + "/runs/{run_id}/csv")
async def csv(run_id: UUID, ctx: Ctx, request: Request):
    return await download(ctx, run_id, "csv", request)


@router.get(BASE + "/schedules")
async def schedules(ctx: Ctx, q: Search = "", cursor: UUID | None = None, limit: Limit = 50):
    return await definitions.listing(ctx.session, ctx.who, "schedules", cursor, limit, q)


@router.post(BASE + "/schedules")
async def create_schedule(body: c.Schedule, ctx: Ctx):
    return await definitions.save(ctx.session, ctx.who, "schedules", body)


@router.put(BASE + "/schedules/{schedule_id}")
async def update_schedule(schedule_id: UUID, body: c.ScheduleEdit, ctx: Ctx):
    return await definitions.save(ctx.session, ctx.who, "schedules", body, schedule_id)


@router.post(BASE + "/schedules/preview")
async def preview_schedule(body: c.Schedule, ctx: Ctx):
    return await definitions.preview_schedule(ctx.session, ctx.who, body, datetime.now(UTC))


@router.get(BASE + "/shifts")
async def shifts(ctx: Ctx, q: Search = "", cursor: UUID | None = None, limit: Limit = 50):
    return await definitions.listing(ctx.session, ctx.who, "shifts", cursor, limit, q)


@router.post(BASE + "/shifts")
async def create_shift(body: c.Shift, ctx: Ctx):
    return await definitions.save(ctx.session, ctx.who, "shifts", body)


@router.put(BASE + "/shifts/{shift_id}")
async def update_shift(shift_id: UUID, body: c.ShiftEdit, ctx: Ctx):
    return await definitions.save(ctx.session, ctx.who, "shifts", body, shift_id)


@router.post(BASE + "/shifts/preview")
async def preview_shift(body: c.ShiftPreview, ctx: Ctx):
    return calendar.shifts(body.shift, body.date)
