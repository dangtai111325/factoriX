"""Internal source authorization. Replica access follows the active peer policy on every use."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID, uuid5

from factorix.application.data_api.signal_reader import physical_modes
from factorix.application.replication.read_access import replica_grants
from factorix.modules.common import fetch_all, fetch_one
from factorix.modules.model_field_units import LOCAL_FIELD_UNIT
from factorix.modules.history_repository import get_model_snapshot_provider
from factorix.platform.errors import AppError
from factorix.platform.permissions import ADMIN_SYSTEM, CONFIG_WRITE, HISTORY_READ, permissions_for_role

from .contracts import Header, Template, Scope


# engine.read() currently maps neither batch identity nor confirmed reset markers
# for any history source. Only advertise evidence that reaches each Reading.
HISTORY_EVIDENCE: tuple[str, ...] = ()


def require_draft_evidence(template: Template) -> None:
    """Validate selections on new API drafts without invalidating saved snapshots and artifacts."""
    for binding in template.bindings():
        if binding.method == "batch_sum" and "batch_id" not in HISTORY_EVIDENCE:
            raise AppError(
                422, "BATCH_PROVENANCE_UNAVAILABLE", "Batch total requires batch IDs in history. Choose another method."
            )
        if binding.reset_policy == "declared_reset" and "reset_marker" not in HISTORY_EVIDENCE:
            raise AppError(
                422, "RESET_PROVENANCE_UNAVAILABLE",
                "Declared reset requires confirmed reset markers in history. Choose another reset policy.",
            )


@dataclass(frozen=True, slots=True)
class Access:
    tenant: UUID
    actor: UUID
    installation: UUID
    role: str
    permissions: frozenset[str]

    @property
    def manage(self):
        return CONFIG_WRITE in self.permissions

    @property
    def metrics(self):
        return ADMIN_SYSTEM in self.permissions


def unavailable():
    return AppError(404, "REPORT_UNAVAILABLE", "The report or a required source is unavailable.")


async def access(session, tenant, actor):
    row = await fetch_one(
        session,
        """SELECT i.installation_id,i.role,a.role AS account_role
        FROM admin_accounts a CROSS JOIN installation_profile i
        WHERE a.tenant_id=:tenant AND a.id=:actor AND a.disabled_at IS NULL AND i.singleton_id=1""",
        dict(tenant=tenant, actor=actor),
    )
    permissions = frozenset(permissions_for_role(row["account_role"])) if row else frozenset()
    if HISTORY_READ not in permissions:
        raise unavailable()
    return Access(tenant, actor, row["installation_id"], row["role"], permissions)


_QUERY = """
WITH RECURSIVE assets AS (
    SELECT id,parent_id,name,CAST(:installation AS uuid) AS origin_id FROM resources
       WHERE tenant_id=:tenant AND archived_at IS NULL AND status='ACTIVE'
    UNION ALL SELECT center_id,mapped_parent_id,name,origin_installation_id FROM replica_resources
       WHERE tenant_id=:tenant AND accessible AND status='ACTIVE'
), tree AS (
    SELECT id,origin_id,ARRAY[id] AS path,name::text AS label FROM assets WHERE parent_id IS NULL
    UNION ALL SELECT a.id,a.origin_id,t.path||a.id,t.label||' / '||a.name
      FROM assets a JOIN tree t ON t.id=a.parent_id AND t.origin_id=a.origin_id
      WHERE NOT a.id=ANY(t.path) AND cardinality(t.path)<64
), sources AS (
    SELECT s.id, 'signal'::text AS kind, CAST(:installation AS uuid) AS origin_id,
        s.display_name AS label,s.data_type,s.unit,s.version AS schema_revision,s.expected_interval_ms,
        COALESCE(e.active_epoch,1) AS epoch,false AS replica,s.resource_id,'[]'::jsonb AS history_modes,
        NULL::uuid AS model_id,NULL::uuid AS field_id,NULL::text AS field_path,NULL::timestamptz AS valid_from
      FROM signal_definitions s LEFT JOIN telemetry_generations e ON e.tenant_id=s.tenant_id
     WHERE s.tenant_id=:tenant AND s.status='ACTIVE'
    UNION ALL
    SELECT s.center_id,'signal',s.origin_installation_id,s.display_name,s.data_type,s.unit,s.version,s.expected_interval_ms,
        e.current_epoch,true,s.mapped_resource_id,
        CASE WHEN c.effective_mode='FULL_HISTORY' THEN c.history_modes_json ELSE '[]'::jsonb END,NULL,NULL,NULL,NULL
      FROM replica_signals s JOIN replica_source_capabilities c ON c.tenant_id=s.tenant_id AND c.mapped_source_id=s.center_id
      JOIN replica_identity_map m ON m.tenant_id=s.tenant_id AND m.center_id=s.center_id AND m.kind='signal'
           AND m.origin_installation_id=s.origin_installation_id AND m.origin_id=s.origin_id
      JOIN replica_origin_epochs e ON e.tenant_id=m.tenant_id AND e.origin_installation_id=m.origin_installation_id
           AND e.origin_tenant_id=m.origin_tenant_id
     WHERE s.tenant_id=:tenant AND s.status='ACTIVE' AND s.accessible AND NOT c.policy_excluded AND c.effective_mode IN ('FULL_HISTORY','LATEST')
    UNION ALL
    SELECT i.point_id,'model_field',CAST(:installation AS uuid),g.display_name||' / '||i.field_path,
           i.data_type,""" + LOCAL_FIELD_UNIT + """ AS unit,g.version,g.sample_ms,COALESCE(e.active_epoch,1),false,g.resource_id,
           '[]'::jsonb,g.id,i.field_id,i.field_path,i.valid_from
      FROM integration_model_fields i JOIN output_groups g ON g.tenant_id=i.tenant_id AND g.id=i.model_id
      LEFT JOIN telemetry_generations e ON e.tenant_id=g.tenant_id
     WHERE i.tenant_id=:tenant AND NOT i.replica AND i.active AND g.status='ACTIVE' AND g.version=i.schema_revision
    UNION ALL
    SELECT CAST(:journal AS uuid),'alarm_journal',CAST(:installation AS uuid),'Alarm journal','journal',NULL,
        1,NULL,1,false,NULL,'[]'::jsonb,NULL,NULL,NULL,NULL
    UNION ALL
    SELECT CAST(:metrics AS uuid),'operational_metric',CAST(:installation AS uuid),'Integration activity','metrics',NULL,
        1,60000,1,false,NULL,'[]'::jsonb,NULL,NULL,NULL,NULL WHERE CAST(:allow_metrics AS boolean)
)
SELECT s.*,t.path AS ancestors,concat_ws(' / ',t.label,s.label) AS path
 FROM sources s LEFT JOIN tree t ON t.id=s.resource_id AND t.origin_id=s.origin_id
 WHERE (s.resource_id IS NULL OR t.id IS NOT NULL)
 AND (CAST(:ids AS uuid[]) IS NULL OR s.id=ANY(CAST(:ids AS uuid[])))
 AND (CAST(:origin AS uuid) IS NULL OR s.origin_id=:origin)
 AND (CAST(:kind AS text) IS NULL OR s.kind=:kind)
 AND (CAST(:after AS uuid) IS NULL OR s.id>:after)
 AND (:q='' OR strpos(lower(concat_ws(' / ',t.label,s.label)),lower(:q))>0)
 ORDER BY s.id LIMIT :limit
"""


async def sources(session, ctx, *, ids=None, kind=None, origin=None, after=None, q="", limit=51):
    raw = await fetch_all(
        session,
        _QUERY,
        dict(
            tenant=ctx.tenant,
            installation=ctx.installation,
            journal=uuid5(ctx.installation, "reports/alarms"),
            metrics=uuid5(ctx.installation, "reports/integrations"),
            allow_metrics=ctx.metrics,
            ids=ids,
            kind=kind,
            origin=origin,
            after=after,
            q=q,
            limit=limit,
        ),
    )
    replicas = [r["id"] for r in raw if r["replica"]]
    grants = await replica_grants(session, ctx.tenant, replicas) if replicas else {}
    allowed = [
        r
        for r in raw
        if not r["replica"] or ((g := grants.get(r["id"])) and g.origin == r["origin_id"] and g.kind == "signal")
    ]
    modes = await physical_modes(session, ctx.tenant, [r for r in allowed if r["kind"] == "signal"])
    for row in allowed:
        if row["kind"] == "model_field":
            row["modes"] = {"snapshot": None} if get_model_snapshot_provider() else {}
        else:
            row["modes"] = modes.get(row["id"], {})
    return allowed, raw[-1]["id"] if len(raw) == limit else None


def descriptor(row):
    return {
        k: row[k]
        for k in (
            "id",
            "kind",
            "origin_id",
            "label",
            "path",
            "data_type",
            "unit",
            "schema_revision",
            "expected_interval_ms",
        )
    } | {
        "history_modes": list(row["modes"]),
        "available_from": None,
        "available_to": None,
        "latest_only": row["kind"] in {"signal", "model_field"} and not row["modes"],
    }


def in_scope(row, scope: Scope):
    for key in type(scope).model_fields:
        ids = getattr(scope, key)
        if not ids:
            continue
        if key == "origin_ids":
            if row["kind"] != "alarm_journal" and row["origin_id"] not in ids:
                return False
        elif key == "model_ids":
            if row["model_id"] not in ids:
                return False
        elif not set(ids).intersection(row["ancestors"] or []):
            return False
    return True


async def resolve(session, ctx, template: Template):
    if any(isinstance(block, Header) and block.logo_id for block in template.blocks):
        raise AppError(422, "REPORT_LOGO_UNAVAILABLE", "No approved company logo is configured for this installation.")
    bindings = template.bindings()
    ids = list({b.source_id for b in bindings})
    items, _ = await sources(session, ctx, ids=ids, limit=len(ids) + 1) if ids else ([], None)
    by_id = {r["id"]: r for r in items}
    if len(items) != len(ids) or len(by_id) != len(ids):
        raise unavailable()
    # The journal is installation-local but can contain transitions from several peers.
    if any(row["kind"] == "alarm_journal" for row in items):
        origins = set(template.scope.origin_ids)
        peers = origins - {ctx.installation}
        if peers:
            confirmed = await fetch_all(
                session,
                """
                SELECT origin_installation_id FROM fleet_installations
                WHERE tenant_id=:tenant AND enrollment_state='CONFIRMED' AND revoked_at IS NULL
                  AND origin_installation_id=ANY(CAST(:peers AS uuid[]))
                """,
                {"tenant": ctx.tenant, "peers": list(peers)},
            )
            if peers != {r["origin_installation_id"] for r in confirmed}:
                raise unavailable()
        for row in items:
            if row["kind"] == "alarm_journal":
                row["journal_origins"] = sorted(origins) or None
    for b in bindings:
        row = by_id[b.source_id]
        if (
            row["origin_id"] != b.origin_id
            or row["kind"] != b.kind
            or row["unit"] != b.unit
            or row["schema_revision"] != b.schema_revision
            or not in_scope(row, template.scope)
        ):
            raise unavailable()
        if b.mode and b.mode not in row["modes"]:
            raise AppError(409, "HISTORY_UNAVAILABLE", "Choose an available history mode for every source.")
    return by_id


def fingerprint(items):
    return {
        str(i): [
            row["epoch"],
            row["schema_revision"],
            str(row["origin_id"]),
            {mode: str(dataset) for mode, dataset in row["modes"].items()},
        ]
        for i, row in items.items()
    }
