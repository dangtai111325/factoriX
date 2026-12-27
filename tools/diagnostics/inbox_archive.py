"""Offline Center maintenance, one bounded page at a time. See inbox_archive.md."""
from __future__ import annotations

import argparse
import asyncio
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
from uuid import UUID

import asyncpg

MARKER = "_factorix_archive_v1"
MAX_BYTES = 32 * 1024 * 1024
MAX_ROWS = 250
STREAMS = ("signal_operational", "signal_recorded")
# Bound the scan before looking up history. A page that has no candidates is not
# necessarily the end of this stream. Never infer completeness from MAX(seq).
PAGE = """
WITH page AS MATERIALIZED (
    SELECT id,seq FROM public.replication_inbox
    WHERE tenant_id=$1 AND origin_installation_id=$2 AND stream_kind=$3
      AND stream_generation=$4 AND seq > $5
    ORDER BY seq LIMIT $6
)
SELECT p.seq, c.*
FROM page p LEFT JOIN LATERAL (
    SELECT (to_jsonb(i)-'payload_json')::text AS ledger, i.payload_json::text AS payload,
           pg_column_size(i.payload_json) AS stored
    FROM public.replication_inbox i
    JOIN public.replication_checkpoints cp ON cp.tenant_id=i.tenant_id
        AND cp.peer_installation_id=i.origin_installation_id AND cp.stream_kind=i.stream_kind
        AND cp.stream_generation=i.stream_generation
    JOIN public.replica_identity_map m ON m.tenant_id=i.tenant_id AND m.kind=i.source_kind
        AND m.origin_id=i.origin_source_id AND m.origin_tenant_id=i.origin_tenant_id
        AND m.origin_installation_id=i.origin_installation_id
    JOIN LATERAL (
        SELECT 1 FROM public.replica_history_records h
        WHERE h.tenant_id=i.tenant_id AND h.mapped_source_id=m.center_id
          AND h.stream_kind=i.stream_kind AND h.event_key=i.event_key
          AND h.origin_installation_id=i.origin_installation_id AND h.origin_epoch=i.source_epoch
          AND h.content_hash=i.content_hash
        LIMIT 1
    ) proof ON true
    WHERE i.id=p.id AND i.state='APPLIED' AND i.td_applied AND i.source_kind='signal'
      AND i.stream_kind IN ('signal_operational','signal_recorded')
      AND i.lease_owner IS NULL AND i.lease_until IS NULL AND i.retry_after IS NULL
      AND i.reason_code IS NULL AND i.received_at <= i.applied_at
      AND i.applied_at < transaction_timestamp() - make_interval(days => $7)
      AND i.seq <= cp.contiguous_received AND i.seq <= cp.contiguous_applied
      AND jsonb_typeof(i.payload_json)='object' AND NOT (i.payload_json ? '_factorix_archive_v1')
      AND octet_length(i.payload_json::text) BETWEEN 128 AND 65536
    -- Keep the inner lookup parameterized by the bounded page. Flattening
    -- this lateral join can scan the entire ledger before applying p.id.
    OFFSET 0
) c ON true ORDER BY p.seq
"""
HOLDS = """
SELECT EXISTS (SELECT FROM public.replication_gap_ranges WHERE tenant_id=$1 AND resolution='UNRESOLVED')
    OR EXISTS (SELECT FROM public.replication_epoch_transitions WHERE tenant_id=$1 AND state<>'DELIVERED')
    OR EXISTS (SELECT FROM public.replication_capture_intents WHERE tenant_id=$1 AND state='PENDING')
    OR EXISTS (SELECT FROM public.replication_backfill_jobs WHERE tenant_id=$1 AND status NOT IN ('COMPLETE','CANCELED'))
"""
CHANGE = """
UPDATE public.replication_inbox i SET payload_json = $1::jsonb
WHERE i.id=$2 AND (to_jsonb(i)-'payload_json')=$3::jsonb AND i.payload_json = $4::jsonb
  AND i.state='APPLIED' AND i.td_applied AND i.lease_owner IS NULL AND i.lease_until IS NULL
  AND i.retry_after IS NULL AND i.reason_code IS NULL
RETURNING pg_column_size(payload_json)
"""


class Refused(Exception):
    """Only fixed, payload-free diagnostic messages may be printed."""


def require(value, reason: str) -> None:
    if not value:
        raise Refused(reason)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(payload: str) -> str:
    # The receiver checks this on ingress. JSONB may normalize numbers, so skip
    # anything that cannot be verified again. Never replace the original hash.
    return digest(json.dumps(json.loads(payload), sort_keys=True, separators=(",", ":")).encode())


def protect(directory: Path) -> None:
    require(directory.is_absolute() and directory.resolve(strict=True) == directory, "use an absolute private directory")
    info = directory.stat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
            "archive directory must be private and owned by the operator")


def read_file(path: Path, expected: str) -> dict:
    protect(path.parent)
    require(re.fullmatch("[0-9a-f]{64}", expected), "an external archive digest is required")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        info = os.fstat(f.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
                "archive must be a private regular file")
        data = f.read(MAX_BYTES + 1)
    require(len(data) <= MAX_BYTES and digest(data) == expected, "archive length or digest mismatch")
    with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as f:
        raw = f.read(MAX_BYTES + 1)
    require(len(raw) <= MAX_BYTES, "archive exceeds page budget")
    doc = json.loads(raw)
    require(doc["format"] == 1 and 0 < len(doc["rows"]) <= MAX_ROWS, "invalid archive version or size")
    for r in doc["rows"]:
        meta = json.loads(r["ledger"])
        require(meta["content_hash"] == canonical(r["payload"]) and meta["stream_kind"] in STREAMS
                and meta["source_kind"] == "signal" and MARKER not in json.loads(r["payload"]),
                "unexpected record in archive")
    return doc


def store(path: Path, doc: dict) -> dict:
    protect(path.parent)
    raw = json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode()
    require(len(raw) <= MAX_BYTES, "use a smaller page")
    data = gzip.compress(raw, mtime=0)
    checksum = digest(data)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    require(read_file(path, checksum) == doc, "archive readback failed")
    return {"archive_bytes": len(data), "sha256": checksum}


async def scan(conn, scope):
    tenant = UUID(scope["tenant"])
    require(1 <= scope["limit"] <= MAX_ROWS and scope["after"] >= 0 and scope["stream"] in STREAMS,
            "invalid stream page")
    days = [scope[k] for k in ("retention_days", "restore_days", "offline_days")]
    require(all(1 <= d <= 36500 for d in days), "supply all three positive policy horizons")
    require(not await conn.fetchval(HOLDS, tenant), "tenant has pending work or unresolved gaps")
    horizon = max(days[0], days[1] + days[2])
    page = await conn.fetch(PAGE, tenant, UUID(scope["peer"]), scope["stream"], UUID(scope["generation"]),
                            scope["after"], scope["limit"], horizon)
    items, skipped, size = [], 0, 0
    for row in page:
        if row["payload"] is None:
            continue
        if canonical(row["payload"]) != json.loads(row["ledger"])["content_hash"]:
            skipped += 1
            continue
        items.append({"ledger": row["ledger"], "payload": row["payload"]})
        size += row["stored"]
    require(len(page) == len({row["seq"] for row in page}), "ambiguous identity mapping")
    return items, {"horizon_days": horizon, "examined": len(page), "eligible": len(items),
                   "unverified_hash": skipped, "payload_bytes": size,
                   "next_after": page[-1]["seq"] if len(page) == scope["limit"] else None}


async def run(conn, args):
    writing = args.action in ("compact", "restore")
    doc = read_file(args.file, args.sha256) if writing else None
    if writing:
        require(args.offline, "stop writers and confirm offline maintenance")
    scope = {k: str(getattr(args, k)) for k in ("tenant", "peer", "generation", "stream")}
    scope.update({k: getattr(args, k) for k in ("limit", "after", "retention_days", "restore_days", "offline_days")})
    result = {"action": args.action}
    async with conn.transaction(isolation="serializable", readonly=not writing):
        await conn.execute("""
            SET LOCAL search_path = pg_catalog, public;
            SET LOCAL TIME ZONE 'UTC';
            SET LOCAL lock_timeout = '250ms';
            SET LOCAL statement_timeout = '10s';
            SET LOCAL idle_in_transaction_session_timeout = '15s';
        """)
        center = await conn.fetchval("SELECT installation_id FROM public.installation_profile "
                                     "WHERE singleton_id=1 AND role='CENTER'")
        require(center and center == args.center, "wrong installation or role")
        if writing:
            # Use a dedicated operator. Refuse broad app/owner privileges.
            allowed = await conn.fetchval("""
                SELECT NOT rolsuper AND NOT rolcreaterole AND NOT rolbypassrls
                 AND NOT has_table_privilege('public.replication_inbox','INSERT,DELETE,UPDATE,TRUNCATE')
                 AND has_column_privilege('public.replication_inbox','payload_json','UPDATE')
                 AND NOT EXISTS (
                     SELECT FROM pg_attribute a
                     WHERE a.attrelid='public.replication_inbox'::regclass AND a.attnum>0 AND NOT a.attisdropped
                       AND a.attname<>'payload_json' AND has_column_privilege(a.attrelid,a.attnum,'UPDATE'))
                FROM pg_roles WHERE rolname=current_user
            """)
            require(allowed, "use a limited operator with UPDATE only on inbox payload_json")
            require(await conn.fetchval("SELECT pg_try_advisory_xact_lock(hashtext('factorix.inbox-archive'))"),
                    "another archive operator is active")
            require(doc["center"] == str(center) and doc["scope"] == scope, "installation or page mismatch")
        if args.action != "restore":
            rows, metrics = await scan(conn, scope)
            result.update(metrics)
            if writing:
                require(rows == doc["rows"], "proof or page changed since archive, run preview again")
        if writing:
            marker = json.dumps({MARKER: args.sha256})
            new_bytes = 0
            for r in doc["rows"]:
                ledger = json.loads(r["ledger"])
                require((ledger["tenant_id"], ledger["origin_installation_id"], ledger["stream_generation"],
                         ledger["stream_kind"]) == (scope["tenant"], scope["peer"], scope["generation"], scope["stream"]),
                        "record outside requested scope")
                before, after = (r["payload"], marker) if args.action == "compact" else (marker, r["payload"])
                size = await conn.fetchval(CHANGE, after, UUID(ledger["id"]), r["ledger"], before)
                require(size is not None, "record changed or missing, rolling back entire page")
                new_bytes += size
            result.update(changed=len(doc["rows"]), replacement_bytes=new_bytes, sha256=args.sha256)
    if args.action == "archive" and rows:
        result.update(store(args.file, {"format": 1, "center": str(center), "scope": scope, "rows": rows}))
    return result


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preview", "archive", "compact", "restore"), default="preview", nargs="?")
    for name in ("center", "tenant", "peer", "generation"):
        parser.add_argument("--" + name, type=UUID, required=True)
    parser.add_argument("--stream", choices=STREAMS, required=True)
    parser.add_argument("--after", type=int, default=0)
    parser.add_argument("--limit", type=int, default=100)
    for name in ("retention", "restore", "offline"):
        parser.add_argument("--" + name + "-days", type=int, required=True)
    parser.add_argument("--file", type=Path)
    parser.add_argument("--sha256")
    parser.add_argument("--offline", action="store_true", help="Confirm exclusive offline maintenance")
    args = parser.parse_args()
    if args.action != "preview" and not args.file:
        parser.error("supply a private archive path")
    if args.action in ("compact", "restore") and not args.sha256:
        parser.error("supply the verified archive digest")
    return args


async def main():
    args = parse_args()
    require(os.name == "posix" and os.getenv("FACTORIX_MAINTENANCE_DSN"), "requires POSIX and a maintenance DSN")
    conn = await asyncpg.connect(os.environ["FACTORIX_MAINTENANCE_DSN"], timeout=5, command_timeout=12)
    try:
        print(json.dumps(await run(conn, args), sort_keys=True))
    finally:
        await conn.close(timeout=5)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Refused as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit(f"Maintenance did not finish ({type(exc).__name__}). Verify the ledger before retrying.")
