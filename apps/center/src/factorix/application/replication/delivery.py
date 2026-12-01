"""Edge sender, Center durable inbox, materializer, dual ACK, epoch transition, and backfill."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from factorix.application.fleet.endpoint_policy import fetch_peer_json
from factorix.application.installation import get_profile
from factorix.application.replication.capture import (
    HISTORY_STREAMS,
    LIVE_STREAMS,
    capture_records,
)
from factorix.application.replication.catalog_export import canonical_hash, canonical_json
from factorix.modules.common import as_uuid, audit, execute, fetch_all, fetch_one, utcnow
from factorix.platform.errors import AppError
from factorix.platform.security import decrypt_secret
from factorix.platform.settings import get_settings

logger = logging.getLogger(__name__)

MAX_BATCH_RECORDS = 500
MAX_BATCH_BYTES = 1_048_576  # 1 MiB
LEASE_SECONDS = 30
BACKOFF_CAP_SECONDS = 300


def _is_postgres(session: AsyncSession) -> bool:
    try:
        bind = session.get_bind()
        return getattr(getattr(bind, "dialect", None), "name", "") == "postgresql"
    except Exception:
        return False


async def _sync_tx(session: AsyncSession, lock_key: int | None = None) -> None:
    if not _is_postgres(session):
        return
    await session.execute(text("SET LOCAL synchronous_commit = on"))
    if lock_key is not None:
        await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": lock_key})


def _parse_iso_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    s = str(value or "").strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    return datetime.fromisoformat(s)


# ---------------------------------------------------------------------------
# Edge Sender (claims READY fair live+history leases -> RECEIPTED -> ACKED)
# ---------------------------------------------------------------------------


def _pack_bounded_batches(rows: list[dict[str, Any]]) -> tuple[list[list[dict[str, Any]]], list[dict[str, Any]]]:
    """Split claimed rows into batches respecting both 500-record and 1 MiB bounds; quarantine oversized singles."""
    batches: list[list[dict[str, Any]]] = []
    oversized: list[dict[str, Any]] = []
    cur: list[dict[str, Any]] = []
    cur_bytes = 2
    for row in rows:
        item = {
            "stream_kind": row["stream_kind"],
            "stream_generation": str(row["stream_generation"]),
            "seq": int(row["seq"]),
            "source_kind": row["source_kind"],
            "origin_source_id": str(row["source_id"]),
            "source_epoch": int(row["source_epoch"]),
            "event_key": row["event_key"],
            "metadata_revision": int(row["metadata_revision"]),
            "policy_revision": int(row["policy_revision"]),
            "payload": row["payload_json"],
            "content_hash": row["content_hash"],
        }
        encoded_len = len(canonical_json(item).encode("utf-8")) + 2
        if encoded_len > MAX_BATCH_BYTES:
            oversized.append(row)
            continue
        if cur and (len(cur) >= MAX_BATCH_RECORDS or cur_bytes + encoded_len > MAX_BATCH_BYTES):
            batches.append(cur)
            cur = []
            cur_bytes = 2
        cur.append({"row": row, "wire": item, "bytes": encoded_len})
        cur_bytes += encoded_len
    if cur:
        batches.append(cur)
    return batches, oversized


async def run_edge_sender_cycle(session: AsyncSession) -> dict[str, int]:
    """Run one bounded Edge replication cycle: recover stale leases, send fair live+history, poll applied ACKs."""
    profile = await get_profile(session)
    if profile is None or str(profile["role"]).upper() != "EDGE":
        return {"sent": 0, "receipted": 0, "acked": 0, "requeued": 0, "quarantined": 0}

    trust = await fetch_one(
        session,
        "SELECT * FROM peer_trust WHERE direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING') LIMIT 1",
        {},
    )
    if trust is None or trust.get("sync_paused"):
        return {"sent": 0, "receipted": 0, "acked": 0, "requeued": 0, "quarantined": 0}

    tenant_id = as_uuid(trust["tenant_id"])
    ptid = as_uuid(trust["id"])
    cfg = get_settings()
    token = decrypt_secret(cfg.data_key, bytes(trust["encrypted_token"]))
    now = utcnow()

    # 1. Recover expired IN_FLIGHT leases safely without creating new IDs
    await _sync_tx(session)
    await execute(
        session,
        """
        UPDATE replication_outbox
        SET state = 'READY', lease_token = NULL, lease_until = NULL, updated_at = :now
        WHERE tenant_id = :tid AND peer_trust_id = :ptid
          AND state = 'IN_FLIGHT' AND lease_until IS NOT NULL AND lease_until < :now
        """,
        {"tid": tenant_id, "ptid": ptid, "now": now},
    )

    # 2. Fair selection: up to 150 live + guaranteed 100 history slice so live traffic never starves backfill
    live_rows = await fetch_all(
        session,
        """
        SELECT * FROM replication_outbox
        WHERE tenant_id = :tid AND peer_trust_id = :ptid
          AND state = 'READY'
          AND stream_kind = ANY(:kinds)
          AND (next_attempt_at IS NULL OR next_attempt_at <= :now)
        ORDER BY seq ASC
        LIMIT 150
        """,
        {"tid": tenant_id, "ptid": ptid, "kinds": list(LIVE_STREAMS), "now": now},
    )
    hist_rows = await fetch_all(
        session,
        """
        SELECT * FROM replication_outbox
        WHERE tenant_id = :tid AND peer_trust_id = :ptid
          AND state = 'READY'
          AND stream_kind = ANY(:kinds)
          AND (next_attempt_at IS NULL OR next_attempt_at <= :now)
        ORDER BY seq ASC
        LIMIT 100
        """,
        {"tid": tenant_id, "ptid": ptid, "kinds": list(HISTORY_STREAMS), "now": now},
    )
    claimed = [*live_rows, *hist_rows]
    lease_token = uuid4()
    lease_until = now + timedelta(seconds=LEASE_SECONDS)
    if claimed:
        claimed_ids = [as_uuid(r["id"]) for r in claimed]
        await execute(
            session,
            """
            UPDATE replication_outbox
            SET state = 'IN_FLIGHT',
                lease_owner = :owner,
                lease_token = :ltok,
                lease_until = :luntil,
                attempt_count = attempt_count + 1,
                updated_at = :now
            WHERE id = ANY(:ids) AND state = 'READY'
            """,
            {"owner": f"edge-{profile['installation_id']}", "ltok": lease_token, "luntil": lease_until, "now": now, "ids": claimed_ids},
        )
    # Commit lease BEFORE network HTTP I/O
    await session.commit()

    sent = 0
    receipted = 0
    acked = 0
    requeued = 0
    quarantined = 0

    batches, oversized = _pack_bounded_batches(claimed)
    for ov in oversized:
        await execute(
            session,
            """
            UPDATE replication_outbox
            SET state = 'QUARANTINED', error_code = 'PAYLOAD_TOO_LARGE',
                error_message = 'Single event exceeded 1 MiB replication limit.',
                lease_token = NULL, lease_until = NULL, updated_at = :now
            WHERE id = :id AND lease_token = :ltok
            """,
            {"id": ov["id"], "ltok": lease_token, "now": utcnow()},
        )
        quarantined += 1

    for chunk in batches:
        batch_id = str(uuid4())
        wire_events = [c["wire"] for c in chunk]
        rows_by_key = {(c["wire"]["stream_kind"], c["wire"]["event_key"]): c["row"] for c in chunk}
        try:
            code, resp, _ = await fetch_peer_json(
                str(trust["peer_endpoint"]),
                "/api/v1/replication/ingest/batch",
                method="POST",
                json_body={"batch_id": batch_id, "events": wire_events},
                headers={"Authorization": f"Bearer {token}"},
                expected_fingerprint=str(trust["peer_tls_fingerprint"]),
                timeout_s=15.0,
            )
        except AppError as exc:
            # Transport failure / timeout: release lease back to READY with backoff, keep payload intact
            for c in chunk:
                row = c["row"]
                delay = min(BACKOFF_CAP_SECONDS, 2 ** min(int(row["attempt_count"]) + 1, 8))
                await execute(
                    session,
                    """
                    UPDATE replication_outbox
                    SET state = 'READY', next_attempt_at = :next_at, error_code = :ecode,
                        error_message = :emsg, lease_token = NULL, lease_until = NULL, updated_at = :now
                    WHERE id = :id AND lease_token = :ltok
                    """,
                    {"id": row["id"], "ltok": lease_token, "next_at": utcnow() + timedelta(seconds=delay), "ecode": exc.code, "emsg": exc.message[:240], "now": utcnow()},
                )
                requeued += 1
            await session.commit()
            continue

        if code in {401, 403}:
            for c in chunk:
                row = c["row"]
                await execute(
                    session,
                    """
                    UPDATE replication_outbox
                    SET state = 'READY', next_attempt_at = :next_at, error_code = 'AUTH_SUSPENDED',
                        error_message = 'Center rejected credential; trust repair required.',
                        lease_token = NULL, lease_until = NULL, updated_at = :now
                    WHERE id = :id AND lease_token = :ltok
                    """,
                    {"id": row["id"], "ltok": lease_token, "next_at": utcnow() + timedelta(seconds=60), "now": utcnow()},
                )
                requeued += 1
            await session.commit()
            break

        if code >= 500 or code == 429:
            for c in chunk:
                row = c["row"]
                delay = min(BACKOFF_CAP_SECONDS, 2 ** min(int(row["attempt_count"]) + 1, 8))
                await execute(
                    session,
                    """
                    UPDATE replication_outbox
                    SET state = 'READY', next_attempt_at = :next_at, error_code = :ecode,
                        lease_token = NULL, lease_until = NULL, updated_at = :now
                    WHERE id = :id AND lease_token = :ltok
                    """,
                    {"id": row["id"], "ltok": lease_token, "next_at": utcnow() + timedelta(seconds=delay), "ecode": f"HTTP_{code}", "now": utcnow()},
                )
                requeued += 1
            await session.commit()
            continue

        sent += len(chunk)
        ts_now = utcnow()
        for res in resp.get("results") or []:
            key = (str(res["stream_kind"]), str(res["event_key"]))
            row = rows_by_key.get(key)
            if row is None:
                continue
            st = str(res.get("status") or "").upper()
            if st in {"APPLIED", "DUPLICATE_APPLIED"}:
                await execute(
                    session,
                    """
                    UPDATE replication_outbox
                    SET state = 'ACKED', receipt_at = COALESCE(receipt_at, :now), applied_at = :now,
                        lease_token = NULL, lease_until = NULL, error_code = NULL, updated_at = :now
                    WHERE id = :id AND lease_token = :ltok
                    """,
                    {"id": row["id"], "ltok": lease_token, "now": ts_now},
                )
                acked += 1
            elif st in {"RECEIVED", "DUPLICATE_RECEIVED", "WAITING_METADATA"}:
                await execute(
                    session,
                    """
                    UPDATE replication_outbox
                    SET state = 'RECEIPTED', receipt_at = COALESCE(receipt_at, :now),
                        lease_token = NULL, lease_until = NULL, error_code = NULL, updated_at = :now
                    WHERE id = :id AND lease_token = :ltok
                    """,
                    {"id": row["id"], "ltok": lease_token, "now": ts_now},
                )
                receipted += 1
            elif st in {"IDENTITY_CONFLICT", "QUARANTINED"}:
                await execute(
                    session,
                    """
                    UPDATE replication_outbox
                    SET state = 'QUARANTINED', error_code = :ecode, error_message = :emsg,
                        lease_token = NULL, lease_until = NULL, updated_at = :now
                    WHERE id = :id AND lease_token = :ltok
                    """,
                    {"id": row["id"], "ltok": lease_token, "ecode": st, "emsg": str(res.get("reason") or ""), "now": ts_now},
                )
                quarantined += 1
            elif st in {"FENCED", "POLICY_EXCLUDED"}:
                await execute(
                    session,
                    """
                    UPDATE replication_outbox
                    SET state = 'FENCED', error_code = :ecode, lease_token = NULL, lease_until = NULL, updated_at = :now
                    WHERE id = :id AND lease_token = :ltok
                    """,
                    {"id": row["id"], "ltok": lease_token, "ecode": st, "now": ts_now},
                )
            else:
                await execute(
                    session,
                    """
                    UPDATE replication_outbox
                    SET state = 'READY', lease_token = NULL, lease_until = NULL, updated_at = :now
                    WHERE id = :id AND lease_token = :ltok
                    """,
                    {"id": row["id"], "ltok": lease_token, "now": ts_now},
                )
                requeued += 1
        await session.commit()

    # 3. Poll final APPLIED ACKs for any RECEIPTED rows
    receipted_rows = await fetch_all(
        session,
        """
        SELECT id, stream_kind, event_key FROM replication_outbox
        WHERE tenant_id = :tid AND peer_trust_id = :ptid AND state = 'RECEIPTED'
        ORDER BY seq ASC
        LIMIT 250
        """,
        {"tid": tenant_id, "ptid": ptid},
    )
    if receipted_rows:
        keys_param = ",".join(f"{r['stream_kind']}|{r['event_key']}" for r in receipted_rows)
        try:
            ack_code, ack_body, _ = await fetch_peer_json(
                str(trust["peer_endpoint"]),
                f"/api/v1/replication/ingest/acks?keys={keys_param}",
                method="GET",
                headers={"Authorization": f"Bearer {token}"},
                expected_fingerprint=str(trust["peer_tls_fingerprint"]),
                timeout_s=10.0,
            )
            if ack_code == 200:
                ack_map = {(str(a["stream_kind"]), str(a["event_key"])): str(a["status"]) for a in (ack_body.get("statuses") or [])}
                ts_now = utcnow()
                for rr in receipted_rows:
                    dst = ack_map.get((str(rr["stream_kind"]), str(rr["event_key"])))
                    if dst == "APPLIED":
                        await execute(
                            session,
                            "UPDATE replication_outbox SET state = 'ACKED', applied_at = :now, updated_at = :now WHERE id = :id",
                            {"id": rr["id"], "now": ts_now},
                        )
                        acked += 1
                    elif dst in {"QUARANTINED", "FENCED"}:
                        await execute(
                            session,
                            "UPDATE replication_outbox SET state = :dst, updated_at = :now WHERE id = :id",
                            {"id": rr["id"], "dst": dst, "now": ts_now},
                        )
                await session.commit()
        except AppError:
            pass

    return {"sent": sent, "receipted": receipted, "acked": acked, "requeued": requeued, "quarantined": quarantined}


# ---------------------------------------------------------------------------
# Center Durable Inbox & Ack Query
# ---------------------------------------------------------------------------


async def ingest_replication_batch(session: AsyncSession, *, peer: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Center receiver: validate batch, commit durable `replication_inbox` + dedup, return RECEIPT statuses only."""
    events = list(body.get("events") or [])
    if len(events) > MAX_BATCH_RECORDS:
        raise AppError(413, "BATCH_TOO_LARGE", f"Maximum {MAX_BATCH_RECORDS} events per batch.")

    tenant_id = peer["tenant_id"]
    oiid = peer["origin_installation_id"]
    otid = peer["origin_tenant_id"]
    now = utcnow()

    await _sync_tx(session, lock_key=74200402)
    results: list[dict[str, Any]] = []
    touched_streams: set[tuple[str, UUID]] = set()

    for ev in events:
        skind = str(ev.get("stream_kind") or "")
        sgen = UUID(str(ev["stream_generation"]))
        seq = int(ev["seq"])
        ekey = str(ev["event_key"])
        src_kind = str(ev.get("source_kind") or "signal")
        src_id = UUID(str(ev["origin_source_id"]))
        chash = str(ev.get("content_hash") or "")
        payload = ev.get("payload") or {}
        touched_streams.add((skind, sgen))

        existing = await fetch_one(
            session,
            """
            SELECT state, content_hash, seq FROM replication_inbox
            WHERE tenant_id = :tid AND origin_installation_id = :oiid AND stream_kind = :skind AND event_key = :ek
            """,
            {"tid": tenant_id, "oiid": oiid, "skind": skind, "ek": ekey},
        )
        if existing is not None:
            if not hmac.compare_digest(str(existing["content_hash"]), chash):
                results.append(
                    {
                        "stream_kind": skind,
                        "stream_generation": str(sgen),
                        "seq": seq,
                        "event_key": ekey,
                        "status": "IDENTITY_CONFLICT",
                        "reason": "Semantic identity already received with different payload hash.",
                    }
                )
                continue
            cur_st = str(existing["state"])
            ret_st = "DUPLICATE_APPLIED" if cur_st == "APPLIED" else "DUPLICATE_RECEIVED"
            results.append({"stream_kind": skind, "stream_generation": str(sgen), "seq": seq, "event_key": ekey, "status": ret_st})
            continue

        # Ensure seq conflict with DIFFERENT event is flagged explicitly
        seq_clash = await fetch_one(
            session,
            """
            SELECT event_key FROM replication_inbox
            WHERE tenant_id = :tid AND origin_installation_id = :oiid AND stream_kind = :skind
              AND stream_generation = :sgen AND seq = :seq
            """,
            {"tid": tenant_id, "oiid": oiid, "skind": skind, "sgen": sgen, "seq": seq},
        )
        if seq_clash is not None and str(seq_clash["event_key"]) != ekey:
            results.append(
                {
                    "stream_kind": skind,
                    "stream_generation": str(sgen),
                    "seq": seq,
                    "event_key": ekey,
                    "status": "IDENTITY_CONFLICT",
                    "reason": "Stream sequence already occupied by a different event_key.",
                }
            )
            continue

        await execute(
            session,
            """
            INSERT INTO replication_inbox (
                id, tenant_id, origin_installation_id, origin_tenant_id, stream_kind, stream_generation, seq,
                event_key, source_kind, origin_source_id, source_epoch, metadata_revision, policy_revision,
                payload_json, content_hash, state, received_at
            )
            VALUES (
                :id, :tid, :oiid, :otid, :skind, :sgen, :seq,
                :ek, :srckind, :srcid, :epoch, :mrev, :prev,
                CAST(:payload AS jsonb), :chash, 'RECEIVED', :now
            )
            """,
            {
                "id": uuid4(),
                "tid": tenant_id,
                "oiid": oiid,
                "otid": otid,
                "skind": skind,
                "sgen": sgen,
                "seq": seq,
                "ek": ekey,
                "srckind": src_kind,
                "srcid": src_id,
                "epoch": int(ev.get("source_epoch") or 1),
                "mrev": int(ev.get("metadata_revision") or 1),
                "prev": int(ev.get("policy_revision") or 1),
                "payload": canonical_json(payload),
                "chash": chash,
                "now": now,
            },
        )
        results.append({"stream_kind": skind, "stream_generation": str(sgen), "seq": seq, "event_key": ekey, "status": "RECEIVED"})

    # Advance contiguous_received checkpoints without skipping missing sequences
    received_ckpts: dict[str, int] = {}
    for skind, sgen in touched_streams:
        seqs = await fetch_all(
            session,
            """
            SELECT seq FROM replication_inbox
            WHERE tenant_id = :tid AND origin_installation_id = :oiid AND stream_kind = :skind AND stream_generation = :sgen
            ORDER BY seq ASC
            """,
            {"tid": tenant_id, "oiid": oiid, "skind": skind, "sgen": sgen},
        )
        contig = 0
        for row in seqs:
            s_val = int(row["seq"])
            if s_val == contig + 1:
                contig = s_val
            elif s_val > contig + 1:
                break
        await execute(
            session,
            """
            INSERT INTO replication_checkpoints (
                tenant_id, peer_installation_id, stream_kind, stream_generation,
                contiguous_received, contiguous_applied, next_send_seq, updated_at
            )
            VALUES (:tid, :pid, :skind, :sgen, :crec, 0, 1, :now)
            ON CONFLICT (tenant_id, peer_installation_id, stream_kind, stream_generation) DO UPDATE SET
                contiguous_received = GREATEST(replication_checkpoints.contiguous_received, EXCLUDED.contiguous_received),
                updated_at = EXCLUDED.updated_at
            """,
            {"tid": tenant_id, "pid": oiid, "skind": skind, "sgen": sgen, "crec": contig, "now": now},
        )
        received_ckpts[f"{skind}:{sgen}"] = contig

    return {"batch_id": body.get("batch_id"), "results": results, "received_checkpoints": received_ckpts}


async def query_ingest_acks(session: AsyncSession, *, peer: dict[str, Any], keys: str) -> dict[str, Any]:
    pairs = [k.split("|", 1) for k in keys.split(",") if "|" in k]
    if not pairs:
        return {"statuses": []}
    statuses: list[dict[str, Any]] = []
    for skind, ekey in pairs[:500]:
        row = await fetch_one(
            session,
            """
            SELECT state, reason_code FROM replication_inbox
            WHERE tenant_id = :tid AND origin_installation_id = :oiid AND stream_kind = :skind AND event_key = :ek
            """,
            {"tid": peer["tenant_id"], "oiid": peer["origin_installation_id"], "skind": skind, "ek": ekey},
        )
        if row is not None:
            statuses.append({"stream_kind": skind, "event_key": ekey, "status": str(row["state"]), "reason_code": row.get("reason_code")})
    return {"statuses": statuses}


# ---------------------------------------------------------------------------
# Center Materializer (Inbox -> PG Replica Latest / PG+TD History -> APPLIED)
# ---------------------------------------------------------------------------


async def run_center_materializer_cycle(session: AsyncSession, *, td_client: Any = None) -> dict[str, int]:
    """Apply durable RECEIVED/WAITING_METADATA inbox items to `replica_latest` and `replica_history_records` (+TDengine)."""
    profile = await get_profile(session)
    if profile is None or str(profile["role"]).upper() != "CENTER":
        return {"applied": 0, "waiting_metadata": 0, "fenced": 0}

    await _sync_tx(session, lock_key=74200403)
    rows = await fetch_all(
        session,
        """
        SELECT * FROM replication_inbox
        WHERE state IN ('RECEIVED', 'WAITING_METADATA')
        ORDER BY received_at ASC, seq ASC
        LIMIT 500
        """,
        {},
    )
    if not rows:
        return {"applied": 0, "waiting_metadata": 0, "fenced": 0}

    now = utcnow()
    applied = 0
    waiting_meta = 0
    fenced = 0
    touched: set[tuple[UUID, UUID, str, UUID]] = set()
    td_batches: list[dict[str, Any]] = []
    epoch_cache: dict[tuple[UUID, UUID, UUID], int] = {}
    id_cache: dict[tuple[UUID, UUID, UUID, str, UUID], UUID | None] = {}

    for r in rows:
        tid = as_uuid(r["tenant_id"])
        oiid = as_uuid(r["origin_installation_id"])
        otid = as_uuid(r["origin_tenant_id"])
        skind = str(r["stream_kind"])
        sgen = as_uuid(r["stream_generation"])
        src_kind = str(r["source_kind"])
        osrc_id = as_uuid(r["origin_source_id"])
        src_epoch = int(r["source_epoch"])
        touched.add((tid, oiid, skind, sgen))

        ep_key = (tid, oiid, otid)
        if ep_key not in epoch_cache:
            epoch_row = await fetch_one(
                session,
                """
                SELECT current_epoch FROM replica_origin_epochs
                WHERE tenant_id = :tid AND origin_installation_id = :oiid AND origin_tenant_id = :otid
                """,
                {"tid": tid, "oiid": oiid, "otid": otid},
            )
            epoch_cache[ep_key] = int((epoch_row or {}).get("current_epoch") or 1)
        active_epoch = epoch_cache[ep_key]
        if src_epoch < active_epoch:
            await execute(
                session,
                "UPDATE replication_inbox SET state = 'FENCED', reason_code = 'EPOCH_FENCED', applied_at = :now WHERE id = :id",
                {"id": r["id"], "now": now},
            )
            fenced += 1
            continue

        map_key = (tid, oiid, otid, src_kind, osrc_id)
        if map_key not in id_cache:
            id_row = await fetch_one(
                session,
                """
                SELECT center_id FROM replica_identity_map
                WHERE tenant_id = :tid AND origin_installation_id = :oiid AND origin_tenant_id = :otid
                  AND kind = :kind AND origin_id = :oid
                """,
                {"tid": tid, "oiid": oiid, "otid": otid, "kind": src_kind, "oid": osrc_id},
            )
            id_cache[map_key] = as_uuid(id_row["center_id"]) if id_row is not None else None
        mapped_id = id_cache[map_key]
        if mapped_id is None:
            await execute(
                session,
                "UPDATE replication_inbox SET state = 'WAITING_METADATA', reason_code = 'UNKNOWN_SOURCE_METADATA' WHERE id = :id",
                {"id": r["id"]},
            )
            waiting_meta += 1
            continue
        payload = r.get("payload_json") or {}
        et = _parse_iso_dt(payload.get("event_time") or now)
        st_time = _parse_iso_dt(payload["source_time"]) if payload.get("source_time") else None
        edge_rt = _parse_iso_dt(payload["edge_received_time"]) if payload.get("edge_received_time") else et
        val_type = str(payload.get("data_type") or "float64")
        unit = payload.get("unit")
        quality = str(payload.get("quality") or "UNKNOWN")
        val = payload.get("value")
        val_json = canonical_json({"v": val})
        ord_key = f"{src_epoch:012d}:{et.isoformat()}:{int(r['seq']):016d}"

        if skind in LIVE_STREAMS or skind in HISTORY_STREAMS:
            # Update monotonic latest projection using event-time & epoch ordering (never overwrite newer latest with old replay!)
            existing_latest = await fetch_one(
                session,
                "SELECT origin_epoch, event_time FROM replica_latest WHERE tenant_id = :tid AND mapped_source_id = :msid AND representation = :rep",
                {"tid": tid, "msid": mapped_id, "rep": src_kind},
            )
            should_update_latest = (
                existing_latest is None
                or (src_epoch, et) >= (int(existing_latest["origin_epoch"]), _parse_iso_dt(existing_latest["event_time"]))
            )
            if should_update_latest:
                await execute(
                    session,
                    """
                    INSERT INTO replica_latest (
                        tenant_id, mapped_source_id, representation, origin_installation_id, origin_tenant_id,
                        origin_epoch, value_type, value_json, unit, source_quality, event_time, source_time,
                        edge_received_time, center_received_at, center_applied_at, ordering_key, updated_at
                    )
                    VALUES (
                        :tid, :msid, :rep, :oiid, :otid,
                        :epoch, :vt, CAST(:vj AS jsonb), :unit, :qual, :et, :st,
                        :ert, :crec, :now, :okey, :now
                    )
                    ON CONFLICT (tenant_id, mapped_source_id, representation) DO UPDATE SET
                        origin_epoch = EXCLUDED.origin_epoch,
                        value_type = EXCLUDED.value_type,
                        value_json = EXCLUDED.value_json,
                        unit = EXCLUDED.unit,
                        source_quality = EXCLUDED.source_quality,
                        event_time = EXCLUDED.event_time,
                        source_time = EXCLUDED.source_time,
                        edge_received_time = EXCLUDED.edge_received_time,
                        center_applied_at = EXCLUDED.center_applied_at,
                        ordering_key = EXCLUDED.ordering_key,
                        updated_at = EXCLUDED.updated_at
                    """,
                    {
                        "tid": tid,
                        "msid": mapped_id,
                        "rep": src_kind,
                        "oiid": oiid,
                        "otid": otid,
                        "epoch": src_epoch,
                        "vt": val_type,
                        "vj": val_json,
                        "unit": unit,
                        "qual": quality,
                        "et": et,
                        "st": st_time,
                        "ert": edge_rt,
                        "crec": r["received_at"],
                        "now": now,
                        "okey": ord_key,
                    },
                )

        if skind in HISTORY_STREAMS:
            await execute(
                session,
                """
                INSERT INTO replica_history_records (
                    tenant_id, mapped_source_id, origin_installation_id, origin_epoch,
                    stream_kind, event_key, event_time, source_time, value_type, value_json,
                    unit, source_quality, content_hash, applied_at
                )
                VALUES (
                    :tid, :msid, :oiid, :epoch,
                    :skind, :ek, :et, :st, :vt, CAST(:vj AS jsonb),
                    :unit, :qual, :chash, :now
                )
                ON CONFLICT (tenant_id, mapped_source_id, stream_kind, event_key) DO NOTHING
                """,
                {
                    "tid": tid,
                    "msid": mapped_id,
                    "oiid": oiid,
                    "epoch": src_epoch,
                    "skind": skind,
                    "ek": r["event_key"],
                    "et": et,
                    "st": st_time,
                    "vt": val_type,
                    "vj": val_json,
                    "unit": unit,
                    "qual": quality,
                    "chash": r["content_hash"],
                    "now": now,
                },
            )
            await execute(
                session,
                """
                INSERT INTO replica_source_capabilities (
                    tenant_id, mapped_source_id, policy_revision, effective_mode, history_modes_json,
                    fidelity, coverage_start, coverage_end, updated_at
                )
                VALUES (:tid, :msid, :prev, 'FULL_HISTORY', CAST(:hmodes AS jsonb), 'operational_full', :et, :et, :now)
                ON CONFLICT (tenant_id, mapped_source_id) DO UPDATE SET
                    policy_revision = EXCLUDED.policy_revision,
                    effective_mode = 'FULL_HISTORY',
                    coverage_start = LEAST(COALESCE(replica_source_capabilities.coverage_start, EXCLUDED.coverage_start), EXCLUDED.coverage_start),
                    coverage_end = GREATEST(COALESCE(replica_source_capabilities.coverage_end, EXCLUDED.coverage_end), EXCLUDED.coverage_end),
                    updated_at = EXCLUDED.updated_at
                """,
                {"tid": tid, "msid": mapped_id, "prev": int(r["policy_revision"]), "hmodes": canonical_json([skind]), "et": et, "now": now},
            )
            if td_client is not None:
                td_batches.append({"tenant_id": tid, "mapped_source_id": mapped_id, "epoch": src_epoch, "event_key": r["event_key"], "et": et, "val": val, "qual": quality, "vt": val_type})
        else:
            await execute(
                session,
                """
                INSERT INTO replica_source_capabilities (
                    tenant_id, mapped_source_id, policy_revision, effective_mode, history_modes_json,
                    fidelity, updated_at
                )
                VALUES (:tid, :msid, :prev, 'LATEST', '[]'::jsonb, 'latest_only', :now)
                ON CONFLICT (tenant_id, mapped_source_id) DO UPDATE SET
                    policy_revision = GREATEST(replica_source_capabilities.policy_revision, EXCLUDED.policy_revision),
                    updated_at = EXCLUDED.updated_at
                """,
                {"tid": tid, "msid": mapped_id, "prev": int(r["policy_revision"]), "now": now},
            )

        await execute(
            session,
            "UPDATE replication_inbox SET state = 'APPLIED', reason_code = NULL, applied_at = :now WHERE id = :id",
            {"id": r["id"], "now": now},
        )
        applied += 1

    # Write Central TDengine operational mirror rows when configured
    if td_client is not None and td_batches:
        try:
            await _write_replica_tdengine(td_client, td_batches)
        except Exception:
            logger.exception("Replica TDengine write failed (PG durable replica_history_records retained)")

    # Advance contiguous_applied checkpoints per stream in deterministic order
    for tid, oiid, skind, sgen in sorted(touched, key=lambda x: (str(x[0]), str(x[1]), x[2], str(x[3]))):
        done_rows = await fetch_all(
            session,
            """
            SELECT seq FROM replication_inbox
            WHERE tenant_id = :tid AND origin_installation_id = :oiid
              AND stream_kind = :skind AND stream_generation = :sgen
              AND state IN ('APPLIED', 'FENCED', 'POLICY_EXCLUDED')
            ORDER BY seq ASC
            """,
            {"tid": tid, "oiid": oiid, "skind": skind, "sgen": sgen},
        )
        contig = 0
        for dr in done_rows:
            sv = int(dr["seq"])
            if sv == contig + 1:
                contig = sv
            elif sv > contig + 1:
                break
        await execute(
            session,
            """
            UPDATE replication_checkpoints
            SET contiguous_applied = GREATEST(contiguous_applied, :ca), updated_at = :now
            WHERE tenant_id = :tid AND peer_installation_id = :oiid AND stream_kind = :skind AND stream_generation = :sgen
            """,
            {"ca": contig, "now": now, "tid": tid, "oiid": oiid, "skind": skind, "sgen": sgen},
        )
    for tid, oiid in sorted({(t, o) for t, o, _, _ in touched}, key=lambda x: (str(x[0]), str(x[1]))):
        await execute(
            session,
            """
            UPDATE fleet_installations
            SET last_successful_sync_at = :now, sync_state = 'UP_TO_DATE', updated_at = :now
            WHERE tenant_id = :tid AND origin_installation_id = :oiid AND desired_paused = FALSE
            """,
            {"now": now, "tid": tid, "oiid": oiid},
        )

    return {"applied": applied, "waiting_metadata": waiting_meta, "fenced": fenced}


async def _write_replica_tdengine(td_client: Any, items: list[dict[str, Any]]) -> None:
    """Write confirmed historical replica events to isolated per-tenant Central TDengine replica DB."""
    from factorix.platform.tdengine import quote_fq_table, to_td_timestamp_us

    by_tenant: dict[UUID, list[dict[str, Any]]] = {}
    for it in items:
        by_tenant.setdefault(it["tenant_id"], []).append(it)
    for tid, rows in by_tenant.items():
        db = f"fx_rep_{tid.hex[:16]}"
        await td_client.execute(f"CREATE DATABASE IF NOT EXISTS {db} KEEP 3650 DURATION 10")
        await td_client.execute(
            f"CREATE STABLE IF NOT EXISTS {db}.rep_events (ts TIMESTAMP, event_key NCHAR(128), val_num DOUBLE, val_str NCHAR(256), quality NCHAR(32), val_type NCHAR(24)) TAGS (mapped_id NCHAR(64), origin_epoch BIGINT)"
        )
        sql_parts: list[str] = ["INSERT INTO"]
        for row in rows:
            msid = str(row["mapped_source_id"])
            ep = int(row["epoch"])
            st_name = quote_fq_table(db, f"r_{msid.replace('-', '')[:20]}_{ep}")
            # Avoid overwriting same-microsecond events with distinct keys by appending deterministic sub-offset if needed? No —
            # subtable keys are `(ts)` in TDengine; keep exact timestamp on single row or suffix subtable when multi-key same ts.
            ts_us = to_td_timestamp_us(row["et"])
            val = row["val"]
            vnum = float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else ("1.0" if val is True else "0.0" if val is False else "NULL")
            vstr = "NULL" if val is None else f"'{str(val).replace(chr(39), '')[:250]}'"
            ek = str(row["event_key"]).replace("'", "")[:120]
            qual = str(row["qual"]).replace("'", "")[:28]
            vt = str(row["vt"]).replace("'", "")[:20]
            sql_parts.append(
                f"{st_name} USING {db}.rep_events TAGS ('{msid}', {ep}) VALUES ({ts_us}, '{ek}', {vnum}, {vstr}, '{qual}', '{vt}')"
            )
        await td_client.execute(" ".join(sql_parts))


# ---------------------------------------------------------------------------
# Epoch Transitions, Backfill Jobs, Progress & Quarantine
# ---------------------------------------------------------------------------


async def handle_epoch_transition(session: AsyncSession, *, peer: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Advance origin epoch on Center for this Edge ONLY, fencing stale latest rows."""
    new_epoch = int(body.get("new_epoch") or 1)
    cutoff_raw = body.get("cutoff_at")
    cutoff = _parse_iso_dt(cutoff_raw) if cutoff_raw else utcnow()
    reason = str(body.get("reason") or "EDGE_RESET")
    tid = peer["tenant_id"]
    oiid = peer["origin_installation_id"]
    otid = peer["origin_tenant_id"]

    await _sync_tx(session, lock_key=74200404)
    now = utcnow()
    await execute(
        session,
        """
        INSERT INTO replica_origin_epochs (tenant_id, origin_installation_id, origin_tenant_id, current_epoch, cutoff_at, transition_reason, updated_at)
        VALUES (:tid, :oiid, :otid, :ep, :cut, :reason, :now)
        ON CONFLICT (tenant_id, origin_installation_id, origin_tenant_id) DO UPDATE SET
            current_epoch = GREATEST(replica_origin_epochs.current_epoch, EXCLUDED.current_epoch),
            cutoff_at = EXCLUDED.cutoff_at,
            transition_reason = EXCLUDED.transition_reason,
            updated_at = EXCLUDED.updated_at
        """,
        {"tid": tid, "oiid": oiid, "otid": otid, "ep": new_epoch, "cut": cutoff, "reason": reason, "now": now},
    )
    # Fence stale replica_latest entries exclusively for this origin_installation_id
    await execute(
        session,
        """
        UPDATE replica_latest
        SET source_quality = 'STALE', source_evidence_json = CAST(:evidence AS jsonb), updated_at = :now
        WHERE tenant_id = :tid AND origin_installation_id = :oiid AND origin_epoch < :ep
        """,
        {"evidence": '{"epoch_fenced":true}', "tid": tid, "oiid": oiid, "ep": new_epoch, "now": now},
    )
    return {"status": "FENCED", "origin_installation_id": str(oiid), "current_epoch": new_epoch}


async def create_backfill_job(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    origin_installation_id: UUID,
    client_request_id: str,
    selector: dict[str, Any],
    history_mode: str,
    from_ts: datetime,
    to_ts: datetime,
) -> dict[str, Any]:
    if from_ts >= to_ts:
        raise AppError(422, "INVALID_RANGE", "Backfill 'from_ts' must be strictly before 'to_ts'.")
    existing = await fetch_one(
        session,
        "SELECT * FROM replication_backfill_jobs WHERE tenant_id = :tid AND client_request_id = :crid",
        {"tid": tenant_id, "crid": client_request_id},
    )
    if existing is not None:
        return {**existing, "id": str(existing["id"]), "origin_installation_id": str(existing["origin_installation_id"])}

    job_id = uuid4()
    now = utcnow()
    await execute(
        session,
        """
        INSERT INTO replication_backfill_jobs (
            id, tenant_id, origin_installation_id, client_request_id, selector_json,
            history_mode, from_ts, to_ts, status, created_at, updated_at
        )
        VALUES (:id, :tid, :oiid, :crid, CAST(:sel AS jsonb), :hm, :fts, :tts, 'QUEUED', :now, :now)
        """,
        {
            "id": job_id,
            "tid": tenant_id,
            "oiid": origin_installation_id,
            "crid": client_request_id,
            "sel": canonical_json(selector),
            "hm": history_mode,
            "fts": from_ts,
            "tts": to_ts,
            "now": now,
        },
    )
    await audit(session, tenant_id=tenant_id, event_type="BACKFILL_CREATED", actor_id=actor_id, entity_type="backfill_job", entity_id=job_id, before=None, after={"from": from_ts.isoformat(), "to": to_ts.isoformat()}, correlation_id=uuid4().hex)
    row = await fetch_one(session, "SELECT * FROM replication_backfill_jobs WHERE id = :id", {"id": job_id})
    assert row is not None
    return {**row, "id": str(row["id"]), "origin_installation_id": str(row["origin_installation_id"])}


async def run_backfill_job_on_edge(session: AsyncSession, *, tenant_id: UUID, job_id: UUID, page_limit: int = 500) -> dict[str, Any]:
    """Deterministic keyset-paged backfill reading retained local PG observations into outbox (deduped seamlessly)."""
    job = await fetch_one(
        session,
        "SELECT * FROM replication_backfill_jobs WHERE id = :id AND tenant_id = :tid",
        {"id": job_id, "tid": tenant_id},
    )
    if job is None:
        raise AppError(404, "NOT_FOUND", "Backfill job not found.")
    if job["status"] in {"CANCELED", "COMPLETE"}:
        return {**job, "id": str(job["id"])}

    sel = dict(job.get("selector_json") or {})
    sig_ids = [UUID(str(x)) for x in (sel.get("signal_ids") or [])]
    sql = """
        SELECT o.signal_id, s.resource_id, o.event_time, o.source_time, o.received_time,
               o.value_type, o.value_json, s.unit, o.quality, o.event_uid, o.data_epoch
        FROM observations o
        JOIN signal_definitions s ON s.id = o.signal_id AND s.tenant_id = o.tenant_id
        WHERE o.tenant_id = :tid AND o.event_time >= :fts AND o.event_time < :tts
    """
    params: dict[str, Any] = {"tid": tenant_id, "fts": job["from_ts"], "tts": job["to_ts"], "lim": page_limit}
    if sig_ids:
        sql += " AND o.signal_id = ANY(:sids)"
        params["sids"] = sig_ids
    sql += " ORDER BY o.event_time ASC, o.event_uid ASC LIMIT :lim"

    rows = await fetch_all(session, sql, params)
    records = [
        {
            "stream_kind": str(job["history_mode"]),
            "source_kind": "signal",
            "source_id": r["signal_id"],
            "resource_id": r["resource_id"],
            "event_key": r.get("event_uid") or hashlib.sha256(f"bf:{r['signal_id']}:{r['event_time']}".encode("utf-8")).hexdigest(),
            "value_type": str(r.get("value_type") or "float64"),
            "value": (r["value_json"].get("v") if isinstance(r.get("value_json"), dict) and "v" in r["value_json"] else r.get("value_json")),
            "unit": r.get("unit"),
            "quality": str(r.get("quality") or "GOOD"),
            "event_time": r["event_time"],
            "source_time": r.get("source_time"),
            "edge_received_time": r.get("received_time"),
            "source_epoch": int(r.get("data_epoch") or 1),
        }
        for r in rows
    ]
    cap_res = await capture_records(session, tenant_id=tenant_id, records=records, confirm_ready=True)
    now = utcnow()
    final_status = "COMPLETE" if len(rows) < page_limit else "RUNNING"
    await execute(
        session,
        """
        UPDATE replication_backfill_jobs
        SET status = :st, produced_count = produced_count + :pcount, known_count = COALESCE(known_count, :kcount), updated_at = :now
        WHERE id = :id
        """,
        {"st": final_status, "pcount": cap_res["captured"], "kcount": len(rows), "now": now, "id": job_id},
    )
    updated = await fetch_one(session, "SELECT * FROM replication_backfill_jobs WHERE id = :id", {"id": job_id})
    assert updated is not None
    return {**updated, "id": str(updated["id"]), "origin_installation_id": str(updated["origin_installation_id"])}


async def cancel_backfill_job(session: AsyncSession, *, tenant_id: UUID, job_id: UUID) -> dict[str, Any]:
    row = await fetch_one(
        session,
        "UPDATE replication_backfill_jobs SET status = 'CANCELED', updated_at = :now WHERE id = :id AND tenant_id = :tid RETURNING *",
        {"id": job_id, "tid": tenant_id, "now": utcnow()},
    )
    if row is None:
        raise AppError(404, "NOT_FOUND", "Backfill job not found.")
    return {**row, "id": str(row["id"])}


async def list_sync_progress(session: AsyncSession, *, tenant_id: UUID) -> dict[str, Any]:
    profile = await get_profile(session)
    role = str((profile or {}).get("role") or "EDGE").upper()
    counts = await fetch_all(
        session,
        """
        SELECT stream_kind, state, COUNT(*) AS cnt
        FROM replication_outbox
        WHERE tenant_id = :tid
        GROUP BY stream_kind, state
        ORDER BY stream_kind, state
        """,
        {"tid": tenant_id},
    ) if role == "EDGE" else await fetch_all(
        session,
        """
        SELECT origin_installation_id, stream_kind, state, COUNT(*) AS cnt
        FROM replication_inbox
        WHERE tenant_id = :tid
        GROUP BY origin_installation_id, stream_kind, state
        ORDER BY origin_installation_id, stream_kind, state
        """,
        {"tid": tenant_id},
    )
    checkpoints = await fetch_all(
        session,
        "SELECT * FROM replication_checkpoints WHERE tenant_id = :tid ORDER BY stream_kind ASC",
        {"tid": tenant_id},
    )
    return {
        "role": role,
        "stream_counts": [{**r, "origin_installation_id": str(r["origin_installation_id"])} if "origin_installation_id" in r else r for r in counts],
        "checkpoints": [{**c, "peer_installation_id": str(c["peer_installation_id"]), "stream_generation": str(c["stream_generation"])} for c in checkpoints],
    }


async def list_gaps(session: AsyncSession, *, tenant_id: UUID) -> list[dict[str, Any]]:
    rows = await fetch_all(
        session,
        "SELECT * FROM replication_gap_ranges WHERE tenant_id = :tid ORDER BY created_at DESC LIMIT 200",
        {"tid": tenant_id},
    )
    return [{**r, "id": str(r["id"]), "origin_installation_id": str(r["origin_installation_id"])} for r in rows]


async def list_quarantine(session: AsyncSession, *, tenant_id: UUID) -> list[dict[str, Any]]:
    profile = await get_profile(session)
    role = str((profile or {}).get("role") or "EDGE").upper()
    if role == "EDGE":
        rows = await fetch_all(
            session,
            "SELECT id, stream_kind, seq, event_key, error_code, error_message, updated_at FROM replication_outbox WHERE tenant_id = :tid AND state = 'QUARANTINED' ORDER BY updated_at DESC LIMIT 200",
            {"tid": tenant_id},
        )
    else:
        rows = await fetch_all(
            session,
            "SELECT id, origin_installation_id, stream_kind, seq, event_key, reason_code AS error_code, received_at AS updated_at FROM replication_inbox WHERE tenant_id = :tid AND state = 'QUARANTINED' ORDER BY received_at DESC LIMIT 200",
            {"tid": tenant_id},
        )
    return [{**r, "id": str(r["id"])} for r in rows]


async def retry_quarantine_item(session: AsyncSession, *, tenant_id: UUID, item_id: UUID) -> dict[str, Any]:
    row = await fetch_one(
        session,
        "UPDATE replication_outbox SET state = 'READY', next_attempt_at = NULL, updated_at = :now WHERE id = :id AND tenant_id = :tid AND state = 'QUARANTINED' RETURNING id, state",
        {"id": item_id, "tid": tenant_id, "now": utcnow()},
    )
    if row is not None:
        return {"id": str(row["id"]), "state": str(row["state"])}
    row_in = await fetch_one(
        session,
        "UPDATE replication_inbox SET state = 'RECEIVED', reason_code = NULL WHERE id = :id AND tenant_id = :tid AND state = 'QUARANTINED' RETURNING id, state",
        {"id": item_id, "tid": tenant_id},
    )
    if row_in is None:
        raise AppError(404, "NOT_FOUND", "Quarantined item not found.")
    return {"id": str(row_in["id"]), "state": str(row_in["state"])}
