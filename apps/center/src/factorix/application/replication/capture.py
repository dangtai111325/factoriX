"""Durable Edge-side replication capture journal & quota guard (no network I/O)."""

from __future__ import annotations

import hashlib
import os
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4, uuid5

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.installation import get_profile
from factorix.application.replication.catalog_export import canonical_hash, canonical_json
from factorix.application.replication.policy import resolve_effective_mode
from factorix.modules.common import as_uuid, execute, fetch_all, fetch_one, utcnow

LIVE_STREAMS = frozenset({"latest_signal", "latest_model"})
HISTORY_STREAMS = frozenset({"signal_operational", "signal_recorded", "model_snapshot", "model_recorded"})
ALL_STREAMS = LIVE_STREAMS | HISTORY_STREAMS

_GEN_NAMESPACE = UUID("7f3b5c1a-41b4-4a2b-9d2c-8e9a0f123456")


def default_stream_generation(peer_trust_id: UUID, stream_kind: str) -> UUID:
    return uuid5(_GEN_NAMESPACE, f"{peer_trust_id}:{stream_kind}")


def sync_quota_bytes() -> int:
    mb = int(os.environ.get("FACTORIX_SYNC_QUOTA_MB", "512") or "512")
    return max(1, mb) * 1024 * 1024


def _is_postgres(session: AsyncSession) -> bool:
    try:
        bind = session.get_bind()
        return getattr(getattr(bind, "dialect", None), "name", "") == "postgresql"
    except Exception:
        return False


def _eligible_for_policy(stream_kind: str, eff_mode: str, history_modes: list[str]) -> bool:
    if eff_mode == "LOCAL_ONLY":
        return False
    if stream_kind in LIVE_STREAMS:
        return True
    if eff_mode != "FULL_HISTORY":
        return False
    if not history_modes:
        return stream_kind in {"signal_operational", "model_recorded"}
    return stream_kind in history_modes


def canonical_record_envelope(
    *,
    installation_id: UUID,
    tenant_id: UUID,
    stream_kind: str,
    source_kind: str,
    source_id: UUID,
    event_key: str,
    value_type: str,
    value: Any,
    unit: str | None,
    quality: str,
    event_time: datetime,
    source_time: datetime | None = None,
    edge_received_time: datetime | None = None,
    source_epoch: int = 1,
    metadata_revision: int = 1,
    policy_revision: int = 1,
    field_path: str | None = None,
    model_version: int | None = None,
    recorded_target_key: str | None = None,
    fidelity: str = "operational_full",
) -> dict[str, Any]:
    return {
        "protocol_version": 1,
        "installation_id": str(installation_id),
        "origin_tenant_id": str(tenant_id),
        "stream_kind": stream_kind,
        "event_uid": event_key,
        "source": {"kind": source_kind, "id": str(source_id), "field_path": field_path},
        "model_version": model_version,
        "recorded_target_key": recorded_target_key,
        "metadata_revision": metadata_revision,
        "policy_revision": policy_revision,
        "source_epoch": source_epoch,
        "event_time": event_time.isoformat(),
        "source_time": source_time.isoformat() if source_time else None,
        "edge_received_time": edge_received_time.isoformat() if edge_received_time else event_time.isoformat(),
        "data_type": value_type,
        "unit": unit,
        "quality": quality,
        "value": value,
        "fidelity": fidelity,
    }


async def capture_records(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    records: list[dict[str, Any]],
    confirm_ready: bool = True,
) -> dict[str, int]:
    """Durably enqueue eligible canonical records into `replication_outbox` without any network call."""
    if not records:
        return {"captured": 0, "skipped_policy": 0, "quota_gaps": 0}

    profile = await get_profile(session)
    if profile is None or str(profile["role"]).upper() != "EDGE":
        return {"captured": 0, "skipped_policy": len(records), "quota_gaps": 0}
    inst_id = as_uuid(profile["installation_id"])

    trust = await fetch_one(
        session,
        """
        SELECT id, peer_installation_id, export_scope_json
        FROM peer_trust
        WHERE tenant_id = :tid AND direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING')
        LIMIT 1
        """,
        {"tid": tenant_id},
    )
    if trust is None:
        return {"captured": 0, "skipped_policy": len(records), "quota_gaps": 0}

    peer_trust_id = as_uuid(trust["id"])
    export_scope = dict(trust.get("export_scope_json") or {"mode": "ALL"})
    policy = await fetch_one(
        session,
        "SELECT * FROM sync_policies WHERE tenant_id = :tid AND origin_installation_id = :oid",
        {"tid": tenant_id, "oid": inst_id},
    )
    pol_rev = int((policy or {}).get("revision") or 1)

    # Check outbox capacity quota before appending new history/live items
    usage_row = await fetch_one(
        session,
        """
        SELECT COALESCE(SUM(OCTET_LENGTH(payload_json::text)), 0) AS used_bytes
        FROM replication_outbox
        WHERE tenant_id = :tid AND peer_trust_id = :ptid
          AND state IN ('PREPARED', 'READY', 'IN_FLIGHT', 'RECEIPTED')
        """,
        {"tid": tenant_id, "ptid": peer_trust_id},
    )
    used_bytes = int((usage_row or {}).get("used_bytes") or 0)
    quota_bytes = sync_quota_bytes()
    if used_bytes >= quota_bytes:
        now_gap = utcnow()
        await execute(
            session,
            """
            INSERT INTO replication_gap_ranges (
                id, tenant_id, origin_installation_id, mapped_source_id, stream_kind,
                source_epoch, from_ts, to_ts, reason, estimated_count, resolution, created_at, updated_at
            )
            VALUES (
                :id, :tid, :oid, NULL, :skind, 1, :now, :now, :reason, :cnt, 'UNRESOLVED', :now, :now
            )
            """,
            {
                "id": uuid4(),
                "tid": tenant_id,
                "oid": inst_id,
                "skind": str(records[0].get("stream_kind") or "signal_operational"),
                "reason": "SYNC_CAPACITY_EXCEEDED",
                "cnt": len(records),
                "now": now_gap,
            },
        )
        return {"captured": 0, "skipped_policy": 0, "quota_gaps": len(records)}

    if _is_postgres(session):
        await session.execute(text("SET LOCAL synchronous_commit = on"))
        await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": 74200401})

    captured = 0
    skipped = 0
    now = utcnow()
    state_val = "READY" if confirm_ready else "PREPARED"

    for rec in records:
        stream_kind = str(rec["stream_kind"])
        if stream_kind not in ALL_STREAMS:
            skipped += 1
            continue
        source_kind = str(rec["source_kind"])
        source_id = UUID(str(rec["source_id"]))
        res_id = str(rec.get("resource_id") or "")
        ancestors = [str(a) for a in (rec.get("ancestor_resource_ids") or [])]
        field_path = rec.get("field_path")

        eff_mode, hmodes = resolve_effective_mode(
            export_scope=export_scope,
            policy=policy,
            resource_id=res_id or None,
            ancestor_resource_ids=ancestors,
            source_kind=source_kind,
            source_id=str(source_id),
            field_path=str(field_path) if field_path else None,
        )
        if not _eligible_for_policy(stream_kind, eff_mode, hmodes):
            skipped += 1
            continue

        stream_gen = default_stream_generation(peer_trust_id, stream_kind)
        event_key = str(rec["event_key"])
        # Check semantic dedup first so we don't burn sequence numbers on duplicate capture
        dup = await fetch_one(
            session,
            """
            SELECT id FROM replication_outbox
            WHERE tenant_id = :tid AND peer_trust_id = :ptid AND stream_kind = :skind AND event_key = :ek
            """,
            {"tid": tenant_id, "ptid": peer_trust_id, "skind": stream_kind, "ek": event_key},
        )
        if dup is not None:
            continue

        ckpt = await fetch_one(
            session,
            """
            INSERT INTO replication_checkpoints (
                tenant_id, peer_installation_id, stream_kind, stream_generation,
                contiguous_received, contiguous_applied, next_send_seq, updated_at
            )
            VALUES (:tid, :pid, :skind, :sgen, 0, 0, 2, :now)
            ON CONFLICT (tenant_id, peer_installation_id, stream_kind, stream_generation) DO UPDATE SET
                next_send_seq = replication_checkpoints.next_send_seq + 1,
                updated_at = EXCLUDED.updated_at
            RETURNING next_send_seq - 1 AS assigned_seq
            """,
            {
                "tid": tenant_id,
                "pid": as_uuid(trust["peer_installation_id"]),
                "skind": stream_kind,
                "sgen": stream_gen,
                "now": now,
            },
        )
        seq = int((ckpt or {}).get("assigned_seq") or 1)
        envelope = rec.get("payload") or canonical_record_envelope(
            installation_id=inst_id,
            tenant_id=tenant_id,
            stream_kind=stream_kind,
            source_kind=source_kind,
            source_id=source_id,
            event_key=event_key,
            value_type=str(rec.get("value_type") or "float64"),
            value=rec.get("value"),
            unit=rec.get("unit"),
            quality=str(rec.get("quality") or "GOOD"),
            event_time=rec.get("event_time") or now,
            source_time=rec.get("source_time"),
            edge_received_time=rec.get("edge_received_time"),
            source_epoch=int(rec.get("source_epoch") or 1),
            metadata_revision=int(rec.get("metadata_revision") or 1),
            policy_revision=pol_rev,
            field_path=str(field_path) if field_path else None,
            model_version=rec.get("model_version"),
            recorded_target_key=rec.get("recorded_target_key"),
            fidelity=str(rec.get("fidelity") or "operational_full"),
        )
        chash = canonical_hash(envelope)
        await execute(
            session,
            """
            INSERT INTO replication_outbox (
                id, tenant_id, peer_trust_id, stream_kind, stream_generation, seq,
                source_kind, source_id, source_epoch, event_key, metadata_revision, policy_revision,
                payload_json, content_hash, state, created_at, updated_at
            )
            VALUES (
                :id, :tid, :ptid, :skind, :sgen, :seq,
                :srckind, :srcid, :epoch, :ek, :mrev, :prev,
                CAST(:payload AS jsonb), :chash, :st, :now, :now
            )
            ON CONFLICT (tenant_id, peer_trust_id, stream_kind, event_key) DO NOTHING
            """,
            {
                "id": uuid4(),
                "tid": tenant_id,
                "ptid": peer_trust_id,
                "skind": stream_kind,
                "sgen": stream_gen,
                "seq": seq,
                "srckind": source_kind,
                "srcid": source_id,
                "epoch": int(rec.get("source_epoch") or 1),
                "ek": event_key,
                "mrev": int(rec.get("metadata_revision") or 1),
                "prev": pol_rev,
                "payload": canonical_json(envelope),
                "chash": chash,
                "st": state_val,
                "now": now,
            },
        )
        captured += 1

    return {"captured": captured, "skipped_policy": skipped, "quota_gaps": 0}


async def confirm_prepared_records(session: AsyncSession, *, tenant_id: UUID, event_keys: list[str]) -> int:
    """Transition locally confirmed `PREPARED` capture items to `READY`."""
    if not event_keys:
        return 0
    if _is_postgres(session):
        await session.execute(text("SET LOCAL synchronous_commit = on"))
    updated = await fetch_all(
        session,
        """
        UPDATE replication_outbox
        SET state = 'READY', updated_at = :now
        WHERE tenant_id = :tid AND state = 'PREPARED' AND event_key = ANY(:keys)
        RETURNING id
        """,
        {"tid": tenant_id, "keys": event_keys, "now": utcnow()},
    )
    return len(updated)


async def capture_baseline_latest_snapshot(session: AsyncSession, *, tenant_id: UUID) -> int:
    """Capture current latest_signal_state + model_state snapshots on demand (no invented history)."""
    sig_rows = await fetch_all(
        session,
        """
        SELECT l.signal_id, s.resource_id, l.value_type, l.value_json, s.unit,
               l.quality, l.event_time, l.source_time, l.last_acquired_at, l.data_epoch
        FROM latest_signal_state l
        JOIN signal_definitions s ON s.id = l.signal_id AND s.tenant_id = l.tenant_id
        WHERE l.tenant_id = :tid AND s.status <> 'ARCHIVED'
        """,
        {"tid": tenant_id},
    )
    records: list[dict[str, Any]] = []
    for r in sig_rows:
        et = r.get("event_time") or utcnow()
        et_iso = et.isoformat() if hasattr(et, "isoformat") else str(et)
        ek = hashlib.sha256(f"baseline:sig:{r['signal_id']}:{et_iso}:{r.get('data_epoch', 1)}".encode("utf-8")).hexdigest()
        val_raw = r.get("value_json")
        val = val_raw.get("v") if isinstance(val_raw, dict) and "v" in val_raw else val_raw
        records.append(
            {
                "stream_kind": "latest_signal",
                "source_kind": "signal",
                "source_id": r["signal_id"],
                "resource_id": r["resource_id"],
                "event_key": ek,
                "value_type": str(r.get("value_type") or "float64"),
                "value": val,
                "unit": r.get("unit"),
                "quality": str(r.get("quality") or "UNKNOWN"),
                "event_time": et,
                "source_time": r.get("source_time"),
                "edge_received_time": r.get("last_acquired_at"),
                "source_epoch": int(r.get("data_epoch") or 1),
                "fidelity": "latest_snapshot",
            }
        )
    res = await capture_records(session, tenant_id=tenant_id, records=records, confirm_ready=True)
    return res["captured"]


async def capture_ingestion_batch_safely(
    tenant_id: UUID,
    latest_rows: list[dict[str, Any]],
    td_records: list[dict[str, Any]],
) -> None:
    """Capture accepted raw/calc ingestion outputs into durable outbox without ever failing local ingestion."""
    if not (latest_rows or td_records):
        return
    try:
        from factorix.platform.db import session_factory

        factory = session_factory()
        async with factory() as session:
            # Fast exit on unpaired Edge or Center
            trust = await fetch_one(
                session,
                "SELECT id FROM peer_trust WHERE tenant_id = :tid AND direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING') LIMIT 1",
                {"tid": tenant_id},
            )
            if trust is None:
                return
            records: list[dict[str, Any]] = []
            for r in latest_rows:
                et = r.get("event_time") or utcnow()
                records.append(
                    {
                        "stream_kind": "latest_signal",
                        "source_kind": "signal",
                        "source_id": r["signal_id"],
                        "resource_id": r.get("resource_id"),
                        "event_key": str(r.get("event_uid") or uuid4()),
                        "value_type": str(r.get("value_type") or "float64"),
                        "value": r.get("value"),
                        "unit": r.get("unit"),
                        "quality": str(r.get("quality") or "GOOD"),
                        "event_time": et,
                        "source_time": r.get("source_time"),
                        "edge_received_time": r.get("last_acquired_at"),
                        "source_epoch": int(r.get("data_epoch") or 1),
                    }
                )
            for td in td_records:
                et = td.get("event_time") or utcnow()
                records.append(
                    {
                        "stream_kind": "signal_operational",
                        "source_kind": "signal",
                        "source_id": td["signal_id"],
                        "resource_id": td.get("resource_id"),
                        "event_key": str(td.get("event_uid") or uuid4()),
                        "value_type": str(td.get("value_type") or "float64"),
                        "value": td.get("value"),
                        "unit": td.get("unit"),
                        "quality": str(td.get("raw_quality") or "GOOD"),
                        "event_time": et,
                        "source_time": td.get("source_time"),
                        "edge_received_time": td.get("acquired_at"),
                        "source_epoch": int(td.get("data_epoch") or 1),
                    }
                )
            await capture_records(session, tenant_id=tenant_id, records=records, confirm_ready=True)
            await session.commit()
    except Exception:
        # Never block or fail local ingestion if replication outbox capture encounters an issue
        pass


async def capture_model_samples_safely(session: AsyncSession, rows: list[dict[str, Any]]) -> None:
    """Capture committed model_state / snapshot rows into durable outbox inside caller transaction."""
    if not rows or not _is_postgres(session):
        return
    try:
        by_tenant: dict[UUID, list[dict[str, Any]]] = {}
        for r in rows:
            tid = as_uuid(r["tenant_id"])
            gid = as_uuid(r["group_id"])
            sampled_at = r.get("sampled_at") or utcnow()
            ek = hashlib.sha256(f"model:{gid}:{sampled_at.isoformat() if hasattr(sampled_at, 'isoformat') else sampled_at}".encode("utf-8")).hexdigest()
            by_tenant.setdefault(tid, []).append(
                {
                    "stream_kind": "latest_model",
                    "source_kind": "model",
                    "source_id": gid,
                    "event_key": ek,
                    "value_type": "json",
                    "value": r.get("body_text"),
                    "quality": "GOOD" if int(r.get("error_count") or 0) == 0 else "UNCERTAIN",
                    "event_time": sampled_at,
                    "source_epoch": 1,
                }
            )
        for tid, recs in by_tenant.items():
            await capture_records(session, tenant_id=tid, records=recs, confirm_ready=True)
    except Exception:
        pass
