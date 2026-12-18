"""Committed Latest version and content rules for the fenced Live receiver."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.ingestion.notify import NOTIFY_CHANNEL_STREAM, _latest_ids_payloads
from factorix.application.replication.catalog_export import canonical_hash, canonical_json
from factorix.modules.common import execute, fetch_all, fetch_one, utcnow
from factorix.platform.errors import AppError
from factorix_core.contracts.replication_live import LiveOrderEvidence, LiveSample, live_ordering_key, sample_ordering_key


def live_source_evidence(sample: LiveSample) -> dict[str, Any]:
    """Persist only source evidence; session/frame IDs are not data versions."""
    return {
        "live_version": 1,
        "event_uid": sample.event_uid,
        "source_sequence": sample.sample_seq,
        "acquired_at": sample.acquired_at.isoformat(),
        "sample_hash": canonical_hash(sample.to_dict()),
    }


def newer_live_sample(sample: LiveSample, current: dict[str, Any] | None) -> bool:
    """Reject conflicts; accept exact retransmission as a no-op.

    The caller holds a peer fence and serializes with the legacy materializer.
    At cutover, compare the comparable Edge received timestamp (not its durable seq).
    """
    if current is None:
        return True
    epoch = int(current["origin_epoch"])
    edge_received = current.get("edge_received_time")
    evidence = current.get("source_evidence_json") or {}
    if evidence.get("live_version") != 1:
        if sample.source_epoch != epoch:
            return sample.source_epoch > epoch
        # Legacy rows may lack Edge received evidence. Do not compare Center or event clocks.
        return edge_received is None or sample.received_time >= edge_received
    if not isinstance(edge_received, datetime) or not evidence.get("event_uid") or not evidence.get("sample_hash"):
        raise AppError(409, "LIVE_ORDER_EVIDENCE_MISSING", "Committed Live source ordering evidence is incomplete.")
    incoming = sample_ordering_key(sample)
    previous = live_ordering_key(LiveOrderEvidence(epoch, edge_received, evidence.get("source_sequence"), evidence["event_uid"]))
    if incoming == previous:
        if evidence["sample_hash"] != live_source_evidence(sample)["sample_hash"]:
            raise AppError(409, "LIVE_SAMPLE_CONFLICT", "One Live source version has conflicting contents.")
        return False
    return incoming > previous


async def persist_live_latest(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    origin_id: UUID,
    origin_tenant_id: UUID,
    authorized: Sequence[tuple[UUID, LiveSample, str, str | None]],
    received_at: datetime,
) -> tuple[UUID, ...]:
    """Write a policy-validated batch under an already held writer fence.

    The caller owns the transaction: a complete snapshot and its transport
    activation are committed together. PostgreSQL delivers NOTIFY only on commit.
    """
    if not authorized:
        return ()
    ids = [mapped_id for mapped_id, *_ in authorized]
    if len(ids) != len(set(ids)):
        raise AppError(422, "LIVE_DUPLICATE_SOURCE", "A Live batch contains duplicate mapped source IDs.")
    params = {"tid": tenant_id, "oiid": origin_id, "otid": origin_tenant_id}
    old = await fetch_all(session, """
        SELECT mapped_source_id, origin_installation_id, origin_tenant_id, origin_epoch,
               representation, edge_received_time, source_evidence_json
        FROM replica_latest WHERE tenant_id=:tid AND mapped_source_id=ANY(CAST(:ids AS uuid[]))
        ORDER BY mapped_source_id, representation FOR UPDATE
    """, {**params, "ids": ids})
    previous = {(row["mapped_source_id"], row["representation"]): row for row in old}
    writes: list[dict[str, Any]] = []
    for mapped_id, sample, value_type, unit in authorized:
        if sample.source_kind not in {"signal", "model"} or sample.field_path is not None:
            raise AppError(422, "LIVE_INVALID_REPRESENTATION", "Live Latest requires a full signal or model representation.")
        current = previous.get((mapped_id, sample.source_kind))
        if current is not None and (current["origin_installation_id"] != origin_id or current["origin_tenant_id"] != origin_tenant_id):
            raise AppError(409, "LIVE_ORIGIN_CONFLICT", "Mapped Live representation belongs to another origin.")
        if not newer_live_sample(sample, current):
            continue
        writes.append({
            "id": str(mapped_id), "rep": sample.source_kind, "epoch": sample.source_epoch,
            "value_type": value_type, "value_json": {"v": sample.value}, "unit": unit, "quality": sample.quality,
            "event_time": sample.acquired_at.isoformat(),
            "source_time": sample.source_time.isoformat() if sample.source_time else None,
            "edge_received": sample.received_time.isoformat(), "evidence": live_source_evidence(sample),
            "ordering_key": canonical_json([sample.source_epoch, sample.received_time.isoformat(), sample.sample_seq, sample.event_uid]),
        })
    if not writes:
        return ()
    changed = await fetch_all(session, """
        INSERT INTO replica_latest (
            tenant_id, mapped_source_id, representation, origin_installation_id, origin_tenant_id,
            origin_epoch, value_type, value_json, unit, source_quality, event_time, source_time,
            edge_received_time, center_received_at, center_applied_at, ordering_key, source_evidence_json, updated_at
        )
        SELECT :tid, r.id, r.rep, :oiid, :otid, r.epoch, r.value_type, r.value_json, r.unit, r.quality,
               r.event_time, r.source_time, r.edge_received, :received, :applied, r.ordering_key, r.evidence, :applied
        FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS r(
            id uuid, rep text, epoch bigint, value_type text, value_json jsonb, unit text, quality text,
            event_time timestamptz, source_time timestamptz, edge_received timestamptz, ordering_key text, evidence jsonb
        )
        ON CONFLICT (tenant_id, mapped_source_id, representation) DO UPDATE SET
            origin_epoch=EXCLUDED.origin_epoch, value_type=EXCLUDED.value_type, value_json=EXCLUDED.value_json,
            unit=EXCLUDED.unit, source_quality=EXCLUDED.source_quality, event_time=EXCLUDED.event_time,
            source_time=EXCLUDED.source_time, edge_received_time=EXCLUDED.edge_received_time,
            center_received_at=EXCLUDED.center_received_at, center_applied_at=EXCLUDED.center_applied_at,
            ordering_key=EXCLUDED.ordering_key, source_evidence_json=EXCLUDED.source_evidence_json,
            updated_at=EXCLUDED.updated_at
        WHERE replica_latest.origin_installation_id=EXCLUDED.origin_installation_id
          AND replica_latest.origin_tenant_id=EXCLUDED.origin_tenant_id
        RETURNING mapped_source_id, representation
    """, {**params, "rows": canonical_json(writes), "received": received_at, "applied": utcnow()})
    if len(changed) != len(writes):
        raise AppError(409, "LIVE_ORIGIN_CONFLICT", "A conflicting origin prevented the complete Live write.")
    payloads = _latest_ids_payloads(tenant_id, sorted(str(row["mapped_source_id"]) for row in changed
                                                    if row["representation"] == "signal"), [], None)
    if payloads:
        await execute(session, "SELECT pg_notify(:channel, payload) FROM unnest(CAST(:payloads AS text[])) AS data(payload)",
                      {"channel": NOTIFY_CHANNEL_STREAM, "payloads": payloads})
    return tuple(row["mapped_source_id"] for row in changed)
