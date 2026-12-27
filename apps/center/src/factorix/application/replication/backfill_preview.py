"""Center preview evidence for a specific representation, origin, window and current read grants."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.replication.history_evidence import WINDOW_EVIDENCE, window_params
from factorix.application.replication.read_access import replica_grants
from factorix.modules.common import as_uuid, fetch_all, fetch_one
from factorix.platform.errors import AppError


_CANDIDATES = """
    SELECT m.center_id, m.origin_id, m.origin_installation_id, m.origin_tenant_id,
           r.origin_id AS resource_id, c.policy_excluded, c.effective_mode
    FROM replica_identity_map m
    LEFT JOIN replica_source_capabilities c
      ON c.tenant_id=m.tenant_id AND c.mapped_source_id=m.center_id
    LEFT JOIN replica_signals s ON m.kind='signal' AND s.tenant_id=m.tenant_id
      AND s.center_id=m.center_id AND s.origin_id=m.origin_id AND s.origin_installation_id=m.origin_installation_id
    LEFT JOIN replica_identity_map r ON r.kind='resource' AND r.tenant_id=m.tenant_id
      AND r.origin_installation_id=m.origin_installation_id AND r.origin_tenant_id=m.origin_tenant_id
      AND r.center_id=s.mapped_resource_id
    WHERE m.tenant_id=:tid AND m.kind=:kind
      AND (CAST(:oiid AS uuid) IS NULL OR m.origin_installation_id=:oiid)
"""

# A signal journal is already source-specific. Keep its original bounds even
# when the window is too large for receipt matching. Model rows are shared by
# many fields, so only use the subset witnessed for the caller's grants.
_EVIDENCE = WINDOW_EVIDENCE + """
    , ranges AS (
        SELECT h.event_time FROM permitted p
        JOIN replica_history_records h ON h.tenant_id=:tid AND h.mapped_source_id=p.mapped
          AND h.origin_installation_id=p.origin AND h.origin_epoch=p.epoch
        WHERE CAST(:signal AS boolean) AND h.stream_kind=:hm
          AND h.event_time >= :fts AND h.event_time < :tts
        UNION ALL
        SELECT event_time FROM matched WHERE NOT CAST(:signal AS boolean)
    ), generations AS (
        SELECT DISTINCT mapped, stream_generation FROM matched
    )
    SELECT MIN(event_time) AS rf, MAX(event_time) AS rt,
           (SELECT CASE WHEN bool_and(
                g.estimated_count IS NOT NULL AND verified.stream_generation IS NOT NULL
                AND g.from_ts IS NOT NULL AND g.to_ts IS NOT NULL
                AND g.from_ts >= :fts AND g.to_ts < :tts AND g.to_ts >= g.from_ts
            ) THEN SUM(g.estimated_count) END FROM permitted p
            JOIN replication_gap_ranges g ON g.tenant_id=:tid AND g.mapped_source_id=p.mapped
              AND g.origin_installation_id=p.origin AND g.source_epoch=p.epoch
            LEFT JOIN generations verified ON verified.mapped=p.mapped
              AND verified.stream_generation=g.stream_generation
            WHERE CAST(:estimate AS boolean) AND g.stream_kind=:hm AND g.resolution='UNRESOLVED'
              AND (g.from_ts IS NULL OR g.from_ts < :tts) AND (g.to_ts IS NULL OR g.to_ts >= :fts)
           ) AS est
    FROM ranges
"""


async def center_backfill_preview(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    origin_installation_id: UUID | None,
    history_mode: str,
    selector: dict[str, Any],
    from_ts: datetime,
    to_ts: datetime,
) -> dict[str, Any]:
    """Use the same retained-data authorization as Historian, including field restrictions."""
    if selector and origin_installation_id is None:
        raise AppError(422, "INVALID_BACKFILL_ORIGIN", "Choose an Origin Edge for a filtered backfill.")
    kind = "signal" if history_mode.startswith("signal_") else "model"
    rows = await fetch_all(session, _CANDIDATES, {"tid": tenant_id, "kind": kind, "oiid": origin_installation_id})
    sources = set(selector.get(f"{kind}_ids") or [])
    resources = set(selector.get("resource_ids") or [])
    fields: dict[str, set[str]] = {}
    for entry in selector.get("model_fields") or []:
        fields.setdefault(entry["model_id"], set()).add(entry["field_path"])
    candidates = {
        as_uuid(row["center_id"]): row for row in rows
        if (not sources or str(row["origin_id"]) in sources)
        and (not resources or str(row["resource_id"]) in resources)
        and (not fields or str(row["origin_id"]) in fields)
    }
    grants = await replica_grants(session, tenant_id, list(candidates))
    permitted = []
    for mapped, row in candidates.items():
        grant = grants.get(mapped)
        if not grant or grant.kind != kind or grant.origin != row["origin_installation_id"]:
            continue
        paths = grant.fields
        if history_mode == "model_recorded":
            if fields:
                paths = paths.intersection(fields[str(row["origin_id"])])
            if not paths:
                continue
        permitted.append({
            "mapped": str(mapped), "origin": str(grant.origin), "otid": str(row["origin_tenant_id"]),
            "source": str(row["origin_id"]), "fields": sorted(paths),
        })
    evidence = {}
    if permitted:
        evidence = await fetch_one(session, _EVIDENCE, {
            **window_params(tenant_id, permitted, (history_mode,), from_ts, to_ts),
            "signal": kind == "signal", "estimate": not selector and kind == "signal",
        }) or {}
    # A missing gap ledger does not prove zero loss. Edge retention is not
    # inferable from a mixed-mode Center capability or from the applied span.
    return {
        "history_mode": history_mode, "from_ts": from_ts.isoformat(), "to_ts": to_ts.isoformat(),
        "local_retained_range": {"from": None, "to": None},
        "already_replicated_range": {
            "from": evidence["rf"].isoformat() if evidence.get("rf") else None,
            "to": evidence["rt"].isoformat() if evidence.get("rt") else None,
        },
        "estimated_missing_records": int(evidence["est"]) if not selector and evidence.get("est") is not None else None,
        "policy_exclusions": None if selector else sum(
            bool(row.get("policy_excluded") or row.get("effective_mode") == "LOCAL_ONLY") for row in rows
        ),
    }
