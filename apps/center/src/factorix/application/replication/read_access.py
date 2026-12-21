"""Authorize retained mirror data against current permissions, independent of WAN availability."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.replication.policy import resolve_effective_mode
from factorix.modules.common import fetch_all


@dataclass(frozen=True)
class ReadGrant:
    origin: UUID
    kind: str
    fields: frozenset[str] = frozenset()

    def allows(self, path: str | None) -> bool:
        return path in self.fields if self.kind == "model" else path is None


def _grant(source: dict[str, Any], context: dict[str, Any] | None) -> ReadGrant | None:
    if not context or not source["active"] or source["excluded"]:
        return None
    # Resolve policy against the original tree, never the Center business mounts.
    resources = context["resources"] or {}
    resource = source["resource_id"]
    chain: list[str] = []
    while resource:
        node = resources.get(str(resource))
        if not node or node[0] in chain:
            return None
        chain.append(node[0])
        resource = node[1]

    scope = context["export_scope_json"]
    if not isinstance(scope, dict) or scope.get("mode", "ALL") not in {"ALL", "SELECTED"}:
        return None

    def permitted(path: str | None) -> bool:
        mode, _ = resolve_effective_mode(
            export_scope=scope, policy=context, resource_id=chain[0] if chain else None,
            ancestor_resource_ids=chain[1:], source_id=str(source["origin_id"]),
            source_kind=source["kind"], field_path=path,
        )
        # LATEST stops future history replication. Retained and Center-managed
        # samples are still readable while the source remains shared.
        return mode in {"LATEST", "FULL_HISTORY"}

    if not permitted(None):
        return None
    fields: set[str] = set()
    if source["kind"] == "model":
        for field in source["fields_json"] or []:
            path = field.get("path") if isinstance(field, dict) else None
            if not isinstance(path, str) or not path:
                continue
            # The model catalog uses JSON pointers. Older scope rules used dotted paths.
            if all(permitted(name) for name in {path, path.replace("/", ".")}):
                fields.add(path)
        if not fields:
            return None
    return ReadGrant(source["origin_installation_id"], source["kind"], frozenset(fields))


def _evaluate(
    sources: list[dict[str, Any]], contexts: list[dict[str, Any]],
) -> dict[UUID, ReadGrant | None]:
    """Share inherited decisions within this batch. An explicit signal rule always gets its own evaluation."""
    results: dict[UUID, ReadGrant | None] = dict.fromkeys(row["center_id"] for row in sources)
    grouped = defaultdict(list)
    for row in sources:
        if row["active"] and not row["excluded"]:
            grouped[row["origin_installation_id"], row["origin_tenant_id"]].append(row)

    for context in contexts:
        scope = context["export_scope_json"]
        if not isinstance(scope, dict):
            continue
        denied = set(scope.get("denied_signal_ids") or [])
        inherited = []
        overrides = defaultdict(list)
        for rule in context.get("rules_json") or []:
            kind = rule.get("selector_kind")
            if kind in {"resource", "edge"}:
                inherited.append(rule)
            elif kind == "signal":
                overrides[str(rule.get("selector_id"))].append(rule)
        # The resolver handles all precedence. Avoid scanning unrelated signal or model
        # rules and reconstructing the same original ancestry for every sibling.
        base = {**context, "rules_json": inherited, "export_scope_json": {**scope, "denied_signal_ids": []}}
        per_resource: dict[UUID | None, ReadGrant | None] = {}
        rows = grouped[context["origin_installation_id"], context["origin_tenant_id"]]
        for row in rows:
            sid = str(row["origin_id"])
            if row["kind"] == "model":
                grant = _grant(row, context)
            elif sid in denied:
                continue
            elif sid in overrides:
                grant = _grant(row, {**base, "rules_json": overrides[sid] + inherited})
            else:
                rid = row["resource_id"]
                if rid not in per_resource:
                    per_resource[rid] = _grant(row, base)
                grant = per_resource[rid]
            results[row["center_id"]] = grant
    return results


async def replica_grants(
    session: AsyncSession, tenant_id: UUID, ids: list[UUID] | None,
) -> dict[UUID, ReadGrant | None]:
    """Batch permission check. Missing key means unmapped, None means a known but denied mirror.

    The immutable identity map outlives the projection, including after an empty snapshot.
    No positive decisions are cached across requests. Passing ids=None selects all signals
    for pagination, without loading any values.
    """
    if ids == []:
        return {}
    selector = "im.kind='signal'" if ids is None else "im.kind IN ('signal','model') AND im.center_id=ANY(CAST(:ids AS uuid[]))"
    sources = await fetch_all(session, f"""
        SELECT im.center_id, im.kind, im.origin_id, im.origin_installation_id, im.origin_tenant_id,
               COALESCE(rs.center_id, rm.center_id) IS NOT NULL AS active,
               COALESCE(rs.mapped_resource_id, rm.mapped_resource_id) AS resource_id, rm.fields_json,
               COALESCE(c.policy_excluded OR c.effective_mode='LOCAL_ONLY', false) AS excluded
        FROM replica_identity_map im
        LEFT JOIN replica_signals rs ON im.kind='signal' AND rs.tenant_id=im.tenant_id
          AND rs.center_id=im.center_id AND rs.origin_id=im.origin_id
          AND rs.origin_installation_id=im.origin_installation_id AND rs.accessible AND rs.status='ACTIVE'
        LEFT JOIN replica_models rm ON im.kind='model' AND rm.tenant_id=im.tenant_id
          AND rm.center_id=im.center_id AND rm.origin_id=im.origin_id
          AND rm.origin_installation_id=im.origin_installation_id AND rm.accessible AND rm.status='ACTIVE'
        LEFT JOIN replica_source_capabilities c ON c.tenant_id=im.tenant_id AND c.mapped_source_id=im.center_id
        WHERE im.tenant_id=:tid AND {selector}
    """, {"tid": tenant_id, "ids": ids})
    if not sources:
        return {}
    contexts = await fetch_all(session, """
        SELECT f.origin_installation_id, f.origin_tenant_id, t.export_scope_json, p.default_mode, p.rules_json,
               (SELECT jsonb_object_agg(r.center_id::text, jsonb_build_array(r.origin_id, r.mapped_parent_id))
                  FROM replica_resources r JOIN replica_identity_map m
                    ON m.tenant_id=r.tenant_id AND m.center_id=r.center_id AND m.kind='resource'
                   AND m.origin_id=r.origin_id AND m.origin_installation_id=r.origin_installation_id
                   AND m.origin_tenant_id=f.origin_tenant_id
                 WHERE r.tenant_id=f.tenant_id AND r.origin_installation_id=f.origin_installation_id
                   AND r.accessible AND r.status='ACTIVE') AS resources
        FROM fleet_installations f
        JOIN LATERAL (
            SELECT pt.export_scope_json FROM peer_trust pt
            WHERE pt.tenant_id=f.tenant_id AND pt.fleet_installation_id=f.id
              AND pt.peer_installation_id=f.origin_installation_id AND pt.peer_tenant_id=f.origin_tenant_id
              AND pt.direction='CENTER_TO_EDGE' AND pt.peer_role='EDGE'
              AND pt.state IN ('ACTIVE','ROTATING') AND pt.revoked_at IS NULL
              AND (pt.expires_at IS NULL OR pt.expires_at > now())
            ORDER BY pt.key_version DESC LIMIT 1
        ) t ON true
        LEFT JOIN sync_policies p ON p.tenant_id=f.tenant_id AND p.origin_installation_id=f.origin_installation_id
        WHERE f.tenant_id=:tid AND f.origin_installation_id=ANY(CAST(:origins AS uuid[]))
          AND f.enrollment_state='CONFIRMED' AND f.revoked_at IS NULL
    """, {"tid": tenant_id, "origins": list({s["origin_installation_id"] for s in sources})})
    return _evaluate(sources, contexts)
