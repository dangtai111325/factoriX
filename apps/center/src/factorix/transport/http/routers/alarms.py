"""Owner rule authoring, operator acknowledgement and read-only incident history."""

from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.alarms import service, views
from factorix.application.alarms.contracts import (
    Acknowledge,
    Preview,
    Revision,
    RuleDraft,
    RuleEdit,
    Severity,
    SourceKind,
)
from factorix.application.alarms.evaluator import preview as simulate
from factorix.application.alarms.sources import catalog, valid_source
from factorix.modules.common import fetch_all
from factorix.platform.permissions import ADMINISTRATOR, CONFIG_WRITE, CONNECTIONS_OPERATE, principal_role
from factorix.transport.http.deps import _ids, admin, db_session
from factorix.transport.http.routing import RouteTable

router = RouteTable()
BASE = "/api/v1/alarms"


@dataclass
class AlarmContext:
    session: AsyncSession
    tenant: UUID
    actor: UUID
    permissions: set
    installation: UUID
    role: str
    actor_labels: bool = False

    @property
    def can_ack(self):
        return CONNECTIONS_OPERATE in self.permissions


async def context(principal: dict = Depends(admin), session: AsyncSession = Depends(db_session, scope="function")):
    tenant, actor = _ids(principal)
    node = await service.profile(session, tenant)
    return AlarmContext(
        session, tenant, actor, set(principal["permissions"]), node["installation_id"], node["role"],
        actor_labels=principal_role(principal) == ADMINISTRATOR,
    )


Ctx = Annotated[AlarmContext, Depends(context, scope="function")]
Limit = Annotated[int, Query(ge=1, le=200)]


@router.get(BASE + "/info")
async def info(ctx: Ctx):
    capabilities = ["alarms.read"]
    if ctx.can_ack:
        capabilities.append("alarms.ack")
    if CONFIG_WRITE in ctx.permissions:
        capabilities.append("alarms.manage")
    return {"role": ctx.role, "capabilities": capabilities}


@router.get(BASE + "/sources")
async def sources(
    ctx: Ctx,
    kind: SourceKind | None = None,
    q: str = Query("", max_length=256),
    cursor: UUID | None = None,
    limit: Limit = 50,
):
    rows = await catalog(
        ctx.session, ctx.tenant, ctx.installation, ctx.role, kind=kind, q=q, after=cursor, limit=limit + 1
    )
    return {"items": rows[:limit], "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None}


@router.get(BASE + "/rules")
async def rules(
    ctx: Ctx,
    q: str = Query("", max_length=256),
    enabled: bool | None = None,
    cursor: UUID | None = None,
    limit: Limit = 50,
):
    rows = await fetch_all(
        ctx.session,
        """SELECT * FROM alarm_rules WHERE tenant_id=:tenant AND origin_id=:installation
       AND (:q='' OR strpos(lower(name || ' ' || source_label),lower(:q))>0)
       AND (CAST(:enabled AS boolean) IS NULL OR enabled=:enabled)
       AND (CAST(:after AS uuid) IS NULL OR id>:after) ORDER BY id LIMIT :limit""",
        {
            "tenant": ctx.tenant,
            "installation": ctx.installation,
            "q": q.strip(),
            "enabled": enabled,
            "after": cursor,
            "limit": limit + 1,
        },
    )
    return {
        "items": [service.rule_view(r) for r in rows[:limit]],
        "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None,
    }


@router.post(BASE + "/rules")
async def create(body: RuleDraft, ctx: Ctx):
    return await service.save_rule(ctx.session, ctx.tenant, ctx.actor, body)


@router.get(BASE + "/rules/{rule_id}")
async def rule(rule_id: UUID, ctx: Ctx):
    return service.rule_view(await service.rule_record(ctx.session, ctx.tenant, rule_id))


@router.get(BASE + "/rules/{rule_id}/revisions")
async def revisions(rule_id: UUID, ctx: Ctx, limit: Limit = 50):
    await service.rule_record(ctx.session, ctx.tenant, rule_id)
    rows = await fetch_all(
        ctx.session,
        """SELECT revision,spec,actor,reason,occurred_at FROM alarm_rule_revisions
        WHERE tenant_id=:tenant AND rule_id=:id ORDER BY revision DESC LIMIT :limit""",
        {"tenant": ctx.tenant, "id": rule_id, "limit": limit},
    )
    return {"items": rows}


@router.put(BASE + "/rules/{rule_id}")
async def edit(rule_id: UUID, body: RuleEdit, ctx: Ctx):
    draft = RuleDraft.model_validate(body.model_dump(exclude={"expected_revision", "change_reason"}))
    return await service.save_rule(
        ctx.session,
        ctx.tenant,
        ctx.actor,
        draft,
        rule_id=rule_id,
        expected_revision=body.expected_revision,
        reason=body.change_reason,
    )


@router.post(BASE + "/rules/{rule_id}/duplicate")
async def duplicate(rule_id: UUID, body: Revision, ctx: Ctx):
    current = await service.rule_record(ctx.session, ctx.tenant, rule_id, lock=True)
    if current["revision"] != body.expected_revision:
        raise service.changed()
    copied = {**current["spec"], "enabled": False, "name": current["name"][:150] + " (copy)"}
    return await service.save_rule(ctx.session, ctx.tenant, ctx.actor, RuleDraft.model_validate(copied))


@router.post(BASE + "/preview")
async def preview(body: Preview, ctx: Ctx):
    available = await catalog(
        ctx.session,
        ctx.tenant,
        ctx.installation,
        ctx.role,
        kind=body.rule.source_kind,
        source_id=body.rule.source_id,
        limit=1,
    )
    if not available or not valid_source(body.rule, available[0]):
        raise service.unavailable()
    return simulate(body)


@router.get(BASE + "/filter-options")
async def filter_options(ctx: Ctx, kind: Literal["origin", "factory", "asset"],
                         origin_id: UUID | None = None, factory_id: UUID | None = None,
                         q: str = Query("", max_length=256), cursor: UUID | None = None, limit: Limit = 50):
    return await views.filter_options(ctx.session, ctx.tenant, kind, origin_id=origin_id,
                                      factory_id=factory_id, q=q, after=cursor, limit=limit)


@router.get(BASE + "/incidents")
async def incidents(
    ctx: Ctx,
    state: Literal["active", "needs_action", "all"] = "all",
    severity: Severity | None = None,
    origin_id: UUID | None = None,
    factory_id: UUID | None = None,
    asset_id: UUID | None = None,
    cause_id: UUID | None = None,
    rule_id: UUID | None = None,
    source_id: UUID | None = None,
    q: str = Query("", max_length=256),
    cursor: UUID | None = None,
    limit: Limit = 50,
    show_all_levels: bool = False,
):
    params = views.args(
        ctx.tenant, state=state, severity=severity or "", origin_id=origin_id, factory_id=factory_id,
        asset_id=asset_id, cause_id=cause_id, rule_id=rule_id, source_id=source_id, q=q
    )
    return await views.incidents(
        ctx.session, params, after=cursor, limit=limit, can_ack=ctx.can_ack,
        show_all_levels=show_all_levels, actor_labels=ctx.actor_labels,
    )


@router.get(BASE + "/incidents/{incident_id}")
async def incident(incident_id: UUID, ctx: Ctx):
    result = await views.incidents(
        ctx.session, views.args(ctx.tenant, incident_id=incident_id), limit=1, can_ack=ctx.can_ack,
        actor_labels=ctx.actor_labels,
    )
    if not result["items"]:
        raise service.unavailable()
    return result["items"][0]


@router.post(BASE + "/incidents/{incident_id}/ack")
async def acknowledge(incident_id: UUID, body: Acknowledge, ctx: Ctx):
    await service.ack(ctx.session, ctx.tenant, ctx.actor, incident_id, body.note, body.expected_revision)
    return await incident(incident_id, ctx)


@router.get(BASE + "/history")
async def history(ctx: Ctx, incident_id: UUID | None = None, cursor: UUID | None = None, limit: Limit = 50):
    return await views.timeline(
        ctx.session, ctx.tenant, incident_id=incident_id, after=cursor, limit=limit, actor_labels=ctx.actor_labels,
    )


@router.get(BASE + "/counts")
async def counts(ctx: Ctx):
    return await views.counts(ctx.session, ctx.tenant)
