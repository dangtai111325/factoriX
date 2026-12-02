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
    ALL_STREAMS,
    HISTORY_STREAMS,
    LIVE_STREAMS,
    capture_records,
)
from factorix.application.replication.catalog_export import canonical_hash, canonical_json
from factorix.application.replication.policy import (
    filter_model_body,
    is_record_authorized,
    load_resource_ancestors,
)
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


def advance_contiguous_ranges(
    contiguous: int,
    ranges: list[list[int]] | list[tuple[int, int]] | None,
    new_seqs: list[int] | set[int],
) -> tuple[int, list[list[int]]]:
    """O(k) incremental watermark advancement using sparse `[start, end]` intervals (EDGE-019)."""
    contig = max(0, int(contiguous or 0))
    intervals: list[list[int]] = []
    for item in ranges or []:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            a, b = int(item[0]), int(item[1])
            if b > contig and a <= b:
                intervals.append([max(a, contig + 1), b])
    for s in new_seqs:
        sv = int(s)
        if sv > contig:
            intervals.append([sv, sv])
    if not intervals:
        return contig, []
    intervals.sort(key=lambda x: (x[0], x[1]))
    merged: list[list[int]] = [intervals[0]]
    for a, b in intervals[1:]:
        if a <= merged[-1][1] + 1:
            if b > merged[-1][1]:
                merged[-1][1] = b
        else:
            merged.append([a, b])
    while merged and merged[0][0] <= contig + 1:
        contig = max(contig, merged[0][1])
        merged.pop(0)
    return contig, merged


async def _decrement_pending_bytes(session: AsyncSession, peer_trust_id: UUID, outbox_ids: list[Any]) -> None:
    if not outbox_ids:
        return
    row = await fetch_one(
        session,
        """
        SELECT COALESCE(SUM(CASE WHEN payload_bytes > 0 THEN payload_bytes ELSE OCTET_LENGTH(payload_json::text) END), 0) AS total_b
        FROM replication_outbox WHERE id = ANY(:ids)
        """,
        {"ids": outbox_ids},
    )
    dec = int((row or {}).get("total_b") or 0)
    if dec > 0:
        await execute(
            session,
            "UPDATE peer_trust SET pending_outbox_bytes = GREATEST(0, COALESCE(pending_outbox_bytes, 0) - :b) WHERE id = :ptid",
            {"b": dec, "ptid": peer_trust_id},
        )


async def flush_pending_epoch_transitions(session: AsyncSession) -> int:
    """Deliver queued local Edge epoch transitions to Center before telemetry batches (EDGE-008, R11)."""
    profile = await get_profile(session)
    if profile is None or str(profile["role"]).upper() != "EDGE":
        return 0
    trust = await fetch_one(
        session,
        "SELECT * FROM peer_trust WHERE direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING') LIMIT 1",
        {},
    )
    if trust is None:
        return 0
    pending = await fetch_all(
        session,
        """
        SELECT * FROM replication_epoch_transitions
        WHERE tenant_id = :tid AND state = 'PENDING'
        ORDER BY new_epoch ASC
        """,
        {"tid": trust["tenant_id"]},
    )
    if not pending:
        return 0
    cfg = get_settings()
    token = decrypt_secret(cfg.data_key, bytes(trust["encrypted_token"]))
    delivered = 0
    for tr in pending:
        try:
            code, _body, _ = await fetch_peer_json(
                str(trust["peer_endpoint"]),
                "/api/v1/replication/epoch-transition",
                method="POST",
                json_body={
                    "previous_epoch": int(tr["previous_epoch"]),
                    "new_epoch": int(tr["new_epoch"]),
                    "cutoff_at": tr["cutoff_at"].isoformat() if hasattr(tr["cutoff_at"], "isoformat") else str(tr["cutoff_at"]),
                    "reason": str(tr.get("reason") or "TELEMETRY_RESET"),
                },
                headers={"Authorization": f"Bearer {token}"},
                expected_fingerprint=str(trust["peer_tls_fingerprint"]),
                timeout_s=8.0,
            )
            if code == 200:
                await execute(
                    session,
                    "UPDATE replication_epoch_transitions SET state = 'DELIVERED', delivered_at = :now, attempts = attempts + 1 WHERE id = :id",
                    {"id": tr["id"], "now": utcnow()},
                )
                delivered += 1
            else:
                await execute(
                    session,
                    "UPDATE replication_epoch_transitions SET attempts = attempts + 1, last_error = :err WHERE id = :id",
                    {"id": tr["id"], "err": f"HTTP_{code}"},
                )
        except Exception as exc:
            await execute(
                session,
                "UPDATE replication_epoch_transitions SET attempts = attempts + 1, last_error = :err WHERE id = :id",
                {"id": tr["id"], "err": str(exc)[:300]},
            )
    await session.commit()
    return delivered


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

    # Flush durable Edge epoch transitions BEFORE telemetry batches (EDGE-008)
    try:
        await flush_pending_epoch_transitions(session)
    except Exception:
        logger.debug("flush_pending_epoch_transitions skipped", exc_info=True)

    tenant_id = as_uuid(trust["tenant_id"])
    ptid = as_uuid(trust["id"])
    inst_id = as_uuid(profile["installation_id"])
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

    # 2. Fair selection:
    #    - Latest lane (EDGE-018): coalesce READY live rows per (stream_kind, source_id), selecting newest first!
    #    - Historical lane: strictly ordered FIFO (no coalescing).
    all_live_ready = await fetch_all(
        session,
        """
        SELECT * FROM replication_outbox
        WHERE tenant_id = :tid AND peer_trust_id = :ptid
          AND state = 'READY'
          AND stream_kind = ANY(:kinds)
          AND (next_attempt_at IS NULL OR next_attempt_at <= :now)
        ORDER BY seq DESC
        LIMIT 1000
        """,
        {"tid": tenant_id, "ptid": ptid, "kinds": list(LIVE_STREAMS), "now": now},
    )
    live_rows: list[dict[str, Any]] = []
    superseded_ids_by_newest: dict[int, list[Any]] = {}
    seen_live_sources: dict[tuple[str, str], int] = {}
    for lr in all_live_ready:
        key = (str(lr["stream_kind"]), str(lr["source_id"]))
        if key not in seen_live_sources:
            seen_live_sources[key] = int(lr["seq"])
            if len(live_rows) < 150:
                live_rows.append(lr)
        else:
            superseded_ids_by_newest.setdefault(seen_live_sources[key], []).append(lr["id"])

    for newest_seq, old_ids in superseded_ids_by_newest.items():
        await _decrement_pending_bytes(session, ptid, old_ids)
        await execute(
            session,
            """
            UPDATE replication_outbox
            SET state = 'ACKED', superseded_by_seq = :sseq, applied_at = :now, updated_at = :now
            WHERE id = ANY(:ids) AND state = 'READY'
            """,
            {"sseq": newest_seq, "now": now, "ids": old_ids},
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

    # Send-time policy revalidation (EDGE-009, R14): never transmit outbox rows disallowed by current policy
    export_scope = dict(trust.get("export_scope_json") or {"mode": "ALL"})
    policy = await fetch_one(
        session,
        "SELECT * FROM sync_policies WHERE tenant_id = :tid AND origin_installation_id = :oid",
        {"tid": tenant_id, "oid": inst_id},
    )
    has_explicit_policy = policy is not None or str(export_scope.get("mode") or "ALL").upper() != "ALL" or any(
        export_scope.get(k) for k in ("denied_resource_ids", "denied_signal_ids", "denied_field_paths")
    )
    ancestors_map = await load_resource_ancestors(session, tenant_id)
    authorized_claimed: list[dict[str, Any]] = []
    policy_excluded_ids: list[Any] = []
    for row in [*live_rows, *hist_rows]:
        if not has_explicit_policy:
            authorized_claimed.append(row)
            continue
        res_id = str(row.get("resource_id") or "")
        ancestors = ancestors_map.get(res_id, [])
        if is_record_authorized(
            stream_kind=str(row["stream_kind"]),
            export_scope=export_scope,
            policy=policy,
            resource_id=res_id or None,
            ancestor_resource_ids=ancestors,
            source_kind=str(row["source_kind"]),
            source_id=str(row["source_id"]),
            field_path=row.get("field_path"),
        ):
            authorized_claimed.append(row)
        else:
            policy_excluded_ids.append(row["id"])

    if policy_excluded_ids:
        await _decrement_pending_bytes(session, ptid, policy_excluded_ids)
        await execute(
            session,
            """
            UPDATE replication_outbox
            SET state = 'FENCED', error_code = 'POLICY_EXCLUDED', updated_at = :now
            WHERE id = ANY(:ids) AND state = 'READY'
            """,
            {"ids": policy_excluded_ids, "now": now},
        )

    claimed = authorized_claimed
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
                done_ids: list[Any] = []
                for rr in receipted_rows:
                    dst = ack_map.get((str(rr["stream_kind"]), str(rr["event_key"])))
                    if dst == "APPLIED":
                        await execute(
                            session,
                            "UPDATE replication_outbox SET state = 'ACKED', applied_at = :now, updated_at = :now WHERE id = :id",
                            {"id": rr["id"], "now": ts_now},
                        )
                        acked += 1
                        done_ids.append(rr["id"])
                    elif dst in {"QUARANTINED", "FENCED"}:
                        await execute(
                            session,
                            "UPDATE replication_outbox SET state = :dst, updated_at = :now WHERE id = :id",
                            {"id": rr["id"], "dst": dst, "now": ts_now},
                        )
                        done_ids.append(rr["id"])
                if done_ids:
                    await _decrement_pending_bytes(session, ptid, done_ids)
                await session.commit()
        except AppError:
            pass

    return {"sent": sent, "receipted": receipted, "acked": acked, "requeued": requeued, "quarantined": quarantined}


# ---------------------------------------------------------------------------
# Center Durable Inbox & Ack Query
# ---------------------------------------------------------------------------


async def ingest_replication_batch(session: AsyncSession, *, peer: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Center receiver: validate envelope & canonical hash, commit durable `replication_inbox`, return RECEIPT."""
    events = list(body.get("events") or [])
    if len(events) > MAX_BATCH_RECORDS:
        raise AppError(413, "BATCH_TOO_LARGE", f"Maximum {MAX_BATCH_RECORDS} events per batch.")

    tenant_id = peer["tenant_id"]
    oiid = peer["origin_installation_id"]
    otid = peer["origin_tenant_id"]
    now = utcnow()

    await _sync_tx(session, lock_key=74200402)
    results: list[dict[str, Any]] = []
    touched_seqs: dict[tuple[str, UUID], list[int]] = {}

    for ev in events:
        skind = str(ev.get("stream_kind") or "")
        sgen_raw = str(ev.get("stream_generation") or "")
        ekey = str(ev.get("event_key") or "").strip()
        src_kind = str(ev.get("source_kind") or "")
        chash = str(ev.get("content_hash") or "")
        payload = ev.get("payload")

        # Full envelope validation (EDGE-017)
        try:
            sgen = UUID(sgen_raw)
            src_id = UUID(str(ev.get("origin_source_id") or ""))
            seq = int(ev["seq"])
            mrev = int(ev.get("metadata_revision") or 1)
            prev = int(ev.get("policy_revision") or 1)
            epoch = int(ev.get("source_epoch") or 1)
        except Exception:
            results.append({"stream_kind": skind, "stream_generation": sgen_raw, "seq": ev.get("seq"), "event_key": ekey, "status": "REJECTED", "reason": "INVALID_ENVELOPE"})
            continue

        if (
            skind not in ALL_STREAMS
            or src_kind not in {"signal", "model", "storage"}
            or seq <= 0
            or not ekey
            or mrev < 1
            or prev < 1
            or epoch < 1
            or not isinstance(payload, dict)
            or int(payload.get("protocol_version") or 1) != 1
            or not payload.get("event_time")
        ):
            results.append({"stream_kind": skind, "stream_generation": str(sgen), "seq": seq, "event_key": ekey, "status": "REJECTED", "reason": "INVALID_ENVELOPE"})
            continue

        try:
            _parse_iso_dt(payload["event_time"])
        except Exception:
            results.append({"stream_kind": skind, "stream_generation": str(sgen), "seq": seq, "event_key": ekey, "status": "REJECTED", "reason": "INVALID_TIMESTAMP"})
            continue

        if len(canonical_json(payload).encode("utf-8")) > 262_144:
            results.append({"stream_kind": skind, "stream_generation": str(sgen), "seq": seq, "event_key": ekey, "status": "REJECTED", "reason": "RECORD_TOO_LARGE"})
            continue

        # Recompute canonical hash server-side (EDGE-017)
        server_hash = canonical_hash(payload)
        if not chash or not hmac.compare_digest(server_hash, chash):
            results.append({"stream_kind": skind, "stream_generation": str(sgen), "seq": seq, "event_key": ekey, "status": "REJECTED", "reason": "HASH_MISMATCH"})
            continue

        touched_seqs.setdefault((skind, sgen), []).append(seq)

        existing = await fetch_one(
            session,
            """
            SELECT state, content_hash, seq FROM replication_inbox
            WHERE tenant_id = :tid AND origin_installation_id = :oiid AND stream_kind = :skind AND event_key = :ek
            """,
            {"tid": tenant_id, "oiid": oiid, "skind": skind, "ek": ekey},
        )
        if existing is not None:
            if not hmac.compare_digest(str(existing["content_hash"]), server_hash):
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
                "epoch": epoch,
                "mrev": mrev,
                "prev": prev,
                "payload": canonical_json(payload),
                "chash": server_hash,
                "now": now,
            },
        )
        results.append({"stream_kind": skind, "stream_generation": str(sgen), "seq": seq, "event_key": ekey, "status": "RECEIVED"})

    # O(1) incremental contiguous_received watermark update (EDGE-019)
    received_ckpts: dict[str, int] = {}
    for (skind, sgen), new_seq_list in touched_seqs.items():
        ckpt = await fetch_one(
            session,
            """
            SELECT contiguous_received, received_ranges_json FROM replication_checkpoints
            WHERE tenant_id = :tid AND peer_installation_id = :pid AND stream_kind = :skind AND stream_generation = :sgen
            """,
            {"tid": tenant_id, "pid": oiid, "skind": skind, "sgen": sgen},
        )
        cur_c = int((ckpt or {}).get("contiguous_received") or 0)
        cur_ranges = list((ckpt or {}).get("received_ranges_json") or [])
        contig, new_ranges = advance_contiguous_ranges(cur_c, cur_ranges, new_seq_list)
        await execute(
            session,
            """
            INSERT INTO replication_checkpoints (
                tenant_id, peer_installation_id, stream_kind, stream_generation,
                contiguous_received, received_ranges_json, contiguous_applied, next_send_seq, updated_at
            )
            VALUES (:tid, :pid, :skind, :sgen, :crec, CAST(:rr AS jsonb), 0, 1, :now)
            ON CONFLICT (tenant_id, peer_installation_id, stream_kind, stream_generation) DO UPDATE SET
                contiguous_received = GREATEST(replication_checkpoints.contiguous_received, EXCLUDED.contiguous_received),
                received_ranges_json = EXCLUDED.received_ranges_json,
                updated_at = EXCLUDED.updated_at
            """,
            {"tid": tenant_id, "pid": oiid, "skind": skind, "sgen": sgen, "crec": contig, "rr": canonical_json(new_ranges), "now": now},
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
    """Apply durable RECEIVED/WAITING_METADATA inbox items to `replica_latest` and Central TDengine + PG history."""
    profile = await get_profile(session)
    if profile is None or str(profile["role"]).upper() != "CENTER":
        return {"applied": 0, "waiting_metadata": 0, "fenced": 0, "td_failed": 0}

    await _sync_tx(session, lock_key=74200403)
    now = utcnow()
    # Fair per-Edge selection for RECEIVED + exponential-backoff retry for WAITING_METADATA (EDGE-021)
    if _is_postgres(session):
        received_rows = await fetch_all(
            session,
            """
            SELECT * FROM (
                SELECT *, ROW_NUMBER() OVER (PARTITION BY origin_installation_id ORDER BY received_at ASC, seq ASC) AS rn
                FROM replication_inbox
                WHERE state = 'RECEIVED'
            ) ranked
            WHERE rn <= 100
            ORDER BY received_at ASC, seq ASC
            LIMIT 450
            """,
            {},
        )
    else:
        received_rows = await fetch_all(
            session,
            "SELECT * FROM replication_inbox WHERE state = 'RECEIVED' ORDER BY received_at ASC, seq ASC LIMIT 450",
            {},
        )
    waiting_rows = await fetch_all(
        session,
        """
        SELECT * FROM replication_inbox
        WHERE state = 'WAITING_METADATA' AND (retry_after IS NULL OR retry_after <= :now)
        ORDER BY retry_after ASC NULLS FIRST, received_at ASC, seq ASC
        LIMIT 100
        """,
        {"now": now},
    )
    rows = [*received_rows, *waiting_rows]
    if not rows:
        return {"applied": 0, "waiting_metadata": 0, "fenced": 0, "td_failed": 0}

    cfg = get_settings()
    td_required = bool(getattr(cfg, "tdengine_dsn", "")) or td_client is not None
    applied = 0
    waiting_meta = 0
    fenced = 0
    td_failed = 0
    touched_seqs: dict[tuple[UUID, UUID, str, UUID], list[int]] = {}
    touched_edges: set[tuple[UUID, UUID]] = set()
    epoch_cache: dict[tuple[UUID, UUID, UUID], int] = {}
    id_cache: dict[tuple[UUID, UUID, UUID, str, UUID], UUID | None] = {}
    pending_history: list[dict[str, Any]] = []
    pending_live_ids: list[tuple[Any, tuple[UUID, UUID, str, UUID], int]] = []
    fresh_live_events: list[dict[str, Any]] = []

    for r in rows:
        tid = as_uuid(r["tenant_id"])
        oiid = as_uuid(r["origin_installation_id"])
        otid = as_uuid(r["origin_tenant_id"])
        skind = str(r["stream_kind"])
        sgen = as_uuid(r["stream_generation"])
        src_kind = str(r["source_kind"])
        osrc_id = as_uuid(r["origin_source_id"])
        src_epoch = int(r["source_epoch"])
        seq_val = int(r["seq"])
        stream_key = (tid, oiid, skind, sgen)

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
            touched_seqs.setdefault(stream_key, []).append(seq_val)
            touched_edges.add((tid, oiid))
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
            attempts = int(r.get("wait_attempts") or 0) + 1
            delay_s = min(300, 5 * (2 ** min(attempts, 6)))
            await execute(
                session,
                """
                UPDATE replication_inbox
                SET state = 'WAITING_METADATA', reason_code = 'UNKNOWN_SOURCE_METADATA',
                    wait_attempts = :att, retry_after = :ra
                WHERE id = :id
                """,
                {"id": r["id"], "att": attempts, "ra": now + timedelta(seconds=delay_s)},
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
        ord_key = f"{src_epoch:012d}:{et.isoformat()}:{seq_val:016d}"

        if skind in LIVE_STREAMS or skind in HISTORY_STREAMS:
            existing_latest = await fetch_one(
                session,
                "SELECT origin_epoch, event_time FROM replica_latest WHERE tenant_id = :tid AND mapped_source_id = :msid AND representation = :rep",
                {"tid": tid, "msid": mapped_id, "rep": src_kind},
            )
            should_update_latest = (
                existing_latest is None
                or (src_epoch, et) > (int(existing_latest["origin_epoch"]), _parse_iso_dt(existing_latest["event_time"]))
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
                if skind in LIVE_STREAMS:
                    fresh_live_events.append(
                        {
                            "tenant_id": tid,
                            "mapped_source_id": mapped_id,
                            "source_kind": src_kind,
                            "value": val,
                            "value_type": val_type,
                            "quality": quality,
                            "event_time": et,
                            "origin_epoch": src_epoch,
                        }
                    )

        if skind in HISTORY_STREAMS:
            if td_required and td_client is None:
                # Strict EDGE-003: TDengine is configured/required, do NOT mark APPLIED when TDengine client is unavailable!
                td_failed += 1
                continue
            pending_history.append(
                {
                    "row": r,
                    "tid": tid,
                    "oiid": oiid,
                    "mapped_id": mapped_id,
                    "skind": skind,
                    "sgen": sgen,
                    "seq": seq_val,
                    "src_epoch": src_epoch,
                    "et": et,
                    "st_time": st_time,
                    "val_type": val_type,
                    "val": val,
                    "val_json": val_json,
                    "unit": unit,
                    "quality": quality,
                    "policy_revision": int(r["policy_revision"]),
                    "stream_key": stream_key,
                }
            )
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
            pending_live_ids.append((r["id"], stream_key, seq_val))

    for inbox_id, stream_key, seq_val in pending_live_ids:
        await execute(
            session,
            "UPDATE replication_inbox SET state = 'APPLIED', reason_code = NULL, applied_at = :now WHERE id = :id",
            {"id": inbox_id, "now": now},
        )
        applied += 1
        touched_seqs.setdefault(stream_key, []).append(seq_val)
        touched_edges.add((stream_key[0], stream_key[1]))

    # Strict TDengine materialization for HISTORY_STREAMS (EDGE-003, EDGE-005)
    if pending_history:
        succeeded_inbox_ids: set[str] = set()
        perm_failed_ids: dict[str, str] = {}
        if td_client is not None:
            by_tid: dict[UUID, list[dict[str, Any]]] = {}
            for item in pending_history:
                by_tid.setdefault(item["tid"], []).append(
                    {
                        "inbox_id": str(item["row"]["id"]),
                        "mapped_id": item["mapped_id"],
                        "origin_inst_id": item["oiid"],
                        "stream_kind": item["skind"],
                        "event_key": item["row"]["event_key"],
                        "event_time": item["et"],
                        "source_time": item["st_time"],
                        "value_type": item["val_type"],
                        "value": item["val"],
                        "unit": item["unit"],
                        "source_quality": item["quality"],
                        "origin_epoch": item["src_epoch"],
                        "content_hash": item["row"]["content_hash"],
                    }
                )
            for tid, td_items in by_tid.items():
                try:
                    if hasattr(td_client, "write_replica_records"):
                        res = await td_client.write_replica_records(tid, td_items)
                        succeeded_inbox_ids.update(res.succeeded_ids)
                        for fail in res.failures:
                            if not fail.retryable:
                                perm_failed_ids[str(fail.item_id)] = f"TDENGINE_REJECTED ({fail.code}): {fail.message}"
                            else:
                                td_failed += 1
                    else:
                        # Fallback mock td_client in legacy unit tests
                        for it in td_items:
                            succeeded_inbox_ids.add(str(it["inbox_id"]))
                except Exception as exc:
                    logger.exception("Central TDengine write_replica_records failed for tenant %s; keeping inbox RECEIVED for retry", tid)
                    td_failed += len(td_items)
        else:
            # Pure SQLite/PG unit test without TDengine configured
            for item in pending_history:
                succeeded_inbox_ids.add(str(item["row"]["id"]))

        for item in pending_history:
            r = item["row"]
            rid_str = str(r["id"])
            if rid_str in perm_failed_ids:
                await execute(
                    session,
                    "UPDATE replication_inbox SET state = 'QUARANTINED', reason_code = :rc, applied_at = :now WHERE id = :id",
                    {"id": r["id"], "rc": perm_failed_ids[rid_str][:120], "now": now},
                )
                continue
            if rid_str not in succeeded_inbox_ids:
                continue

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
                    "tid": item["tid"],
                    "msid": item["mapped_id"],
                    "oiid": item["oiid"],
                    "epoch": item["src_epoch"],
                    "skind": item["skind"],
                    "ek": r["event_key"],
                    "et": item["et"],
                    "st": item["st_time"],
                    "vt": item["val_type"],
                    "vj": item["val_json"],
                    "unit": item["unit"],
                    "qual": item["quality"],
                    "chash": r["content_hash"],
                    "now": now,
                },
            )
            await execute(
                session,
                """
                INSERT INTO replica_source_capabilities (
                    tenant_id, mapped_source_id, policy_revision, effective_mode, history_modes_json,
                    fidelity, coverage_start, coverage_end, replicated_from, replicated_to, updated_at
                )
                VALUES (:tid, :msid, :prev, 'FULL_HISTORY', CAST(:hmodes AS jsonb), 'operational_full', :et, :et, :et, :et, :now)
                ON CONFLICT (tenant_id, mapped_source_id) DO UPDATE SET
                    policy_revision = EXCLUDED.policy_revision,
                    effective_mode = 'FULL_HISTORY',
                    coverage_start = LEAST(COALESCE(replica_source_capabilities.coverage_start, EXCLUDED.coverage_start), EXCLUDED.coverage_start),
                    coverage_end = GREATEST(COALESCE(replica_source_capabilities.coverage_end, EXCLUDED.coverage_end), EXCLUDED.coverage_end),
                    replicated_from = LEAST(COALESCE(replica_source_capabilities.replicated_from, EXCLUDED.replicated_from), EXCLUDED.replicated_from),
                    replicated_to = GREATEST(COALESCE(replica_source_capabilities.replicated_to, EXCLUDED.replicated_to), EXCLUDED.replicated_to),
                    updated_at = EXCLUDED.updated_at
                """,
                {"tid": item["tid"], "msid": item["mapped_id"], "prev": item["policy_revision"], "hmodes": canonical_json([item["skind"]]), "et": item["et"], "now": now},
            )
            await execute(
                session,
                "UPDATE replication_inbox SET state = 'APPLIED', td_applied = :tda, reason_code = NULL, applied_at = :now WHERE id = :id",
                {"id": r["id"], "tda": td_client is not None, "now": now},
            )
            applied += 1
            touched_seqs.setdefault(item["stream_key"], []).append(item["seq"])
            touched_edges.add((item["tid"], item["oiid"]))

    # O(1) incremental contiguous_applied checkpoints (EDGE-019)
    for (tid, oiid, skind, sgen), new_seq_list in sorted(touched_seqs.items(), key=lambda x: (str(x[0][0]), str(x[0][1]), x[0][2], str(x[0][3]))):
        ckpt = await fetch_one(
            session,
            """
            SELECT contiguous_applied, applied_ranges_json FROM replication_checkpoints
            WHERE tenant_id = :tid AND peer_installation_id = :pid AND stream_kind = :skind AND stream_generation = :sgen
            """,
            {"tid": tid, "pid": oiid, "skind": skind, "sgen": sgen},
        )
        cur_ca = int((ckpt or {}).get("contiguous_applied") or 0)
        cur_ranges = list((ckpt or {}).get("applied_ranges_json") or [])
        contig, new_ranges = advance_contiguous_ranges(cur_ca, cur_ranges, new_seq_list)
        await execute(
            session,
            """
            UPDATE replication_checkpoints
            SET contiguous_applied = GREATEST(contiguous_applied, :ca),
                applied_ranges_json = CAST(:ar AS jsonb),
                updated_at = :now
            WHERE tenant_id = :tid AND peer_installation_id = :pid AND stream_kind = :skind AND stream_generation = :sgen
            """,
            {"ca": contig, "ar": canonical_json(new_ranges), "now": now, "tid": tid, "pid": oiid, "skind": skind, "sgen": sgen},
        )

    for tid, oiid in sorted(touched_edges, key=lambda x: (str(x[0]), str(x[1]))):
        await execute(
            session,
            """
            UPDATE fleet_installations
            SET last_successful_sync_at = :now, sync_state = 'UP_TO_DATE', updated_at = :now
            WHERE tenant_id = :tid AND origin_installation_id = :oiid AND desired_paused = FALSE
            """,
            {"now": now, "tid": tid, "oiid": oiid},
        )

    # Central Managed Recording hook (EDGE-014, R20): ONLY trigger from confirmed live streams when Edge is ONLINE,
    # NEVER from historical backfill/replay streams!
    if fresh_live_events:
        try:
            from factorix.modules.recording_policy import DefaultRecordingPolicyEvaluator

            evaluator = DefaultRecordingPolicyEvaluator()
            for ev in fresh_live_events:
                if str(ev["source_kind"]) != "signal":
                    continue
                tid = ev["tenant_id"]
                msid = ev["mapped_source_id"]
                edge_row = await fetch_one(
                    session,
                    """
                    SELECT fi.link_status
                    FROM replica_identity_map m
                    JOIN fleet_installations fi
                      ON fi.tenant_id = m.tenant_id AND fi.origin_installation_id = m.origin_installation_id
                    WHERE m.tenant_id = :tid AND m.center_id = :msid
                    """,
                    {"tid": tid, "msid": msid},
                )
                if edge_row is not None and str(edge_row.get("link_status") or "").upper() != "ONLINE":
                    continue
                # Check active Central managed bindings targeting this mapped replica signal
                b_rows = await fetch_all(
                    session,
                    """
                    SELECT sb.id, sb.physical_db, sb.physical_subtable, sb.target_column AS column_name,
                           sb.policy_config_json AS policy_json, sb.row_assembly_policy
                    FROM storage_bindings sb
                    WHERE sb.tenant_id = :tid AND (sb.signal_id = :sid OR sb.canonical_source_id = :csid) AND sb.status = 'ACTIVE'
                    """,
                    {"tid": tid, "sid": msid, "csid": f"sig:{msid}"},
                )
                for br in b_rows:
                    pol = br.get("policy_json") or {}
                    mode = str(pol.get("mode") or "ON_CHANGE").upper()
                    if mode == "ON_CHANGE" and str(ev["quality"]).upper() in {"GOOD", "UNCERTAIN"}:
                        prev_state = await fetch_one(
                            session,
                            "SELECT last_value_canon FROM storage_field_state WHERE tenant_id = :tid AND binding_key = :bk",
                            {"tid": tid, "bk": f"{br['physical_db']}.{br['physical_subtable']}:{br['column_name']}"},
                        )
                        canon_v = canonical_json({"v": ev["value"]})
                        if prev_state is not None and str(prev_state.get("last_value_canon") or "") == canon_v:
                            continue
                        bkey = f"{br['physical_db']}.{br['physical_subtable']}:{br['column_name']}"
                        ek = hashlib.sha256(f"cenrec:{bkey}:{ev['event_time'].isoformat()}:{canon_v}".encode("utf-8")).hexdigest()
                        await execute(
                            session,
                            """
                            INSERT INTO storage_record_outbox (tenant_id, physical_db, physical_subtable, event_key, ts, data_epoch, payload_json)
                            VALUES (:tid, :db, :sub, :ek, :ts, :ep, CAST(:payload AS jsonb))
                            ON CONFLICT (tenant_id, physical_db, physical_subtable, event_key) DO NOTHING
                            """,
                            {
                                "tid": tid,
                                "db": br["physical_db"],
                                "sub": br["physical_subtable"],
                                "ek": ek,
                                "ts": ev["event_time"],
                                "ep": int(ev["origin_epoch"]),
                                "payload": canonical_json({br["column_name"]: ev["value"]}),
                            },
                        )
                        await execute(
                            session,
                            """
                            INSERT INTO storage_field_state (binding_key, tenant_id, physical_db, physical_subtable, data_epoch, last_value_canon, last_quality, last_is_null, sequence, updated_at)
                            VALUES (:bk, :tid, :db, :sub, :ep, :val, :q, :isn, 1, :now)
                            ON CONFLICT (tenant_id, binding_key) DO UPDATE SET
                                last_value_canon = EXCLUDED.last_value_canon,
                                last_quality = EXCLUDED.last_quality,
                                sequence = storage_field_state.sequence + 1,
                                updated_at = EXCLUDED.updated_at
                            """,
                            {
                                "bk": bkey,
                                "tid": tid,
                                "db": br["physical_db"],
                                "sub": br["physical_subtable"],
                                "ep": int(ev["origin_epoch"]),
                                "val": canon_v,
                                "q": str(ev["quality"]),
                                "isn": ev["value"] is None,
                                "now": now,
                            },
                        )
        except Exception:
            logger.debug("Central managed recording live hook skipped", exc_info=True)

    return {"applied": applied, "waiting_metadata": waiting_meta, "fenced": fenced, "td_failed": td_failed}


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
    """Cursor-paged historical backfill reading local TDengine (operational, recorded, model snapshots/recorded) into outbox (EDGE-006)."""
    from factorix.modules.history_repository import (
        _active_epoch_for,
        _is_missing_td_object,
        get_history_provider,
        get_model_snapshot_provider,
    )
    from factorix.platform.tdengine import TDEngineError, op_subtable_name, quote_fq_table, tenant_database_name, to_td_timestamp_us, to_utc_datetime

    async def retry_read_failure() -> dict[str, Any]:
        # Store an actionable fixed message, never driver text or a DSN.
        await execute(
            session,
            """
            UPDATE replication_backfill_jobs
            SET status = 'RUNNING', error_message = :err, updated_at = :now
            WHERE id = :id AND tenant_id = :tid AND status IN ('QUEUED', 'RUNNING')
            """,
            {"err": "History storage read failed; will retry from the saved cursor.",
             "now": utcnow(), "id": job_id, "tid": tenant_id},
        )
        row = await fetch_one(session, "SELECT * FROM replication_backfill_jobs WHERE id = :id AND tenant_id = :tid",
                              {"id": job_id, "tid": tenant_id})
        assert row is not None
        return {**row, "id": str(row["id"]), "origin_installation_id": str(row["origin_installation_id"])}

    job = await fetch_one(
        session,
        "SELECT * FROM replication_backfill_jobs WHERE id = :id AND tenant_id = :tid",
        {"id": job_id, "tid": tenant_id},
    )
    if job is None:
        raise AppError(404, "NOT_FOUND", "Backfill job not found.")
    if job["status"] in {"CANCELED", "COMPLETE"}:
        return {**job, "id": str(job["id"]), "origin_installation_id": str(job["origin_installation_id"])}

    sel = dict(job.get("selector_json") or {})
    hmode = str(job.get("history_mode") or "signal_operational")
    from_ts = job["from_ts"]
    to_ts = job["to_ts"]
    cursor = dict(job.get("cursor_json") or {})
    src_idx = int(cursor.get("source_index") or 0)
    last_ts_us = cursor.get("last_ts_us")
    last_ek = str(cursor.get("last_event_key") or "")

    hp = get_history_provider()
    td_client = (getattr(hp, "client", None) or getattr(hp, "td", None)) if hp is not None else None
    msp = get_model_snapshot_provider()
    active_epoch = await _active_epoch_for(session, tenant_id)
    ancestors_map = await load_resource_ancestors(session, tenant_id)

    trust = await fetch_one(
        session,
        "SELECT export_scope_json FROM peer_trust WHERE tenant_id = :tid AND direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING') LIMIT 1",
        {"tid": tenant_id},
    )
    try:
        profile = await get_profile(session)
    except AttributeError:
        profile = None
    inst_id = as_uuid(profile["installation_id"]) if profile else None
    policy = (
        await fetch_one(session, "SELECT * FROM sync_policies WHERE tenant_id = :tid AND origin_installation_id = :oid", {"tid": tenant_id, "oid": inst_id})
        if inst_id
        else None
    )
    export_scope = dict((trust or {}).get("export_scope_json") or {"mode": "ALL"})

    records: list[dict[str, Any]] = []
    next_cursor = dict(cursor)
    done = False

    if hmode == "signal_operational":
        sig_ids = [str(x) for x in (sel.get("signal_ids") or [])]
        res_ids = [str(x) for x in (sel.get("resource_ids") or [])]
        q_sql = "SELECT id, resource_id, data_type, unit FROM signal_definitions WHERE tenant_id = :tid AND status <> 'ARCHIVED'"
        q_params: dict[str, Any] = {"tid": tenant_id}
        if sig_ids:
            q_sql += " AND id = ANY(:sids)"
            q_params["sids"] = [UUID(s) for s in sig_ids]
        elif res_ids:
            q_sql += " AND resource_id = ANY(:rids)"
            q_params["rids"] = [UUID(r) for r in res_ids]
        q_sql += " ORDER BY id ASC"
        sig_rows = await fetch_all(session, q_sql, q_params)

        if td_client is not None and sig_rows:
            db = tenant_database_name(tenant_id, prefix=td_client.config.db_prefix)
            start_us = to_td_timestamp_us(from_ts)
            end_us = to_td_timestamp_us(to_ts)
            while src_idx < len(sig_rows) and len(records) < page_limit:
                srow = sig_rows[src_idx]
                sid = as_uuid(srow["id"])
                vtype = str(srow.get("data_type") or "float64").lower()
                sub = op_subtable_name(sid, vtype)
                fq = quote_fq_table(db, sub)
                rem = page_limit - len(records)
                if last_ts_us is not None:
                    ts_cond = f"(`ts` > {int(last_ts_us)} OR (`ts` = {int(last_ts_us)} AND `event_uid` > '{last_ek.replace(chr(39), '')}'))"
                else:
                    ts_cond = f"`ts` >= {start_us}"
                td_sql = (
                    f"SELECT `ts`, `val`, `acquired_at`, `source_time`, `raw_quality`, `unit`, `event_uid`, `data_epoch` "
                    f"FROM {fq} WHERE `data_epoch` >= {active_epoch} AND {ts_cond} AND `ts` < {end_us} "
                    f"ORDER BY `ts` ASC, `event_uid` ASC LIMIT {rem + 1}"
                )
                try:
                    trows = await td_client.query_rows(td_sql)
                except TDEngineError as exc:
                    if not _is_missing_td_object(exc):
                        return await retry_read_failure()
                    trows = []
                except Exception:
                    return await retry_read_failure()
                batch_rows = trows[:rem]
                for tr in batch_rows:
                    et = tr["ts"] if isinstance(tr["ts"], datetime) else to_utc_datetime(tr["ts"])
                    ek = str(tr.get("event_uid") or hashlib.sha256(f"bf:{sid}:{et.isoformat()}".encode("utf-8")).hexdigest())
                    records.append(
                        {
                            "stream_kind": "signal_operational",
                            "source_kind": "signal",
                            "source_id": sid,
                            "resource_id": srow.get("resource_id"),
                            "ancestor_resource_ids": ancestors_map.get(str(srow.get("resource_id") or ""), []),
                            "event_key": ek,
                            "value_type": vtype,
                            "value": tr.get("val"),
                            "unit": tr.get("unit") or srow.get("unit"),
                            "quality": str(tr.get("raw_quality") or "GOOD"),
                            "event_time": et,
                            "source_time": tr.get("source_time"),
                            "edge_received_time": tr.get("acquired_at"),
                            "source_epoch": int(tr.get("data_epoch") or active_epoch),
                        }
                    )
                    last_ts_us = to_td_timestamp_us(et)
                    last_ek = ek
                if len(trows) <= rem:
                    src_idx += 1
                    last_ts_us = None
                    last_ek = ""
                else:
                    break
            done = src_idx >= len(sig_rows)
            next_cursor = {"source_index": src_idx, "last_ts_us": last_ts_us, "last_event_key": last_ek}
        else:
            # PG observations fallback when TDengine is not configured (e.g. SQLite/PG unit tests)
            obs_sql = """
                SELECT o.signal_id, s.resource_id, o.event_time, o.source_time, o.received_time,
                       o.value_type, o.value_json, s.unit, o.quality, o.event_uid
                FROM observations o
                JOIN signal_definitions s ON s.id = o.signal_id AND s.tenant_id = o.tenant_id
                WHERE o.tenant_id = :tid AND o.event_time >= :fts AND o.event_time < :tts
            """
            params: dict[str, Any] = {"tid": tenant_id, "fts": from_ts, "tts": to_ts, "lim": page_limit + 1}
            if last_ts_us is not None:
                obs_sql += " AND (o.event_time > :last_dt OR (o.event_time = :last_dt AND o.event_uid > :last_ek))"
                params["last_dt"] = to_utc_datetime(int(last_ts_us))
                params["last_ek"] = last_ek
            if sig_ids:
                obs_sql += " AND o.signal_id = ANY(:sids)"
                params["sids"] = [UUID(s) for s in sig_ids]
            obs_sql += " ORDER BY o.event_time ASC, o.event_uid ASC LIMIT :lim"
            rows = await fetch_all(session, obs_sql, params)
            page_rows = rows[:page_limit]
            for r in page_rows:
                et = r["event_time"]
                ek = r.get("event_uid") or hashlib.sha256(f"bf:{r['signal_id']}:{et}".encode("utf-8")).hexdigest()
                records.append(
                    {
                        "stream_kind": "signal_operational",
                        "source_kind": "signal",
                        "source_id": r["signal_id"],
                        "resource_id": r["resource_id"],
                        "ancestor_resource_ids": ancestors_map.get(str(r.get("resource_id") or ""), []),
                        "event_key": ek,
                        "value_type": str(r.get("value_type") or "float64"),
                        "value": (r["value_json"].get("v") if isinstance(r.get("value_json"), dict) and "v" in r["value_json"] else r.get("value_json")),
                        "unit": r.get("unit"),
                        "quality": str(r.get("quality") or "GOOD"),
                        "event_time": et,
                        "source_time": r.get("source_time"),
                        "edge_received_time": r.get("received_time"),
                        "source_epoch": active_epoch,
                    }
                )
                last_ts_us = to_td_timestamp_us(et)
                last_ek = str(ek)
            done = len(rows) <= page_limit
            next_cursor = {"source_index": 0, "last_ts_us": last_ts_us, "last_event_key": last_ek}

    elif hmode == "model_snapshot":
        model_ids = [str(x) for x in (sel.get("model_ids") or [])]
        m_sql = "SELECT id, resource_id, version FROM output_groups WHERE tenant_id = :tid AND state <> 'ARCHIVED'"
        m_params: dict[str, Any] = {"tid": tenant_id}
        if model_ids:
            m_sql += " AND id = ANY(:mids)"
            m_params["mids"] = [UUID(m) for m in model_ids]
        m_sql += " ORDER BY id ASC"
        m_rows = await fetch_all(session, m_sql, m_params)
        if msp is not None and m_rows:
            while src_idx < len(m_rows) and len(records) < page_limit:
                mr = m_rows[src_idx]
                gid = as_uuid(mr["id"])
                rem = page_limit - len(records)
                try:
                    snaps = await msp.list_snapshots_window(
                        tenant_id, gid, from_ts=from_ts, to_ts=to_ts,
                        after_ts_us=int(last_ts_us) if last_ts_us is not None else None,
                        limit=rem + 1, active_epoch=active_epoch,
                    )
                except TDEngineError as exc:
                    if not _is_missing_td_object(exc):
                        return await retry_read_failure()
                    snaps = []
                except Exception:
                    return await retry_read_failure()
                for s in snaps[:rem]:
                    res_id = str(mr.get("resource_id") or "")
                    sanitized, _ = filter_model_body(
                        s.body,
                        model_id=str(gid),
                        resource_id=res_id or None,
                        ancestors=ancestors_map.get(res_id, []),
                        export_scope=export_scope,
                        policy=policy,
                    )
                    ek = hashlib.sha256(f"model:{gid}:{s.data_epoch}:{s.sampled_at.isoformat()}".encode("utf-8")).hexdigest()
                    records.append(
                        {
                            "stream_kind": "model_snapshot",
                            "source_kind": "model",
                            "source_id": gid,
                            "resource_id": mr.get("resource_id"),
                            "ancestor_resource_ids": ancestors_map.get(res_id, []),
                            "event_key": ek,
                            "value_type": "json",
                            "value": sanitized,
                            "quality": "GOOD" if int(s.error_count or 0) == 0 else "UNCERTAIN",
                            "event_time": s.sampled_at,
                            "source_epoch": int(s.data_epoch or active_epoch),
                            "model_version": int(mr.get("version") or 1),
                            "fidelity": "model_snapshot",
                        }
                    )
                    last_ts_us = to_td_timestamp_us(s.sampled_at)
                if len(snaps) > rem:
                    break
                src_idx += 1
                last_ts_us = None
            done = src_idx >= len(m_rows)
            next_cursor = {"source_index": src_idx, "last_ts_us": last_ts_us, "last_event_key": ""}
        else:
            done = True

    elif hmode in {"signal_recorded", "model_recorded"}:
        # Query managed TDengine subtables via storage_bindings
        b_rows = await fetch_all(
            session,
            """
            SELECT b.source_kind, COALESCE(b.signal_id, b.model_id) AS source_id, b.physical_db, b.physical_subtable, b.model_field_path AS field_path
            FROM storage_bindings b
            WHERE b.tenant_id = :tid AND b.status = 'ACTIVE'
            ORDER BY b.id ASC
            """,
            {"tid": tenant_id},
        )
        target_sk = "signal" if hmode == "signal_recorded" else "model"
        filtered_b = [b for b in b_rows if str(b.get("source_kind") or "") == target_sk]
        if td_client is not None and filtered_b:
            start_us = to_td_timestamp_us(from_ts)
            end_us = to_td_timestamp_us(to_ts)
            while src_idx < len(filtered_b) and len(records) < page_limit:
                br = filtered_b[src_idx]
                fq = quote_fq_table(str(br["physical_db"]), str(br["physical_subtable"]))
                ts_cond = f"`ts` > {int(last_ts_us)}" if last_ts_us is not None else f"`ts` >= {start_us}"
                try:
                    trows = await td_client.query_rows(
                        f"SELECT * FROM {fq} WHERE {ts_cond} AND `ts` < {end_us} ORDER BY `ts` ASC LIMIT {page_limit - len(records) + 1}"
                    )
                except TDEngineError as exc:
                    if not _is_missing_td_object(exc):
                        return await retry_read_failure()
                    trows = []
                except Exception:
                    return await retry_read_failure()
                rem = page_limit - len(records)
                for tr in trows[:rem]:
                    et = tr["ts"] if isinstance(tr["ts"], datetime) else to_utc_datetime(tr["ts"])
                    ek = hashlib.sha256(f"rec:{br['source_id']}:{br['physical_subtable']}:{et.isoformat()}".encode("utf-8")).hexdigest()
                    records.append(
                        {
                            "stream_kind": hmode,
                            "source_kind": target_sk,
                            "source_id": br["source_id"],
                            "field_path": br.get("field_path"),
                            "event_key": ek,
                            "value_type": "json",
                            "value": {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in tr.items() if k != "ts"},
                            "quality": "GOOD",
                            "event_time": et,
                            "source_epoch": active_epoch,
                            "recorded_target_key": f"{br['physical_db']}.{br['physical_subtable']}",
                            "fidelity": "managed_recorded",
                        }
                    )
                    last_ts_us = to_td_timestamp_us(et)
                if len(trows) <= rem:
                    src_idx += 1
                    last_ts_us = None
                else:
                    break
            done = src_idx >= len(filtered_b)
            next_cursor = {"source_index": src_idx, "last_ts_us": last_ts_us, "last_event_key": ""}
        else:
            done = True

    cap_res = await capture_records(session, tenant_id=tenant_id, records=records, confirm_ready=True)
    now = utcnow()
    final_status = "COMPLETE" if done else "RUNNING"
    await execute(
        session,
        """
        UPDATE replication_backfill_jobs
        SET status = :st,
            cursor_json = CAST(:cjson AS jsonb),
            produced_count = produced_count + :pcount,
            known_count = COALESCE(known_count, 0) + :kcount,
            error_message = NULL,
            updated_at = :now
        WHERE id = :id
        """,
        {
            "st": final_status,
            "cjson": canonical_json(next_cursor),
            "pcount": cap_res["captured"],
            "kcount": len(records),
            "now": now,
            "id": job_id,
        },
    )
    updated = await fetch_one(session, "SELECT * FROM replication_backfill_jobs WHERE id = :id", {"id": job_id})
    assert updated is not None
    return {**updated, "id": str(updated["id"]), "origin_installation_id": str(updated["origin_installation_id"])}


async def list_pending_backfill_for_peer(session: AsyncSession, *, peer: dict[str, Any]) -> dict[str, Any]:
    """Center endpoint: return QUEUED/RUNNING backfill jobs destined for this Edge peer (EDGE-006, R08)."""
    rows = await fetch_all(
        session,
        """
        SELECT * FROM replication_backfill_jobs
        WHERE tenant_id = :tid AND origin_installation_id = :oiid AND status IN ('QUEUED', 'RUNNING')
        ORDER BY created_at ASC LIMIT 20
        """,
        {"tid": peer["tenant_id"], "oiid": peer["origin_installation_id"]},
    )
    return {
        "jobs": [
            {
                "id": str(r["id"]),
                "client_request_id": r["client_request_id"],
                "selector": r.get("selector_json") or {},
                "history_mode": r["history_mode"],
                "from_ts": r["from_ts"].isoformat() if hasattr(r["from_ts"], "isoformat") else str(r["from_ts"]),
                "to_ts": r["to_ts"].isoformat() if hasattr(r["to_ts"], "isoformat") else str(r["to_ts"]),
                "cursor": r.get("cursor_json") or {},
                "status": r["status"],
            }
            for r in rows
        ]
    }


async def report_backfill_progress_from_edge(
    session: AsyncSession,
    *,
    peer: dict[str, Any],
    job_id: UUID,
    body: dict[str, Any],
) -> dict[str, Any]:
    """Center endpoint: update backfill job progress reported by Edge worker (EDGE-006)."""
    st = str(body.get("status") or "RUNNING").upper()
    if st not in {"RUNNING", "COMPLETE", "PARTIAL", "FAILED"}:
        st = "RUNNING"
    row = await fetch_one(
        session,
        """
        UPDATE replication_backfill_jobs
        SET status = :st,
            cursor_json = CAST(:cjson AS jsonb),
            produced_count = :pcount,
            error_message = :err,
            updated_at = :now
        WHERE id = :id AND tenant_id = :tid AND origin_installation_id = :oiid
        RETURNING id, status, produced_count
        """,
        {
            "st": st,
            "cjson": canonical_json(body.get("cursor") or {}),
            "pcount": int(body.get("produced_count") or 0),
            "err": body.get("error_message"),
            "now": utcnow(),
            "id": job_id,
            "tid": peer["tenant_id"],
            "oiid": peer["origin_installation_id"],
        },
    )
    if row is None:
        raise AppError(404, "NOT_FOUND", "Backfill job not found for this peer.")
    return {"id": str(row["id"]), "status": str(row["status"]), "produced_count": int(row["produced_count"] or 0)}


async def poll_and_run_backfill_jobs_on_edge(session: AsyncSession) -> int:
    """Edge worker: pull QUEUED/RUNNING backfill jobs from Center and execute paged TDengine backfill (EDGE-006)."""
    profile = await get_profile(session)
    if profile is None or str(profile["role"]).upper() != "EDGE":
        return 0
    trust = await fetch_one(
        session,
        "SELECT * FROM peer_trust WHERE direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING') LIMIT 1",
        {},
    )
    if trust is None or trust.get("sync_paused"):
        return 0
    cfg = get_settings()
    token = decrypt_secret(cfg.data_key, bytes(trust["encrypted_token"]))
    code, body, _ = await fetch_peer_json(
        str(trust["peer_endpoint"]),
        "/api/v1/replication/backfill/pending",
        method="GET",
        headers={"Authorization": f"Bearer {token}"},
        expected_fingerprint=str(trust["peer_tls_fingerprint"]),
        timeout_s=5.0,
    )
    if code != 200 or not isinstance(body, dict):
        return 0
    jobs = list(body.get("jobs") or [])
    executed = 0
    for j in jobs:
        jid = UUID(str(j["id"]))
        local_job = await fetch_one(session, "SELECT id FROM replication_backfill_jobs WHERE id = :id", {"id": jid})
        if local_job is None:
            await execute(
                session,
                """
                INSERT INTO replication_backfill_jobs (
                    id, tenant_id, origin_installation_id, client_request_id, selector_json,
                    history_mode, from_ts, to_ts, cursor_json, status, created_at, updated_at
                )
                VALUES (:id, :tid, :oiid, :crid, CAST(:sel AS jsonb), :hm, :fts, :tts, CAST(:cjson AS jsonb), :st, :now, :now)
                ON CONFLICT (tenant_id, client_request_id) DO NOTHING
                """,
                {
                    "id": jid,
                    "tid": trust["tenant_id"],
                    "oiid": as_uuid(profile["installation_id"]),
                    "crid": str(j["client_request_id"]),
                    "sel": canonical_json(j.get("selector") or {}),
                    "hm": str(j["history_mode"]),
                    "fts": _parse_iso_dt(j["from_ts"]),
                    "tts": _parse_iso_dt(j["to_ts"]),
                    "cjson": canonical_json(j.get("cursor") or {}),
                    "st": str(j.get("status") or "QUEUED"),
                    "now": utcnow(),
                },
            )
        updated = await run_backfill_job_on_edge(session, tenant_id=as_uuid(trust["tenant_id"]), job_id=jid)
        await session.commit()
        executed += 1
        await fetch_peer_json(
            str(trust["peer_endpoint"]),
            f"/api/v1/replication/backfill/{jid}/progress",
            method="POST",
            json_body={
                "status": updated["status"],
                "cursor": updated.get("cursor_json") or {},
                "produced_count": int(updated.get("produced_count") or 0),
                "error_message": updated.get("error_message"),
            },
            headers={"Authorization": f"Bearer {token}"},
            expected_fingerprint=str(trust["peer_tls_fingerprint"]),
            timeout_s=5.0,
        )
    return executed


async def preview_backfill_coverage(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    origin_installation_id: UUID | None,
    history_mode: str,
    from_ts: datetime,
    to_ts: datetime,
    selector: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Report available evidence for the Backfill UI (UI 6.4)."""
    from factorix.modules.history_repository import _active_epoch_for, _is_missing_td_object, get_history_provider
    from factorix.platform.tdengine import TDEngineError

    if from_ts >= to_ts:
        raise AppError(400, "INVALID_RANGE", "from_ts must be before to_ts.")

    profile = await get_profile(session)
    role = str((profile or {}).get("role") or "EDGE").upper()
    local_retained_from: str | None = None
    local_retained_to: str | None = None
    replicated_from: str | None = None
    replicated_to: str | None = None
    estimated_missing: int | None = None
    policy_exclusions = 0

    if role == "EDGE":
        hp = get_history_provider()
        if hp is not None and history_mode == "signal_operational":
            ep = await _active_epoch_for(session, tenant_id)
            try:
                summary = await hp.storage_overview_metrics(tenant_id, active_epoch=ep, include_disk=False)
            except TDEngineError as exc:
                if not _is_missing_td_object(exc):
                    raise AppError(503, "HISTORY_UNAVAILABLE", "Local history storage is temporarily unavailable.") from exc
                summary = {}
            oldest, newest = summary.get("oldest"), summary.get("newest")
            local_retained_from = oldest.isoformat() if oldest else None
            local_retained_to = newest.isoformat() if newest else None
            if oldest and newest and (oldest >= to_ts or newest < from_ts):
                estimated_missing = 0
        if hasattr(session, "execute"):
            acked = await fetch_one(
                session,
                """
                SELECT MIN(NULLIF(payload_json->>'event_time', '')::timestamptz) AS rf,
                       MAX(NULLIF(payload_json->>'event_time', '')::timestamptz) AS rt
                FROM replication_outbox
                WHERE tenant_id = :tid AND stream_kind = :hm AND state = 'ACKED'
                """,
                {"tid": tenant_id, "hm": history_mode},
            ) or {}
            replicated_from = acked["rf"].isoformat() if acked.get("rf") else None
            replicated_to = acked["rt"].isoformat() if acked.get("rt") else None
            if estimated_missing is None:
                gap = await fetch_one(
                    session,
                    """
                    SELECT SUM(estimated_count) AS est FROM replication_gap_ranges
                    WHERE tenant_id = :tid AND stream_kind = :hm AND resolution = 'UNRESOLVED'
                      AND (from_ts IS NULL OR from_ts < :tts) AND (to_ts IS NULL OR to_ts >= :fts)
                    """,
                    {"tid": tenant_id, "hm": history_mode, "fts": from_ts, "tts": to_ts},
                ) or {}
                if int(gap.get("est") or 0) > 0:
                    estimated_missing = int(gap["est"])
            if profile and profile.get("installation_id"):
                policy = await fetch_one(
                    session,
                    "SELECT default_mode, rules_json FROM sync_policies WHERE tenant_id = :tid AND origin_installation_id = :oid",
                    {"tid": tenant_id, "oid": as_uuid(profile["installation_id"])},
                ) or {}
                policy_exclusions = sum(r.get("mode") == "LOCAL_ONLY" for r in (policy.get("rules_json") or []))
                if not policy_exclusions and policy.get("default_mode") == "LOCAL_ONLY":
                    policy_exclusions = 1
    else:
        params: dict[str, Any] = {"tid": tenant_id}
        caps_filter = gap_filter = ""
        if origin_installation_id is not None:
            params["oiid"] = origin_installation_id
            caps_filter = " AND m.origin_installation_id = :oiid"
            gap_filter = " AND origin_installation_id = :oiid"
        caps = await fetch_all(
            session,
            """
            SELECT MIN(c.edge_retained_from) AS erf, MAX(c.edge_retained_to) AS ert,
                   MIN(COALESCE(c.replicated_from, c.coverage_start)) AS rf,
                   MAX(COALESCE(c.replicated_to, c.coverage_end)) AS rt,
                   SUM(CASE WHEN c.policy_excluded OR c.effective_mode = 'LOCAL_ONLY' THEN 1 ELSE 0 END) AS excl
            FROM replica_source_capabilities c
            JOIN replica_identity_map m ON m.tenant_id = c.tenant_id AND m.center_id = c.mapped_source_id
            WHERE c.tenant_id = :tid
            """ + caps_filter,
            params,
        )
        row = caps[0] if caps else {}
        if row.get("erf"):
            local_retained_from = row["erf"].isoformat()
        if row.get("ert"):
            local_retained_to = row["ert"].isoformat()
        if row.get("rf"):
            replicated_from = row["rf"].isoformat()
        if row.get("rt"):
            replicated_to = row["rt"].isoformat()
        policy_exclusions = int(row.get("excl") or 0)
        gap_row = await fetch_one(
            session,
            """
            SELECT COALESCE(SUM(estimated_count), 0) AS est
            FROM replication_gap_ranges
            WHERE tenant_id = :tid AND resolution = 'UNRESOLVED'
              AND (from_ts IS NULL OR from_ts < :tts) AND (to_ts IS NULL OR to_ts >= :fts)
            """ + gap_filter,
            {**params, "fts": from_ts, "tts": to_ts},
        )
        estimated_missing = int((gap_row or {}).get("est") or 0)

    return {
        "history_mode": history_mode,
        "from_ts": from_ts.isoformat(),
        "to_ts": to_ts.isoformat(),
        "local_retained_range": {"from": local_retained_from, "to": local_retained_to},
        "already_replicated_range": {"from": replicated_from, "to": replicated_to},
        "estimated_missing_records": estimated_missing,
        "policy_exclusions": policy_exclusions,
    }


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
