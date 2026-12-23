"""Deterministic replication policy precedence, validation, and Center-Edge policy exchange."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.installation import get_profile
from factorix.application.replication.catalog_export import canonical_hash, canonical_json
from factorix.application.replication.peer_lock import lock_replica_peer
from factorix.modules.common import as_uuid, audit, execute, fetch_all, fetch_one, utcnow
from factorix.platform.errors import AppError

VALID_MODES = frozenset({"LOCAL_ONLY", "LATEST", "FULL_HISTORY"})
VALID_SELECTORS = frozenset({"edge", "resource", "signal", "model", "field"})
VALID_HISTORY_MODES = frozenset({"signal_operational", "signal_recorded", "model_snapshot", "model_recorded"})


def validate_policy_payload(
    *,
    default_mode: str,
    rules: list[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]], str]:
    mode = (default_mode or "LATEST").strip().upper()
    if mode not in VALID_MODES:
        raise AppError(422, "INVALID_POLICY_MODE", f"Mode must be one of {sorted(VALID_MODES)}.")

    cleaned_rules: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str]] = set()
    for raw in rules:
        skind = str(raw.get("selector_kind") or "").strip().lower()
        sid = str(raw.get("selector_id") or "").strip()
        fpath = str(raw.get("field_path") or "").strip()
        rmode = str(raw.get("mode") or "").strip().upper()
        if skind not in VALID_SELECTORS or not sid or rmode not in VALID_MODES:
            raise AppError(422, "INVALID_POLICY_RULE", "Each rule requires valid selector_kind, selector_id, and mode.")
        if skind == "field" and not fpath:
            raise AppError(422, "INVALID_POLICY_RULE", "Field policy rule requires non-empty field_path.")

        dedup_key = (skind, sid, fpath)
        if dedup_key in seen_keys:
            raise AppError(
                422,
                "DUPLICATE_POLICY_RULE",
                f"Duplicate rule for selector ({skind}, {sid}, {fpath or '*'}). Replace existing rule cleanly.",
            )
        seen_keys.add(dedup_key)

        modes = raw.get("history_modes")
        if modes is not None and (not isinstance(modes, list) or any(not isinstance(m, str) or not m.strip() for m in modes)):
            raise AppError(422, "INVALID_HISTORY_MODE", "History modes must be a list of nonempty names.")
        hmodes = [m.strip() for m in modes or []]
        if len(set(hmodes)) != len(hmodes):
            raise AppError(422, "INVALID_HISTORY_MODE", "History modes must be distinct.")
        if type(raw.get("priority") or 0) is not int:
            raise AppError(422, "INVALID_POLICY_RULE", "Priority must be an integer.")
        if rmode == "FULL_HISTORY":
            if not hmodes:
                hmodes = ["signal_operational"] if skind in {"resource", "signal", "edge"} else ["model_recorded"]
            if any(hm not in VALID_HISTORY_MODES for hm in hmodes):
                raise AppError(422, "INVALID_HISTORY_MODE", "Unsupported history_modes selection.")

        cleaned_rules.append(
            {
                "rule_id": str(raw.get("rule_id") or uuid4()),
                "selector_kind": skind,
                "selector_id": sid,
                "field_path": fpath or None,
                "mode": rmode,
                "history_modes": hmodes if rmode == "FULL_HISTORY" else [],
                "start_at": raw.get("start_at"),
                "priority": int(raw.get("priority") or 0),
            }
        )

    phash = canonical_hash({"default_mode": mode, "rules": cleaned_rules})
    return mode, cleaned_rules, phash


async def load_resource_ancestors(session: AsyncSession, tenant_id: UUID) -> dict[str, list[str]]:
    """Build parent ancestor chain `[parent_id, grandparent_id, ...]` for every resource in a tenant (EDGE-009)."""
    if not hasattr(session, "execute"):
        return {}
    rows = await fetch_all(
        session,
        "SELECT id, parent_id FROM resources WHERE tenant_id = :tid",
        {"tid": tenant_id},
    )
    parent_by_id: dict[str, str | None] = {
        str(r["id"]): (str(r["parent_id"]) if r.get("parent_id") else None)
        for r in rows
    }
    ancestors: dict[str, list[str]] = {}
    for rid in parent_by_id:
        chain: list[str] = []
        seen = {rid}
        cur = parent_by_id.get(rid)
        while cur and cur not in seen:
            chain.append(cur)
            seen.add(cur)
            cur = parent_by_id.get(cur)
        ancestors[rid] = chain
    return ancestors


def filter_model_body(
    body_obj: Any,
    *,
    model_id: str,
    resource_id: str | None,
    ancestors: list[str] | None,
    export_scope: dict[str, Any] | None,
    policy: dict[str, Any] | None,
) -> tuple[Any, list[str]]:
    """Strip any LOCAL_ONLY / denied nested fields from a Data Model JSON body (EDGE-009, R13).

    Returns ``(sanitized_body, excluded_field_paths)``. If ``body_obj`` is not a dict, returns ``(body_obj, [])``.
    """
    if isinstance(body_obj, str):
        try:
            parsed = json.loads(body_obj)
        except Exception:
            return body_obj, []
    else:
        parsed = body_obj
    if not isinstance(parsed, dict):
        return parsed, []

    excluded: list[str] = []

    def _walk(node: Any, prefix: str) -> Any:
        if isinstance(node, dict):
            out: dict[str, Any] = {}
            for k, v in node.items():
                path = f"{prefix}.{k}" if prefix else str(k)
                if isinstance(v, dict):
                    sub = _walk(v, path)
                    if isinstance(sub, dict) and sub:
                        out[k] = sub
                else:
                    mode, _ = resolve_effective_mode(
                        export_scope=export_scope,
                        policy=policy,
                        resource_id=resource_id,
                        ancestor_resource_ids=ancestors,
                        source_kind="model",
                        source_id=model_id,
                        field_path=path,
                    )
                    if mode == "LOCAL_ONLY":
                        excluded.append(path)
                    else:
                        out[k] = v
            return out
        return node

    sanitized = _walk(parsed, "")
    return sanitized, excluded


def is_record_authorized(
    *,
    stream_kind: str,
    export_scope: dict[str, Any] | None,
    policy: dict[str, Any] | None,
    resource_id: str | None = None,
    ancestor_resource_ids: list[str] | None = None,
    source_kind: str = "signal",
    source_id: str = "",
    field_path: str | None = None,
) -> bool:
    """Shared export authorization check used by metadata export, capture, outbox delivery, and backfill (EDGE-009)."""
    eff_mode, hmodes = resolve_effective_mode(
        export_scope=export_scope,
        policy=policy,
        resource_id=resource_id,
        ancestor_resource_ids=ancestor_resource_ids,
        source_kind=source_kind,
        source_id=source_id,
        field_path=field_path,
    )
    if eff_mode == "LOCAL_ONLY":
        return False
    if stream_kind in {"latest_signal", "latest_model"}:
        return True
    if eff_mode != "FULL_HISTORY":
        return False
    if not hmodes:
        return stream_kind in {"signal_operational", "model_recorded"}
    return stream_kind in hmodes


def resolve_effective_mode(
    *,
    export_scope: dict[str, Any] | None,
    policy: dict[str, Any] | None,
    resource_id: str | None = None,
    ancestor_resource_ids: list[str] | None = None,
    source_kind: str = "signal",
    source_id: str = "",
    field_path: str | None = None,
) -> tuple[str, list[str]]:
    """Deterministic precedence: local_deny > field > signal/model > closest ancestor resource > Edge default."""
    scope = export_scope or {}
    denied = scope.get("denied_resource_ids")
    selected = str(scope.get("mode") or "ALL").upper() == "SELECTED"
    ancestors = ancestor_resource_ids or ()
    if denied or selected:
        chain = {str(item) for item in ancestors}
        if resource_id:
            chain.add(str(resource_id))
        if denied and not chain.isdisjoint(map(str, denied)):
            return "LOCAL_ONLY", []
        if selected and chain.isdisjoint(map(str, scope.get("resource_ids") or ())):
            return "LOCAL_ONLY", []
    if source_kind == "signal" and scope.get("denied_signal_ids") and source_id in map(str, scope["denied_signal_ids"]):
        return "LOCAL_ONLY", []
    if field_path and scope.get("denied_field_paths") and field_path in map(str, scope["denied_field_paths"]):
        return "LOCAL_ONLY", []

    pol = policy or {}
    rules = pol.get("rules_json") or pol.get("rules") or ()
    if field_path and source_id:
        for rule in rules:
            if (rule.get("selector_kind") == "field" and str(rule.get("selector_id")) == source_id
                    and rule.get("field_path") == field_path):
                return str(rule["mode"]), list(rule.get("history_modes") or [])
    for rule in rules:
        if rule.get("selector_kind") == source_kind and str(rule.get("selector_id")) == source_id:
            return str(rule["mode"]), list(rule.get("history_modes") or [])

    # Inherited rules have lower precedence. Index once for this lookup instead
    # of scanning all rules for each ancestor. Preserve first-match semantics.
    if rules:
        resources: dict[str, dict[str, Any]] = {}
        origin = str(pol.get("origin_installation_id") or "")
        edge_rule = None
        for rule in rules:
            kind = rule.get("selector_kind")
            if kind == "resource":
                resources.setdefault(str(rule.get("selector_id")), rule)
            elif kind == "edge" and origin and edge_rule is None and str(rule.get("selector_id")) == origin:
                edge_rule = rule
        match = resources.get(str(resource_id)) if resource_id else None
        if match is None and resources:
            for ancestor in ancestors:
                match = resources.get(str(ancestor))
                if match is not None:
                    break
        if match is None:
            match = edge_rule
        if match is not None:
            return str(match["mode"]), list(match.get("history_modes") or [])

    def_mode = str(pol.get("default_mode") or "LATEST").upper()
    return def_mode, ["signal_operational"] if def_mode == "FULL_HISTORY" else []


async def get_edge_policy(session: AsyncSession, *, tenant_id: UUID, fleet_id: UUID | None = None) -> dict[str, Any]:
    if fleet_id is not None:
        fleet = await fetch_one(
            session,
            "SELECT id, origin_installation_id, label FROM fleet_installations WHERE id = :fid AND tenant_id = :tid",
            {"fid": fleet_id, "tid": tenant_id},
        )
        if fleet is None:
            raise AppError(404, "NOT_FOUND", "Edge installation not found.")
        oiid = as_uuid(fleet["origin_installation_id"])
    else:
        prof = await get_profile(session)
        if prof is None:
            raise AppError(409, "INSTALLATION_NOT_INITIALIZED", "Setup required.")
        oiid = as_uuid(prof["installation_id"])

    pol = await fetch_one(
        session,
        "SELECT * FROM sync_policies WHERE tenant_id = :tid AND origin_installation_id = :oid",
        {"tid": tenant_id, "oid": oiid},
    )
    st = await fetch_one(
        session,
        "SELECT * FROM sync_policy_status WHERE tenant_id = :tid AND origin_installation_id = :oid",
        {"tid": tenant_id, "oid": oiid},
    )
    return {
        "origin_installation_id": str(oiid),
        "revision": int((pol or {}).get("revision") or 1),
        "default_mode": str((pol or {}).get("default_mode") or "LATEST"),
        "rules": list((pol or {}).get("rules_json") or []),
        "policy_hash": (pol or {}).get("policy_hash") or "",
        "desired_revision": int((st or {}).get("desired_revision") or (pol or {}).get("revision") or 1),
        "applied_revision": int((st or {}).get("applied_revision") or 0),
        "status": str((st or {}).get("status") or "PENDING"),
        "diagnostics": dict((st or {}).get("diagnostics_json") or {}),
    }


async def _validate_changed_selectors(
    session: AsyncSession, *, tenant_id: UUID, origin: UUID, origin_tenant: UUID,
    rules: list[dict[str, Any]], previous: list[dict[str, Any]],
) -> None:
    """Resolve origin IDs, never Center IDs. Retain unchanged retired selectors."""
    old = {canonical_json(rule) for rule in previous}
    pending: dict[str, list[dict[str, Any]]] = {}
    for rule in rules:
        if canonical_json(rule) in old:
            continue
        kind = rule["selector_kind"]
        sid = rule["selector_id"]
        try:
            if str(UUID(sid)) != sid:
                raise ValueError
        except ValueError:
            raise AppError(422, "INVALID_POLICY_SELECTOR", "An origin UUID is required.") from None
        if kind != "field" and rule["field_path"] is not None:
            raise AppError(422, "INVALID_POLICY_SELECTOR", "Only field rules can specify a field path.")
        if kind == "edge":
            if sid != str(origin):
                raise AppError(422, "INVALID_POLICY_SELECTOR", "Edge selector must match the selected installation.")
            continue
        allowed = {
            "resource": {"signal_operational", "signal_recorded"},
            "signal": {"signal_operational", "signal_recorded"},
            "model": {"model_snapshot", "model_recorded"},
            "field": {"model_recorded"},
        }
        if not set(rule["history_modes"]).issubset(allowed[kind]):
            raise AppError(422, "INVALID_HISTORY_MODE", "History mode does not match the selected source kind.")
        pending.setdefault("model" if kind == "field" else kind, []).append(rule)

    for kind, group in pending.items():
        table, extra = {
            "resource": ("replica_resources", ""),
            "signal": ("replica_signals", ", r.history_capable"),
            "model": ("replica_models", ", r.fields_json"),
        }[kind]
        rows = await fetch_all(session, f"""
            SELECT m.origin_id{extra}
            FROM replica_identity_map m
            JOIN {table} r ON r.tenant_id=m.tenant_id AND r.center_id=m.center_id
              AND r.origin_installation_id=m.origin_installation_id AND r.origin_id=m.origin_id
            WHERE m.tenant_id=:tid AND m.origin_installation_id=:oid AND m.origin_tenant_id=:otid
              AND m.kind=:kind AND m.origin_id=ANY(CAST(:ids AS uuid[]))
              AND r.accessible AND r.status='ACTIVE' FOR SHARE OF r
        """, {"tid": tenant_id, "oid": origin, "otid": origin_tenant, "kind": kind,
              "ids": [UUID(rule["selector_id"]) for rule in group]})
        by_id = {str(row["origin_id"]): row for row in rows}
        for rule in group:
            row = by_id.get(rule["selector_id"])
            if row is None:
                raise AppError(422, "INVALID_POLICY_SELECTOR", "Source is unavailable on the selected Edge.")
            if rule["selector_kind"] == "field" and not any(
                isinstance(field, dict) and field.get("path") == rule["field_path"]
                for field in row.get("fields_json") or []
            ):
                raise AppError(422, "INVALID_POLICY_SELECTOR", "Unknown or unavailable model field.")
            if kind == "signal" and rule["mode"] == "FULL_HISTORY" and not row["history_capable"]:
                raise AppError(422, "INVALID_HISTORY_MODE", "History is disabled for this signal.")


async def save_desired_policy(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    fleet_id: UUID,
    expected_revision: int,
    default_mode: str,
    rules: list[dict[str, Any]],
) -> dict[str, Any]:
    """Save desired sync policy on Center with optimistic revision check."""
    fleet = await fetch_one(
        session,
        "SELECT id, origin_installation_id, desired_policy_revision FROM fleet_installations WHERE id = :fid AND tenant_id = :tid",
        {"fid": fleet_id, "tid": tenant_id},
    )
    if fleet is None:
        raise AppError(404, "NOT_FOUND", "Edge installation not found.")
    oiid = as_uuid(fleet["origin_installation_id"])
    mode, cleaned_rules, phash = validate_policy_payload(default_mode=default_mode, rules=rules)
    await lock_replica_peer(session, tenant_id=tenant_id, origin_installation_id=oiid)

    try:
        bind = session.get_bind()
        if getattr(getattr(bind, "dialect", None), "name", "") == "postgresql":
            await session.execute(text("SET LOCAL synchronous_commit = on"))
    except Exception:
        pass

    # Lock in the same order as the Live writer (fleet before policy).
    # Revision 1 exists implicitly even before Center stores a policy row.
    current = await fetch_one(session, """
        SELECT f.origin_tenant_id, f.desired_policy_revision, f.applied_policy_revision,
               p.id, p.revision, p.rules_json
        FROM fleet_installations f LEFT JOIN sync_policies p
          ON p.tenant_id=f.tenant_id AND p.origin_installation_id=f.origin_installation_id
        WHERE f.id=:fid AND f.tenant_id=:tid AND f.origin_installation_id=:oid
          AND f.enrollment_state='CONFIRMED'
        FOR UPDATE OF f
    """, {"fid": fleet_id, "tid": tenant_id, "oid": oiid})
    if current is None:
        raise AppError(409, "FLEET_NOT_BOUND", "The selected Edge is no longer confirmed.")
    cur_rev = int(current["revision"] or 1)
    if cur_rev != expected_revision:
        raise AppError(409, "VERSION_CONFLICT", f"Expected policy revision {cur_rev}, got {expected_revision}.")
    next_rev = max(cur_rev, current["desired_policy_revision"], current["applied_policy_revision"]) + 1
    await _validate_changed_selectors(
        session, tenant_id=tenant_id, origin=oiid, origin_tenant=current["origin_tenant_id"],
        rules=cleaned_rules, previous=current["rules_json"] or [],
    )
    now = utcnow()
    if current["id"] is None:
        await execute(
            session,
            """
            INSERT INTO sync_policies (
                id, tenant_id, fleet_installation_id, origin_installation_id,
                revision, scope_revision, default_mode, rules_json, policy_hash, created_at, updated_at
            )
            VALUES (:id, :tid, :fid, :oid, :rev, 1, :mode, CAST(:rules AS jsonb), :phash, :now, :now)
            """,
            {
                "id": uuid4(),
                "tid": tenant_id,
                "fid": fleet_id,
                "oid": oiid,
                "rev": next_rev,
                "mode": mode,
                "rules": json.dumps(cleaned_rules),
                "phash": phash,
                "now": now,
            },
        )
    else:
        await execute(
            session,
            """
            UPDATE sync_policies
            SET revision = :rev, default_mode = :mode, rules_json = CAST(:rules AS jsonb),
                policy_hash = :phash, updated_at = :now
            WHERE id = :id
            """,
            {
                "id": current["id"],
                "rev": next_rev,
                "mode": mode,
                "rules": json.dumps(cleaned_rules),
                "phash": phash,
                "now": now,
            },
        )

    await execute(
        session,
        """
        INSERT INTO sync_policy_status (tenant_id, origin_installation_id, desired_revision, applied_revision, status, updated_at)
        VALUES (:tid, :oid, :rev, :applied, 'PENDING', :now)
        ON CONFLICT (tenant_id, origin_installation_id) DO UPDATE SET
            desired_revision = EXCLUDED.desired_revision,
            applied_revision = EXCLUDED.applied_revision, status = 'PENDING', diagnostics_json = '{}'::jsonb,
            updated_at = EXCLUDED.updated_at
        """,
        {"tid": tenant_id, "oid": oiid, "rev": next_rev, "applied": current["applied_policy_revision"], "now": now},
    )
    await execute(
        session,
        "UPDATE fleet_installations SET desired_policy_revision = :rev, updated_at = :now WHERE id = :fid",
        {"rev": next_rev, "now": now, "fid": fleet_id},
    )
    await audit(
        session,
        tenant_id=tenant_id,
        event_type="SYNC_POLICY_SAVED",
        actor_id=actor_id,
        entity_type="fleet_installation",
        entity_id=fleet_id,
        before=None,
        after={"revision": next_rev, "default_mode": mode, "rules_count": len(cleaned_rules)},
        correlation_id=uuid4().hex,
    )
    return await get_edge_policy(session, tenant_id=tenant_id, fleet_id=fleet_id)


async def apply_policy_ack_from_edge(session: AsyncSession, *, peer: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Apply only an ACK for this peer's current desired revision."""
    revision = body.get("applied_revision")
    rejected = body.get("rejected_rules", [])
    if type(revision) is not int or revision < 1 or not isinstance(rejected, list):
        raise AppError(422, "INVALID_POLICY_ACK", "Expected a positive revision and a list of rejected rules.")
    params = {"tid": peer["tenant_id"], "oid": peer["origin_installation_id"],
              "fid": peer["fleet_installation_id"], "rev": revision, "now": utcnow()}
    await lock_replica_peer(session, tenant_id=params["tid"], origin_installation_id=params["oid"])
    fleet = await fetch_one(session, """
        SELECT f.desired_policy_revision, f.applied_policy_revision, p.policy_hash
        FROM fleet_installations f LEFT JOIN sync_policies p
          ON p.tenant_id=f.tenant_id AND p.origin_installation_id=f.origin_installation_id
        WHERE f.tenant_id=:tid AND f.id=:fid AND f.origin_installation_id=:oid
          AND f.enrollment_state='CONFIRMED'
        FOR UPDATE OF f
    """, params)
    if (not fleet or revision != fleet["desired_policy_revision"] or revision < fleet["applied_policy_revision"]
            or ("policy_hash" in body and body["policy_hash"] != (fleet.get("policy_hash") or ""))):
        raise AppError(409, "VERSION_CONFLICT", "Policy ACK does not match the current desired revision.")
    status = "REJECTED" if rejected else "APPLIED"
    applied = fleet["applied_policy_revision"] if rejected else revision
    await execute(session, """
        INSERT INTO sync_policy_status (tenant_id, origin_installation_id, desired_revision, applied_revision,
                                        status, diagnostics_json, updated_at)
        VALUES (:tid, :oid, :rev, :applied, :st, CAST(:diag AS jsonb), :now)
        ON CONFLICT (tenant_id, origin_installation_id) DO UPDATE SET
            desired_revision=EXCLUDED.desired_revision, applied_revision=EXCLUDED.applied_revision,
            status=EXCLUDED.status, diagnostics_json=EXCLUDED.diagnostics_json, updated_at=EXCLUDED.updated_at
    """, {**params, "applied": applied, "st": status,
          "diag": canonical_json({"rejected_rules": rejected} if rejected else {})})
    if not rejected:
        await execute(session, """
            UPDATE fleet_installations SET applied_policy_revision=:rev, updated_at=:now
            WHERE tenant_id=:tid AND id=:fid AND origin_installation_id=:oid AND desired_policy_revision=:rev
        """, params)
    return {"status": status, "applied_revision": applied}
