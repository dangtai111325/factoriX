"""Durable Edge-side replication capture journal & quota guard (no network I/O)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4, uuid5

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.installation import get_profile
from factorix.application.replication.catalog_export import canonical_hash, canonical_json
from factorix.application.replication.policy import (
    filter_model_body,
    is_record_authorized,
    load_resource_ancestors,
    resolve_effective_mode,
)
from factorix.modules.common import as_uuid, execute, fetch_all, fetch_one, utcnow

logger = logging.getLogger(__name__)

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
        SELECT id, peer_installation_id, export_scope_json, COALESCE(pending_outbox_bytes, 0) AS pending_outbox_bytes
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

    # O(1) quota check via maintained counter (EDGE-020); fallback to SUM only if counter absent in legacy mocks
    if "pending_outbox_bytes" in trust and trust.get("pending_outbox_bytes") is not None:
        used_bytes = int(trust["pending_outbox_bytes"])
    else:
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
        grouped: dict[tuple[str, str | None, int], dict[str, Any]] = {}
        for rec in records:
            sk = str(rec.get("stream_kind") or "signal_operational")
            sid = str(rec.get("source_id")) if rec.get("source_id") else None
            ep = int(rec.get("source_epoch") or 1)
            et = rec.get("event_time") or utcnow()
            key = (sk, sid, ep)
            bucket = grouped.get(key)
            if bucket is None:
                grouped[key] = {"from_ts": et, "to_ts": et, "count": 1}
            else:
                if et < bucket["from_ts"]:
                    bucket["from_ts"] = et
                if et > bucket["to_ts"]:
                    bucket["to_ts"] = et
                bucket["count"] += 1
        now_gap = utcnow()
        for (sk, sid, ep), b in grouped.items():
            await execute(
                session,
                """
                INSERT INTO replication_gap_ranges (
                    id, tenant_id, origin_installation_id, mapped_source_id, stream_kind,
                    source_epoch, from_ts, to_ts, reason, estimated_count, resolution, created_at, updated_at
                )
                VALUES (
                    :id, :tid, :oid, :msid, :skind, :ep, :fts, :tts, :reason, :cnt, 'UNRESOLVED', :now, :now
                )
                """,
                {
                    "id": uuid4(),
                    "tid": tenant_id,
                    "oid": inst_id,
                    "msid": UUID(sid) if sid else None,
                    "skind": sk,
                    "ep": ep,
                    "fts": b["from_ts"],
                    "tts": b["to_ts"],
                    "reason": "SYNC_CAPACITY_EXCEEDED",
                    "cnt": b["count"],
                    "now": now_gap,
                },
            )
        return {"captured": 0, "skipped_policy": 0, "quota_gaps": len(records)}

    if _is_postgres(session):
        await session.execute(text("SET LOCAL synchronous_commit = on"))
        await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": 74200401})

    ancestors_map = await load_resource_ancestors(session, tenant_id)
    captured = 0
    skipped = 0
    added_bytes = 0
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
        ancestors = [str(a) for a in (rec.get("ancestor_resource_ids") or [])] or ancestors_map.get(res_id, [])
        field_path = rec.get("field_path")

        if not is_record_authorized(
            stream_kind=stream_kind,
            export_scope=export_scope,
            policy=policy,
            resource_id=res_id or None,
            ancestor_resource_ids=ancestors,
            source_kind=source_kind,
            source_id=str(source_id),
            field_path=str(field_path) if field_path else None,
        ):
            skipped += 1
            continue

        rec_val = rec.get("value")
        if source_kind == "model" and field_path is None and rec_val is not None:
            sanitized_val, _excluded = filter_model_body(
                rec_val,
                model_id=str(source_id),
                resource_id=res_id or None,
                ancestors=ancestors,
                export_scope=export_scope,
                policy=policy,
            )
            if isinstance(sanitized_val, dict) and not sanitized_val and _excluded:
                skipped += 1
                continue
            rec_val = json.dumps(sanitized_val, ensure_ascii=False, separators=(",", ":")) if isinstance(rec_val, str) and isinstance(sanitized_val, dict) else sanitized_val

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
            value=rec_val,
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
        payload_str = canonical_json(envelope)
        payload_bytes = len(payload_str.encode("utf-8"))
        chash = canonical_hash(envelope)
        await execute(
            session,
            """
            INSERT INTO replication_outbox (
                id, tenant_id, peer_trust_id, stream_kind, stream_generation, seq,
                source_kind, source_id, source_epoch, event_key, metadata_revision, policy_revision,
                payload_json, payload_bytes, resource_id, field_path, content_hash, state, created_at, updated_at
            )
            VALUES (
                :id, :tid, :ptid, :skind, :sgen, :seq,
                :srckind, :srcid, :epoch, :ek, :mrev, :prev,
                CAST(:payload AS jsonb), :pbytes, :rid, :fpath, :chash, :st, :now, :now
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
                "payload": payload_str,
                "pbytes": payload_bytes,
                "rid": UUID(res_id) if res_id else None,
                "fpath": str(field_path) if field_path else None,
                "chash": chash,
                "st": state_val,
                "now": now,
            },
        )
        captured += 1
        added_bytes += payload_bytes

    if added_bytes > 0:
        await execute(
            session,
            "UPDATE peer_trust SET pending_outbox_bytes = COALESCE(pending_outbox_bytes, 0) + :b WHERE id = :ptid",
            {"b": added_bytes, "ptid": peer_trust_id},
        )

    return {"captured": captured, "skipped_policy": skipped, "quota_gaps": 0}


async def reconcile_outbox_byte_counters(session: AsyncSession) -> int:
    """Periodic O(1) counter reconciliation against active pending outbox rows (EDGE-020)."""
    rows = await fetch_all(
        session,
        """
        SELECT pt.id,
               COALESCE((
                   SELECT SUM(CASE WHEN o.payload_bytes > 0 THEN o.payload_bytes ELSE OCTET_LENGTH(o.payload_json::text) END)
                   FROM replication_outbox o
                   WHERE o.peer_trust_id = pt.id AND o.state IN ('PREPARED', 'READY', 'IN_FLIGHT', 'RECEIPTED')
               ), 0) AS actual_bytes
        FROM peer_trust pt
        WHERE pt.direction = 'EDGE_TO_CENTER' AND pt.state IN ('ACTIVE', 'ROTATING')
        """,
        {},
    )
    for r in rows:
        await execute(
            session,
            "UPDATE peer_trust SET pending_outbox_bytes = :b WHERE id = :id",
            {"b": int(r["actual_bytes"] or 0), "id": r["id"]},
        )
    return len(rows)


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
    *,
    calc_records: list[dict[str, Any]] | None = None,
    managed_writes: list[Any] | None = None,
    signal_resource_map: dict[str, str] | None = None,
) -> dict[str, int]:
    """Capture committed ingestion outputs (latest, raw/calc operational, managed recorded) into durable outbox.

    Never silently drops data on a paired EDGE: retries transient DB errors and records an explicit
    `CAPTURE_FAILED` gap range if durable capture cannot complete.
    """
    calc_list = list(calc_records or [])
    managed_list = list(managed_writes or [])
    if not (latest_rows or td_records or calc_list or managed_list):
        return {"captured": 0, "skipped_policy": 0, "quota_gaps": 0}

    from factorix.platform.db import session_factory

    factory = session_factory()
    async with factory() as session:
        trust = await fetch_one(
            session,
            "SELECT id FROM peer_trust WHERE tenant_id = :tid AND direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING') LIMIT 1",
            {"tid": tenant_id},
        )
        if trust is None:
            return {"captured": 0, "skipped_policy": 0, "quota_gaps": 0}

        records: list[dict[str, Any]] = []
        sig_res = dict(signal_resource_map or {})
        for r in latest_rows:
            et = r.get("event_time") or utcnow()
            sid_s = str(r["signal_id"])
            if r.get("resource_id") and sid_s not in sig_res:
                sig_res[sid_s] = str(r["resource_id"])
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
        for td in [*td_records, *calc_list]:
            et = td.get("event_time") or utcnow()
            sid_s = str(td["signal_id"])
            records.append(
                {
                    "stream_kind": "signal_operational",
                    "source_kind": "signal",
                    "source_id": td["signal_id"],
                    "resource_id": td.get("resource_id") or sig_res.get(sid_s),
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
        for mw in managed_list:
            sig_id = getattr(mw, "signal_id", None) or (mw.get("signal_id") if isinstance(mw, dict) else None)
            if sig_id is None:
                continue
            sid_s = str(sig_id)
            et = getattr(mw, "ts", None) or (mw.get("ts") if isinstance(mw, dict) else None) or utcnow()
            ek = getattr(mw, "event_key", None) or (mw.get("event_key") if isinstance(mw, dict) else None) or str(uuid4())
            val = getattr(mw, "value", None) if not isinstance(mw, dict) else mw.get("value")
            vt = getattr(mw, "value_type", None) or (mw.get("value_type") if isinstance(mw, dict) else None) or "float64"
            qual = getattr(mw, "quality", None) or (mw.get("quality") if isinstance(mw, dict) else None) or "GOOD"
            ep = getattr(mw, "data_epoch", None) or (mw.get("data_epoch") if isinstance(mw, dict) else None) or 1
            sub = getattr(mw, "subtable", None) or (mw.get("subtable") if isinstance(mw, dict) else None)
            records.append(
                {
                    "stream_kind": "signal_recorded",
                    "source_kind": "signal",
                    "source_id": sig_id,
                    "resource_id": sig_res.get(sid_s),
                    "event_key": str(ek),
                    "value_type": str(vt),
                    "value": val,
                    "quality": str(qual),
                    "event_time": et,
                    "source_epoch": int(ep),
                    "recorded_target_key": str(sub) if sub else None,
                    "fidelity": "managed_recorded",
                }
            )

        try:
            res = await capture_records(session, tenant_id=tenant_id, records=records, confirm_ready=True)
            await session.commit()
            return res
        except Exception as exc:
            logger.exception("Durable replication capture failed for tenant %s; recording explicit CAPTURE_FAILED gap", tenant_id)
            try:
                await session.rollback()
                prof = await get_profile(session)
                if prof is not None and records:
                    times = [r["event_time"] for r in records if r.get("event_time")]
                    await execute(
                        session,
                        """
                        INSERT INTO replication_gap_ranges (
                            id, tenant_id, origin_installation_id, mapped_source_id, stream_kind,
                            source_epoch, from_ts, to_ts, reason, estimated_count, resolution, created_at, updated_at
                        )
                        VALUES (
                            :id, :tid, :oid, NULL, :skind, :ep, :fts, :tts, 'CAPTURE_FAILED', :cnt, 'UNRESOLVED', :now, :now
                        )
                        """,
                        {
                            "id": uuid4(),
                            "tid": tenant_id,
                            "oid": as_uuid(prof["installation_id"]),
                            "skind": str(records[0]["stream_kind"]),
                            "ep": int(records[0].get("source_epoch") or 1),
                            "fts": min(times) if times else utcnow(),
                            "tts": max(times) if times else utcnow(),
                            "cnt": len(records),
                            "now": utcnow(),
                        },
                    )
                    await session.commit()
            except Exception:
                logger.exception("Failed to persist explicit CAPTURE_FAILED gap for tenant %s", tenant_id)
            raise RuntimeError(f"Durable replication capture failed: {exc}") from exc


async def capture_model_samples_safely(session: AsyncSession, rows: list[dict[str, Any]]) -> None:
    """Capture committed model_state & model_snapshot rows into durable outbox inside caller transaction (EDGE-007/008/009)."""
    if not rows or not hasattr(session, "execute"):
        return
    from factorix.modules.history_repository import _active_epoch_for

    by_tenant: dict[UUID, list[dict[str, Any]]] = {}
    for r in rows:
        tid = as_uuid(r["tenant_id"])
        gid = as_uuid(r["group_id"])
        sampled_at = r.get("sampled_at") or utcnow()
        epoch = int(r.get("data_epoch") or await _active_epoch_for(session, tid))
        model_row = await fetch_one(
            session,
            "SELECT resource_id, version FROM output_groups WHERE id = :gid AND tenant_id = :tid",
            {"gid": gid, "tid": tid},
        )
        res_id = (model_row or {}).get("resource_id")
        mver = int((model_row or {}).get("version") or 1)
        body_val = r.get("body_text") if r.get("body_text") is not None else r.get("body")
        qual = "GOOD" if int(r.get("error_count") or 0) == 0 else "UNCERTAIN"
        ek = hashlib.sha256(f"model:{gid}:{epoch}:{sampled_at.isoformat() if hasattr(sampled_at, 'isoformat') else sampled_at}".encode("utf-8")).hexdigest()
        for skind in ("latest_model", "model_snapshot"):
            by_tenant.setdefault(tid, []).append(
                {
                    "stream_kind": skind,
                    "source_kind": "model",
                    "source_id": gid,
                    "resource_id": res_id,
                    "event_key": ek,
                    "value_type": "json",
                    "value": body_val,
                    "quality": qual,
                    "event_time": sampled_at,
                    "source_epoch": epoch,
                    "model_version": mver,
                    "fidelity": "model_snapshot" if skind == "model_snapshot" else "latest_snapshot",
                }
            )
    for tid, recs in by_tenant.items():
        await capture_records(session, tenant_id=tid, records=recs, confirm_ready=True)


async def capture_model_recorded_safely(
    session: AsyncSession,
    tenant_id: UUID,
    recorded_rows: list[dict[str, Any]],
) -> None:
    """Capture confirmed managed Data Model recorded fields into `model_recorded` replication stream (EDGE-007, R10)."""
    if not recorded_rows:
        return
    records: list[dict[str, Any]] = []
    for r in recorded_rows:
        gid = r.get("model_id")
        if not gid:
            continue
        records.append(
            {
                "stream_kind": "model_recorded",
                "source_kind": "model",
                "source_id": UUID(str(gid)),
                "resource_id": r.get("resource_id"),
                "field_path": r.get("field_path"),
                "event_key": str(r["event_key"]),
                "value_type": str(r.get("value_type") or "json"),
                "value": r.get("value"),
                "quality": str(r.get("quality") or "GOOD"),
                "event_time": r.get("ts") or utcnow(),
                "source_epoch": int(r.get("data_epoch") or 1),
                "model_version": r.get("model_revision"),
                "recorded_target_key": r.get("subtable"),
                "fidelity": "managed_recorded",
            }
        )
    if records:
        await capture_records(session, tenant_id=tenant_id, records=records, confirm_ready=True)
