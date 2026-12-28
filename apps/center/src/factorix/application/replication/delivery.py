"""Edge sender, Center durable inbox, materializer, dual ACK, epoch transition, and backfill."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from factorix_core.tdengine.sql import quote_str, ts_iso_literal

from factorix.application.fleet.endpoint_policy import fetch_peer_json
from factorix.application.installation import get_profile
from factorix.application.replication.backfill_preview import center_backfill_preview
from factorix.application.replication.capture import (
    ALL_STREAMS,
    HISTORY_STREAMS,
    LIVE_STREAMS,
    capture_records,
    default_stream_generation,
    needs_resource_ancestors,
    sync_quota_bytes,
)
from factorix.application.replication.catalog_export import canonical_hash, canonical_json
from factorix.application.replication.materialization_policy import (
    MAPPING_ORIGIN_CONFLICT,
    has_explicit_policy,
    policy_disposition,
    source_disposition,
)
from factorix.application.replication.peer_lock import lock_fleet_for_replica_write, lock_replica_peer
from factorix.application.replication.policy import (
    filter_model_body,
    is_record_authorized,
    load_resource_ancestors,
)
from factorix.application.reset.inventory import _tenant_advisory_lock_key
from factorix.modules.common import as_uuid, audit, execute, fetch_all, fetch_one, utcnow
from factorix.platform.errors import AppError
from factorix.platform.security import decrypt_secret
from factorix.platform.settings import get_settings

logger = logging.getLogger(__name__)

_APPLIED_ACKS = {"APPLIED", "DUPLICATE_APPLIED"}
_RECEIPT_ACKS = {"RECEIVED", "DUPLICATE_RECEIVED", "WAITING_METADATA"}
_QUARANTINE_ACKS = {"IDENTITY_CONFLICT", "QUARANTINED", "REJECTED"}
_FENCED_ACKS = {"FENCED", "POLICY_EXCLUDED"}
_BATCH_ACK_STATUSES = _APPLIED_ACKS | _RECEIPT_ACKS | _QUARANTINE_ACKS | _FENCED_ACKS

MAX_BATCH_RECORDS = 500
MAX_BATCH_BYTES = 1_048_576  # 1 MiB
MAX_RECORD_BYTES = 262_144
# Compact wire wrapper {"batch_id":"<36-char UUID>","events":[...]} before any event bytes.
_BATCH_ENVELOPE_BYTES = len(f'{{"batch_id":"{UUID(int=0)}","events":[]}}'.encode("utf-8"))
LEASE_SECONDS = 30
MISSING_RECEIPT_GRACE_SECONDS = 60
BACKOFF_CAP_SECONDS = 300
LEGACY_LIVE_TRANSPORT = "LEGACY"
WSS_V1_LIVE_TRANSPORT = "WSS_V1"
LEGACY_LATEST_SUPPRESSED = "LEGACY_LATEST_SUPPRESSED"
PEER_TRANSPORT_UNAUTHORIZED = "PEER_TRANSPORT_UNAUTHORIZED"


def _peer_live_transport(row: Any) -> str | None:
    if isinstance(row, dict):
        value = row.get("live_transport")
    else:
        value = getattr(row, "live_transport", None)
    text_value = str(value or "").strip()
    return text_value if text_value in {LEGACY_LIVE_TRANSPORT, WSS_V1_LIVE_TRANSPORT} else None


def _json_object(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except Exception:
            return {}
    return value


def _normalize_export_scope(value: Any) -> dict[str, Any] | None:
    parsed = value
    if isinstance(parsed, str):
        try:
            parsed = json.loads(parsed)
        except Exception:
            return None
    if parsed is None:
        parsed = {"mode": "ALL"}
    if not isinstance(parsed, dict):
        return None
    mode = str(parsed.get("mode") or "ALL").strip().upper()
    if mode not in {"ALL", "SELECTED"}:
        return None
    normalized: dict[str, Any] = {"mode": mode}
    for key in ("resource_ids", "denied_resource_ids", "denied_signal_ids", "denied_field_paths"):
        values = parsed.get(key) or []
        if not isinstance(values, list):
            return None
        normalized[key] = [str(item) for item in values]
    return normalized


def _normalize_policy_row(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    rules = row.get("rules_json")
    if rules is None:
        rules = row.get("rules") or []
    if isinstance(rules, str):
        try:
            rules = json.loads(rules)
        except Exception:
            rules = []
    if not isinstance(rules, list):
        rules = []
    return {
        "default_mode": str(row.get("default_mode") or "LATEST").strip().upper(),
        "rules_json": rules,
        "origin_installation_id": str(row.get("origin_installation_id") or ""),
    }


async def _resolve_batch_peer_bindings(
    session: AsyncSession, scopes: list[tuple[UUID, UUID, UUID]], *, lock: bool
) -> dict[tuple[UUID, UUID, UUID], dict[str, Any] | None]:
    """Resolve the single authorized binding and export scope for this batch, failing closed on ambiguity."""
    bindings: dict[tuple[UUID, UUID, UUID], dict[str, Any] | None] = {scope: None for scope in scopes}
    if not scopes:
        return bindings
    lock_clause = "FOR UPDATE OF pt" if lock and _is_postgres(session) else ""
    rows = await fetch_all(
        session,
        f"""
        SELECT k.tid, k.oiid, k.otid, pt.id AS peer_trust_id, pt.live_transport, pt.export_scope_json
        FROM unnest(CAST(:tids AS uuid[]), CAST(:oiids AS uuid[]), CAST(:otids AS uuid[])) AS k(tid, oiid, otid)
        JOIN fleet_installations fi
          ON fi.tenant_id = k.tid AND fi.origin_installation_id = k.oiid AND fi.origin_tenant_id = k.otid
         AND fi.enrollment_state <> 'REVOKED' AND fi.link_status <> 'REVOKED' AND fi.revoked_at IS NULL
        JOIN peer_trust pt
          ON pt.tenant_id = k.tid AND pt.fleet_installation_id = fi.id
         AND pt.peer_installation_id = k.oiid AND pt.peer_tenant_id = k.otid
         AND pt.direction = 'CENTER_TO_EDGE' AND pt.peer_role = 'EDGE'
         AND pt.state IN ('ACTIVE', 'ROTATING')
         AND pt.revoked_at IS NULL
         AND (pt.expires_at IS NULL OR pt.expires_at > :now)
        ORDER BY pt.id
        {lock_clause}
        """,
        {
            "tids": [scope[0] for scope in scopes],
            "oiids": [scope[1] for scope in scopes],
            "otids": [scope[2] for scope in scopes],
            "now": utcnow(),
        },
    )
    resolved: dict[tuple[UUID, UUID, UUID], list[tuple[str | None, dict[str, Any] | None]]] = {
        scope: [] for scope in scopes
    }
    for row in rows or []:
        key = (as_uuid(row["tid"]), as_uuid(row["oiid"]), as_uuid(row["otid"]))
        if key in resolved:
            raw_scope = row.get("export_scope_json") if isinstance(row, dict) else getattr(row, "export_scope_json", None)
            resolved[key].append((_peer_live_transport(row), _normalize_export_scope(raw_scope)))
    for scope, entries in resolved.items():
        transports = {transport for transport, _ in entries}
        if len(transports) != 1:
            continue
        transport = next(iter(transports))
        if transport is None:
            continue
        export_scopes = {canonical_json(export_scope) for _, export_scope in entries if export_scope is not None}
        export_scope = entries[0][1] if len(export_scopes) == 1 and all(esc is not None for _, esc in entries) else None
        bindings[scope] = {"live_transport": transport, "export_scope_json": export_scope}
    return bindings


async def _resolve_batch_peer_transports(
    session: AsyncSession, scopes: list[tuple[UUID, UUID, UUID]], *, lock: bool
) -> dict[tuple[UUID, UUID, UUID], str | None]:
    bindings = await _resolve_batch_peer_bindings(session, scopes, lock=lock)
    return {scope: (binding["live_transport"] if binding else None) for scope, binding in bindings.items()}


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


def _as_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc) if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _replica_order_key(epoch: int, event_time: datetime, seq: int) -> str:
    """Fixed-width sortable key: origin epoch, microsecond timestamp, stream sequence (EDGE-027).

    Two events can share an epoch and a timestamp; the sequence is the documented tie-breaker, so
    it must take part in the comparison instead of being written and ignored.
    """
    return f"{int(epoch):012d}:{_as_utc(event_time).isoformat(timespec='microseconds')}:{int(seq):016d}"


def _replica_order_tuple(raw: Any, epoch: int, event_time: datetime, seq: int) -> tuple[int, datetime, int]:
    """Parse a stored ``ordering_key`` (legacy keys included) or fall back to the row's own tuple."""
    key = str(raw or "")
    if key:
        head, sep, tail = key.partition(":")
        middle, sep2, last = tail.rpartition(":")
        if sep and sep2:
            try:
                return (int(head), _as_utc(_parse_iso_dt(middle)), int(last))
            except (TypeError, ValueError):
                pass
    return (int(epoch), _as_utc(event_time), int(seq))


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


def _coverage_intervals(contiguous: int, sparse_ranges: list[list[int]]) -> list[list[int]]:
    contiguous, sparse = advance_contiguous_ranges(contiguous, sparse_ranges, [])
    return ([[1, contiguous]] if contiguous else []) + sparse


def _subtract_intervals(expected: list[list[int]], actual: list[list[int]]) -> list[list[int]]:
    missing: list[list[int]] = []
    j = 0
    for lo, hi in expected:
        while j < len(actual) and actual[j][1] < lo:
            j += 1
        while j < len(actual) and actual[j][0] <= hi:
            start, end = actual[j]
            if start > lo:
                missing.append([lo, start - 1])
            lo = max(lo, end + 1)
            if lo > hi:
                break
            j += 1
        if lo <= hi:
            missing.append([lo, hi])
    return missing


async def _record_edge_applied_checkpoints(
    session: AsyncSession, *, tenant_id: UUID, peer_installation_id: UUID,
    peer_trust_id: UUID, acked_rows: list[dict[str, Any]], now: datetime,
) -> None:
    acked_by_stream: dict[tuple[str, UUID], list[int]] = {}
    acked_by_epoch: dict[tuple[int, str, UUID], list[int]] = {}
    for row in acked_rows:
        kind, generation, seq = row["stream_kind"], row["stream_generation"], row["seq"]
        acked_by_stream.setdefault((kind, generation), []).append(seq)
        acked_by_epoch.setdefault((row["source_epoch"], kind, generation), []).append(seq)
    for (epoch, kind, generation), seqs in sorted(acked_by_epoch.items()):
        await execute(
            session,
            """INSERT INTO replication_applied_coverage
                (tenant_id, peer_trust_id, source_epoch, stream_kind, stream_generation, acked_ranges)
            SELECT :tid, :ptid, :epoch, :kind, :generation, range_agg(int8range(seq, seq, '[]'))
                FROM unnest(CAST(:seqs AS bigint[])) AS rows(seq)
            ON CONFLICT (tenant_id, peer_trust_id, source_epoch, stream_kind, stream_generation) DO UPDATE SET
                acked_ranges = replication_applied_coverage.acked_ranges + EXCLUDED.acked_ranges""",
            {"tid": tenant_id, "ptid": peer_trust_id, "epoch": epoch, "kind": kind, "generation": generation, "seqs": seqs},
        )
    for (kind, generation), seqs in sorted(acked_by_stream.items()):
        params = {"tid": tenant_id, "pid": peer_installation_id, "kind": kind, "generation": generation}
        row = await fetch_one(
            session,
            """SELECT contiguous_applied, applied_ranges_json FROM replication_checkpoints
            WHERE tenant_id = :tid AND peer_installation_id = :pid
                AND stream_kind = :kind AND stream_generation = :generation FOR UPDATE""",
            params,
        )
        row = row or {}
        contiguous, ranges = advance_contiguous_ranges(
            row.get("contiguous_applied", 0), row.get("applied_ranges_json"), seqs,
        )
        await execute(
            session,
            """INSERT INTO replication_checkpoints (tenant_id, peer_installation_id, stream_kind,
                stream_generation, contiguous_applied, applied_ranges_json, next_send_seq, updated_at)
            VALUES (:tid, :pid, :kind, :generation, :ca, CAST(:ranges AS jsonb), :next_seq, :now)
            ON CONFLICT (tenant_id, peer_installation_id, stream_kind, stream_generation) DO UPDATE SET
                contiguous_applied = EXCLUDED.contiguous_applied,
                applied_ranges_json = EXCLUDED.applied_ranges_json, updated_at = EXCLUDED.updated_at""",
            {**params, "ca": contiguous, "ranges": canonical_json(ranges), "next_seq": max(seqs) + 1, "now": now},
        )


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
    if trust is None or trust.get("sync_paused") or trust.get("security_suspended"):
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
    await session.commit()  # no transaction held across a peer request
    for tr in pending:
        try:
            code, body, _ = await fetch_peer_json(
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
            confirmed = (
                code == 200 and isinstance(body, dict)
                and body.get("status") == "FENCED"
                and type(body.get("current_epoch")) is int
                and body["current_epoch"] >= int(tr["new_epoch"])
                and str(body.get("origin_installation_id")) == str(profile["installation_id"])
            )
            error = None if confirmed else ("INVALID_EPOCH_ACK" if code == 200 else f"HTTP_{code}")
        except (AppError, OSError, TimeoutError) as exc:
            error = exc.code if isinstance(exc, AppError) else "PEER_UNREACHABLE"
        if error:
            await execute(
                session,
                "UPDATE replication_epoch_transitions SET attempts = attempts + 1, last_error = :err "
                "WHERE id = :id AND state = 'PENDING'",
                {"id": tr["id"], "err": error},
            )
            await session.commit()
            break  # Later transitions depend on this acknowledgement.
        await execute(
            session,
            "UPDATE replication_epoch_transitions SET state = 'DELIVERED', delivered_at = :now, "
            "last_error = NULL, attempts = attempts + 1 WHERE id = :id AND state = 'PENDING'",
            {"id": tr["id"], "now": utcnow()},
        )
        await session.commit()
        delivered += 1
    return delivered


# ---------------------------------------------------------------------------
# Edge Sender (claims READY fair live+history leases -> RECEIPTED -> ACKED)
# ---------------------------------------------------------------------------


async def reconcile_checkpoints_with_center(session: AsyncSession, *, batch_limit: int = 500) -> dict[str, int]:
    """Replay retained ACKed records only where Center's applied coverage regressed."""
    result = dict(streams_checked=0, requeued=0, gaps_recorded=0)
    profile = await get_profile(session)
    if not profile or profile["role"] != "EDGE":
        return result
    trust = await fetch_one(session, """SELECT * FROM peer_trust WHERE direction = 'EDGE_TO_CENTER'
        AND state IN ('ACTIVE', 'ROTATING') AND NOT sync_paused LIMIT 1""", {})
    if not trust or trust.get("security_suspended"):
        return result
    tid, origin = as_uuid(trust["tenant_id"]), as_uuid(profile["installation_id"])
    await flush_pending_epoch_transitions(session)
    epoch_sql = "SELECT active_epoch, lifecycle_state FROM telemetry_generations WHERE tenant_id = :tid"
    pending_sql = """SELECT id FROM replication_epoch_transitions
        WHERE tenant_id = :tid AND origin_installation_id = :origin AND state = 'PENDING' LIMIT 1"""
    epoch = await fetch_one(session, epoch_sql, {"tid": tid})
    if (epoch and epoch["lifecycle_state"] != "ACTIVE") or await fetch_one(
        session, pending_sql, {"tid": tid, "origin": origin},
    ):
        return result
    epoch_id = int(epoch["active_epoch"]) if epoch else 1
    # Snapshot local evidence before asking Center; newer ACKs are not evidence of a regression in this reply.
    snapshot_at = utcnow()
    params = {"tid": tid, "ptid": trust["id"], "epoch": epoch_id, "origin": origin, "snapshot_at": snapshot_at}
    coverage_rows = await fetch_all(session, """SELECT stream_kind, stream_generation,
            ARRAY(SELECT ARRAY[lower(r), upper(r) - 1] FROM unnest(acked_ranges) AS r ORDER BY lower(r)) AS ranges
        FROM replication_applied_coverage
        WHERE tenant_id = :tid AND peer_trust_id = :ptid AND source_epoch = :epoch""", params)
    local_coverage = {(r["stream_kind"], r["stream_generation"]): r["ranges"] for r in coverage_rows}
    if epoch_id == 1:
        # Only an unreset tenant's legacy ACKs have a known epoch without retained outbox rows.
        legacy_rows = await fetch_all(session, """SELECT stream_kind, stream_generation, contiguous_applied, applied_ranges_json
            FROM replication_checkpoints WHERE tenant_id = :tid AND peer_installation_id = :pid
                AND (contiguous_applied > 0 OR jsonb_array_length(applied_ranges_json) > 0)""",
            {"tid": tid, "pid": trust["peer_installation_id"]})
        for row in legacy_rows:
            kind, generation = row["stream_kind"], row["stream_generation"]
            if kind in ALL_STREAMS and generation == default_stream_generation(as_uuid(trust["id"]), kind):
                local_coverage[kind, generation] = _coverage_intervals(
                    row["contiguous_applied"], (row["applied_ranges_json"] or []) + local_coverage.get((kind, generation), []),
                )
    await session.commit()  # Do not retain the coverage read transaction during network I/O.
    code, body, _ = await fetch_peer_json(
        str(trust["peer_endpoint"]), "/api/v1/replication/checkpoints", method="GET",
        headers={"Authorization": f"Bearer {decrypt_secret(get_settings().data_key, bytes(trust['encrypted_token']))}"},
        expected_fingerprint=str(trust["peer_tls_fingerprint"]), timeout_s=8.0,
    )
    if code != 200 or not isinstance(body, dict) or not isinstance(body.get("checkpoints"), list):
        return result
    center_coverage: dict[tuple[str, UUID], list[list[int]]] = {}
    for row in body["checkpoints"]:
        if not isinstance(row, dict):
            return result
        kind, generation = row.get("stream_kind"), row.get("stream_generation")
        contiguous, ranges = row.get("contiguous_applied"), row.get("applied_ranges", [])
        if not isinstance(kind, str) or kind not in ALL_STREAMS or not isinstance(generation, str):
            return result
        if type(contiguous) is not int or not 0 <= contiguous < 2**63 or not isinstance(ranges, list):
            return result
        if any(not isinstance(r, list) or len(r) != 2 or any(type(v) is not int for v in r)
               or not 1 <= r[0] <= r[1] < 2**63 for r in ranges):
            return result
        try:
            key = (kind, UUID(generation))
        except ValueError:
            return result
        if key in center_coverage:
            return result
        center_coverage[key] = _coverage_intervals(contiguous, ranges)

    # Serialize local reconciliation writes with each other and the reset saga, not the HTTP request.
    if _is_postgres(session):
        lock = await fetch_one(session, "SELECT pg_try_advisory_xact_lock(:k) AS acquired", {"k": _tenant_advisory_lock_key(tid)})
        if not lock or not lock["acquired"]:
            return result
    current_epoch = await fetch_one(session, epoch_sql, {"tid": tid})
    current_trust = await fetch_one(session, """SELECT id, pending_outbox_bytes FROM peer_trust
        WHERE id = :ptid AND tenant_id = :tid AND direction = 'EDGE_TO_CENTER'
          AND state IN ('ACTIVE', 'ROTATING') AND NOT sync_paused AND NOT security_suspended"""
        + (" FOR UPDATE" if _is_postgres(session) else ""), params)
    if current_epoch != epoch or not current_trust or await fetch_one(session, pending_sql, {"tid": tid, "origin": origin}):
        await session.commit()
        return result
    await _sync_tx(session)
    params["now"] = utcnow()
    remaining = max(0, batch_limit)
    pending_bytes = 0
    available_bytes = max(0, sync_quota_bytes() - int(current_trust.get("pending_outbox_bytes") or 0))
    scope = """tenant_id = :tid AND peer_trust_id = :ptid AND stream_kind = :kind
        AND stream_generation = :generation AND source_epoch = :epoch"""
    for (kind, generation), coverage in sorted(local_coverage.items()):
        result["streams_checked"] += 1
        missing = _subtract_intervals(coverage, center_coverage.get((kind, generation), []))
        stream_params = {**params, "kind": kind, "generation": generation}
        candidates: list[dict[str, Any]] = []
        unretained = 0
        for lo, hi in missing:
            span = {**stream_params, "lo": lo, "hi": hi}
            if remaining:
                rows = await fetch_all(session, f"""SELECT id, source_id, seq,
                        CASE WHEN payload_bytes > 0 THEN payload_bytes ELSE OCTET_LENGTH(payload_json::text) END AS bytes
                    FROM replication_outbox WHERE {scope} AND state = 'ACKED' AND superseded_by_seq IS NULL
                        AND updated_at <= :snapshot_at AND seq BETWEEN :lo AND :hi
                    ORDER BY seq LIMIT :lim""", {**span, "lim": remaining})
                candidates.extend(rows)
                remaining -= len(rows)
            if kind in HISTORY_STREAMS:
                count = await fetch_one(session, f"""SELECT COUNT(*) AS present FROM replication_outbox
                    WHERE {scope} AND seq BETWEEN :lo AND :hi""", span)
                unretained += max(0, hi - lo + 1 - int((count or {}).get("present", 0)))
        if kind in LIVE_STREAMS:
            candidates = list({row["source_id"]: row for row in candidates}.values())
        # A retained ACK remains available for the next cycle when pending work drains.
        admitted = []
        reserved = pending_bytes
        for candidate in candidates:
            reserved += int(candidate["bytes"])
            if reserved > available_bytes:
                break
            admitted.append(candidate["id"])
        if admitted:
            changed = await fetch_all(session, f"""UPDATE replication_outbox
                SET state = 'READY', applied_at = NULL, lease_token = NULL, lease_until = NULL, updated_at = :now
                WHERE {scope} AND id = ANY(:ids) AND state = 'ACKED' AND superseded_by_seq IS NULL
                    AND updated_at <= :snapshot_at
                RETURNING CASE WHEN payload_bytes > 0 THEN payload_bytes ELSE OCTET_LENGTH(payload_json::text) END AS bytes""",
                {**stream_params, "ids": admitted})
            result["requeued"] += len(changed)
            pending_bytes += sum(row["bytes"] for row in changed)
        if unretained:
            gap = await fetch_one(session, """INSERT INTO replication_gap_ranges
                (id, tenant_id, origin_installation_id, stream_kind, source_epoch, peer_trust_id, stream_generation,
                    reason, estimated_count)
                SELECT :id, :tid, :origin, :kind, :epoch, :ptid, :generation, 'CENTER_BACKUP_REGRESSION', :count
                WHERE NOT EXISTS (SELECT 1 FROM replication_gap_ranges WHERE tenant_id = :tid
                    AND origin_installation_id = :origin AND stream_kind = :kind AND source_epoch = :epoch
                    AND peer_trust_id = :ptid AND stream_generation = :generation
                    AND reason = 'CENTER_BACKUP_REGRESSION' AND resolution = 'UNRESOLVED') RETURNING id""",
                {**stream_params, "id": uuid4(), "count": unretained})
            result["gaps_recorded"] += int(gap is not None)
    if pending_bytes:
        await execute(session, """UPDATE peer_trust SET pending_outbox_bytes = pending_outbox_bytes + :size
            WHERE id = :ptid""", {"ptid": trust["id"], "size": pending_bytes})
    await session.commit()
    return result


def _wire_json_bytes(value: Any) -> int:
    """UTF-8 byte length of the compact JSON body sent over the wire."""
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8"))


def _pack_bounded_batches(rows: list[dict[str, Any]]) -> tuple[list[list[dict[str, Any]]], list[dict[str, Any]]]:
    """Split claimed rows into batches respecting both 500-record and 1 MiB bounds; quarantine oversized singles."""
    batches: list[list[dict[str, Any]]] = []
    oversized: list[dict[str, Any]] = []
    cur: list[dict[str, Any]] = []
    cur_bytes = 0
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
        item_bytes = _wire_json_bytes(item)
        if (
            _BATCH_ENVELOPE_BYTES + item_bytes > MAX_BATCH_BYTES
            or len(canonical_json(item["payload"]).encode("utf-8")) > MAX_RECORD_BYTES
        ):
            oversized.append(row)
            continue
        next_bytes = (cur_bytes + 1 + item_bytes) if cur else (_BATCH_ENVELOPE_BYTES + item_bytes)
        if cur and (len(cur) >= MAX_BATCH_RECORDS or next_bytes > MAX_BATCH_BYTES):
            batches.append(cur)
            cur = []
            next_bytes = _BATCH_ENVELOPE_BYTES + item_bytes
        cur.append({"row": row, "wire": item, "bytes": item_bytes})
        cur_bytes = next_bytes
    if cur:
        batches.append(cur)
    return batches, oversized


def _select_live_rows(oldest, newest, *, limit: int):
    """Bounded fair window: oldest keys first; choose newest event within each key."""
    groups = {}
    for row in [*oldest, *newest]:
        key = (row["stream_kind"], row["source_id"], row["stream_generation"],
               row["source_epoch"], row.get("field_path"), row.get("resource_id"), row["policy_revision"])
        # A malformed or oversized candidate must never supersede a valid one.
        try:
            payload = row["payload_json"]
            _parse_iso_dt(payload["event_time"])
            valid = len(canonical_json(payload).encode("utf-8")) <= MAX_RECORD_BYTES
            valid = valid and canonical_hash(payload) == row["content_hash"]
        except (ValueError, TypeError, KeyError, AttributeError):
            valid = False
        if not valid or int(row.get("attempt_count") or 0) > 0:
            # Retried READY rows may already be durably received despite a lost HTTP response.
            # Retry their original identity rather than superseding an uncertain delivery.
            key = (*key, row["id"])
        groups.setdefault(key, {})[row["id"]] = row
    selected, superseded = [], {}
    for rows in list(groups.values())[:limit]:
        candidates = list(rows.values())
        winner = candidates[0] if len(candidates) == 1 else max(
            candidates, key=lambda r: (_parse_iso_dt(r["payload_json"]["event_time"]), int(r["seq"])))
        selected.append(winner)
        for row in candidates:
            if row["id"] != winner["id"]:
                superseded[row["id"]] = int(winner["seq"])
    return selected, superseded


def _validate_batch_ack(
    batch_id: str, chunk: list[dict[str, Any]], response: dict[str, Any],
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Validate the complete reply before any outbox or checkpoint transition."""
    invalid = AppError(502, "INVALID_BATCH_ACK", "Center returned an invalid or incomplete batch acknowledgement.")
    results = response.get("results")
    if response.get("batch_id") != batch_id or not isinstance(results, list) or len(results) != len(chunk):
        raise invalid

    expected = {(item["wire"]["stream_kind"], item["wire"]["event_key"]): item for item in chunk}
    matched = []
    for result in results:
        if not isinstance(result, dict) or not all(
            isinstance(result.get(field), str) for field in ("stream_kind", "event_key", "status")
        ):
            raise invalid
        item = expected.pop((result["stream_kind"], result["event_key"]), None)
        if (
            item is None
            or result.get("stream_generation") != item["wire"]["stream_generation"]
            or type(result.get("seq")) is not int
            or result["seq"] != item["wire"]["seq"]
            or result["status"].upper() not in _BATCH_ACK_STATUSES
        ):
            raise invalid
        matched.append((item["row"], result))
    return matched


async def _due_history_rows(
    session: AsyncSession, *, tenant_id: UUID, peer_trust_id: UUID, now: datetime
) -> list[dict[str, Any]]:
    """Interleave due stream prefixes. Sequence numbers are local to each stream."""
    params = {"tid": tenant_id, "ptid": peer_trust_id, "kinds": list(HISTORY_STREAMS), "now": now}
    if _is_postgres(session):
        # Rank at most 100 candidates per stream, never the whole offline backlog.
        candidates = """
            SELECT candidate.* FROM unnest(CAST(:kinds AS text[])) AS k(kind)
            CROSS JOIN LATERAL (
                SELECT * FROM replication_outbox
                WHERE tenant_id=:tid AND peer_trust_id=:ptid AND stream_kind=k.kind
                  AND state='READY' AND (next_attempt_at IS NULL OR next_attempt_at<=:now)
                ORDER BY seq,created_at,id LIMIT 100) AS candidate
        """
    else:
        candidates = """
            SELECT * FROM replication_outbox
            WHERE tenant_id = :tid AND peer_trust_id = :ptid
              AND state = 'READY'
              AND stream_kind = ANY(:kinds)
              AND (next_attempt_at IS NULL OR next_attempt_at <= :now)
        """
    return await fetch_all(
        session,
        candidates + """
        ORDER BY row_number() OVER (PARTITION BY stream_kind ORDER BY seq,created_at,id),
                 created_at,stream_kind,id
        LIMIT 100
        """,
        params,
    )


async def run_edge_sender_cycle(session: AsyncSession, *, poll_acks: bool = True) -> dict[str, int]:
    """Run one bounded Edge replication cycle: recover stale leases, send fair live+history, poll applied ACKs."""
    profile = await get_profile(session)
    if profile is None or str(profile["role"]).upper() != "EDGE":
        return {"sent": 0, "receipted": 0, "acked": 0, "requeued": 0, "quarantined": 0}

    trust = await fetch_one(
        session,
        "SELECT * FROM peer_trust WHERE direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING') LIMIT 1",
        {},
    )
    if trust is None or trust.get("sync_paused") or trust.get("security_suspended"):
        return {"sent": 0, "receipted": 0, "acked": 0, "requeued": 0, "quarantined": 0}

    # Flush durable Edge epoch transitions BEFORE telemetry batches (EDGE-008)
    await flush_pending_epoch_transitions(session)

    tenant_id = as_uuid(trust["tenant_id"])
    ptid = as_uuid(trust["id"])
    inst_id = as_uuid(profile["installation_id"])
    cfg = get_settings()
    token = decrypt_secret(cfg.data_key, bytes(trust["encrypted_token"]))
    now = utcnow()

    # Serialize claims from the background sender and manual Sync Now; release before HTTP.
    # 1. Recover expired IN_FLIGHT leases safely without creating new IDs
    await _sync_tx(session, lock_key=74200405)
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

    # Include the oldest due work, not only the newest tail: a hot source cannot
    # indefinitely exclude a quiet source. Supersession is restricted to live
    # rows with the same identity, generation and epoch; history is never folded.
    live_params = {"tid": tenant_id, "ptid": ptid, "kinds": list(LIVE_STREAMS), "now": now}
    live_window = """
        SELECT * FROM replication_outbox
        WHERE tenant_id = :tid AND peer_trust_id = :ptid
          AND state = 'READY'
          AND stream_kind = ANY(:kinds)
          AND (next_attempt_at IS NULL OR next_attempt_at <= :now)
    """
    if _is_postgres(session):
        # Per-stream index scans avoid sorting the entire pending backlog.
        def window(direction: str) -> str:
            return f"""SELECT candidate.* FROM unnest(CAST(:kinds AS text[])) AS k(kind)
                CROSS JOIN LATERAL (
                    SELECT * FROM replication_outbox
                    WHERE tenant_id=:tid AND peer_trust_id=:ptid AND stream_kind=k.kind
                      AND state='READY' AND (next_attempt_at IS NULL OR next_attempt_at <= :now)
                    ORDER BY seq {direction} LIMIT 2500
                ) AS candidate ORDER BY candidate.created_at {direction}, candidate.seq {direction}"""
        oldest = await fetch_all(session, window("ASC"), live_params)
        newest = await fetch_all(session, window("DESC"), live_params) if len(oldest) >= 2500 else []
    else:
        oldest = await fetch_all(session, live_window + " ORDER BY seq ASC LIMIT 2500", live_params)
        newest = await fetch_all(session, live_window + " ORDER BY seq DESC LIMIT 2500", live_params)
    live_rows, superseded = _select_live_rows(oldest, newest, limit=500)
    if superseded and _is_postgres(session):
        # Account only for rows actually transitioned, never for a concurrent fence.
        changed = await fetch_all(session, """
            UPDATE replication_outbox AS o
            SET state = 'ACKED', superseded_by_seq = replacements.seq,
                applied_at = :now, updated_at = :now
            FROM unnest(CAST(:ids AS uuid[]), CAST(:seqs AS bigint[])) AS replacements(id, seq)
            WHERE o.id = replacements.id AND o.state = 'READY'
            RETURNING o.id
            """, {"ids": list(superseded), "seqs": list(superseded.values()), "now": now})
        await _decrement_pending_bytes(session, ptid, [r["id"] for r in changed])
    elif superseded:
        for old_id, newest_seq in superseded.items():
            await _decrement_pending_bytes(session, ptid, [old_id])
            await execute(session, """
                UPDATE replication_outbox SET state = 'ACKED', superseded_by_seq = :sseq,
                    applied_at = :now, updated_at = :now
                WHERE id = ANY(:ids) AND state = 'READY'
                """, {"sseq": newest_seq, "now": now, "ids": [old_id]})

    hist_rows = await _due_history_rows(session, tenant_id=tenant_id, peer_trust_id=ptid, now=now)

    # Send-time policy revalidation (EDGE-009, R14): never transmit outbox rows disallowed by current policy
    export_scope = dict(trust.get("export_scope_json") or {"mode": "ALL"})
    policy = await fetch_one(
        session,
        "SELECT * FROM sync_policies WHERE tenant_id = :tid AND origin_installation_id = :oid",
        {"tid": tenant_id, "oid": inst_id},
    )
    explicit_policy = has_explicit_policy(export_scope, policy)
    ancestors_map = (
        await load_resource_ancestors(session, tenant_id)
        if (live_rows or hist_rows) and needs_resource_ancestors(export_scope, policy) else {}
    )
    authorized_claimed: list[dict[str, Any]] = []
    policy_excluded_ids: list[Any] = []
    for row in [*live_rows, *hist_rows]:
        if not explicit_policy:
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
        exclusion_sql = """
            UPDATE replication_outbox
            SET state = 'FENCED', error_code = 'POLICY_EXCLUDED', updated_at = :now
            WHERE id = ANY(:ids) AND state = 'READY'
        """
        excluded_params = {"ids": policy_excluded_ids, "now": now}
        if _is_postgres(session):
            excluded = await fetch_all(session, exclusion_sql + " RETURNING id", excluded_params)
            policy_excluded_ids = [row["id"] for row in excluded]
        else:
            await execute(session, exclusion_sql, excluded_params)
        await _decrement_pending_bytes(session, ptid, policy_excluded_ids)

    claimed = authorized_claimed
    lease_token = uuid4()
    lease_until = now + timedelta(seconds=LEASE_SECONDS)
    if claimed:
        claimed_ids = [as_uuid(r["id"]) for r in claimed]
        params = {"owner": f"edge-{inst_id}", "ltok": lease_token, "luntil": lease_until,
                  "now": now, "ids": claimed_ids, "tid": tenant_id, "ptid": ptid}
        claim_sql = """
            UPDATE replication_outbox
            SET state = 'IN_FLIGHT',
                lease_owner = :owner,
                lease_token = :ltok,
                lease_until = :luntil,
                attempt_count = attempt_count + 1,
                updated_at = :now
            WHERE id = ANY(:ids) AND state = 'READY'
              AND tenant_id = :tid AND peer_trust_id = :ptid
              AND NOT EXISTS (
                  SELECT 1 FROM replication_epoch_transitions WHERE tenant_id = :tid AND state = 'PENDING'
              )
        """
        if _is_postgres(session):
            # Re-check the epoch at claim time. A reset can fence rows after selection.
            leased = await fetch_all(session, claim_sql + " RETURNING id", params)
            owned = {as_uuid(row["id"]) for row in leased}
            claimed = [row for row in claimed if as_uuid(row["id"]) in owned]
        else:
            await execute(session, claim_sql, params)
    # Commit lease BEFORE network HTTP I/O
    await session.commit()

    sent = 0
    receipted = 0
    acked = 0
    requeued = 0
    quarantined = 0

    batches, oversized = _pack_bounded_batches(claimed)
    for ov in oversized:
        changed = await fetch_one(
            session,
            """
            UPDATE replication_outbox
            SET state = 'QUARANTINED', error_code = 'PAYLOAD_TOO_LARGE',
                error_message = 'Single event exceeded replication payload or batch limit.',
                lease_token = NULL, lease_until = NULL, updated_at = :now
            WHERE id = :id AND lease_token = :ltok AND state = 'IN_FLIGHT'
            RETURNING id
            """,
            {"id": ov["id"], "ltok": lease_token, "now": utcnow()},
        )
        if changed is not None:
            await _decrement_pending_bytes(session, ptid, [changed["id"]])
            quarantined += 1
    if oversized:
        await session.commit()

    for chunk in batches:
        batch_id = str(uuid4())
        wire_events = [c["wire"] for c in chunk]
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
            if code == 200:
                results = _validate_batch_ack(batch_id, chunk, resp)
            elif code not in {401, 403}:
                raise AppError(code, f"HTTP_{code}", "Center did not acknowledge the replication batch.")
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
                    WHERE id = :id AND lease_token = :ltok AND state = 'IN_FLIGHT'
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
                    WHERE id = :id AND lease_token = :ltok AND state = 'IN_FLIGHT'
                    """,
                    {"id": row["id"], "ltok": lease_token, "next_at": utcnow() + timedelta(seconds=60), "now": utcnow()},
                )
                requeued += 1
            await session.commit()
            break

        await _sync_tx(session)
        sent += len(chunk)
        ts_now = utcnow()
        applied: list[dict[str, Any]] = []
        done_ids: list[Any] = []
        receipt_ids = set()
        for row, res in results:
            st = res["status"].upper()
            if st in _APPLIED_ACKS:
                changed = await fetch_one(
                    session,
                    """
                    UPDATE replication_outbox
                    SET state = 'ACKED', receipt_at = COALESCE(receipt_at, :now), applied_at = :now,
                        lease_token = NULL, lease_until = NULL, error_code = NULL, updated_at = :now
                    WHERE id = :id AND lease_token = :ltok AND state = 'IN_FLIGHT'
                    RETURNING stream_kind, stream_generation, source_epoch, seq
                    """,
                    {"id": row["id"], "ltok": lease_token, "now": ts_now},
                )
                if changed is not None:
                    applied.append(changed)
                    done_ids.append(row["id"])
                    acked += 1
            elif st in _RECEIPT_ACKS:
                if _is_postgres(session):
                    receipt_ids.add(row["id"])
                    continue
                await execute(
                    session,
                    """
                    UPDATE replication_outbox
                    SET state = 'RECEIPTED', receipt_at = COALESCE(receipt_at, :now),
                        lease_token = NULL, lease_until = NULL, error_code = NULL, updated_at = :now
                    WHERE id = :id AND lease_token = :ltok AND state = 'IN_FLIGHT'
                    """,
                    {"id": row["id"], "ltok": lease_token, "now": ts_now},
                )
                receipted += 1
            elif st in _QUARANTINE_ACKS:
                changed = await fetch_one(
                    session,
                    """
                    UPDATE replication_outbox
                    SET state = 'QUARANTINED', error_code = :ecode, error_message = :emsg,
                        lease_token = NULL, lease_until = NULL, updated_at = :now
                    WHERE id = :id AND lease_token = :ltok AND state = 'IN_FLIGHT'
                    RETURNING id
                    """,
                    {"id": row["id"], "ltok": lease_token, "ecode": st, "emsg": str(res.get("reason") or ""), "now": ts_now},
                )
                if changed is not None:
                    done_ids.append(changed["id"])
                    quarantined += 1
            elif st in _FENCED_ACKS:
                changed = await fetch_one(
                    session,
                    """
                    UPDATE replication_outbox
                    SET state = 'FENCED', error_code = :ecode, lease_token = NULL, lease_until = NULL, updated_at = :now
                    WHERE id = :id AND lease_token = :ltok AND state = 'IN_FLIGHT'
                    RETURNING id
                    """,
                    {"id": row["id"], "ltok": lease_token, "ecode": st, "now": ts_now},
                )
                if changed is not None:
                    done_ids.append(changed["id"])
        if receipt_ids:
            received = await fetch_all(session, """UPDATE replication_outbox
                SET state='RECEIPTED', receipt_at=COALESCE(receipt_at,:now), lease_token=NULL,
                    lease_until=NULL,error_code=NULL,updated_at=:now
                WHERE id=ANY(CAST(:ids AS uuid[])) AND tenant_id=:tid AND peer_trust_id=:ptid
                  AND lease_token=:ltok AND state='IN_FLIGHT' RETURNING id""",
                {"ids": list(receipt_ids), "tid": tenant_id, "ptid": ptid, "ltok": lease_token, "now": ts_now})
            receipted += len(received)
        # Match capture lock order: peer byte counter before stream checkpoints.
        await _decrement_pending_bytes(session, ptid, done_ids)
        await _record_edge_applied_checkpoints(
            session, tenant_id=tenant_id, peer_installation_id=as_uuid(trust["peer_installation_id"]),
            peer_trust_id=ptid, acked_rows=applied, now=ts_now,
        )
        await session.commit()

    if poll_acks:
        acked += await _poll_edge_receipts(session, trust, tenant_id, ptid, token)
    return {"sent": sent, "receipted": receipted, "acked": acked, "requeued": requeued, "quarantined": quarantined}


async def run_edge_ack_cycle(session: AsyncSession) -> int:
    profile = await get_profile(session)
    if profile is None or str(profile["role"]).upper() != "EDGE":
        return 0
    trust = await fetch_one(session, "SELECT * FROM peer_trust WHERE direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE','ROTATING') LIMIT 1", {})
    if trust is None or trust.get("sync_paused") or trust.get("security_suspended"):
        return 0
    token = decrypt_secret(get_settings().data_key, bytes(trust["encrypted_token"]))
    return await _poll_edge_receipts(session, trust, as_uuid(trust["tenant_id"]), as_uuid(trust["id"]), token)


async def _poll_edge_receipts(session: AsyncSession, trust: dict[str, Any], tenant_id: UUID, ptid: UUID, token: str) -> int:
    # 3. Poll final APPLIED ACKs for any RECEIPTED rows
    acked = 0
    if _is_postgres(session):
        # Bound each stream's lookup by the existing peer/stream/sequence index.
        # Reserve capacity for the newest receipts so a metadata wait cannot block all ACKs.
        params={"tid":tenant_id,"ptid":ptid,"kinds":sorted(ALL_STREAMS)}
        windows=[]
        for direction in ("ASC","DESC"):
            window=await fetch_all(session,f"""SELECT candidate.* FROM unnest(CAST(:kinds AS text[])) AS k(kind)
                CROSS JOIN LATERAL (SELECT id,stream_kind,stream_generation,seq,event_key FROM replication_outbox
                    WHERE tenant_id=:tid AND peer_trust_id=:ptid AND state='RECEIPTED' AND stream_kind=k.kind
                    ORDER BY seq {direction} LIMIT 375) AS candidate""",params)
            groups={kind:[] for kind in params["kinds"]}
            for row in window:
                groups[row["stream_kind"]].append(row)
            window=[group[i] for i in range(max(map(len,groups.values()),default=0)) for group in groups.values() if i<len(group)]
            windows.extend(window[:375])
        receipted_rows=list({row["id"]:row for row in windows}.values())
    else:
        receipted_rows = await fetch_all(
            session,
            """
            SELECT id, stream_kind, stream_generation, seq, event_key FROM replication_outbox
            WHERE tenant_id = :tid AND peer_trust_id = :ptid AND state = 'RECEIPTED'
            ORDER BY seq ASC
            LIMIT 750
            """,
            {"tid": tenant_id, "ptid": ptid},
        )
    await session.commit()  # release the read transaction before HTTPS
    # Drain receipts in bounded URLs; one cycle may send 600 records, so ACK capacity
    # must not be artificially limited to 250. Keep the protocol-v1 delimiter format.
    ack_chunks = []
    chunk = []
    size = 0
    for row in receipted_rows:
        key = quote(f"{row['stream_kind']}|{row['event_key']}", safe="|:")
        if chunk and (size + len(key) + 1 > 7000 or len(chunk) >= 500):
            ack_chunks.append(chunk)
            chunk, size = [], 0
        chunk.append((row,key))
        size += len(key) + 1
    if chunk:
        ack_chunks.append(chunk)
    for ack_chunk in ack_chunks:
        keys_param = ",".join(key for _,key in ack_chunk)
        ack_rows = [row for row,_ in ack_chunk]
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
                # Protocol v1 omits unknown keys. Only a valid reply for this request
                # can prove a missing receipt. Do not act on malformed or partial data.
                statuses = ack_body.get("statuses") if isinstance(ack_body, dict) else None
                if not isinstance(statuses, list):
                    continue
                expected = {(str(r["stream_kind"]), str(r["event_key"])): r["id"] for r in ack_rows}
                ack_map = {}
                complete = True
                for entry in statuses:
                    if not isinstance(entry, dict) or not isinstance(entry.get("status"), str):
                        complete = False
                        continue
                    key = (str(entry.get("stream_kind")), str(entry.get("event_key")))
                    if key not in expected:
                        complete = False
                        continue
                    if key in ack_map:
                        complete = False
                        if ack_map[key] != entry["status"]:
                            ack_map[key] = None  # contradictory replies cannot advance a checkpoint
                        continue
                    ack_map[key] = entry["status"]
                await _sync_tx(session)
                ts_now = utcnow()
                missing = [row_id for key, row_id in expected.items() if key not in ack_map]
                if complete and missing:
                    # Reuse the original identity. This is still pending work, so neither
                    # quota nor checkpoints change. A fresh receipt wins a delayed reply.
                    await execute(
                        session,
                        """UPDATE replication_outbox
                           SET state = 'READY', receipt_at = NULL, next_attempt_at = NULL,
                               error_code = 'CENTER_RECEIPT_MISSING', updated_at = :now
                           WHERE tenant_id = :tid AND peer_trust_id = :ptid AND id = ANY(:ids)
                             AND state = 'RECEIPTED' AND updated_at <= :cutoff""",
                        {"tid": tenant_id, "ptid": ptid, "ids": missing, "now": ts_now,
                         "cutoff": ts_now - timedelta(seconds=MISSING_RECEIPT_GRACE_SECONDS)},
                    )
                done_ids = []
                applied = []
                if _is_postgres(session):
                    ids = list({rr["id"] for rr in ack_rows if ack_map.get((str(rr["stream_kind"]), str(rr["event_key"]))) == "APPLIED"})
                    if ids:
                        changed_rows = await fetch_all(session, """UPDATE replication_outbox
                            SET state='ACKED',applied_at=:now,updated_at=:now
                            WHERE id=ANY(CAST(:ids AS uuid[])) AND tenant_id=:tid AND peer_trust_id=:ptid
                              AND state='RECEIPTED' RETURNING id,stream_kind,stream_generation,source_epoch,seq""",
                            {"ids":ids,"tid":tenant_id,"ptid":ptid,"now":ts_now})
                        applied.extend(changed_rows)
                        done_ids.extend(r["id"] for r in changed_rows)
                        acked += len(changed_rows)
                for rr in ack_rows:
                    dst = ack_map.get((str(rr["stream_kind"]), str(rr["event_key"])))
                    if dst == "APPLIED":
                        if _is_postgres(session):
                            continue
                        changed = await fetch_one(
                            session,
                            """UPDATE replication_outbox SET state = 'ACKED', applied_at = :now, updated_at = :now
                            WHERE id = :id AND state = 'RECEIPTED'
                            RETURNING stream_kind, stream_generation, source_epoch, seq""",
                            {"id": rr["id"], "now": ts_now},
                        )
                        if changed is not None:
                            applied.append(changed)
                            acked += 1
                            done_ids.append(rr["id"])
                    elif dst in {"QUARANTINED", "FENCED", "POLICY_EXCLUDED"}:
                        changed = await fetch_one(
                            session,
                            """UPDATE replication_outbox SET state = :dst, error_code = :reason, updated_at = :now
                            WHERE id = :id AND tenant_id=:tid AND peer_trust_id=:ptid
                              AND state = 'RECEIPTED' RETURNING id""",
                            {"id": rr["id"], "tid": tenant_id, "ptid": ptid,
                             "dst": "FENCED" if dst == "POLICY_EXCLUDED" else dst,
                             "reason": dst, "now": ts_now},
                        )
                        if changed is not None:
                            done_ids.append(rr["id"])
                # Match capture lock order: peer byte counter before stream checkpoints.
                await _decrement_pending_bytes(session, ptid, done_ids)
                await _record_edge_applied_checkpoints(
                    session, tenant_id=tenant_id, peer_installation_id=as_uuid(trust["peer_installation_id"]),
                    peer_trust_id=ptid, acked_rows=applied, now=ts_now,
                )
                await session.commit()
        except AppError:
            pass

    return acked


# ---------------------------------------------------------------------------
# Center Durable Inbox & Ack Query
# ---------------------------------------------------------------------------


async def ingest_replication_batch(session: AsyncSession, *, peer: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Center receiver: validate envelope & canonical hash, commit durable `replication_inbox`, return RECEIPT."""
    events = list(body.get("events") or [])
    if len(events) > MAX_BATCH_RECORDS:
        raise AppError(413, "BATCH_TOO_LARGE", f"Maximum {MAX_BATCH_RECORDS} events per batch.")
    if _wire_json_bytes(body) > MAX_BATCH_BYTES:
        raise AppError(413, "BATCH_TOO_LARGE", f"Maximum {MAX_BATCH_BYTES} bytes per batch.")

    tenant_id = peer["tenant_id"]
    oiid = peer["origin_installation_id"]
    otid = peer["origin_tenant_id"]
    now = utcnow()

    pending = []
    results: list[dict[str, Any]] = []
    touched_seqs: dict[tuple[str, UUID], list[int]] = {}

    for ev in events:
        if not isinstance(ev, dict):
            results.append({"status": "REJECTED", "reason": "INVALID_ENVELOPE"})
            continue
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
            protocol = int(payload.get("protocol_version", 1)) if isinstance(payload, dict) else 0
        except Exception:
            results.append({"stream_kind": skind, "stream_generation": sgen_raw, "seq": ev.get("seq"), "event_key": ekey, "status": "REJECTED", "reason": "INVALID_ENVELOPE"})
            continue

        if (
            skind not in ALL_STREAMS
            or src_kind not in {"signal", "model", "storage"}
            or not 0 < seq < 2**63
            or not ekey
            or not 0 < mrev < 2**31
            or not 0 < prev < 2**31
            or not 0 < epoch < 2**63
            or not isinstance(payload, dict)
            or protocol != 1
            or not payload.get("event_time")
        ):
            results.append({"stream_kind": skind, "stream_generation": str(sgen), "seq": seq, "event_key": ekey, "status": "REJECTED", "reason": "INVALID_ENVELOPE"})
            continue

        try:
            _parse_iso_dt(payload["event_time"])
        except Exception:
            results.append({"stream_kind": skind, "stream_generation": str(sgen), "seq": seq, "event_key": ekey, "status": "REJECTED", "reason": "INVALID_TIMESTAMP"})
            continue

        if len(canonical_json(payload).encode("utf-8")) > MAX_RECORD_BYTES:
            results.append({"stream_kind": skind, "stream_generation": str(sgen), "seq": seq, "event_key": ekey, "status": "REJECTED", "reason": "RECORD_TOO_LARGE"})
            continue

        # Recompute canonical hash server-side (EDGE-017)
        server_hash = canonical_hash(payload)
        if not chash or not chash.isascii() or not hmac.compare_digest(server_hash, chash):
            results.append({"stream_kind": skind, "stream_generation": str(sgen), "seq": seq, "event_key": ekey, "status": "REJECTED", "reason": "HASH_MISMATCH"})
            continue

        pending.append((len(results), skind, sgen, seq, ekey, src_kind, src_id, epoch, mrev, prev, payload, server_hash))
        results.append({})

    await _sync_tx(session, lock_key=74200402)
    postgres = _is_postgres(session)
    existing_by_key = {}
    seq_by_key = {}
    if postgres and pending:
        scope = {"tid": tenant_id, "oiid": oiid}
        rows = await fetch_all(session, """
            SELECT i.stream_kind,i.event_key,i.state,i.content_hash,i.seq,
                   i.origin_tenant_id,i.source_kind,i.origin_source_id,i.source_epoch
            FROM replication_inbox i JOIN unnest(CAST(:kinds AS text[]),CAST(:keys AS text[])) k(kind,ek)
              ON i.stream_kind=k.kind AND i.event_key=k.ek
            WHERE i.tenant_id=:tid AND i.origin_installation_id=:oiid
        """, {**scope, "kinds": [r[1] for r in pending], "keys": [r[4] for r in pending]})
        existing_by_key = {(r["stream_kind"], r["event_key"]): r for r in rows}
        rows = await fetch_all(session, """
            SELECT i.stream_kind,i.stream_generation,i.seq,i.event_key
            FROM replication_inbox i JOIN unnest(CAST(:kinds AS text[]),CAST(:generations AS uuid[]),CAST(:seqs AS bigint[])) k(kind,gen,seq)
              ON i.stream_kind=k.kind AND i.stream_generation=k.gen AND i.seq=k.seq
            WHERE i.tenant_id=:tid AND i.origin_installation_id=:oiid
        """, {**scope, "kinds": [r[1] for r in pending], "generations": [r[2] for r in pending], "seqs": [r[3] for r in pending]})
        seq_by_key = {(r["stream_kind"], as_uuid(r["stream_generation"]), r["seq"]): r for r in rows}
    inserts = []
    insert_sql = """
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
        """
    for position, skind, sgen, seq, ekey, src_kind, src_id, epoch, mrev, prev, payload, server_hash in pending:
        # Ensure seq conflict with DIFFERENT event is flagged explicitly
        seq_clash = seq_by_key.get((skind, sgen, seq)) if postgres else await fetch_one(
            session,
            """
            SELECT event_key FROM replication_inbox
            WHERE tenant_id = :tid AND origin_installation_id = :oiid AND stream_kind = :skind
              AND stream_generation = :sgen AND seq = :seq
            """,
            {"tid": tenant_id, "oiid": oiid, "skind": skind, "sgen": sgen, "seq": seq},
        )
        if seq_clash is not None and str(seq_clash["event_key"]) != ekey:
            results[position] = {
                "stream_kind": skind,
                "stream_generation": str(sgen),
                "seq": seq,
                "event_key": ekey,
                "status": "IDENTITY_CONFLICT",
                "reason": "Stream sequence already occupied by a different event_key.",
            }
            continue

        existing = existing_by_key.get((skind, ekey)) if postgres else await fetch_one(
            session, """SELECT state, content_hash, seq, origin_tenant_id, source_kind, origin_source_id, source_epoch
            FROM replication_inbox
            WHERE tenant_id = :tid AND origin_installation_id = :oiid AND stream_kind = :skind AND event_key = :ek""",
            {"tid": tenant_id, "oiid": oiid, "skind": skind, "ek": ekey},
        )
        if existing is not None:
            # A matching payload alone cannot acknowledge another source.
            # Older payloads may not encode the source or epoch themselves.
            if (
                not hmac.compare_digest(str(existing["content_hash"]), server_hash)
                or existing["origin_tenant_id"] != otid or existing["origin_source_id"] != src_id
                or existing["source_kind"] != src_kind or existing["source_epoch"] != epoch
            ):
                results[position] = {
                    "stream_kind": skind,
                    "stream_generation": str(sgen),
                    "seq": seq,
                    "event_key": ekey,
                    "status": "IDENTITY_CONFLICT",
                    "reason": "Semantic identity already received with different source, epoch or payload.",
                }
                continue
            cur_st = str(existing["state"])
            if cur_st == "APPLIED":
                ret_st = "DUPLICATE_APPLIED"
            elif cur_st in {"POLICY_EXCLUDED", "QUARANTINED", "FENCED", "WAITING_METADATA"}:
                ret_st = cur_st
            else:
                ret_st = "DUPLICATE_RECEIVED"
            results[position] = {"stream_kind": skind, "stream_generation": str(sgen), "seq": seq, "event_key": ekey, "status": ret_st}
            continue

        params = {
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
        }
        if postgres:
            inserts.append(params)
            existing_by_key[(skind, ekey)] = {
                "content_hash": server_hash, "state": "RECEIVED", "origin_tenant_id": otid,
                "origin_source_id": src_id, "source_kind": src_kind, "source_epoch": epoch,
            }
            seq_by_key[(skind, sgen, seq)] = {"event_key": ekey}
        else:
            await execute(session, insert_sql, params)
        touched_seqs.setdefault((skind, sgen), []).append(seq)
        results[position] = {"stream_kind": skind, "stream_generation": str(sgen), "seq": seq, "event_key": ekey, "status": "RECEIVED"}
    if inserts:
        await session.execute(text(insert_sql), inserts)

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
    if _is_postgres(session):
        pairs = pairs[:500]
        rows = await fetch_all(session, """SELECT i.stream_kind, i.event_key, i.state, i.reason_code
            FROM unnest(CAST(:kinds AS text[]), CAST(:keys AS text[])) AS k(kind,event_key)
            JOIN replication_inbox i ON i.tenant_id=:tid AND i.origin_installation_id=:oiid
              AND i.origin_tenant_id=:otid AND i.stream_kind=k.kind AND i.event_key=k.event_key""",
            {"tid":peer["tenant_id"],"oiid":peer["origin_installation_id"],"otid":peer["origin_tenant_id"],
             "kinds":[k[0] for k in pairs],"keys":[k[1] for k in pairs]})
        return {"statuses":[{"stream_kind":r["stream_kind"],"event_key":r["event_key"],
                              "status":str(r["state"]),"reason_code":r.get("reason_code")} for r in rows]}
    statuses: list[dict[str, Any]] = []
    for skind, ekey in pairs[:500]:
        row = await fetch_one(
            session,
            """
            SELECT state, reason_code FROM replication_inbox
            WHERE tenant_id = :tid AND origin_installation_id = :oiid AND origin_tenant_id = :otid
              AND stream_kind = :skind AND event_key = :ek
            """,
            {"tid": peer["tenant_id"], "oiid": peer["origin_installation_id"], "otid": peer["origin_tenant_id"],
             "skind": skind, "ek": ekey},
        )
        if row is not None:
            statuses.append({"stream_kind": skind, "event_key": ekey, "status": str(row["state"]), "reason_code": row.get("reason_code")})
    return {"statuses": statuses}


# ---------------------------------------------------------------------------
# Center Materializer (Inbox -> PG Replica Latest / PG+TD History -> APPLIED)
# ---------------------------------------------------------------------------


async def _record_replica_model_snapshot(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    mapped_id: UUID,
    origin_installation_id: UUID,
    payload: dict[str, Any],
    epoch: int,
) -> int:
    """Write a replicated Data Model snapshot into its Central managed-recording targets (EDGE-026).

    Mirrors the signal hook: live ``model_snapshot`` only, never ``model_recorded`` replay, and only
    while the Edge is ONLINE. Recording targets are loaded by mapped Center model id, so a binding
    created against a replicated model keeps its replica identity end to end.
    """
    from factorix.modules import storage_model_recorder as SMR

    body = payload.get("value")
    if not isinstance(body, dict):
        return 0
    edge_row = await fetch_one(
        session,
        """
        SELECT fi.link_status
        FROM replica_identity_map m
        JOIN fleet_installations fi
          ON fi.tenant_id = m.tenant_id AND fi.origin_installation_id = m.origin_installation_id
        WHERE m.tenant_id = :tid AND m.center_id = :msid AND m.origin_installation_id = :oiid
        """,
        {"tid": tenant_id, "msid": mapped_id, "oiid": origin_installation_id},
    )
    if edge_row is None or str(edge_row.get("link_status") or "").upper() != "ONLINE":
        return 0
    targets = await SMR.load_targets(session, tenant_id)
    model_targets = targets.get(str(mapped_id)) or []
    if not model_targets:
        return 0
    quality = str(payload.get("quality") or "GOOD").upper()
    reason = payload.get("quality_reason")
    source_time = _parse_iso_dt(payload["source_time"]) if payload.get("source_time") else None
    paths = {b.path for target in model_targets for b in target.bindings if b.model_id == str(mapped_id)}
    result = SMR.ModelResult(
        model_id=str(mapped_id),
        model_revision=int(payload.get("model_version") or 1),
        sampled_at=_parse_iso_dt(payload["event_time"]) if payload.get("event_time") else utcnow(),
        body=body,
        field_quality={path: (quality, str(reason) if reason else None) for path in paths},
        field_source_ts=({path: source_time for path in paths} if source_time is not None else {}),
    )
    return await SMR.capture_model_results(session, tenant_id, [result], epoch=epoch)


async def _reload_peer_inbox_rows(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    origin_installation_id: UUID,
    row_ids: list[Any],
    now: datetime,
) -> list[dict[str, Any]]:
    """Bounded re-read of this peer's selected inbox rows after acquiring its per-peer advisory lock."""
    id_predicate = "id = ANY(CAST(:ids AS uuid[]))" if _is_postgres(session) else "id = ANY(:ids)"
    lock_clause = " FOR UPDATE" if _is_postgres(session) else ""
    return await fetch_all(
        session,
        f"""
        SELECT * FROM replication_inbox
        WHERE tenant_id = :tid AND origin_installation_id = :oiid
          AND {id_predicate}
          AND (state = 'RECEIVED' OR (state = 'WAITING_METADATA' AND (retry_after IS NULL OR retry_after <= :now)))
        ORDER BY received_at ASC, seq ASC
        LIMIT 1000{lock_clause}
        """,
        {"tid": tenant_id, "oiid": origin_installation_id, "ids": row_ids, "now": now},
    )


async def _mark_inbox_excluded(session: AsyncSession, ids: list[Any], *, state: str, reason: str) -> None:
    unique_ids = list(dict.fromkeys(ids))
    if not unique_ids:
        return
    if _is_postgres(session):
        await execute(
            session,
            f"""UPDATE replication_inbox
            SET state='{state}', reason_code='{reason}', applied_at=NULL
            WHERE id=ANY(CAST(:ids AS uuid[]))""",
            {"ids": unique_ids},
        )
    else:
        for inbox_id in unique_ids:
            await execute(
                session,
                f"""UPDATE replication_inbox
                SET state='{state}', reason_code='{reason}', applied_at=NULL
                WHERE id = :id""",
                {"id": inbox_id},
            )


async def _write_history_batch(
    session: AsyncSession, items: list[dict[str, Any]], *, now: datetime, td_applied: bool
) -> None:
    """Publish only confirmed records, their coverage and inbox state in one transaction.

    Keep the peer row lock short during catch-up. Pipeline history inserts, merge
    bounds per source and acknowledge exactly the successful inbox IDs together.
    """
    records = []
    coverage: dict[tuple[UUID, UUID], dict[str, Any]] = {}
    for item in items:
        r = item["row"]
        records.append(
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
                "qreason": (str(item["quality_reason"])[:128] if item.get("quality_reason") else None),
                "isnull": item.get("is_null"),
                "chash": r["content_hash"],
                "now": now,
            }
        )
        key = (item["tid"], item["mapped_id"])
        bounds = coverage.setdefault(key, {
            "tid": item["tid"], "msid": item["mapped_id"], "prev": item["policy_revision"],
            "hmodes": canonical_json([item["skind"]]), "start": item["et"], "end": item["et"], "now": now,
        })
        bounds["start"] = min(bounds["start"], item["et"])
        bounds["end"] = max(bounds["end"], item["et"])
        bounds["prev"] = max(bounds["prev"], item["policy_revision"])

    history_sql = """
    INSERT INTO replica_history_records (
        tenant_id, mapped_source_id, origin_installation_id, origin_epoch,
        stream_kind, event_key, event_time, source_time, value_type, value_json,
        unit, source_quality, quality_reason, is_null, content_hash, applied_at
    )
    VALUES (
        :tid, :msid, :oiid, :epoch,
        :skind, :ek, :et, :st, :vt, CAST(:vj AS jsonb),
        :unit, :qual, :qreason, :isnull, :chash, :now
    )
    ON CONFLICT (tenant_id, mapped_source_id, stream_kind, event_key) DO NOTHING
    """
    coverage_sql = """
    INSERT INTO replica_source_capabilities (
        tenant_id, mapped_source_id, policy_revision, effective_mode, history_modes_json,
        fidelity, coverage_start, coverage_end, replicated_from, replicated_to, updated_at
    )
    VALUES (:tid, :msid, :prev, 'FULL_HISTORY', CAST(:hmodes AS jsonb), 'operational_full', :start, :end, :start, :end, :now)
    ON CONFLICT (tenant_id, mapped_source_id) DO UPDATE SET
        policy_revision = GREATEST(replica_source_capabilities.policy_revision, EXCLUDED.policy_revision),
        effective_mode = CASE WHEN replica_source_capabilities.policy_revision > EXCLUDED.policy_revision
                              THEN replica_source_capabilities.effective_mode ELSE 'FULL_HISTORY' END,
        fidelity = EXCLUDED.fidelity,
        coverage_start = LEAST(COALESCE(replica_source_capabilities.coverage_start, EXCLUDED.coverage_start), EXCLUDED.coverage_start),
        coverage_end = GREATEST(COALESCE(replica_source_capabilities.coverage_end, EXCLUDED.coverage_end), EXCLUDED.coverage_end),
        replicated_from = LEAST(COALESCE(replica_source_capabilities.replicated_from, EXCLUDED.replicated_from), EXCLUDED.replicated_from),
        replicated_to = GREATEST(COALESCE(replica_source_capabilities.replicated_to, EXCLUDED.replicated_to), EXCLUDED.replicated_to),
        updated_at = EXCLUDED.updated_at
    """
    postgres = _is_postgres(session)
    for statement, params in ((history_sql, records), (coverage_sql, list(coverage.values()))):
        if postgres and len(params) > 1:
            await session.execute(text(statement), params)
        else:
            for row in params:
                await execute(session, statement, row)

    for item in items:
        if item["skind"] == "model_snapshot":
            await _record_replica_model_snapshot(
                session,
                tenant_id=item["tid"],
                mapped_id=item["mapped_id"],
                origin_installation_id=item["oiid"],
                payload=dict(item["row"].get("payload_json") or {}),
                epoch=int(item["src_epoch"]),
            )

    mark = """UPDATE replication_inbox SET state = 'APPLIED', td_applied = :tda,
              reason_code = NULL, applied_at = :now WHERE """
    ids = [item["row"]["id"] for item in items]
    if postgres and len(ids) > 1:
        await execute(session, mark + "id = ANY(CAST(:ids AS uuid[]))", {"ids": ids, "tda": td_applied, "now": now})
    else:
        for inbox_id in ids:
            await execute(session, mark + "id = :id", {"id": inbox_id, "tda": td_applied, "now": now})


async def _materialize_peer_rows(
    session: AsyncSession, rows: list[dict[str, Any]], *, td_client: Any = None
) -> dict[str, int]:
    """Apply one peer's bounded inbox rows under its held per-peer advisory lock; caller owns commit."""
    now = utcnow()
    batch_scopes = sorted(
        {(as_uuid(r["tenant_id"]), as_uuid(r["origin_installation_id"]), as_uuid(r["origin_tenant_id"])) for r in rows},
        key=lambda scope: (str(scope[0]), str(scope[1]), str(scope[2])),
    )
    initial_bindings = await _resolve_batch_peer_bindings(session, batch_scopes, lock=False)
    authorized_scopes = {scope for scope, binding in initial_bindings.items() if binding is not None}
    unauthorized_ids: list[Any] = [
        r["id"]
        for r in rows
        if (as_uuid(r["tenant_id"]), as_uuid(r["origin_installation_id"]), as_uuid(r["origin_tenant_id"]))
        not in authorized_scopes
    ]
    rows = [
        r
        for r in rows
        if (as_uuid(r["tenant_id"]), as_uuid(r["origin_installation_id"]), as_uuid(r["origin_tenant_id"]))
        in authorized_scopes
    ]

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
    source_meta_cache: dict[tuple[UUID, UUID, UUID, str, UUID], dict[str, Any]] = {}
    mapping_conflict_keys: set[tuple[UUID, UUID, UUID, str, UUID]] = set()
    policy_cache: dict[tuple[UUID, UUID], dict[str, Any] | None] = {}
    resource_cache: dict[tuple[UUID, UUID], dict[UUID, dict[str, Any]] | None] = {}
    pending_history: list[dict[str, Any]] = []
    pending_live_ids: list[tuple[Any, tuple[UUID, UUID, str, UUID], int, tuple[UUID, UUID, UUID]]] = []
    fresh_live_events: list[dict[str, Any]] = []
    latest_cache: dict[tuple[UUID, UUID, str], dict[str, Any] | None] = {}
    latest_writes: list[dict[str, Any]] = []
    capability_writes: list[tuple[tuple[UUID, UUID, UUID], dict[str, Any], tuple[UUID, UUID, str]]] = []
    pending_epoch_fenced: list[tuple[Any, tuple[UUID, UUID, UUID]]] = []
    pending_metadata_waits: list[tuple[Any, int, datetime, tuple[UUID, UUID, UUID], str]] = []

    def defer_metadata(row: dict[str, Any], scope: tuple[UUID, UUID, UUID], reason: str) -> None:
        attempts = int(row.get("wait_attempts") or 0) + 1
        delay_s = min(300, 5 * (2 ** min(attempts, 6)))
        pending_metadata_waits.append((row["id"], attempts, now + timedelta(seconds=delay_s), scope, reason))

    policy_excluded_ids: list[tuple[Any, str]] = []
    quarantine_ids: list[tuple[Any, str]] = []
    row_latest_keys: dict[Any, tuple[UUID, UUID, str]] = {}
    keys: list[tuple[UUID, UUID, UUID, str, UUID]] = list(dict.fromkeys(
        (as_uuid(r["tenant_id"]), as_uuid(r["origin_installation_id"]),
         as_uuid(r["origin_tenant_id"]), str(r["source_kind"]), as_uuid(r["origin_source_id"]))
        for r in rows
    ))
    if keys and _is_postgres(session):
        mapped = await fetch_all(session, """SELECT k.tid,k.oiid,k.otid,k.source_kind,k.oid,m.center_id,
                COALESCE(rs.accessible, rm.accessible) AS accessible,
                COALESCE(rs.status, rm.status) AS status,
                COALESCE(rs.mapped_resource_id, rm.mapped_resource_id) AS mapped_resource_id,
                (rs.center_id IS NOT NULL OR rm.center_id IS NOT NULL) AS project_exists,
                EXISTS (
                    SELECT 1 FROM replica_catalog_changes c
                    WHERE m.center_id IS NOT NULL AND c.tenant_id = m.tenant_id
                      AND c.entity_kind = m.kind AND c.entity_id = m.center_id
                      AND c.operation = 'TOMBSTONE' AND c.payload_json->>'status' = 'DELETED'
                      AND c.payload_json->>'origin_installation_id' = m.origin_installation_id::text
                      AND c.payload_json->>'origin_tenant_id' = m.origin_tenant_id::text
                      AND c.payload_json->>'origin_id' = m.origin_id::text
                ) AS retired
            FROM unnest(CAST(:tids AS uuid[]),CAST(:oiids AS uuid[]),CAST(:otids AS uuid[]),
                CAST(:kinds AS text[]),CAST(:oids AS uuid[])) AS k(tid,oiid,otid,source_kind,oid)
            LEFT JOIN replica_identity_map m ON m.tenant_id=k.tid AND m.origin_installation_id=k.oiid
                AND m.origin_tenant_id=k.otid AND m.kind=k.source_kind AND m.origin_id=k.oid
            LEFT JOIN replica_signals rs ON k.source_kind='signal' AND rs.center_id=m.center_id
                AND rs.tenant_id=m.tenant_id AND rs.origin_installation_id=m.origin_installation_id AND rs.origin_id=m.origin_id
            LEFT JOIN replica_models rm ON k.source_kind='model' AND rm.center_id=m.center_id
                AND rm.tenant_id=m.tenant_id AND rm.origin_installation_id=m.origin_installation_id AND rm.origin_id=m.origin_id""",
            {"tids":[k[0] for k in keys],"oiids":[k[1] for k in keys],"otids":[k[2] for k in keys],
             "kinds":[k[3] for k in keys],"oids":[k[4] for k in keys]})
        for row_map in mapped or []:
            map_key = (as_uuid(row_map["tid"]), as_uuid(row_map["oiid"]), as_uuid(row_map["otid"]),
                       str(row_map["source_kind"]), as_uuid(row_map["oid"]))
            center_id = as_uuid(row_map["center_id"]) if row_map.get("center_id") else None
            id_cache[map_key] = center_id
            source_meta_cache[map_key] = {
                "center_id": center_id,
                "project_exists": bool(row_map.get("project_exists")),
                "accessible": row_map.get("accessible"),
                "status": row_map.get("status"),
                "mapped_resource_id": as_uuid(row_map["mapped_resource_id"]) if row_map.get("mapped_resource_id") else None,
                "retired": bool(row_map.get("retired")),
            }
    elif keys:
        for map_key in keys:
            tid, oiid, otid, src_kind, osrc_id = map_key
            table = "replica_signals" if src_kind == "signal" else "replica_models"
            join_catalog = (
                f"LEFT JOIN {table} r ON r.center_id = m.center_id AND r.tenant_id = m.tenant_id "
                "AND r.origin_installation_id = m.origin_installation_id AND r.origin_id = m.origin_id"
                if src_kind in {"signal", "model"} else ""
            )
            catalog_columns = (
                "r.accessible, r.status, r.mapped_resource_id, (r.center_id IS NOT NULL) AS project_exists, "
                "EXISTS (SELECT 1 FROM replica_catalog_changes c WHERE c.tenant_id = m.tenant_id "
                "AND c.entity_kind = m.kind AND c.entity_id = m.center_id AND c.operation = 'TOMBSTONE' "
                "AND c.payload_json->>'status' = 'DELETED' "
                "AND c.payload_json->>'origin_installation_id' = m.origin_installation_id::text "
                "AND c.payload_json->>'origin_tenant_id' = m.origin_tenant_id::text "
                "AND c.payload_json->>'origin_id' = m.origin_id::text) AS retired"
                if join_catalog else "NULL AS accessible, NULL AS status, NULL AS mapped_resource_id, FALSE AS project_exists, FALSE AS retired"
            )
            row_map = await fetch_one(
                session,
                f"""SELECT m.center_id, {catalog_columns}
                FROM replica_identity_map m {join_catalog}
                WHERE m.tenant_id = :tid AND m.origin_installation_id = :oiid
                  AND m.origin_tenant_id = :otid AND m.kind = :kind AND m.origin_id = :oid
                LIMIT 1""",
                {"tid": tid, "oiid": oiid, "otid": otid, "kind": src_kind, "oid": osrc_id},
            )
            center_id = as_uuid(row_map["center_id"]) if row_map and row_map.get("center_id") else None
            id_cache[map_key] = center_id
            if row_map is not None:
                source_meta_cache[map_key] = {
                    "center_id": center_id,
                    "project_exists": bool(row_map.get("project_exists")),
                    "accessible": row_map.get("accessible"),
                    "status": row_map.get("status"),
                    "mapped_resource_id": as_uuid(row_map["mapped_resource_id"]) if row_map.get("mapped_resource_id") else None,
                    "retired": bool(row_map.get("retired")),
                }
    center_owners: dict[tuple[UUID, UUID], set[tuple[UUID, UUID, UUID, str, UUID]]] = {}
    for map_key, center_id in id_cache.items():
        if center_id is not None:
            center_owners.setdefault((map_key[0], center_id), set()).add(map_key)
    for owners in center_owners.values():
        if len(owners) > 1:
            mapping_conflict_keys.update(owners)
    for tid, oiid in sorted({(key[0], key[1]) for key in keys}):
        policy_row = await fetch_one(
            session,
            "SELECT default_mode, rules_json, origin_installation_id, revision FROM sync_policies "
            "WHERE tenant_id = :tid AND origin_installation_id = :oid"
            + (" FOR SHARE" if _is_postgres(session) else ""),
            {"tid": tid, "oid": oiid},
        )
        policy_cache[(tid, oiid)] = _normalize_policy_row(policy_row)
    if keys and _is_postgres(session):
        latest_keys = list(dict.fromkeys((k[0], mid, k[3]) for k, mid in id_cache.items() if mid is not None))
        if latest_keys:
            latest_rows = await fetch_all(session,"""SELECT k.tid,k.mid,k.rep,l.origin_installation_id,l.origin_tenant_id,
                    l.origin_epoch,l.event_time,l.ordering_key
                FROM unnest(CAST(:tids AS uuid[]),CAST(:mids AS uuid[]),CAST(:reps AS text[])) AS k(tid,mid,rep)
                LEFT JOIN replica_latest l ON l.tenant_id=k.tid AND l.mapped_source_id=k.mid AND l.representation=k.rep""",
                {"tids":[k[0] for k in latest_keys],"mids":[k[1] for k in latest_keys],"reps":[k[2] for k in latest_keys]})
            for row_latest in latest_rows:
                latest_cache[(as_uuid(row_latest["tid"]),as_uuid(row_latest["mid"]),row_latest["rep"])] = (
                    row_latest if row_latest.get("event_time") else None
                )

    async def _load_resources(tid: UUID, oiid: UUID) -> dict[UUID, dict[str, Any]] | None:
        cache_key = (tid, oiid)
        if cache_key in resource_cache:
            return resource_cache[cache_key]
        suffix = " FOR SHARE" if _is_postgres(session) else ""
        rows_res = await fetch_all(
            session,
            f"""SELECT center_id, origin_id, mapped_parent_id, accessible, status
            FROM replica_resources
            WHERE tenant_id = :tid AND origin_installation_id = :oiid
            ORDER BY center_id LIMIT 5001{suffix}""",
            {"tid": tid, "oiid": oiid},
        )
        if len(rows_res or []) > 5000:
            resource_cache[cache_key] = None
        else:
            resource_cache[cache_key] = {as_uuid(res_row["center_id"]): res_row for res_row in (rows_res or [])}
        return resource_cache[cache_key]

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
        map_key = (tid, oiid, otid, src_kind, osrc_id)
        mapped_id = id_cache.get(map_key)
        source_meta = source_meta_cache.get(map_key)
        disposition = source_disposition(
            source_epoch=src_epoch, active_epoch=epoch_cache[ep_key], mapped_id=mapped_id,
            mapping_conflict=map_key in mapping_conflict_keys, source_kind=src_kind, metadata=source_meta,
        )
        if disposition is not None:
            if disposition.action == "FENCED":
                pending_epoch_fenced.append((r["id"], ep_key))
            elif disposition.action == "WAITING_METADATA":
                defer_metadata(r, ep_key, disposition.reason)
            elif disposition.action == "QUARANTINED":
                quarantine_ids.append((r["id"], disposition.reason))
            elif disposition.action == "POLICY_EXCLUDED":
                policy_excluded_ids.append((r["id"], disposition.reason))
            else:
                raise RuntimeError("Source admission cannot bypass the policy check.")
            continue

        # Only eligible mappings may trigger a resource lookup. These reads,
        # the final peer recheck and all state transitions stay under the same lock.
        assert source_meta is not None and mapped_id is not None
        mapped_resource_id = source_meta.get("mapped_resource_id")
        resources = await _load_resources(tid, oiid) if mapped_resource_id is not None else {}
        payload = _json_object(r.get("payload_json") or {})
        if not isinstance(payload, dict):
            payload = {}
        binding = initial_bindings.get(ep_key)
        decision = policy_disposition(
            mapped_resource_id=mapped_resource_id, resources=resources,
            export_scope=binding.get("export_scope_json") if binding else None,
            policy=policy_cache.get((tid, oiid)), stream_kind=skind, source_kind=src_kind,
            source_id=osrc_id, payload=payload,
        )
        if decision.action != "APPLY":
            policy_excluded_ids.append((r["id"], decision.reason))
            continue

        et = _parse_iso_dt(payload.get("event_time") or now)
        st_time = _parse_iso_dt(payload["source_time"]) if payload.get("source_time") else None
        edge_rt = _parse_iso_dt(payload["edge_received_time"]) if payload.get("edge_received_time") else et
        val_type = str(payload.get("data_type") or "float64")
        unit = payload.get("unit")
        quality = str(payload.get("quality") or "UNKNOWN")
        val = payload.get("value")
        val_json = canonical_json({"v": val})
        ord_key = _replica_order_key(src_epoch, et, seq_val)
        new_order = (int(src_epoch), _as_utc(et), int(seq_val))

        if skind in LIVE_STREAMS or skind in HISTORY_STREAMS:
            latest_key = (tid,mapped_id,src_kind)
            row_latest_keys[r["id"]] = latest_key
            if latest_key in latest_cache:
                existing_latest = latest_cache[latest_key]
            else:
                existing_latest = await fetch_one(
                    session,
                    "SELECT origin_installation_id, origin_tenant_id, origin_epoch, event_time, ordering_key FROM replica_latest "
                    "WHERE tenant_id = :tid AND mapped_source_id = :msid AND representation = :rep",
                    {"tid": tid, "msid": mapped_id, "rep": src_kind},
                )
            if existing_latest is not None and (
                (existing_latest.get("origin_installation_id") is not None
                 and as_uuid(existing_latest["origin_installation_id"]) != oiid)
                or (existing_latest.get("origin_tenant_id") is not None
                    and as_uuid(existing_latest["origin_tenant_id"]) != otid)
            ):
                quarantine_ids.append((r["id"], MAPPING_ORIGIN_CONFLICT))
                continue
            should_update_latest = existing_latest is None or new_order > _replica_order_tuple(
                existing_latest.get("ordering_key"),
                int(existing_latest["origin_epoch"]),
                _parse_iso_dt(existing_latest["event_time"]),
                0,
            )
            if should_update_latest:
                latest_sql = """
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
                        center_received_at = EXCLUDED.center_received_at,
                        center_applied_at = EXCLUDED.center_applied_at,
                        ordering_key = EXCLUDED.ordering_key,
                        updated_at = EXCLUDED.updated_at
                    WHERE replica_latest.origin_installation_id = EXCLUDED.origin_installation_id
                      AND replica_latest.origin_tenant_id = EXCLUDED.origin_tenant_id
                    """
                latest_params = {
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
                    }
                latest_writes.append(latest_params)
                latest_cache[latest_key] = {
                    "origin_installation_id": oiid,
                    "origin_tenant_id": otid,
                    "origin_epoch": src_epoch,
                    "event_time": et,
                    "ordering_key": ord_key,
                }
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
                            "origin_installation_id": oiid,
                            "origin_tenant_id": otid,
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
                    "quality_reason": payload.get("quality_reason"),
                    "is_null": payload.get("is_null"),
                    "policy_revision": int(r["policy_revision"]),
                    "otid": otid,
                    "stream_key": stream_key,
                    "latest_key": latest_key,
                }
            )
        else:
            capability_sql = """
                INSERT INTO replica_source_capabilities (
                    tenant_id, mapped_source_id, policy_revision, effective_mode, history_modes_json,
                    fidelity, updated_at
                )
                VALUES (:tid, :msid, :prev, 'LATEST', '[]'::jsonb, 'latest_only', :now)
                ON CONFLICT (tenant_id, mapped_source_id) DO UPDATE SET
                    policy_revision = GREATEST(replica_source_capabilities.policy_revision, EXCLUDED.policy_revision),
                    updated_at = EXCLUDED.updated_at
                """
            capability_params = {"tid": tid, "msid": mapped_id, "prev": int(r["policy_revision"]), "now": now}
            capability_writes.append(((tid, oiid, otid), capability_params, latest_key))
            pending_live_ids.append((r["id"], stream_key, seq_val, (tid, oiid, otid)))

    # History TDengine writes are a network wait. Run them before acquiring peer row locks
    # so a slow TDengine does not block live_apply.py's peer_trust row lock.
    td_succeeded_inbox_ids: set[str] = set()
    td_perm_failed_ids: dict[str, str] = {}
    if pending_history:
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
                        "quality_reason": item.get("quality_reason"),
                        "is_null": item.get("is_null"),
                        "origin_epoch": item["src_epoch"],
                        "content_hash": item["row"]["content_hash"],
                    }
                )
            for tid, td_items in by_tid.items():
                try:
                    if hasattr(td_client, "write_replica_records"):
                        res = await td_client.write_replica_records(tid, td_items)
                        td_succeeded_inbox_ids.update(res.succeeded_ids)
                        for fail in res.failures:
                            if not fail.retryable:
                                td_perm_failed_ids[str(fail.item_id)] = f"TDENGINE_REJECTED ({fail.code}): {fail.message}"
                            else:
                                td_failed += 1
                    else:
                        # Fallback mock td_client in legacy unit tests
                        for it in td_items:
                            td_succeeded_inbox_ids.add(str(it["inbox_id"]))
                except Exception as exc:
                    logger.exception("Central TDengine write_replica_records failed for tenant %s; keeping inbox RECEIVED for retry", tid)
                    td_failed += len(td_items)
        else:
            # Pure SQLite/PG unit test without TDengine configured
            for item in pending_history:
                td_succeeded_inbox_ids.add(str(item["row"]["id"]))

    # After the remote write, follow Live's fleet -> trust order. Never hold
    # these row locks across TDengine I/O. Scopes are sorted by tenant and origin.
    for tid, oiid in dict.fromkeys((tid, oiid) for tid, oiid, _ in batch_scopes):
        await lock_fleet_for_replica_write(session, tenant_id=tid, origin_installation_id=oiid)
    peer_bindings = await _resolve_batch_peer_bindings(session, batch_scopes, lock=True)
    peer_transports = {
        scope: (binding["live_transport"] if binding else None) for scope, binding in peer_bindings.items()
    }
    authorized_final_scopes = {
        scope for scope in authorized_scopes
        if peer_transports.get(scope) in {LEGACY_LIVE_TRANSPORT, WSS_V1_LIVE_TRANSPORT}
    }
    for inbox_id, scope in pending_epoch_fenced:
        if scope not in authorized_final_scopes:
            unauthorized_ids.append(inbox_id)
            continue
        await execute(
            session,
            "UPDATE replication_inbox SET state = 'FENCED', reason_code = 'EPOCH_FENCED', applied_at = :now WHERE id = :id",
            {"id": inbox_id, "now": now},
        )
        # FENCED is a terminal disposition, never evidence of applied history.
        fenced += 1
    for inbox_id, attempts, retry_after, scope, reason in pending_metadata_waits:
        if scope not in authorized_final_scopes:
            unauthorized_ids.append(inbox_id)
            continue
        await execute(
            session,
            """
            UPDATE replication_inbox
            SET state = 'WAITING_METADATA', reason_code = :reason,
                wait_attempts = :att, retry_after = :ra
            WHERE id = :id
            """,
            {"id": inbox_id, "att": attempts, "ra": retry_after, "reason": reason},
        )
        waiting_meta += 1
    suppressed_scopes = {
        scope for scope in authorized_final_scopes
        if peer_transports.get(scope) == WSS_V1_LIVE_TRANSPORT
    }
    latest_writes = [
        params for params in latest_writes
        if (params["tid"], params["oiid"], params["otid"]) in authorized_final_scopes
        and (params["tid"], params["oiid"], params["otid"]) not in suppressed_scopes
    ]
    fresh_live_events = [
        event for event in fresh_live_events
        if (event["tenant_id"], event["origin_installation_id"], event["origin_tenant_id"]) in authorized_final_scopes
        and (event["tenant_id"], event["origin_installation_id"], event["origin_tenant_id"]) not in suppressed_scopes
    ]
    capability_writes = [
        entry for entry in capability_writes if entry[0] in authorized_final_scopes
    ]
    authorized_history: list[dict[str, Any]] = []
    for item in pending_history:
        if (item["tid"], item["oiid"], item["otid"]) not in authorized_final_scopes:
            unauthorized_ids.append(item["row"]["id"])
        else:
            authorized_history.append(item)
    pending_history = authorized_history

    # Preserve row order and transaction atomicity while avoiding one awaited round trip per record.
    if latest_writes:
        if _is_postgres(session):
            await session.execute(text(latest_sql), latest_writes)
            conflict_rows = await fetch_all(
                session,
                """SELECT k.tid,k.mid,k.rep
                FROM unnest(CAST(:tids AS uuid[]),CAST(:mids AS uuid[]),CAST(:reps AS text[]),
                            CAST(:oiids AS uuid[]),CAST(:otids AS uuid[])) AS k(tid,mid,rep,exp_oiid,exp_otid)
                LEFT JOIN replica_latest l ON l.tenant_id=k.tid AND l.mapped_source_id=k.mid AND l.representation=k.rep
                WHERE l.mapped_source_id IS NULL
                   OR l.origin_installation_id IS DISTINCT FROM k.exp_oiid
                   OR l.origin_tenant_id IS DISTINCT FROM k.exp_otid""",
                {
                    "tids": [p["tid"] for p in latest_writes],
                    "mids": [p["msid"] for p in latest_writes],
                    "reps": [p["rep"] for p in latest_writes],
                    "oiids": [p["oiid"] for p in latest_writes],
                    "otids": [p["otid"] for p in latest_writes],
                },
            )
            conflict_latest_keys = {
                (as_uuid(row_c["tid"]), as_uuid(row_c["mid"]), str(row_c["rep"]))
                for row_c in (conflict_rows or [])
            }
        else:
            for params in latest_writes:
                await execute(session, latest_sql, params)
            conflict_latest_keys = set()
        if conflict_latest_keys:
            conflict_inbox_ids = {
                inbox_id for inbox_id, latest_key in row_latest_keys.items() if latest_key in conflict_latest_keys
            }
            quarantine_ids.extend((inbox_id, MAPPING_ORIGIN_CONFLICT) for inbox_id in conflict_inbox_ids)
            pending_live_ids = [entry for entry in pending_live_ids if entry[0] not in conflict_inbox_ids]
            pending_history = [item for item in pending_history if item["row"]["id"] not in conflict_inbox_ids]
            capability_writes = [entry for entry in capability_writes if entry[2] not in conflict_latest_keys]
            fresh_live_events = [
                event for event in fresh_live_events
                if (event["tenant_id"], event["mapped_source_id"], event["source_kind"]) not in conflict_latest_keys
            ]
    if policy_excluded_ids or quarantine_ids:
        grouped_exclusions: dict[str, list[Any]] = {}
        for inbox_id, reason in [*policy_excluded_ids, *quarantine_ids]:
            grouped_exclusions.setdefault(reason, []).append(inbox_id)
        for reason, inbox_ids in grouped_exclusions.items():
            await _mark_inbox_excluded(
                session,
                inbox_ids,
                state="QUARANTINED" if reason == MAPPING_ORIGIN_CONFLICT else "POLICY_EXCLUDED",
                reason=reason,
            )
    if capability_writes:
        if _is_postgres(session):
            await session.execute(text(capability_sql), [params for _, params, _ in capability_writes])
        else:
            for _, params, _ in capability_writes:
                await execute(session, capability_sql, params)

    normal_live_ids: list[tuple[Any, tuple[UUID, UUID, str, UUID], int]] = []
    suppressed_live_ids: list[Any] = []
    for inbox_id, stream_key, seq_val, scope in pending_live_ids:
        if scope not in authorized_final_scopes:
            unauthorized_ids.append(inbox_id)
        elif scope in suppressed_scopes:
            suppressed_live_ids.append(inbox_id)
        else:
            normal_live_ids.append((inbox_id, stream_key, seq_val))
    if normal_live_ids and _is_postgres(session):
        await execute(session, """UPDATE replication_inbox
            SET state='APPLIED', reason_code=NULL, applied_at=:now
            WHERE id=ANY(CAST(:ids AS uuid[]))""",
            {"ids": [r[0] for r in normal_live_ids], "now": now})
    for inbox_id, stream_key, seq_val in normal_live_ids:
        if not _is_postgres(session):
            await execute(
                session,
                "UPDATE replication_inbox SET state = 'APPLIED', reason_code = NULL, applied_at = :now WHERE id = :id",
                {"id": inbox_id, "now": now},
            )
        applied += 1
        touched_seqs.setdefault(stream_key, []).append(seq_val)
        touched_edges.add((stream_key[0], stream_key[1]))
    if suppressed_live_ids:
        if _is_postgres(session):
            await execute(
                session,
                """UPDATE replication_inbox
                SET state='POLICY_EXCLUDED', reason_code='LEGACY_LATEST_SUPPRESSED', applied_at=NULL
                WHERE id=ANY(CAST(:ids AS uuid[]))""",
                {"ids": suppressed_live_ids},
            )
        else:
            for inbox_id in suppressed_live_ids:
                await execute(
                    session,
                    """UPDATE replication_inbox
                    SET state='POLICY_EXCLUDED', reason_code='LEGACY_LATEST_SUPPRESSED', applied_at=NULL
                    WHERE id = :id""",
                    {"id": inbox_id},
                )
    if unauthorized_ids:
        unauthorized_ids = list(dict.fromkeys(unauthorized_ids))
        if _is_postgres(session):
            await execute(
                session,
                f"""UPDATE replication_inbox
                SET state='POLICY_EXCLUDED', reason_code='{PEER_TRANSPORT_UNAUTHORIZED}', applied_at=NULL
                WHERE id=ANY(CAST(:ids AS uuid[]))""",
                {"ids": unauthorized_ids},
            )
        else:
            for inbox_id in unauthorized_ids:
                await execute(
                    session,
                    f"""UPDATE replication_inbox
                    SET state='POLICY_EXCLUDED', reason_code='{PEER_TRANSPORT_UNAUTHORIZED}', applied_at=NULL
                    WHERE id = :id""",
                    {"id": inbox_id},
                )

    # Only confirmed writes may advance the checkpoint. Retryable failures remain pending.
    confirmed = []
    for item in pending_history:
        inbox_id = item["row"]["id"]
        failure = td_perm_failed_ids.get(str(inbox_id))
        if failure:
            await execute(
                session,
                "UPDATE replication_inbox SET state = 'QUARANTINED', reason_code = :rc, applied_at = :now WHERE id = :id",
                {"id": inbox_id, "rc": failure[:120], "now": now},
            )
        elif str(inbox_id) in td_succeeded_inbox_ids:
            confirmed.append(item)
    last_history = {}
    if confirmed:
        await _write_history_batch(session, confirmed, now=now, td_applied=td_client is not None)
        applied += len(confirmed)
        for item in confirmed:
            touched_seqs.setdefault(item["stream_key"], []).append(item["seq"])
            touched_edges.add((item["tid"], item["oiid"]))
            # All confirmed rows share one apply timestamp. Keep a single
            # witness per Edge, not an entry for every signal or history row.
            last_history[(item["tid"], item["oiid"])] = item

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
        witness = last_history.get((tid, oiid))
        ref = canonical_json({
            "id": str(witness["row"]["id"]),
            "generation": str(witness["sgen"]),
            "mapped": str(witness["mapped_id"]),
        }) if witness else None
        await execute(
            session,
            """
            UPDATE fleet_installations
            SET last_successful_sync_at = CASE WHEN desired_paused THEN last_successful_sync_at ELSE :now END,
                sync_state = CASE WHEN desired_paused THEN sync_state ELSE 'UP_TO_DATE' END,
                health_summary_json = CASE WHEN origin_tenant_id=CAST(:otid AS uuid)
                    THEN jsonb_set(health_summary_json,'{_center_history}',CAST(:ref AS jsonb))
                    ELSE health_summary_json END,
                updated_at = :now
            WHERE tenant_id = :tid AND origin_installation_id = :oiid
              AND (desired_paused = FALSE OR origin_tenant_id=CAST(:otid AS uuid))
            """,
            {"now": now, "tid": tid, "oiid": oiid, "otid": witness["otid"] if witness else None, "ref": ref},
        )

    # Central Managed Recording hook (EDGE-014, R20): ONLY trigger from confirmed live streams when Edge is ONLINE,
    # NEVER from historical backfill/replay streams!
    if fresh_live_events:
        try:
            from factorix.modules.recording_policy import DefaultRecordingPolicyEvaluator

            evaluator = DefaultRecordingPolicyEvaluator()
            active_recording = None
            if _is_postgres(session):
                active_recording = set()
                per_tenant = {}
                for ev in fresh_live_events:
                    if ev["source_kind"] == "signal":
                        per_tenant.setdefault(ev["tenant_id"],set()).add(ev["mapped_source_id"])
                for tid, ids in per_tenant.items():
                    matched = await fetch_all(session,"""SELECT k.id FROM unnest(CAST(:ids AS uuid[])) AS k(id)
                        WHERE EXISTS (SELECT 1 FROM storage_bindings sb WHERE sb.tenant_id=:tid
                            AND sb.status='ACTIVE' AND (sb.signal_id=k.id OR sb.canonical_source_id='sig:'||k.id::text))""",
                        {"tid":tid,"ids":list(ids)})
                    active_recording.update((tid,as_uuid(r["id"])) for r in matched)
            for ev in fresh_live_events:
                if str(ev["source_kind"]) != "signal":
                    continue
                tid = ev["tenant_id"]
                msid = ev["mapped_source_id"]
                if active_recording is not None and (tid,msid) not in active_recording:
                    continue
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

    if fresh_live_events and _is_postgres(session):
        from factorix.application.ingestion.notify import NOTIFY_CHANNEL_STREAM, _latest_ids_payloads

        # v2 notifications carry only committed IDs; the bridge reloads the canonical latest
        # values after transaction commit. Never announce denied or retired mirror definitions.
        changed_by_tenant: dict[UUID, set[UUID]] = {}
        for ev in fresh_live_events:
            if ev["source_kind"] == "signal":
                changed_by_tenant.setdefault(ev["tenant_id"], set()).add(ev["mapped_source_id"])
        for tid, changed_ids in changed_by_tenant.items():
            visible = await fetch_all(session, """
                SELECT rs.center_id FROM replica_signals rs JOIN fleet_installations fi
                  ON fi.tenant_id=rs.tenant_id AND fi.origin_installation_id=rs.origin_installation_id
                WHERE rs.tenant_id=:tid AND rs.center_id=ANY(CAST(:ids AS uuid[]))
                  AND rs.accessible=TRUE AND rs.status='ACTIVE' AND fi.enrollment_state <> 'REVOKED'
                """, {"tid":tid,"ids":list(changed_ids)})
            payloads = _latest_ids_payloads(tid, sorted(str(r["center_id"]) for r in visible), [], None, replica=True)
            if payloads:
                await execute(session, "SELECT pg_notify(:channel, payload) FROM unnest(CAST(:payloads AS text[])) AS chunks(payload)",
                              {"channel":NOTIFY_CHANNEL_STREAM,"payloads":payloads})

    return {"applied": applied, "waiting_metadata": waiting_meta, "fenced": fenced, "td_failed": td_failed}


async def run_center_materializer_cycle(session: AsyncSession, *, td_client: Any = None) -> dict[str, int]:
    """Process durable inbox peers one per independent transaction with bounded re-read and per-peer locking."""
    profile = await get_profile(session)
    if profile is None or str(profile["role"]).upper() != "CENTER":
        return {"applied": 0, "waiting_metadata": 0, "fenced": 0, "td_failed": 0}

    now = utcnow()
    # Only route keys cross the wire before the per-peer lock. Rank within
    # each queue and interleave peers so an older backlog cannot fill a cycle.
    rows = await fetch_all(
        session,
        """
        WITH ranked AS (
            SELECT id, tenant_id, origin_installation_id, state, received_at, seq, retry_after,
                   ROW_NUMBER() OVER (
                       PARTITION BY state, tenant_id, origin_installation_id
                       ORDER BY CASE WHEN state = 'WAITING_METADATA' THEN retry_after END NULLS FIRST,
                                received_at, seq, id
                   ) AS rn
            FROM replication_inbox
            WHERE state = 'RECEIVED'
               OR (state = 'WAITING_METADATA' AND (retry_after IS NULL OR retry_after <= :now))
        ), received AS (
            SELECT id, tenant_id, origin_installation_id FROM ranked
            WHERE state = 'RECEIVED' AND rn <= 500
            ORDER BY rn, received_at, seq, id LIMIT 1000
        ), waiting AS (
            SELECT id, tenant_id, origin_installation_id FROM ranked
            WHERE state = 'WAITING_METADATA'
            ORDER BY rn, retry_after NULLS FIRST, received_at, seq, id LIMIT 100
        )
        SELECT id, tenant_id, origin_installation_id FROM received
        UNION ALL
        SELECT id, tenant_id, origin_installation_id FROM waiting
        """,
        {"now": now},
    )
    if not rows:
        return {"applied": 0, "waiting_metadata": 0, "fenced": 0, "td_failed": 0}
    peer_rows_by_key: dict[tuple[UUID, UUID], list[Any]] = {}
    for r in rows:
        key = (as_uuid(r["tenant_id"]), as_uuid(r["origin_installation_id"]))
        peer_rows_by_key.setdefault(key, []).append(r["id"])
    totals = {"applied": 0, "waiting_metadata": 0, "fenced": 0, "td_failed": 0}
    for (tenant_id, origin_installation_id), row_ids in peer_rows_by_key.items():
        # One peer per independent transaction: permission mutations for this peer wait here,
        # while other peers, Live frames, and heartbeats remain independent.
        await lock_replica_peer(session, tenant_id=tenant_id, origin_installation_id=origin_installation_id)
        await _sync_tx(session)
        peer_now = utcnow()
        peer_rows = await _reload_peer_inbox_rows(
            session,
            tenant_id=tenant_id,
            origin_installation_id=origin_installation_id,
            row_ids=row_ids,
            now=peer_now,
        )
        if peer_rows:
            result = await _materialize_peer_rows(session, peer_rows, td_client=td_client)
            for key in totals:
                totals[key] += result[key]
        await session.commit()
    return totals


# ---------------------------------------------------------------------------
# Epoch Transitions, Backfill Jobs, Progress & Quarantine
# ---------------------------------------------------------------------------


async def handle_epoch_transition(session: AsyncSession, *, peer: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Advance origin epoch on Center for this Edge ONLY, fencing stale latest rows."""
    new_epoch = body.get("new_epoch")
    if type(new_epoch) is not int or not 0 < new_epoch < 2**63:
        raise AppError(422, "INVALID_EPOCH", "A positive origin epoch is required.")
    cutoff_raw = body.get("cutoff_at")
    try:
        cutoff = _as_utc(_parse_iso_dt(cutoff_raw)) if cutoff_raw is not None else utcnow()
    except (TypeError, ValueError, OverflowError):
        raise AppError(422, "INVALID_EPOCH_CUTOFF", "Invalid origin epoch cutoff.") from None
    reason = str(body.get("reason") or "EDGE_RESET")
    tid = peer["tenant_id"]
    oiid = peer["origin_installation_id"]
    otid = peer["origin_tenant_id"]

    await lock_replica_peer(session, tenant_id=tid, origin_installation_id=oiid)
    await _sync_tx(session, lock_key=74200404)
    now = utcnow()
    params = {"tid": tid, "oiid": oiid, "otid": otid, "ep": new_epoch, "cut": cutoff, "reason": reason, "now": now}
    advanced = await fetch_one(
        session,
        """
        INSERT INTO replica_origin_epochs (tenant_id, origin_installation_id, origin_tenant_id, current_epoch, cutoff_at, transition_reason, updated_at)
        VALUES (:tid, :oiid, :otid, :ep, :cut, :reason, :now)
        ON CONFLICT (tenant_id, origin_installation_id, origin_tenant_id) DO UPDATE SET
            current_epoch = EXCLUDED.current_epoch,
            cutoff_at = EXCLUDED.cutoff_at,
            transition_reason = EXCLUDED.transition_reason,
            updated_at = EXCLUDED.updated_at
        WHERE replica_origin_epochs.current_epoch < EXCLUDED.current_epoch
        RETURNING current_epoch
        """,
        params,
    )
    if advanced is None:
        # The conditional UPSERT locks the conflicting row even on a no-op.
        # A new statement sees the winner under READ COMMITTED.
        current = await fetch_one(
            session,
            """SELECT current_epoch FROM replica_origin_epochs
               WHERE tenant_id = :tid AND origin_installation_id = :oiid AND origin_tenant_id = :otid""",
            params,
        )
        if not current:
            raise AppError(409, "EPOCH_CHANGED", "The current origin epoch is unavailable. Retry the transition.")
        return {"status": "FENCED", "origin_installation_id": str(oiid), "current_epoch": int(current["current_epoch"])}
    # Only a strictly newer epoch may invalidate the matching origin's projection.
    await execute(
        session,
        """
        UPDATE replica_latest
        SET source_quality = 'STALE', source_evidence_json = CAST(:evidence AS jsonb), updated_at = :now
        WHERE tenant_id = :tid AND origin_installation_id = :oiid AND origin_tenant_id = :otid AND origin_epoch < :ep
        """,
        {**params, "evidence": '{"epoch_fenced":true}'},
    )
    return {"status": "FENCED", "origin_installation_id": str(oiid), "current_epoch": new_epoch}


def _backfill_selector(history_mode: str, selector: dict[str, Any] | None) -> dict[str, Any]:
    allowed = {
        "signal_operational": {"signal_ids", "resource_ids"},
        "signal_recorded": {"signal_ids", "resource_ids"},
        "model_snapshot": {"model_ids"},
        "model_recorded": {"model_ids", "model_fields"},
    }
    if history_mode not in allowed or (selector is not None and not isinstance(selector, dict)):
        raise AppError(422, "INVALID_BACKFILL_SELECTOR", "Invalid backfill history representation or selector.")
    normalized: dict[str, Any] = {}
    try:
        for key, values in (selector or {}).items():
            if key not in allowed[history_mode] or not isinstance(values, list) or not values:
                raise ValueError
            if key != "model_fields":
                normalized[key] = sorted({str(UUID(value)) for value in values if isinstance(value, str)})
                if any(not isinstance(value, str) for value in values):
                    raise ValueError
                continue
            fields = set()
            for entry in values:
                if not isinstance(entry, dict) or set(entry) != {"model_id", "field_path"}:
                    raise ValueError
                model_id, path = entry["model_id"], entry["field_path"]
                if not isinstance(model_id, str) or not isinstance(path, str) or not path.strip() or "\x00" in path:
                    raise ValueError
                fields.add((str(UUID(model_id)), path))
            normalized[key] = [{"model_id": mid, "field_path": path} for mid, path in sorted(fields)]
    except ValueError:
        raise AppError(422, "INVALID_BACKFILL_SELECTOR", "Use supported non-empty UUID lists or exact model and field pairs.") from None
    return normalized


def _selector_id_filter(selector: dict[str, Any], key: str, column: str, params: dict[str, Any]) -> str:
    if key not in selector:
        return ""
    params[key] = [UUID(value) for value in selector[key]]
    return f" AND {column} = ANY(:{key})"


def _selector_field_filter(selector: dict[str, Any], model_column: str, path_column: str, params: dict[str, Any]) -> str:
    if "model_fields" not in selector:
        return ""
    params["model_fields"] = canonical_json(selector["model_fields"])
    return f""" AND EXISTS (
        SELECT 1 FROM jsonb_to_recordset(CAST(:model_fields AS jsonb)) AS f(model_id uuid, field_path text)
        WHERE f.model_id = {model_column} AND f.field_path = {path_column}
    )"""


def public_backfill_job(row: dict[str, Any]) -> dict[str, Any]:
    """Worker scheduling state is private to the installation that accepted the request."""
    result = {**row, "id": str(row["id"]), "origin_installation_id": str(row["origin_installation_id"])}
    if "coverage_json" in result:
        result["coverage_json"] = {
            key: value for key, value in (row.get("coverage_json") or {}).items() if not key.startswith("_")
        }
    return result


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
    local_edge: bool = False,
) -> dict[str, Any]:
    if from_ts >= to_ts:
        raise AppError(422, "INVALID_RANGE", "Backfill 'from_ts' must be strictly before 'to_ts'.")
    selector = _backfill_selector(history_mode, selector)
    job_id = uuid4()
    now = utcnow()
    await execute(
        session,
        """
        INSERT INTO replication_backfill_jobs (
            id, tenant_id, origin_installation_id, client_request_id, selector_json,
            history_mode, from_ts, to_ts, status, coverage_json, created_at, updated_at
        )
        VALUES (:id, :tid, :oiid, :crid, CAST(:sel AS jsonb), :hm, :fts, :tts, 'QUEUED', CAST(:coverage AS jsonb), :now, :now)
        ON CONFLICT (tenant_id, client_request_id) DO NOTHING
        """,
        {
            "id": job_id,
            "tid": tenant_id,
            "oiid": origin_installation_id,
            "crid": client_request_id,
            "coverage": canonical_json({"_edge_local": True} if local_edge else {}),
            "sel": canonical_json(selector),
            "hm": history_mode,
            "fts": from_ts,
            "tts": to_ts,
            "now": now,
        },
    )
    # A new READ COMMITTED statement observes the concurrent winner after ON CONFLICT waited.
    row = await fetch_one(
        session,
        "SELECT * FROM replication_backfill_jobs WHERE tenant_id = :tid AND client_request_id = :crid",
        {"tid": tenant_id, "crid": client_request_id},
    )
    if row is None:
        raise AppError(409, "BACKFILL_REQUEST_CONFLICT", "Retry this backfill request.")
    created = as_uuid(row["id"]) == job_id
    if created:
        await audit(
            session, tenant_id=tenant_id, event_type="BACKFILL_CREATED", actor_id=actor_id,
            entity_type="backfill_job", entity_id=job_id, before=None,
            after={"from": from_ts.isoformat(), "to": to_ts.isoformat()}, correlation_id=uuid4().hex,
        )
    elif (
        as_uuid(row["origin_installation_id"]) != origin_installation_id
        or row["history_mode"] != history_mode
        or row["from_ts"] != from_ts
        or row["to_ts"] != to_ts
        or _backfill_selector(history_mode, row["selector_json"]) != selector
    ):
        raise AppError(409, "BACKFILL_REQUEST_CONFLICT", "Request ID already used for a different backfill.")
    return {**public_backfill_job(row), "_created": created}


async def run_backfill_job_on_edge(session: AsyncSession, *, tenant_id: UUID, job_id: UUID, page_limit: int = 500) -> dict[str, Any]:
    """Produce a page of local history into the outbox (EDGE-006).

    COMPLETE means production finished. Only Center's APPLIED acknowledgement
    can advance applied coverage, independently of this job's status.
    """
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
        return public_backfill_job(row)

    job = await fetch_one(
        session,
        "SELECT * FROM replication_backfill_jobs WHERE id = :id AND tenant_id = :tid"
        + (" FOR UPDATE" if _is_postgres(session) else ""),
        {"id": job_id, "tid": tenant_id},
    )
    if job is None:
        raise AppError(404, "NOT_FOUND", "Backfill job not found.")
    if job["status"] not in {"QUEUED", "RUNNING"}:
        return public_backfill_job(job)

    hmode = str(job.get("history_mode") or "signal_operational")
    try:
        sel = _backfill_selector(hmode, job.get("selector_json"))
    except AppError as exc:
        await execute(
            session,
            "UPDATE replication_backfill_jobs SET status = 'FAILED', error_message = :err, updated_at = :now "
            "WHERE id = :id AND tenant_id = :tid AND status IN ('QUEUED', 'RUNNING')",
            {"err": exc.message, "now": utcnow(), "id": job_id, "tid": tenant_id},
        )
        row = await fetch_one(session, "SELECT * FROM replication_backfill_jobs WHERE id = :id AND tenant_id = :tid", {"id": job_id, "tid": tenant_id})
        assert row is not None
        return public_backfill_job(row)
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

    trust = await fetch_one(
        session,
        "SELECT id, export_scope_json, security_suspended, sync_paused FROM peer_trust WHERE tenant_id = :tid AND direction = 'EDGE_TO_CENTER' AND state IN ('ACTIVE', 'ROTATING') LIMIT 1",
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

    if profile and (not trust or trust.get("security_suspended") or trust.get("sync_paused")):
        return public_backfill_job(job)

    ancestors_map = (
        await load_resource_ancestors(session, tenant_id) if needs_resource_ancestors(export_scope, policy) else {}
    )
    coverage = dict(job.get("coverage_json") or {})
    records: list[dict[str, Any]] = []
    positions: list[dict[str, Any]] = []

    def save_position(index: int, ts: int, key: str) -> None:
        positions.append({"source_index": index, "last_ts_us": ts, "last_event_key": key})

    async def changed_sources(rows: list[dict[str, Any]]) -> bool:
        # A positional cursor cannot survive a changed source list or permission boundary.
        fingerprint = canonical_hash({
            "peer": str((trust or {}).get("id") or ""),
            "scope": export_scope, "policy_revision": (policy or {}).get("revision"),
            "epoch": active_epoch,
            "sources": [
                {"source": {k: str(v) for k, v in row.items()},
                 "ancestors": ancestors_map.get(str(row.get("resource_id") or ""), [])}
                for row in rows
            ],
        })
        if coverage.setdefault("_selection", fingerprint) == fingerprint:
            return False
        message = "Source selection or sharing changed. Review the selection and request backfill again."
        await execute(
            session,
            """UPDATE replication_backfill_jobs SET status = 'PARTIAL', error_message = :err, updated_at = :now
               WHERE id = :id AND tenant_id = :tid AND status IN ('QUEUED', 'RUNNING')""",
            {"err": message, "now": utcnow(), "id": job_id, "tid": tenant_id},
        )
        job.update(status="PARTIAL", error_message=message)
        return True

    next_cursor = dict(cursor)
    done = False

    if hmode == "signal_operational":
        q_sql = "SELECT id, resource_id, data_type, unit FROM signal_definitions WHERE tenant_id = :tid AND status <> 'ARCHIVED'"
        q_params: dict[str, Any] = {"tid": tenant_id}
        q_sql += _selector_id_filter(sel, "signal_ids", "id", q_params)
        q_sql += _selector_id_filter(sel, "resource_ids", "resource_id", q_params)
        q_sql += " ORDER BY id ASC"
        sig_rows = await fetch_all(session, q_sql, q_params)
        if await changed_sources(sig_rows):
            return public_backfill_job(job)

        if td_client is not None:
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
                    ts_cond = (
                        f"`ts` >= {start_us} AND (`ts` > {int(last_ts_us)} OR "
                        f"(`ts` = {int(last_ts_us)} AND `event_uid` > {quote_str(last_ek)}))"
                    )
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
                    save_position(src_idx, last_ts_us, last_ek)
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
                WHERE o.tenant_id = :tid AND s.status <> 'ARCHIVED' AND o.event_time >= :fts AND o.event_time < :tts
            """
            params: dict[str, Any] = {"tid": tenant_id, "fts": from_ts, "tts": to_ts, "lim": page_limit + 1}
            if last_ts_us is not None:
                obs_sql += " AND (o.event_time > :last_dt OR (o.event_time = :last_dt AND o.event_uid > :last_ek))"
                params["last_dt"] = to_utc_datetime(int(last_ts_us))
                params["last_ek"] = last_ek
            obs_sql += _selector_id_filter(sel, "signal_ids", "o.signal_id", params)
            obs_sql += _selector_id_filter(sel, "resource_ids", "s.resource_id", params)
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
                save_position(0, last_ts_us, last_ek)
            done = len(rows) <= page_limit
            next_cursor = {"source_index": 0, "last_ts_us": last_ts_us, "last_event_key": last_ek}

    elif hmode == "model_snapshot":
        m_sql = "SELECT id, resource_id, version FROM output_groups WHERE tenant_id = :tid AND status <> 'ARCHIVED'"
        m_params: dict[str, Any] = {"tid": tenant_id}
        m_sql += _selector_id_filter(sel, "model_ids", "id", m_params)
        m_sql += " ORDER BY id ASC"
        m_rows = await fetch_all(session, m_sql, m_params)
        if await changed_sources(m_rows):
            return public_backfill_job(job)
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
                    save_position(src_idx, last_ts_us, "")
                if len(snaps) > rem:
                    break
                src_idx += 1
                last_ts_us = None
            done = src_idx >= len(m_rows)
            next_cursor = {"source_index": src_idx, "last_ts_us": last_ts_us, "last_event_key": ""}
        else:
            done = True

    elif hmode in {"signal_recorded", "model_recorded"}:
        is_signal = hmode == "signal_recorded"
        target_sk = "signal" if is_signal else "model"
        binding_kind = "signal" if is_signal else "model_field"
        b_params: dict[str, Any] = {"tid": tenant_id, "kind": binding_kind}
        b_sql = """
            SELECT COALESCE(b.signal_id, b.model_id) AS source_id, COALESCE(s.resource_id, m.resource_id) AS resource_id,
                   b.physical_db, b.physical_subtable, b.target_column, b.model_field_path AS field_path
            FROM storage_bindings b
            LEFT JOIN signal_definitions s ON s.tenant_id = b.tenant_id AND s.id = b.signal_id
            LEFT JOIN output_groups m ON m.tenant_id = b.tenant_id AND m.id = b.model_id
            WHERE b.tenant_id = :tid AND b.status = 'ACTIVE' AND b.source_kind = :kind
        """
        if is_signal:
            b_sql += " AND s.id IS NOT NULL AND s.status <> 'ARCHIVED'"
            b_sql += _selector_id_filter(sel, "signal_ids", "b.signal_id", b_params)
            b_sql += _selector_id_filter(sel, "resource_ids", "s.resource_id", b_params)
        else:
            b_sql += " AND m.id IS NOT NULL AND m.status <> 'ARCHIVED'"
            b_sql += _selector_id_filter(sel, "model_ids", "b.model_id", b_params)
            b_sql += _selector_field_filter(sel, "b.model_id", "b.model_field_path", b_params)
        filtered_b = await fetch_all(session, b_sql + " ORDER BY b.id ASC", b_params)
        if await changed_sources(filtered_b):
            return public_backfill_job(job)
        if td_client is not None and filtered_b:
            start_sql = ts_iso_literal(from_ts)
            end_sql = ts_iso_literal(to_ts)
            col_cache: dict[tuple[str, str], set[str]] = {}
            while src_idx < len(filtered_b) and len(records) < page_limit:
                br = filtered_b[src_idx]
                fq = quote_fq_table(str(br["physical_db"]), str(br["physical_subtable"]))
                rem = page_limit - len(records)
                tkey = (str(br["physical_db"]), str(br["physical_subtable"]))
                cols = col_cache.get(tkey)
                if cols is None:
                    # One cheap probe per subtable tells us which optional audit columns exist
                    # (EDGE-024): recorded tables written by the managed recorder carry event_key,
                    # quality, data_epoch, source/publish timestamps and is_null; older/simpler
                    # tables may not. Never guess a column into the query.
                    try:
                        probe = await td_client.query_rows(f"SELECT * FROM {fq} LIMIT 1")
                    except TDEngineError as exc:
                        if not _is_missing_td_object(exc):
                            return await retry_read_failure()
                        probe = []
                    except Exception:
                        return await retry_read_failure()
                    cols = set(probe[0].keys()) if probe else set()
                    col_cache[tkey] = cols
                has_key = "event_key" in cols
                # The durable cursor uses UTC microseconds, while the user's
                # database controls the unit of numeric SQL literals.
                if last_ts_us is not None:
                    cursor_sql = ts_iso_literal(to_utc_datetime(int(last_ts_us)))
                if last_ts_us is not None and last_ek and has_key:
                    ts_cond = (
                        f"AND (`ts` > {cursor_sql} OR (`ts` = {cursor_sql} "
                        f"AND `event_key` > {quote_str(last_ek)}))"
                    )
                elif last_ts_us is not None:
                    # Legacy cursor/subtable without event_key: strict `>` keeps the page moving
                    # (rows sharing that exact timestamp are not re-read and cannot stall the job).
                    ts_cond = f"AND `ts` > {cursor_sql}"
                else:
                    ts_cond = ""
                if "data_epoch" in cols:
                    ts_cond += f" AND `data_epoch` >= {int(active_epoch)}"
                order = "`ts` ASC, `event_key` ASC" if has_key else "`ts` ASC"
                try:
                    trows = await td_client.query_rows(
                        f"SELECT * FROM {fq} WHERE `ts` >= {start_sql} {ts_cond} AND `ts` < {end_sql} "
                        f"ORDER BY {order} LIMIT {rem + 1}"
                    )
                except TDEngineError as exc:
                    if not _is_missing_td_object(exc):
                        return await retry_read_failure()
                    trows = []
                except Exception:
                    return await retry_read_failure()
                batch_rows = trows[:rem]
                for tr in batch_rows:
                    et = tr["ts"] if isinstance(tr["ts"], datetime) else to_utc_datetime(tr["ts"])
                    column = str(br["target_column"])
                    value = tr.get(column)
                    if isinstance(value, datetime):
                        value = value.isoformat()
                    stored_key = tr.get("event_key") if has_key else None
                    if stored_key:
                        # Keep the recorder's own event identity: a replay then de-duplicates
                        # against the original row instead of minting a second event.
                        ek = str(stored_key)
                    else:
                        synth = f"rec:{br['source_id']}:{br['physical_db']}.{br['physical_subtable']}.{column}:{et.isoformat()}"
                        ek = hashlib.sha256(synth.encode("utf-8")).hexdigest()
                    quality = tr.get("quality") if "quality" in cols else None
                    if quality is None and "raw_quality" in cols:
                        quality = tr.get("raw_quality")
                    reason = tr.get("quality_reason") if "quality_reason" in cols else None
                    if reason is None and "reason_code" in cols:
                        reason = tr.get("reason_code")
                    src_time = None
                    for name in ("source_timestamp", "field_source_timestamp", "source_time"):
                        if name in cols and tr.get(name) is not None:
                            src_time = tr.get(name)
                            break
                    pub_time = tr.get("publish_timestamp") if "publish_timestamp" in cols else None
                    epoch_val = tr.get("data_epoch") if "data_epoch" in cols else None
                    is_null_val = tr.get("is_null") if "is_null" in cols else None
                    record: dict[str, Any] = {
                        "stream_kind": hmode,
                        "source_kind": target_sk,
                        "source_id": br["source_id"],
                        "resource_id": br["resource_id"],
                        "ancestor_resource_ids": ancestors_map.get(str(br["resource_id"] or ""), []),
                        "field_path": br.get("field_path") or (tr.get("model_field_path") if "model_field_path" in cols else None),
                        "event_key": ek,
                        "value_type": "json",
                        "value": {column: value},
                        "quality": str(quality or "GOOD").upper(),
                        "event_time": et,
                        "source_epoch": int(epoch_val or active_epoch),
                        "recorded_target_key": f"{br['physical_db']}.{br['physical_subtable']}",
                        "fidelity": "managed_recorded",
                    }
                    if src_time is not None:
                        record["source_time"] = src_time
                    if pub_time is not None:
                        record["edge_received_time"] = pub_time
                    if reason:
                        record["quality_reason"] = str(reason)[:128]
                    if is_null_val is not None:
                        record["is_null"] = bool(is_null_val)
                    records.append(record)
                    last_ts_us = to_td_timestamp_us(et)
                    last_ek = ek
                    save_position(src_idx, last_ts_us, last_ek)
                if len(trows) <= rem:
                    src_idx += 1
                    last_ts_us = None
                    last_ek = ""
                else:
                    break
            done = src_idx >= len(filtered_b)
            next_cursor = {"source_index": src_idx, "last_ts_us": last_ts_us, "last_event_key": last_ek}
        else:
            done = True

    cap_res = await capture_records(session, tenant_id=tenant_id, records=records, confirm_ready=True, backfill=True)
    deferred = cap_res.get("deferred", 0)
    processed = len(records) - deferred
    if deferred:
        next_cursor = positions[processed - 1] if processed else cursor
    for key in ("existing", "skipped_policy", "blocked"):
        coverage[key] = int(coverage.get(key, 0)) + cap_res.get(key, 0)
    # Rows revisited after backpressure count as reads, never as new progress.
    coverage["rows_read"] = int(coverage.get("rows_read", 0)) + len(records)
    coverage["deferred"] = deferred
    coverage["eligible"] = int(coverage.get("eligible", 0)) + processed - cap_res.get("skipped_policy", 0)
    now = utcnow()
    final_status = "COMPLETE" if done and not deferred else "RUNNING"
    message = None
    if deferred:
        message = "Waiting for replication capacity. Backfill will resume at the first deferred record."
    elif done and (coverage["skipped_policy"] or coverage["blocked"]):
        final_status = "PARTIAL"
        message = "Some records were excluded by sharing or blocked in the replication queue."
    await execute(
        session,
        """
        UPDATE replication_backfill_jobs
        SET status = :st,
            cursor_json = CAST(:cjson AS jsonb),
            produced_count = produced_count + :pcount,
            known_count = COALESCE(known_count, 0) + :kcount,
            error_message = :message, coverage_json = CAST(:coverage AS jsonb),
            updated_at = :now
        WHERE id = :id AND tenant_id = :tid AND status IN ('QUEUED', 'RUNNING')
        """,
        {
            "st": final_status,
            "cjson": canonical_json(next_cursor),
            "pcount": cap_res["captured"],
            "kcount": processed,
            "tid": tenant_id, "coverage": canonical_json(coverage), "message": message,
            "now": now,
            "id": job_id,
        },
    )
    updated = await fetch_one(session, "SELECT * FROM replication_backfill_jobs WHERE id = :id", {"id": job_id})
    assert updated is not None
    return public_backfill_job(updated)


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
        raise AppError(422, "INVALID_BACKFILL_STATUS", "Invalid backfill progress status.")
    # Older Edges do not report the number of rows examined. Preserve unknown
    # separately from a verified empty window or from the number enqueued.
    produced = body.get("produced_count", 0)
    known = body.get("known_count")
    if type(produced) is not int or not 0 <= produced < 2**63 or (
        known is not None and (type(known) is not int or not 0 <= known < 2**63)
    ):
        raise AppError(422, "INVALID_BACKFILL_COUNTS", "Backfill counts must be nonnegative 64-bit integers.")
    cursor = body.get("cursor")
    if cursor is not None and not isinstance(cursor, dict):
        raise AppError(422, "INVALID_BACKFILL_CURSOR", "Invalid backfill cursor.")
    # The UPDATE obtains the job row lock. PostgreSQL rechecks these predicates
    # after a concurrent cancel or another progress report wins that lock.
    row = await fetch_one(
        session,
        """
        UPDATE replication_backfill_jobs
        SET status = :st,
            cursor_json = CAST(:cjson AS jsonb),
            produced_count = :pcount,
            known_count = COALESCE(CAST(:known AS bigint), known_count),
            error_message = :err,
            updated_at = :now
        WHERE id = :id AND tenant_id = :tid AND origin_installation_id = :oiid
          AND status IN ('QUEUED', 'RUNNING')
          AND produced_count <= :pcount
          AND (known_count IS NULL OR CAST(:known AS bigint) IS NULL OR known_count <= CAST(:known AS bigint))
          AND (status, produced_count, known_count, cursor_json, error_message) IS DISTINCT FROM
              (:st, :pcount, COALESCE(CAST(:known AS bigint), known_count), CAST(:cjson AS jsonb), :err)
        RETURNING id, status, produced_count
        """,
        {
            "st": st,
            "cjson": canonical_json(cursor or {}),
            "pcount": produced,
            "known": known,
            "err": body.get("error_message"),
            "now": utcnow(),
            "id": job_id,
            "tid": peer["tenant_id"],
            "oiid": peer["origin_installation_id"],
        },
    )
    if row is None:
        # A stale report or a replay after a lost reply is a successful read
        # of the persisted state. Never reveal another origin's job.
        row = await fetch_one(
            session,
            """SELECT id, status, produced_count FROM replication_backfill_jobs
               WHERE id = :id AND tenant_id = :tid AND origin_installation_id = :oiid""",
            {"id": job_id, "tid": peer["tenant_id"], "oiid": peer["origin_installation_id"]},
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
    if trust is None or trust.get("sync_paused") or trust.get("security_suspended"):
        return 0
    executed = 0
    # One local page per worker tick. A remote job never gets the private
    # local marker, so it cannot outlive cancellation by its requesting Center.
    if _is_postgres(session):
        local = await fetch_one(
            session,
            """SELECT id FROM replication_backfill_jobs
               WHERE tenant_id = :tid AND origin_installation_id = :oid AND status IN ('QUEUED', 'RUNNING')
                 AND coverage_json->'_edge_local' = 'true'::jsonb
               ORDER BY updated_at, id LIMIT 1 FOR UPDATE SKIP LOCKED""",
            {"tid": trust["tenant_id"], "oid": profile["installation_id"]},
        )
        if local:
            await run_backfill_job_on_edge(
                session, tenant_id=as_uuid(trust["tenant_id"]), job_id=as_uuid(local["id"]),
            )
            executed += 1
        await session.commit()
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
        return executed
    jobs = list(body.get("jobs") or [])
    for j in jobs:
        jid = UUID(str(j["id"]))
        local_job = await fetch_one(
            session, "SELECT id, coverage_json FROM replication_backfill_jobs WHERE id = :id AND tenant_id = :tid",
            {"id": jid, "tid": trust["tenant_id"]},
        )
        if local_job and (local_job.get("coverage_json") or {}).get("_edge_local"):
            continue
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
                **({"known_count": updated["known_count"]} if updated.get("known_count") is not None else {}),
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
    sel = _backfill_selector(history_mode, selector)
    if role != "EDGE":
        return await center_backfill_preview(
            session, tenant_id=tenant_id, origin_installation_id=origin_installation_id, history_mode=history_mode,
            selector=sel, from_ts=from_ts, to_ts=to_ts,
        )
    local_origin = (profile or {}).get("installation_id")
    if origin_installation_id is not None and (not local_origin or origin_installation_id != as_uuid(local_origin)):
        raise AppError(422, "INVALID_BACKFILL_ORIGIN", "Choose this Edge as the backfill origin.")

    ep = await _active_epoch_for(session, tenant_id)
    params: dict[str, Any] = {"tid": tenant_id, "hm": history_mode, "ep": ep, "fts": from_ts, "tts": to_ts}
    joins = ""
    verdict = ""
    if "resource_ids" in sel:
        joins = " JOIN signal_definitions s ON s.tenant_id = e.tenant_id AND s.id = e.source_id"
        verdict += _selector_id_filter(sel, "resource_ids", "s.resource_id", params)
    verdict += _selector_id_filter(sel, "signal_ids", "e.source_id", params)
    verdict += _selector_id_filter(sel, "model_ids", "e.source_id", params)
    verdict += _selector_field_filter(sel, "e.source_id", "e.payload_json #>> '{source,field_path}'", params)
    event_time = "NULLIF(e.payload_json->>'event_time', '')::timestamptz"
    row = await fetch_one(
        session,
        f"SELECT MIN({event_time}) AS rf, MAX({event_time}) AS rt FROM replication_outbox e{joins} "
        f"WHERE e.tenant_id = :tid AND e.stream_kind = :hm AND e.state = 'ACKED' "
        f"AND e.source_epoch = :ep AND {event_time} >= :fts AND {event_time} < :tts{verdict}",
        params,
    ) or {}
    replicated_range = {
        "from": row["rf"].isoformat() if row.get("rf") else None,
        "to": row["rt"].isoformat() if row.get("rt") else None,
    }
    if sel:
        # Origin-wide retention, gaps and policy counts don't prove coverage for selected sources.
        return {
            "history_mode": history_mode, "from_ts": from_ts.isoformat(), "to_ts": to_ts.isoformat(),
            "local_retained_range": {"from": None, "to": None},
            "already_replicated_range": replicated_range,
            "estimated_missing_records": None, "policy_exclusions": None,
        }
    local_retained_from: str | None = None
    local_retained_to: str | None = None
    estimated_missing: int | None = None
    policy_exclusions = 0

    hp = get_history_provider()
    if hp is not None and history_mode == "signal_operational":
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
    if estimated_missing is None and local_origin:
        gap = await fetch_one(
            session,
            """
            SELECT SUM(estimated_count) AS est FROM replication_gap_ranges
            WHERE tenant_id = :tid AND stream_kind = :hm AND resolution = 'UNRESOLVED'
              AND origin_installation_id = :oid AND source_epoch = :ep
              AND (from_ts IS NULL OR from_ts < :tts) AND (to_ts IS NULL OR to_ts >= :fts)
            """,
            {**params, "oid": as_uuid(local_origin)},
        ) or {}
        if int(gap.get("est") or 0) > 0:
            estimated_missing = int(gap["est"])
    if local_origin:
        policy = await fetch_one(
            session,
            "SELECT default_mode, rules_json FROM sync_policies WHERE tenant_id = :tid AND origin_installation_id = :oid",
            {"tid": tenant_id, "oid": as_uuid(local_origin)},
        ) or {}
        policy_exclusions = sum(r.get("mode") == "LOCAL_ONLY" for r in (policy.get("rules_json") or []))
        if not policy_exclusions and policy.get("default_mode") == "LOCAL_ONLY":
            policy_exclusions = 1

    return {
        "history_mode": history_mode,
        "from_ts": from_ts.isoformat(),
        "to_ts": to_ts.isoformat(),
        "local_retained_range": {"from": local_retained_from, "to": local_retained_to},
        "already_replicated_range": replicated_range,
        "estimated_missing_records": estimated_missing,
        "policy_exclusions": policy_exclusions,
    }


async def cancel_backfill_job(session: AsyncSession, *, tenant_id: UUID, job_id: UUID) -> dict[str, Any]:
    row = await fetch_one(
        session,
        """UPDATE replication_backfill_jobs SET status = 'CANCELED', updated_at = :now
           WHERE id = :id AND tenant_id = :tid AND status IN ('QUEUED', 'RUNNING', 'PAUSED')
           RETURNING *""",
        {"id": job_id, "tid": tenant_id, "now": utcnow()},
    )
    if row is None:
        row = await fetch_one(
            session, "SELECT * FROM replication_backfill_jobs WHERE id = :id AND tenant_id = :tid",
            {"id": job_id, "tid": tenant_id},
        )
    if row is None:
        raise AppError(404, "NOT_FOUND", "Backfill job not found.")
    return public_backfill_job(row)


async def _progress_snapshot(session: AsyncSession, tenant_id: UUID, role: str, view: str) -> dict[str, Any]:
    """Poll only states covered by the pending indexes. Ledger history is opt-in."""
    active = view == "active"
    if role == "EDGE":
        # Same dispatch states as the Edge heartbeat. PREPARED is not yet
        # dispatchable; repair, quarantine and other states remain in ledger.
        states = "AND o.state IN ('READY', 'IN_FLIGHT', 'RECEIPTED')" if active else ""
        sql = f"""
            SELECT p.peer_installation_id, o.stream_kind, o.stream_generation, o.source_epoch,
                   o.state, count(*) AS cnt, min(o.created_at) AS oldest_at, max(o.applied_at) AS latest_application
            FROM replication_outbox o
            JOIN peer_trust p ON p.id = o.peer_trust_id AND p.tenant_id = o.tenant_id
            WHERE o.tenant_id = :tid {states}
            GROUP BY p.peer_installation_id, o.stream_kind, o.stream_generation, o.source_epoch, o.state
            ORDER BY 1, 2, 3, 4, 5
        """
    else:
        states = "AND state IN ('RECEIVED', 'WAITING_METADATA', 'APPLYING')" if active else ""
        sql = f"""
            SELECT origin_installation_id, stream_kind, stream_generation, source_epoch, state,
                   count(*) AS cnt, min(received_at) AS oldest_at, max(applied_at) AS latest_application
            FROM replication_inbox
            WHERE tenant_id = :tid {states}
            GROUP BY origin_installation_id, stream_kind, stream_generation, source_epoch, state
            ORDER BY 1, 2, 3, 4, 5
        """
    counts = await fetch_all(session, sql, {"tid": tenant_id})
    checkpoints = []
    if not active:
        # The writer maintains disjoint, ordered closed intervals. Compute
        # coverage in PostgreSQL without transferring the potentially large JSON.
        checkpoints = await fetch_all(
            session,
            """
            SELECT c.peer_installation_id, c.stream_kind, c.stream_generation,
                   c.contiguous_received, c.contiguous_applied, c.next_send_seq, c.updated_at,
                   (SELECT CASE WHEN count(*) = 1 THEN min(t.live_transport) END
                      FROM peer_trust t WHERE t.tenant_id = c.tenant_id
                       AND t.peer_installation_id = c.peer_installation_id
                       AND t.state IN ('ACTIVE','ROTATING') AND t.revoked_at IS NULL
                       AND (t.expires_at IS NULL OR t.expires_at > statement_timestamp())) AS live_transport,
                   (c.applied_ranges_json -> 0 ->> 0)::bigint AS first_applied_after_break,
                   (SELECT COALESCE(sum((span ->> 1)::bigint - (span ->> 0)::bigint + 1), 0)::bigint
                      FROM jsonb_array_elements(c.applied_ranges_json) AS span) AS applied_after_break,
                   (SELECT COALESCE(sum((span ->> 1)::bigint - (span ->> 0)::bigint + 1), 0)::bigint
                      FROM jsonb_array_elements(c.received_ranges_json) AS span) AS received_after_break
            FROM replication_checkpoints c WHERE c.tenant_id = :tid
            ORDER BY c.peer_installation_id, c.stream_kind, c.stream_generation
            """,
            {"tid": tenant_id},
        )
    return {"role": role, "view": view, "sampled_at": utcnow(), "stream_counts": counts, "checkpoints": checkpoints}


async def list_sync_progress(
    session: AsyncSession, *, tenant_id: UUID, view: str = "full",
) -> dict[str, Any]:
    profile = await get_profile(session)
    role = str((profile or {}).get("role") or "EDGE").upper()
    if view in {"active", "ledger"}:
        return await _progress_snapshot(session, tenant_id, role, view)
    # Keep the unqualified endpoint response unchanged for existing clients.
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
        """
        SELECT tenant_id, peer_installation_id, stream_kind, stream_generation,
               contiguous_received, contiguous_applied, next_send_seq, updated_at,
               received_ranges_json, applied_ranges_json
        FROM replication_checkpoints WHERE tenant_id = :tid ORDER BY stream_kind ASC
        """,
        {"tid": tenant_id},
    )
    return {
        "role": role,
        "stream_counts": [{**r, "origin_installation_id": str(r["origin_installation_id"])} if "origin_installation_id" in r else r for r in counts],
        "checkpoints": [{**c, "peer_installation_id": str(c["peer_installation_id"]), "stream_generation": str(c["stream_generation"])} for c in checkpoints],
    }


def _page_position(
    cursor: str | None, *, area: str, prefix: str = "",
) -> tuple[datetime | None, datetime | None, UUID | None]:
    """Keep the DB observation time and exact timestamptz/UUID sort key across pages."""
    if cursor is None:
        return None, None, None
    try:
        if not 1 <= len(cursor) <= 128 or not cursor.startswith(prefix):
            raise ValueError
        snapshot, created, row_id = cursor[len(prefix):].split("|")
        as_of, before = datetime.fromisoformat(snapshot), datetime.fromisoformat(created)
        if as_of.tzinfo is None or before.tzinfo is None or before > as_of:
            raise ValueError
        return _as_utc(as_of), _as_utc(before), UUID(row_id)
    except (ValueError, OverflowError) as exc:
        raise AppError(422, f"INVALID_{area}_CURSOR", "Refresh the replication list to restart pagination.") from exc


async def list_gap_page(
    session: AsyncSession, *, tenant_id: UUID, limit: int = 200, cursor: str | None = None,
) -> dict[str, Any]:
    if not 1 <= limit <= 200:
        raise AppError(422, "INVALID_GAP_LIMIT", "Gap page size must be between 1 and 200.")
    as_of, before, row_id = _page_position(cursor, area="GAP")
    # Count and page use one statement snapshot, including when the page is empty.
    # The cutoff excludes newer captures while paging. This is not a long-running
    # transaction: a late commit or a resolution update can still become visible.
    position = "AND (g.created_at, g.id) < (:before, :row_id)" if before is not None else ""
    rows = await fetch_all(
        session,
        f"""
        WITH cutoff AS (SELECT COALESCE(CAST(:as_of AS timestamptz), statement_timestamp()) AS as_of),
        totals AS (
            SELECT count(*) AS total, count(CASE WHEN resolution = 'UNRESOLVED' THEN 1 END) AS unresolved
            FROM replication_gap_ranges g CROSS JOIN cutoff
            WHERE g.tenant_id = :tid AND g.created_at <= cutoff.as_of
        ), page AS (
            SELECT g.id, g.tenant_id, g.origin_installation_id, g.mapped_source_id, g.stream_kind,
                   g.source_epoch, g.from_ts, g.to_ts, g.from_seq, g.to_seq, g.reason,
                   g.estimated_count, g.resolution, g.created_at, g.updated_at,
                   g.peer_trust_id, g.stream_generation
            FROM replication_gap_ranges g CROSS JOIN cutoff
            WHERE g.tenant_id = :tid AND g.created_at <= cutoff.as_of {position}
            ORDER BY g.created_at DESC, g.id DESC LIMIT :take
        )
        SELECT totals.total, totals.unresolved, cutoff.as_of, page.*,
               COALESCE(NULLIF(s.display_name, ''), s.key, m.display_name) AS source_label
        FROM totals CROSS JOIN cutoff
        LEFT JOIN page ON TRUE
        LEFT JOIN signal_definitions s ON s.tenant_id = page.tenant_id AND s.id = page.mapped_source_id
             AND page.stream_kind IN ('latest_signal', 'signal_operational', 'signal_recorded')
        LEFT JOIN output_groups m ON m.tenant_id = page.tenant_id AND m.id = page.mapped_source_id
             AND page.stream_kind IN ('latest_model', 'model_snapshot', 'model_recorded')
        ORDER BY page.created_at DESC, page.id DESC
        """,
        {"tid": tenant_id, "take": limit + 1, "as_of": as_of, "before": before, "row_id": row_id},
    )
    snapshot = _as_utc(rows[0]["as_of"]).isoformat()
    items = [
        {key: str(value) if isinstance(value, UUID) else value for key, value in row.items()
         if key not in {"total", "unresolved", "as_of"}}
        for row in rows[:limit] if row["id"] is not None
    ]
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        next_cursor = f"{snapshot}|{_as_utc(last['created_at']).isoformat()}|{last['id']}"
    return {
        "items": items, "total": int(rows[0]["total"]), "unresolved": int(rows[0]["unresolved"]),
        "scope": "LOCAL", "as_of": snapshot, "next_cursor": next_cursor,
    }


async def list_gaps(session: AsyncSession, *, tenant_id: UUID) -> list[dict[str, Any]]:
    """Compatibility for callers expecting the original first-page list."""
    return (await list_gap_page(session, tenant_id=tenant_id))["items"]


async def list_quarantine_page(
    session: AsyncSession, *, tenant_id: UUID, limit: int = 200, cursor: str | None = None,
) -> dict[str, Any]:
    if not 1 <= limit <= 200:
        raise AppError(422, "INVALID_QUARANTINE_LIMIT", "Quarantine page size must be between 1 and 200.")
    profile = await get_profile(session)
    role = str((profile or {}).get("role") or "EDGE").upper()
    prefix = "Q-E|" if role == "EDGE" else "Q-C|"
    as_of, before, row_id = _page_position(cursor, area="QUARANTINE", prefix=prefix)
    # Only fixed column and table names enter the query. The inbox has a receipt
    # timestamp but no updated_at. Fetch one extra row, avoiding a second scan.
    if role == "EDGE":
        table, stamp, fields = "replication_outbox", "updated_at", "error_code, error_message"
    else:
        table, stamp, fields = "replication_inbox", "received_at", "origin_installation_id, reason_code AS error_code"
    position = f"AND ({stamp}, id) < (:before, :row_id)" if before is not None else ""
    rows = await fetch_all(
        session,
        f"""
        WITH cutoff AS (SELECT COALESCE(CAST(:as_of AS timestamptz), statement_timestamp()) AS as_of),
        page AS (
            SELECT id, stream_kind, stream_generation, source_epoch, seq, event_key,
                   {fields}, {stamp} AS updated_at
            FROM {table}
            WHERE tenant_id = :tid AND state = 'QUARANTINED'
              AND {stamp} <= (SELECT as_of FROM cutoff) {position}
            ORDER BY {stamp} DESC, id DESC LIMIT :take
        )
        SELECT cutoff.as_of, page.* FROM cutoff LEFT JOIN page ON TRUE
        ORDER BY page.updated_at DESC, page.id DESC
        """,
        {"tid": tenant_id, "take": limit + 1, "as_of": as_of, "before": before, "row_id": row_id},
    )
    snapshot = _as_utc(rows[0]["as_of"]).isoformat()
    items = [
        {**{k: v for k, v in row.items() if k != "as_of"}, "id": str(row["id"])}
        for row in rows[:limit] if row["id"] is not None
    ]
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        next_cursor = f"{prefix}{snapshot}|{_as_utc(last['updated_at']).isoformat()}|{last['id']}"
    return {"items": items, "scope": "LOCAL", "as_of": snapshot, "next_cursor": next_cursor}


async def list_quarantine(session: AsyncSession, *, tenant_id: UUID) -> list[dict[str, Any]]:
    return (await list_quarantine_page(session, tenant_id=tenant_id))["items"]


async def retry_quarantine_item(session: AsyncSession, *, tenant_id: UUID, item_id: UUID) -> dict[str, Any]:
    # Lock only the peer first, as capture and reconciliation do. Transition
    # the quarantined row conditionally afterwards to avoid a second debit.
    item = await fetch_one(
        session,
        """SELECT o.peer_trust_id, p.pending_outbox_bytes,
                  CASE WHEN o.payload_bytes > 0 THEN o.payload_bytes ELSE OCTET_LENGTH(o.payload_json::text) END AS bytes
           FROM replication_outbox o
           JOIN peer_trust p ON p.id = o.peer_trust_id AND p.tenant_id = o.tenant_id
           WHERE o.id = :id AND o.tenant_id = :tid AND o.state = 'QUARANTINED'"""
        + (" FOR UPDATE OF p" if _is_postgres(session) else ""),
        {"id": item_id, "tid": tenant_id},
    )
    if item:
        size = int(item["bytes"])
        if int(item.get("pending_outbox_bytes") or 0) + size > sync_quota_bytes():
            raise AppError(409, "SYNC_CAPACITY_EXCEEDED", "Replication queue is full. Retry after pending work drains.")
        row = await fetch_one(
            session,
            """UPDATE replication_outbox SET state = 'READY', next_attempt_at = NULL, updated_at = :now
               WHERE id = :id AND tenant_id = :tid AND peer_trust_id = :ptid
                 AND state = 'QUARANTINED' RETURNING id, state""",
            {"id": item_id, "tid": tenant_id, "ptid": item["peer_trust_id"], "now": utcnow()},
        )
        if row is not None:
            await execute(
                session,
                """UPDATE peer_trust SET pending_outbox_bytes = COALESCE(pending_outbox_bytes, 0) + :size
                   WHERE tenant_id = :tid AND id = :ptid""",
                {"size": size, "tid": tenant_id, "ptid": item["peer_trust_id"]},
            )
            return {"id": str(row["id"]), "state": str(row["state"])}
    row_in = await fetch_one(
        session,
        "UPDATE replication_inbox SET state = 'RECEIVED', reason_code = NULL WHERE id = :id AND tenant_id = :tid AND state = 'QUARANTINED' RETURNING id, state",
        {"id": item_id, "tid": tenant_id},
    )
    if row_in is None:
        raise AppError(404, "NOT_FOUND", "Quarantined item not found.")
    return {"id": str(row_in["id"]), "state": str(row_in["state"])}
