"""Durable Edge-side replication capture journal & quota guard (no network I/O)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import dataclass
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


class CaptureFailedWithDurableGapError(RuntimeError):
    def __init__(self, message: str, gap_count: int = 1) -> None:
        super().__init__(message)
        self.gap_count = gap_count


class CaptureGapUnpersistedError(RuntimeError):
    """No committed gap is available to account for the capture failure."""


@dataclass(slots=True)
class CaptureDecision:
    """In-memory evidence pinned to one attempt, never reconstructed under a later policy."""
    installation_id: UUID | None = None
    peer_trust_id: UUID | None = None
    authorized: list[dict[str, Any]] | None = None  # None = decision failed, [] = no replication required.


class OutboxCapturePermanentError(RuntimeError):
    """Outbox capture failed inside the local metadata transaction."""

    def __init__(self, message: str, decision: CaptureDecision) -> None:
        super().__init__(message)
        self.decision = decision


LIVE_STREAMS = frozenset({"latest_signal", "latest_model"})
HISTORY_STREAMS = frozenset({"signal_operational", "signal_recorded", "model_snapshot", "model_recorded"})
ALL_STREAMS = LIVE_STREAMS | HISTORY_STREAMS

_GEN_NAMESPACE = UUID("7f3b5c1a-41b4-4a2b-9d2c-8e9a0f123456")


def default_stream_generation(peer_trust_id: UUID, stream_kind: str) -> UUID:
    return uuid5(_GEN_NAMESPACE, f"{peer_trust_id}:{stream_kind}")


def sync_quota_bytes() -> int:
    mb = int(os.environ.get("FACTORIX_SYNC_QUOTA_MB", "512") or "512")
    return max(1, mb) * 1024 * 1024


_CAPTURE_ADVISORY_LOCK_KEY = 74200401


def _is_postgres(session: AsyncSession) -> bool:
    try:
        bind = session.get_bind()
        return getattr(getattr(bind, "dialect", None), "name", "") == "postgresql"
    except Exception:
        return False


def _peer_live_transport(trust: Any) -> str:
    if trust is None:
        return "LEGACY"
    if isinstance(trust, dict):
        value = trust.get("live_transport")
    else:
        try:
            value = trust["live_transport"]
        except (KeyError, TypeError):
            value = None
    return str(value or "LEGACY").strip().upper()


def _records_for_live_transport(records: list[dict[str, Any]], trust: Any) -> list[dict[str, Any]]:
    """After WSS_V1 cutover, keep durable History/Event capture but create no new Live rows."""
    if _peer_live_transport(trust) != "WSS_V1":
        return records
    return [record for record in records if str(record.get("stream_kind") or "") not in LIVE_STREAMS]


async def _lock_capture_session(session: AsyncSession) -> None:
    if not _is_postgres(session):
        return
    await session.execute(text("SET LOCAL synchronous_commit = on"))
    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _CAPTURE_ADVISORY_LOCK_KEY})


async def _lock_capture_conn(conn: Any) -> None:
    await conn.execute("SET LOCAL synchronous_commit = on")
    await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", _CAPTURE_ADVISORY_LOCK_KEY)


def needs_resource_ancestors(scope: dict[str, Any], policy: dict[str, Any] | None) -> bool:
    """Only subtree scope, denies or resource rules can consult a parent chain."""
    if str(scope.get("mode") or "ALL").upper() != "ALL" or scope.get("denied_resource_ids"):
        return True
    rules = (policy or {}).get("rules_json") or (policy or {}).get("rules") or []
    return not isinstance(rules, list) or any(
        not isinstance(rule, dict) or rule.get("selector_kind") == "resource" for rule in rules
    )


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
    quality_reason: str | None = None,
    is_null: bool | None = None,
) -> dict[str, Any]:
    envelope: dict[str, Any] = {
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
    # Optional recorded fidelity (EDGE-024): only present when the Edge actually knew them, so live
    # operational envelopes stay byte-identical to the previous protocol.
    if quality_reason is not None:
        envelope["quality_reason"] = str(quality_reason)[:128]
    if is_null is not None:
        envelope["is_null"] = bool(is_null)
    return envelope


async def capture_records(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    records: list[dict[str, Any]],
    confirm_ready: bool = True,
    backfill: bool = False,
) -> dict[str, int]:
    """Enqueue canonical records. Backfill can resume at a blocked row instead of creating gaps."""
    if not records:
        return {"captured": 0, "skipped_policy": 0, "quota_gaps": 0}

    profile = await get_profile(session)
    if profile is None or str(profile["role"]).upper() != "EDGE":
        return {"captured": 0, "skipped_policy": len(records), "quota_gaps": 0}
    inst_id = as_uuid(profile["installation_id"])
    await _lock_capture_session(session)

    # Serialize quota and checkpoint updates in the same order as the asyncpg
    # capture and ACK paths. The advisory lock only coordinates capture writers.
    trust = await fetch_one(
        session,
        """
        SELECT id, peer_installation_id, export_scope_json,
               COALESCE(pending_outbox_bytes, 0) AS pending_outbox_bytes,
               COALESCE(live_transport, 'LEGACY') AS live_transport
        FROM peer_trust
        WHERE tenant_id = :tid AND direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING')
        LIMIT 1
        """ + (" FOR UPDATE" if _is_postgres(session) else ""),
        {"tid": tenant_id},
    )
    if trust is None:
        return {"captured": 0, "skipped_policy": len(records), "quota_gaps": 0}
    records = _records_for_live_transport(records, trust)
    if not records:
        return {"captured": 0, "skipped_policy": 0, "quota_gaps": 0}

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
    overflow: list[dict[str, Any]] = []
    deferred = 0
    existing = 0
    blocked = 0
    ancestors_map = (
        await load_resource_ancestors(session, tenant_id) if needs_resource_ancestors(export_scope, policy) else {}
    )
    captured = 0
    skipped = 0
    added_bytes = 0
    now = utcnow()
    state_val = "READY" if confirm_ready else "PREPARED"

    for index, rec in enumerate(records):
        stream_kind = str(rec["stream_kind"])
        if stream_kind not in ALL_STREAMS:
            skipped += 1
            continue
        source_kind = str(rec["source_kind"])
        source_id = UUID(str(rec["source_id"]))
        res_id = str(rec.get("resource_id") or "")
        # A backfill page may have waited on TDengine since its initial policy check.
        ancestors = ancestors_map.get(res_id, [])
        if not backfill and res_id not in ancestors_map:
            ancestors = [str(a) for a in (rec.get("ancestor_resource_ids") or [])]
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
            SELECT id, state FROM replication_outbox
            WHERE tenant_id = :tid AND peer_trust_id = :ptid AND stream_kind = :skind AND event_key = :ek
            """,
            {"tid": tenant_id, "ptid": peer_trust_id, "skind": stream_kind, "ek": event_key},
        )
        if dup is not None:
            if confirm_ready and dup.get("state") == "PREPARED":
                await execute(
                    session,
                    "UPDATE replication_outbox SET state = 'READY', updated_at = :now WHERE id = :id AND state = 'PREPARED'",
                    {"id": dup["id"], "now": now},
                )
                captured += 1
            elif dup.get("state") in {"QUARANTINED", "FENCED", "REPAIR", "GAP"}:
                blocked += 1
            else:
                existing += 1
            continue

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
            quality_reason=rec.get("quality_reason"),
            is_null=rec.get("is_null"),
        )
        payload_str = canonical_json(envelope)
        payload_bytes = len(payload_str.encode("utf-8"))
        # Check the exact UTF-8 size before allocating a sequence. Existing rows
        # cost no additional bytes, even when the outbox is already full.
        if used_bytes + added_bytes + payload_bytes > quota_bytes:
            if backfill:
                deferred = len(records) - index
                break
            overflow.append({**rec, "event_time": rec.get("event_time") or now})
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

    if overflow:
        for (kind, source, epoch), group in _group_gap_records(overflow).items():
            await execute(
                session,
                """INSERT INTO replication_gap_ranges (
                       id, tenant_id, origin_installation_id, mapped_source_id, stream_kind,
                       source_epoch, from_ts, to_ts, reason, estimated_count, resolution, created_at, updated_at
                   ) VALUES (:id, :tid, :oid, :msid, :skind, :ep, :fts, :tts,
                             :reason, :cnt, 'UNRESOLVED', :now, :now)""",
                {"id": uuid4(), "tid": tenant_id, "oid": inst_id, "msid": UUID(source) if source else None,
                 "skind": kind, "ep": epoch, "fts": group["from_ts"], "tts": group["to_ts"],
                 "reason": "SYNC_CAPACITY_EXCEEDED", "cnt": group["count"], "now": now},
            )

    result = {"captured": captured, "skipped_policy": skipped, "quota_gaps": len(overflow)}
    if backfill:
        result.update(existing=existing, blocked=blocked, deferred=deferred)
    return result


async def reconcile_outbox_byte_counters(session: AsyncSession) -> int:
    """Reconcile active peers without overwriting a concurrent admission or ACK."""
    scope = ""
    params = {}
    if _is_postgres(session):
        # Under READ COMMITTED, take the aggregate snapshot *after* waiting for
        # counter writers. A single SELECT ... FOR UPDATE can have a stale SUM.
        locked = await fetch_all(
            session,
            """SELECT id FROM peer_trust WHERE direction = 'EDGE_TO_CENTER'
               AND state IN ('ACTIVE', 'ROTATING') ORDER BY id FOR UPDATE""",
            {},
        )
        if not locked:
            return 0
        scope = " AND pt.id = ANY(:ids)"
        params["ids"] = [row["id"] for row in locked]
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
        """ + scope,
        params,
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


def _build_ingestion_capture_records(
    latest_rows: list[dict[str, Any]],
    td_records: list[dict[str, Any]],
    *,
    calc_records: list[dict[str, Any]] | None = None,
    managed_writes: list[Any] | None = None,
    signal_resource_map: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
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
    for td in [*td_records, *(calc_records or [])]:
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
    for mw in managed_writes or []:
        if isinstance(mw, dict):
            field = mw.get
        else:
            def field(name: str) -> Any:
                return getattr(mw, name, None)
        target = field("target")
        sig_id = getattr(target, "signal_id", None) or field("signal_id")
        if sig_id is None:
            continue
        event_uid = field("event_uid") or field("event_key")
        ek = f"{target.dataset_id}:{target.series_key}:{event_uid}" if target and event_uid else str(event_uid or uuid4())
        et = field("ts") or utcnow()
        qual = field("raw_quality") or field("quality") or "GOOD"
        sub = getattr(target, "td_subtable", None) or field("subtable")
        records.append(
            {
                "stream_kind": "signal_recorded",
                "source_kind": "signal",
                "source_id": sig_id,
                "resource_id": sig_res.get(str(sig_id)),
                "event_key": ek,
                "value_type": str(field("value_type") or "float64"),
                "value": field("value"),
                "quality": str(qual),
                "event_time": et,
                "source_time": field("source_time"),
                "edge_received_time": field("acquired_at"),
                "source_epoch": int(field("data_epoch") or 1),
                "recorded_target_key": str(sub) if sub else None,
                "fidelity": "managed_recorded",
            }
        )
    return records


def build_signal_capture_intent(row: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    record = _build_ingestion_capture_records([], [row])[0]
    uid = str(row["event_uid"])
    return record, {
        "kind": "signal",
        "signal_id": str(record["source_id"]),
        "value_type": record["value_type"],
        "stored_uid": uid[:64],
        "data_epoch": record["source_epoch"],
        "probe_capable": bool(uid) and len(uid) <= 64,
    }


def build_managed_capture_intent(
    write: Any, signal_resource_map: dict[str, str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    record = _build_ingestion_capture_records([], [], managed_writes=[write], signal_resource_map=signal_resource_map)[0]
    target = write.target
    uid_col = "source_event_uid" if target.user_columns else "event_uid"
    width = 256 if target.user_columns else 64
    uid = str(write.event_uid)
    return record, {
        "kind": "managed",
        "td_database": target.td_database,
        "td_subtable": target.td_subtable,
        "uid_col": uid_col,
        "field_key": target.field_key,
        "value_type": target.value_type,
        "stored_uid": uid[:width],
        "data_epoch": record["source_epoch"],
        "probe_capable": bool(uid) and len(uid) <= width and (not target.user_columns or uid_col in target.user_columns),
    }


def _group_gap_records(records: list[dict[str, Any]]) -> dict[tuple[str, str | None, int], dict[str, Any]]:
    groups: dict[tuple[str, str | None, int], dict[str, Any]] = {}
    for record in records:
        source = record.get("source_id")
        key = (str(record["stream_kind"]), str(source) if source else None, int(record.get("source_epoch") or 1))
        ts = record["event_time"]
        group = groups.setdefault(key, {"from_ts": ts, "to_ts": ts, "count": 0})
        group["from_ts"] = min(group["from_ts"], ts)
        group["to_ts"] = max(group["to_ts"], ts)
        group["count"] += 1
    return groups


async def _insert_gap_groups_in_conn(
    conn: Any, tenant_id: UUID, installation_id: UUID, records: list[dict[str, Any]], reason: str,
) -> int:
    groups = _group_gap_records(records)
    await conn.executemany(
        """INSERT INTO replication_gap_ranges (
               id, tenant_id, origin_installation_id, mapped_source_id, stream_kind,
               source_epoch, from_ts, to_ts, reason, estimated_count, resolution, created_at, updated_at
           ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, 'UNRESOLVED', now(), now())""",
        [
            (uuid4(), tenant_id, installation_id, UUID(sid) if sid else None, stream, epoch,
             group["from_ts"], group["to_ts"], reason, group["count"])
            for (stream, sid, epoch), group in groups.items()
        ],
    )
    return len(groups)


def _history_candidates(policy: dict[str, Any], records: list, *, intent: bool = False) -> list:
    """Exclude only streams provably outside the active history policy.

    A broad selector may cover an entire subtree, so leave such batches to
    normal scope resolution. Narrow opt-ins only need intents for those IDs.
    This is a filter, never an authorization grant. Commit and send still
    revalidate the then-current policy, scope and epoch.
    """
    if policy.get("default_mode") not in ("LATEST", "LOCAL_ONLY"):
        return records
    rules = policy.get("rules_json")
    if isinstance(rules, str):
        rules = json.loads(rules)
    if not isinstance(rules, list):
        return records
    sources = set()
    for rule in rules:
        if rule.get("mode") != "FULL_HISTORY":
            continue
        if rule.get("selector_kind") not in ("signal", "model", "field"):
            return records
        sources.add(str(rule["selector_id"]))

    def needed(record):
        return record["stream_kind"] not in HISTORY_STREAMS or str(record["source_id"]) in sources

    return [item for item in records if needed(item[0] if intent else item)]


async def stage_capture_intents_in_pool(
    pool: Any, *, tenant_id: UUID, batch_id: UUID, owner_id: str, owner_lock_key: int | None,
    intents: list[tuple[dict[str, Any], dict[str, Any]]], lease_seconds: int = 120,
) -> list[tuple[str, str]]:
    if pool is None or not intents:
        return []
    async with pool.acquire() as conn:
        # Avoid a separate capture transaction on installations without a paired Edge.
        # A positive preflight grants nothing; the locked query below remains authoritative.
        if not await conn.fetchval("""
            SELECT EXISTS (SELECT 1 FROM installation_profile WHERE singleton_id = 1 AND role = 'EDGE')
               AND EXISTS (SELECT 1 FROM peer_trust WHERE tenant_id = $1
                           AND direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING'))
        """, tenant_id):
            return []
        async with conn.transaction():
            await _lock_capture_conn(conn)
            state = await conn.fetchrow("""
                SELECT COALESCE(pt.live_transport, 'LEGACY') AS live_transport,
                       p.default_mode, p.rules_json
                FROM installation_profile ip
                JOIN peer_trust pt ON pt.tenant_id = $1
                LEFT JOIN sync_policies p ON p.tenant_id = pt.tenant_id
                    AND p.origin_installation_id = ip.installation_id
                WHERE ip.singleton_id = 1 AND ip.role = 'EDGE'
                  AND pt.direction = 'EDGE_TO_CENTER'
                  AND pt.state IN ('ACTIVE', 'ROTATING')
                LIMIT 1
            """, tenant_id)
            if state is None:
                return []
            if _peer_live_transport(state) == "WSS_V1":
                intents = [
                    (record, probe) for record, probe in intents
                    if str(record.get("stream_kind") or "") not in LIVE_STREAMS
                ]
                # Raw is always written locally according to its own policy.
                # Only replicated history needs the extra pre-TD crash journal.
                intents = _history_candidates(dict(state), intents, intent=True)
                if not intents:
                    return []
            rows = [dict(id=uuid4(), stream_kind=r["stream_kind"], source_kind=r["source_kind"],
                         source_id=r["source_id"], resource_id=r.get("resource_id"), source_epoch=r["source_epoch"],
                         event_key=r["event_key"], event_time=r["event_time"], record_json=r, td_probe_json=probe)
                    for r, probe in intents]
            owned = await conn.fetch("""
                INSERT INTO replication_capture_intents (
                    id, tenant_id, batch_id, owner_id, owner_lock_key, stream_kind, source_kind,
                    source_id, resource_id, source_epoch, event_key, event_time, record_json,
                    td_probe_json, lease_until)
                SELECT r.id, $1, $2, $3, $4, r.stream_kind, r.source_kind, r.source_id,
                    r.resource_id, r.source_epoch, r.event_key, r.event_time, r.record_json,
                    r.td_probe_json, now() + $5::double precision * interval '1 second'
                FROM jsonb_to_recordset($6::jsonb) AS r(id uuid, stream_kind text, source_kind text,
                    source_id uuid, resource_id uuid, source_epoch bigint, event_key text,
                    event_time timestamptz, record_json jsonb, td_probe_json jsonb)
                ON CONFLICT (tenant_id, stream_kind, event_key) DO NOTHING
                RETURNING stream_kind, event_key
            """, tenant_id, batch_id, owner_id, owner_lock_key, lease_seconds, canonical_json(rows))
            return [(r["stream_kind"], r["event_key"]) for r in owned]


async def renew_capture_intent_leases_in_pool(
    pool: Any, *, tenant_id: UUID, batch_id: UUID, owner_id: str, lease_seconds: int = 120,
) -> None:
    async with pool.acquire() as conn:
        await conn.execute("""UPDATE replication_capture_intents
            SET lease_until = now() + $4::double precision * interval '1 second', updated_at = now()
            WHERE tenant_id = $1 AND batch_id = $2 AND owner_id = $3 AND state = 'PENDING'""",
            tenant_id, batch_id, owner_id, lease_seconds)


async def clear_capture_intents_in_conn(
    conn: Any, *, tenant_id: UUID, batch_id: UUID, owner_id: str,
    owned_keys: list[tuple[str, str]], captured_keys: list[tuple[str, str]] | None = None,
) -> None:
    if owned_keys:
        kinds, events = zip(*owned_keys)
        await conn.execute("""DELETE FROM replication_capture_intents AS i
            USING unnest($4::text[], $5::text[]) AS k(kind, event_key)
            WHERE i.tenant_id = $1 AND i.batch_id = $2 AND i.owner_id = $3 AND i.state = 'PENDING'
              AND (i.stream_kind, i.event_key) = (k.kind, k.event_key)""",
            tenant_id, batch_id, owner_id, list(kinds), list(events))
    if captured_keys:
        kinds, events = zip(*captured_keys)
        await conn.execute("""DELETE FROM replication_capture_intents AS i
            USING unnest($2::text[], $3::text[]) AS k(kind, event_key)
            WHERE i.tenant_id = $1 AND i.state = 'PENDING'
              AND (i.stream_kind, i.event_key) = (k.kind, k.event_key)
              AND EXISTS (SELECT 1 FROM replication_outbox o JOIN peer_trust pt ON pt.id = o.peer_trust_id
                          WHERE pt.direction = 'EDGE_TO_CENTER' AND pt.state IN ('ACTIVE', 'ROTATING')
                            AND (o.tenant_id, o.stream_kind, o.event_key) = (i.tenant_id, i.stream_kind, i.event_key)
                            AND o.state IN ('READY', 'IN_FLIGHT', 'RECEIPTED', 'ACKED'))""",
            tenant_id, list(kinds), list(events))


async def abort_capture_intents_in_pool(
    pool: Any, *, tenant_id: UUID, batch_id: UUID, owner_id: str, keys: list[tuple[str, str]],
) -> None:
    if keys:
        async with pool.acquire() as conn, conn.transaction():
            await conn.execute("SET LOCAL synchronous_commit = on")
            await clear_capture_intents_in_conn(conn, tenant_id=tenant_id, batch_id=batch_id, owner_id=owner_id, owned_keys=keys)


async def record_capture_failed_gaps_in_pool(
    pool: Any, *, tenant_id: UUID, decision: CaptureDecision, batch_id: UUID | None = None,
    owner_id: str | None = None, owned_keys: list[tuple[str, str]] | None = None,
) -> int:
    """After rollback, account only for authorized records without a durable outbox entry."""
    if decision.authorized is None:
        # Never acknowledge an unclassified batch or label it as measured loss.
        raise CaptureGapUnpersistedError("Capture eligibility could not be established")
    if not decision.authorized and not owned_keys:
        return 0
    try:
        async with pool.acquire() as conn, conn.transaction():
            await _lock_capture_conn(conn)
            missing = {(r["stream_kind"], r["event_key"]): r for r in decision.authorized}
            count = 0
            if missing:
                installation_id = await conn.fetchval(
                    "SELECT installation_id FROM installation_profile WHERE singleton_id = 1"
                )
                if (installation_id is None or installation_id != decision.installation_id
                        or decision.peer_trust_id is None):
                    raise CaptureGapUnpersistedError("Capture installation changed before recovery")
                # Duplicates and a concurrent retry can already have durable evidence.
                # PREPARED still requires promotion, which rolled back with the batch.
                kinds, events = zip(*missing)
                existing = await conn.fetch(
                    """SELECT o.stream_kind, o.event_key FROM replication_outbox o
                        JOIN unnest($3::text[], $4::text[]) AS k(kind, event_key)
                          ON o.stream_kind=k.kind AND o.event_key=k.event_key
                        WHERE o.tenant_id=$1 AND o.peer_trust_id=$2 AND o.state <> 'PREPARED'""",
                    tenant_id, decision.peer_trust_id, list(kinds), list(events),
                )
                for row in existing:
                    missing.pop((row["stream_kind"], row["event_key"]), None)
                if missing:
                    count = await _insert_gap_groups_in_conn(
                        conn, tenant_id, installation_id, list(missing.values()), "CAPTURE_FAILED",
                    )
            if owned_keys:
                affected = [key for key in owned_keys if key in missing]
                if affected:
                    kinds, events = zip(*affected)
                    await conn.execute("""UPDATE replication_capture_intents AS i
                        SET state = 'GAPPED', updated_at = now()
                        FROM unnest($4::text[], $5::text[]) AS k(kind, event_key)
                        WHERE i.tenant_id = $1 AND i.batch_id = $2 AND i.owner_id = $3 AND i.state = 'PENDING'
                          AND (i.stream_kind, i.event_key) = (k.kind, k.event_key)""",
                        tenant_id, batch_id, owner_id, list(kinds), list(events))
                # Match the normal commit for owned intents excluded by policy or already delivered.
                await clear_capture_intents_in_conn(
                    conn, tenant_id=tenant_id, batch_id=batch_id, owner_id=owner_id,
                    owned_keys=[key for key in owned_keys if key not in missing],
                )
            return count
    except CaptureGapUnpersistedError:
        raise
    except Exception as exc:
        raise CaptureGapUnpersistedError("Could not commit capture gaps") from exc


async def _read_capture_intent(td: Any, tenant_id: UUID, probe: dict[str, Any], record: dict[str, Any]) -> str | None:
    from factorix.modules.live_state import _decode_td_value
    from factorix.platform.tdengine import (
        is_missing_object_error, op_subtable_name, quote_fq_table, quote_ident, sql_literal, tenant_database_name,
    )

    if not probe.get("probe_capable"):
        return "CAPTURE_RECONCILE_UNVERIFIABLE"
    signal = probe["kind"] == "signal"
    col = "event_uid" if signal else probe["uid_col"]
    epoch = int(probe["data_epoch"])
    table = (quote_fq_table(tenant_database_name(tenant_id, td.config.db_prefix),
                           op_subtable_name(probe["signal_id"], probe["value_type"])) if signal
             else quote_fq_table(probe["td_database"], probe["td_subtable"]))
    uid = sql_literal(probe["stored_uid"], value_type="string")
    epoch_filter = f" AND `data_epoch` = {epoch}" if col == "event_uid" else ""
    try:
        rows = await td.query_rows(f"SELECT * FROM {table} WHERE {quote_ident(col)} = {uid}{epoch_filter} LIMIT 2")
    except Exception as exc:
        if not is_missing_object_error(exc):
            raise
        rows = []
    if not rows:
        return "CAPTURE_RECONCILE_NOT_FOUND"
    if len(rows) != 1:
        return "CAPTURE_RECONCILE_UNVERIFIABLE"
    row = rows[0]
    value_col = "val" if signal else probe["field_key"]
    if value_col not in row or (row.get("data_epoch") is not None and int(row["data_epoch"]) != epoch):
        return "CAPTURE_RECONCILE_UNVERIFIABLE"
    record["value"] = _decode_td_value(row[value_col], record["value_type"])
    if row.get("raw_quality") is not None:
        record["quality"] = str(row["raw_quality"])
    return None


async def reconcile_capture_intents(session: AsyncSession, *, td_client: Any, limit: int = 200) -> dict[str, int]:
    from factorix.application.ingestion.pg_store import PgIngestionStore

    result = dict(recovered=0, aborted=0, gapped=0, deferred=0)
    if td_client is None:
        return result
    profile = await get_profile(session)
    if not profile or profile["role"] != "EDGE":
        return result
    pending = await fetch_all(session, """
        SELECT i.* FROM replication_capture_intents i
        WHERE i.state = 'PENDING' AND (i.owner_lock_key IS NOT NULL OR i.lease_until <= now())
          AND EXISTS (SELECT 1 FROM peer_trust pt WHERE pt.tenant_id = i.tenant_id
                      AND pt.direction = 'EDGE_TO_CENTER' AND pt.state IN ('ACTIVE', 'ROTATING')
                      AND (pt.live_transport = 'LEGACY' OR i.stream_kind NOT IN ('latest_signal','latest_model')))
          AND (i.owner_lock_key IS NULL OR NOT EXISTS (
              SELECT 1 FROM pg_locks l WHERE l.locktype = 'advisory' AND l.objsubid = 1 AND l.granted
                  AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database())
                  AND ((l.classid::bigint << 32) | l.objid::bigint) = i.owner_lock_key))
        ORDER BY i.created_at, i.id LIMIT :lim
    """, {"lim": limit})
    await session.commit()

    async def owner_released(row: dict[str, Any]) -> bool:
        key = row["owner_lock_key"]
        if key is None:
            return row["lease_until"] <= utcnow()
        return bool((await session.execute(text("SELECT pg_try_advisory_xact_lock(CAST(:key AS bigint))"), {"key": key})).scalar())

    for row in pending:
        if not await owner_released(row):
            await session.rollback()
            result["deferred"] += 1
            continue
        await session.rollback()
        tid = as_uuid(row["tenant_id"])
        record = dict(row["record_json"])
        for name in ("event_time", "source_time", "edge_received_time"):
            if record.get(name):
                record[name] = datetime.fromisoformat(record[name])
        try:
            gap = await _read_capture_intent(td_client, tid, row["td_probe_json"], record)
        except Exception:
            logger.debug("Capture intent readback deferred for %s", row["id"], exc_info=True)
            result["deferred"] += 1
            continue
        locked = await fetch_one(session, """
            SELECT * FROM replication_capture_intents WHERE id = :id AND state = 'PENDING' FOR UPDATE
        """, {"id": row["id"]})
        if not locked or not await owner_released(locked):
            await session.rollback()
            result["deferred"] += 1
            continue
        await session.execute(text("SET LOCAL synchronous_commit = on"))
        if _is_postgres(session):
            await session.execute(
                text("SELECT pg_advisory_xact_lock(:k)"), {"k": _CAPTURE_ADVISORY_LOCK_KEY}
            )
        epoch = await fetch_one(session, "SELECT active_epoch FROM telemetry_generations WHERE tenant_id = :tid FOR SHARE", {"tid": tid})
        current = await fetch_one(session, """
            SELECT id, COALESCE(live_transport, 'LEGACY') AS live_transport
            FROM peer_trust WHERE tenant_id = :tid AND direction = 'EDGE_TO_CENTER'
            AND state IN ('ACTIVE', 'ROTATING') LIMIT 1
        """, {"tid": tid})
        if not current:
            await session.rollback()
            result["deferred"] += 1
            continue
        if _peer_live_transport(current) == "WSS_V1" and str(row["stream_kind"] or "") in LIVE_STREAMS:
            await session.rollback()
            result["deferred"] += 1
            continue
        existing = await fetch_one(session, """
            SELECT id FROM replication_outbox WHERE tenant_id = :tid AND peer_trust_id = :trust
            AND stream_kind = :kind AND event_key = :event AND state IN ('READY', 'IN_FLIGHT', 'RECEIPTED', 'ACKED')
        """, {"tid": tid, "trust": current["id"], "kind": row["stream_kind"], "event": row["event_key"]})
        if int(row["source_epoch"]) < int((epoch or {}).get("active_epoch") or 1):
            result["aborted"] += 1
            gap = None
        elif existing:
            gap = None
        elif gap is None:
            try:
                async with session.begin_nested():
                    captured = await capture_records(session, tenant_id=tid, records=[record], confirm_ready=True)
                result["recovered"] += captured["captured"]
            except Exception as exc:
                if PgIngestionStore.is_retryable_pg_error(exc):
                    await session.rollback()
                    result["deferred"] += 1
                    continue
                gap = "CAPTURE_FAILED"
        if gap:
            raw = await (await session.connection()).get_raw_connection()
            await _insert_gap_groups_in_conn(raw.driver_connection, tid, as_uuid(profile["installation_id"]), [record], gap)
            await execute(session, "UPDATE replication_capture_intents SET state = 'GAPPED', updated_at = now() WHERE id = :id", {"id": row["id"]})
            result["gapped"] += 1
        else:
            await execute(session, "DELETE FROM replication_capture_intents WHERE id = :id", {"id": row["id"]})
        await session.commit()
    return result


async def capture_ingestion_batch_in_conn(
    conn: Any,
    *,
    tenant_id: UUID,
    latest_rows: list[dict[str, Any]],
    td_records: list[dict[str, Any]],
    calc_records: list[dict[str, Any]] | None = None,
    managed_writes: list[Any] | None = None,
    signal_resource_map: dict[str, str] | None = None,
    decision: CaptureDecision | None = None,
) -> dict[str, int]:
    """Capture successful ingestion outputs in the caller's PostgreSQL transaction."""
    decision = decision if decision is not None else CaptureDecision()
    zero = {"captured": 0, "skipped_policy": 0, "quota_gaps": 0}
    profile = await conn.fetchrow("SELECT installation_id, role FROM installation_profile WHERE singleton_id = 1")
    if profile is None or str(profile["role"]).upper() != "EDGE":
        decision.authorized = []
        return zero
    records = _build_ingestion_capture_records(
        latest_rows, td_records, calc_records=calc_records, managed_writes=managed_writes,
        signal_resource_map=signal_resource_map,
    )
    if not records:
        decision.authorized = []
        return zero
    await _lock_capture_conn(conn)
    trust = await conn.fetchrow(
        """SELECT id, peer_installation_id, export_scope_json,
                  COALESCE(pending_outbox_bytes, 0) AS pending_outbox_bytes,
                  COALESCE(live_transport, 'LEGACY') AS live_transport
           FROM peer_trust WHERE tenant_id = $1
             AND direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING')
           LIMIT 1 FOR UPDATE""", tenant_id,
    )
    if trust is None:
        decision.authorized = []
        return zero
    decision.installation_id = profile["installation_id"]
    decision.peer_trust_id = trust["id"]
    records = _records_for_live_transport(records, trust)
    if not records:
        decision.authorized = []
        return zero
    installation_id = profile["installation_id"]
    export_scope = trust["export_scope_json"] or {"mode": "ALL"}
    if isinstance(export_scope, str):
        export_scope = json.loads(export_scope)
    policy_row = await conn.fetchrow(
        "SELECT * FROM sync_policies WHERE tenant_id = $1 AND origin_installation_id = $2", tenant_id, installation_id,
    )
    policy = dict(policy_row) if policy_row else None
    if policy and isinstance(policy.get("rules_json"), str):
        policy["rules_json"] = json.loads(policy["rules_json"])
    revision = int((policy or {}).get("revision") or 1)
    skipped = 0
    if _peer_live_transport(trust) == "WSS_V1":
        candidates = _history_candidates(policy or {}, records)
        skipped = len(records) - len(candidates)
        if not candidates:
            decision.authorized = []
            return {**zero, "skipped_policy": skipped}
        records = candidates
    parents = {
        str(r["id"]): str(r["parent_id"]) if r["parent_id"] else None
        for r in await conn.fetch("SELECT id, parent_id FROM resources WHERE tenant_id = $1", tenant_id)
    } if needs_resource_ancestors(export_scope, policy) else {}
    captured = added_bytes = 0
    overflow: list[dict[str, Any]] = []
    quota = sync_quota_bytes()
    now = utcnow()
    # Authorize first. A LATEST-only WSS peer has no history to dispatch;
    # looking up hundreds of rejected event keys would hold the capture lock
    # across random reads of the entire legacy outbox index.
    authorized = []
    for record in records:
        kind, source_kind = record["stream_kind"], record["source_kind"]
        source_id = as_uuid(record["source_id"])
        resource = record.get("resource_id")
        seen = {str(resource)}
        ancestors = []
        current = parents.get(str(resource))
        while current and current not in seen:
            ancestors.append(current)
            seen.add(current)
            current = parents.get(current)
        path = record.get("field_path")
        if kind not in ALL_STREAMS or not is_record_authorized(
            stream_kind=kind, export_scope=export_scope, policy=policy,
            resource_id=str(resource) if resource else None, ancestor_resource_ids=ancestors,
            source_kind=source_kind, source_id=str(source_id), field_path=path,
        ):
            skipped += 1
            continue
        authorized.append(record)
    decision.authorized = authorized
    if not authorized:
        return {**zero, "skipped_policy": skipped}

    keys = sorted({(r["stream_kind"], r["event_key"]) for r in authorized})
    existing = await conn.fetch("""
        SELECT o.id, o.state, o.stream_kind, o.event_key FROM
        unnest($3::text[], $4::text[]) AS k(stream_kind,event_key)
        JOIN replication_outbox o ON o.tenant_id=$1 AND o.peer_trust_id=$2
          AND o.stream_kind=k.stream_kind AND o.event_key=k.event_key
    """, tenant_id, trust["id"], [k[0] for k in keys], [k[1] for k in keys])
    duplicates = {(r["stream_kind"], r["event_key"]): r for r in existing}
    pending = {}
    promote = []
    for record in authorized:
        kind, source_kind = record["stream_kind"], record["source_kind"]
        source_id = as_uuid(record["source_id"])
        resource = record.get("resource_id")
        path = record.get("field_path")
        key = record["event_key"]
        identity = (kind, key)
        if identity in duplicates:
            duplicate = duplicates[identity]
            if duplicate["state"] == "PREPARED":
                promote.append(duplicate["id"])
                captured += 1
                duplicates[identity] = {"state": "READY"}
            continue
        envelope = canonical_record_envelope(
            installation_id=installation_id, tenant_id=tenant_id, stream_kind=kind, source_kind=source_kind,
            source_id=source_id, event_key=key, value_type=record["value_type"], value=record["value"],
            unit=record.get("unit"), quality=record["quality"], event_time=record["event_time"],
            source_time=record.get("source_time"), edge_received_time=record.get("edge_received_time"),
            source_epoch=record["source_epoch"], policy_revision=revision, field_path=path,
            recorded_target_key=record.get("recorded_target_key"), fidelity=record.get("fidelity", "operational_full"),
        )
        payload = canonical_json(envelope)
        size = len(payload.encode("utf-8"))
        if trust["pending_outbox_bytes"] + added_bytes + size > quota:
            overflow.append(record)
            continue
        pending.setdefault(kind, []).append((source_kind, source_id, record["source_epoch"], key,
                                             revision, payload, size, as_uuid(resource) if resource else None,
                                             path, canonical_hash(envelope)))
        duplicates[identity] = {"state": "READY"}
        captured += 1
        added_bytes += size
    if promote:
        await conn.execute("UPDATE replication_outbox SET state='READY', updated_at=$2 WHERE id=ANY($1::uuid[]) AND state='PREPARED'", promote, now)
    # Reserve sequence ranges once per stream, inside the existing durable transaction.
    inserts = []
    for kind, batch in sorted(pending.items()):
        generation = default_stream_generation(trust["id"], kind)
        first = await conn.fetchval(
            """INSERT INTO replication_checkpoints (tenant_id, peer_installation_id, stream_kind, stream_generation,
                       contiguous_received, contiguous_applied, next_send_seq, updated_at)
               VALUES ($1, $2, $3, $4, 0, 0, 1+$6::bigint, $5)
               ON CONFLICT (tenant_id, peer_installation_id, stream_kind, stream_generation) DO UPDATE
               SET next_send_seq = replication_checkpoints.next_send_seq + $6::bigint, updated_at = EXCLUDED.updated_at
               RETURNING next_send_seq - $6::bigint""",
            tenant_id, trust["peer_installation_id"], kind, generation, now, len(batch),
        )
        for offset, row in enumerate(batch):
            inserts.append((uuid4(), tenant_id, trust["id"], kind, generation, first + offset, *row, now))
    if inserts:
        await conn.executemany(
            """INSERT INTO replication_outbox (id, tenant_id, peer_trust_id, stream_kind, stream_generation, seq,
                     source_kind, source_id, source_epoch, event_key, metadata_revision, policy_revision, payload_json,
                     payload_bytes, resource_id, field_path, content_hash, state, created_at, updated_at)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, 1, $11, $12::jsonb, $13, $14, $15, $16, 'READY', $17, $17)""",
            inserts,
        )
    if added_bytes:
        await conn.execute("UPDATE peer_trust SET pending_outbox_bytes = pending_outbox_bytes + $2 WHERE id = $1", trust["id"], added_bytes)
    if overflow:
        await _insert_gap_groups_in_conn(conn, tenant_id, installation_id, overflow, "SYNC_CAPACITY_EXCEEDED")
    return {"captured": captured, "skipped_policy": skipped, "quota_gaps": len(overflow)}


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

        records = _build_ingestion_capture_records(
            latest_rows, td_records, calc_records=calc_list, managed_writes=managed_list,
            signal_resource_map=signal_resource_map,
        )

        try:
            res = await capture_records(session, tenant_id=tenant_id, records=records, confirm_ready=True)
            await session.commit()
            return res
        except Exception as exc:
            from factorix.application.ingestion.pg_store import PgIngestionStore

            await session.rollback()
            if PgIngestionStore.is_retryable_pg_error(exc):
                raise
            groups = _group_gap_records(records)
            try:
                profile = await get_profile(session)
                if profile is None or not groups:
                    raise CaptureGapUnpersistedError("Capture gap requires an installation and affected records")
                if _is_postgres(session):
                    await session.execute(text("SET LOCAL synchronous_commit = on"))
                for (stream, sid, epoch), group in groups.items():
                    await execute(
                        session,
                        """INSERT INTO replication_gap_ranges (
                               id, tenant_id, origin_installation_id, mapped_source_id, stream_kind,
                               source_epoch, from_ts, to_ts, reason, estimated_count, resolution, created_at, updated_at
                           ) VALUES (:id, :tid, :oid, :sid, :stream, :epoch, :fts, :tts,
                                     'CAPTURE_FAILED', :cnt, 'UNRESOLVED', :now, :now)""",
                        {"id": uuid4(), "tid": tenant_id, "oid": as_uuid(profile["installation_id"]),
                         "sid": UUID(sid) if sid else None, "stream": stream, "epoch": epoch,
                         "fts": group["from_ts"], "tts": group["to_ts"], "cnt": group["count"], "now": utcnow()},
                    )
                await session.commit()
            except Exception as gap_error:
                await session.rollback()
                raise CaptureGapUnpersistedError("Could not commit capture gaps") from gap_error
            raise CaptureFailedWithDurableGapError("Durable replication capture failed", gap_count=len(groups)) from exc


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
