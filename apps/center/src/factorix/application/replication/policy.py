"""Deterministic replication policy precedence, validation, and Center-Edge policy exchange."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.installation import get_profile
from factorix.application.replication.catalog_export import canonical_hash, canonical_json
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

        hmodes = [str(m).strip() for m in (raw.get("history_modes") or []) if str(m).strip()]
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
    scope = export_scope or {"mode": "ALL"}
    denied_res = {str(x) for x in (scope.get("denied_resource_ids") or [])}
    denied_sig = {str(x) for x in (scope.get("denied_signal_ids") or [])}
    denied_fields = {str(x) for x in (scope.get("denied_field_paths") or [])}

    ancestors = [str(x) for x in (ancestor_resource_ids or [])]
    all_res_chain = ([str(resource_id)] if resource_id else []) + ancestors
    if any(r in denied_res for r in all_res_chain):
        return "LOCAL_ONLY", []
    if source_kind == "signal" and source_id in denied_sig:
        return "LOCAL_ONLY", []
    if field_path and field_path in denied_fields:
        return "LOCAL_ONLY", []
    if str(scope.get("mode") or "ALL").upper() == "SELECTED":
        allowed_roots = {str(x) for x in (scope.get("resource_ids") or [])}
        if not any(r in allowed_roots for r in all_res_chain):
            return "LOCAL_ONLY", []

    pol = policy or {"default_mode": "LATEST", "rules_json": []}
    rules = list(pol.get("rules_json") or pol.get("rules") or [])

    # 1. Exact field rule
    if field_path and source_id:
        for r in rules:
            if r.get("selector_kind") == "field" and str(r.get("selector_id")) == source_id and r.get("field_path") == field_path:
                return str(r["mode"]), list(r.get("history_modes") or [])

    # 2. Exact signal or model rule
    for r in rules:
        if r.get("selector_kind") == source_kind and str(r.get("selector_id")) == source_id:
            return str(r["mode"]), list(r.get("history_modes") or [])

    # 3. Closest resource ancestor (walk from resource -> parent -> ...)
    for rid in all_res_chain:
        for r in rules:
            if r.get("selector_kind") == "resource" and str(r.get("selector_id")) == rid:
                return str(r["mode"]), list(r.get("history_modes") or [])

    # 4. Edge default
    def_mode = str(pol.get("default_mode") or "LATEST").upper()
    default_h = ["signal_operational"] if def_mode == "FULL_HISTORY" else []
    return def_mode, default_h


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

    try:
        bind = session.get_bind()
        if getattr(getattr(bind, "dialect", None), "name", "") == "postgresql":
            await session.execute(text("SET LOCAL synchronous_commit = on"))
    except Exception:
        pass

    existing = await fetch_one(
        session,
        "SELECT id, revision FROM sync_policies WHERE tenant_id = :tid AND origin_installation_id = :oid",
        {"tid": tenant_id, "oid": oiid},
    )
    now = utcnow()
    if existing is None:
        if expected_revision != 1:
            raise AppError(409, "VERSION_CONFLICT", "Policy revision mismatch; reload and retry.")
        next_rev = 1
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
        cur_rev = int(existing["revision"])
        if cur_rev != expected_revision:
            raise AppError(409, "VERSION_CONFLICT", f"Expected policy revision {cur_rev}, got {expected_revision}.")
        next_rev = cur_rev + 1
        await execute(
            session,
            """
            UPDATE sync_policies
            SET revision = :rev, default_mode = :mode, rules_json = CAST(:rules AS jsonb),
                policy_hash = :phash, updated_at = :now
            WHERE id = :id
            """,
            {
                "id": existing["id"],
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
        VALUES (:tid, :oid, :rev, 0, 'PENDING', :now)
        ON CONFLICT (tenant_id, origin_installation_id) DO UPDATE SET
            desired_revision = EXCLUDED.desired_revision,
            status = CASE WHEN sync_policy_status.applied_revision = EXCLUDED.desired_revision THEN 'APPLIED' ELSE 'PENDING' END,
            updated_at = EXCLUDED.updated_at
        """,
        {"tid": tenant_id, "oid": oiid, "rev": next_rev, "now": now},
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
    """Center handler when Edge acknowledges validating & applying a policy revision locally."""
    applied_rev = int(body.get("applied_revision") or 0)
    rejected = list(body.get("rejected_rules") or [])
    status = "REJECTED" if rejected else "APPLIED"
    now = utcnow()
    await execute(
        session,
        """
        INSERT INTO sync_policy_status (tenant_id, origin_installation_id, desired_revision, applied_revision, status, diagnostics_json, updated_at)
        VALUES (:tid, :oid, :rev, :rev, :st, CAST(:diag AS jsonb), :now)
        ON CONFLICT (tenant_id, origin_installation_id) DO UPDATE SET
            applied_revision = EXCLUDED.applied_revision,
            status = CASE WHEN EXCLUDED.diagnostics_json <> '{}'::jsonb AND :st = 'REJECTED' THEN 'REJECTED'
                          WHEN EXCLUDED.applied_revision >= sync_policy_status.desired_revision THEN 'APPLIED'
                          ELSE 'PENDING' END,
            diagnostics_json = EXCLUDED.diagnostics_json,
            updated_at = EXCLUDED.updated_at
        """,
        {
            "tid": peer["tenant_id"],
            "oid": peer["origin_installation_id"],
            "rev": applied_rev,
            "st": status,
            "diag": canonical_json({"rejected_rules": rejected} if rejected else {}),
            "now": now,
        },
    )
    if not rejected and peer.get("fleet_installation_id"):
        await execute(
            session,
            "UPDATE fleet_installations SET applied_policy_revision = :rev, updated_at = :now WHERE id = :fid",
            {"rev": applied_rev, "now": now, "fid": peer["fleet_installation_id"]},
        )
    return {"status": status, "applied_revision": applied_rev}
