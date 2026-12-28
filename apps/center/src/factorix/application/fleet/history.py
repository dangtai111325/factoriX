"""Center-side proof of the last applied history batch on an Edge fleet card.

One pointer per peer, updated under the existing materializer lock. It is only a
lookup hint: recheck the original receipt, journal and current read grant before
showing a timestamp. Older installations start with no evidence, without an
unbounded scan of the journal or a schema change.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.modules.common import fetch_all


def public_summary(summary: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in summary.items() if k != "_center_history"}


# Limit lookup to one primary key per visible installation. The checkpoint is
# a generation witness only: updated_at also advances on receipt, before apply.
_HISTORY_EVIDENCE = """
    SELECT f.id, i.applied_at, i.origin_installation_id, i.source_kind, m.center_id,
           i.stream_kind, CASE WHEN i.stream_kind='model_recorded'
                               THEN i.payload_json #>> '{source,field_path}' END AS field_path
    FROM replication_inbox i
    JOIN fleet_installations f ON f.tenant_id=i.tenant_id
      AND f.origin_installation_id=i.origin_installation_id AND f.origin_tenant_id=i.origin_tenant_id
    JOIN replica_identity_map m ON m.tenant_id=i.tenant_id AND m.origin_installation_id=i.origin_installation_id
      AND m.origin_tenant_id=i.origin_tenant_id AND m.kind=i.source_kind AND m.origin_id=i.origin_source_id
    JOIN replica_history_records h ON h.tenant_id=i.tenant_id AND h.mapped_source_id=m.center_id
      AND h.stream_kind=i.stream_kind AND h.event_key=i.event_key
      AND h.origin_installation_id=i.origin_installation_id AND h.origin_epoch=i.source_epoch
      AND h.content_hash=i.content_hash AND h.applied_at=i.applied_at
    JOIN replication_checkpoints c ON c.tenant_id=i.tenant_id AND c.peer_installation_id=i.origin_installation_id
      AND c.stream_kind=i.stream_kind AND c.stream_generation=i.stream_generation
    LEFT JOIN replica_origin_epochs ep ON ep.tenant_id=i.tenant_id AND ep.origin_installation_id=i.origin_installation_id
      AND ep.origin_tenant_id=i.origin_tenant_id
    WHERE i.tenant_id=:tid AND i.id=ANY(CAST(:ids AS uuid[]))
      AND i.state='APPLIED' AND i.td_applied AND i.applied_at IS NOT NULL AND i.source_epoch=COALESCE(ep.current_epoch,1)
      AND ((i.source_kind='signal' AND i.stream_kind IN ('signal_operational','signal_recorded'))
        OR (i.source_kind='model' AND i.stream_kind IN ('model_snapshot','model_recorded')))
      AND f.enrollment_state='CONFIRMED' AND f.link_status<>'REVOKED' AND f.revoked_at IS NULL
      AND f.health_summary_json->'_center_history'->>'id'=i.id::text
      AND f.health_summary_json->'_center_history'->>'generation'=i.stream_generation::text
      AND f.health_summary_json->'_center_history'->>'mapped'=m.center_id::text
      AND NOT EXISTS (
          SELECT 1 FROM replication_checkpoints newer
          WHERE newer.tenant_id=i.tenant_id AND newer.peer_installation_id=i.origin_installation_id
            AND newer.stream_kind=i.stream_kind AND newer.stream_generation<>i.stream_generation
            AND newer.updated_at>=i.received_at
      )
"""


async def attach_history(
    session: AsyncSession, tenant_id: UUID, page: list[dict[str, Any]], rows: list[dict[str, Any]],
) -> None:
    from factorix.application.replication.read_access import replica_grants

    visible = {item["id"]: item for item in page}
    receipt_ids = []
    for row in rows:
        if str(row["id"]) not in visible:
            continue
        ref = (row.get("health_summary_json") or {}).get("_center_history")
        if isinstance(ref, dict):
            try:
                receipt_ids.append(UUID(str(ref.get("id"))))
            except ValueError:
                continue
    if not receipt_ids:
        return
    evidence = await fetch_all(session, _HISTORY_EVIDENCE, {"tid": tenant_id, "ids": receipt_ids})
    grants = await replica_grants(session, tenant_id, [r["center_id"] for r in evidence])
    for row in evidence:
        item = visible.get(str(row["id"]))
        grant = grants.get(row["center_id"])
        if not item or not grant or grant.origin != row["origin_installation_id"] or grant.kind != row["source_kind"]:
            continue
        if row["stream_kind"] == "model_recorded" and not grant.allows(row["field_path"]):
            continue
        if item["origin_installation_id"] == str(grant.origin):
            item["last_history_applied_at"] = row["applied_at"]
