"""Bounded SQLite WAL outage spool for Acquisition.

Normal operation publishes directly to RabbitMQ without hitting SQLite. Only when RabbitMQ is
genuinely unreachable (connection/confirm failure, not slowness or queue-full backpressure) do
unconfirmed observations spill here for at-least-once replay with latest-per-signal
prioritization and data_epoch fencing so reset-fenced old data never replays into a new epoch.

Budgets (count and bytes) are enforced by *refusing new spills* (the publisher records an
explicit acquisition gap); pending rows are never evicted to make room. The optional TTL
(``FACTORIX_SPOOL_TTL_HOURS``; default 0 = disabled since v6 R2, so an outage backlog is
never aged out) is an explicit, counted and logged retention policy, not a silent drop.
"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from itertools import islice
from pathlib import Path
from typing import Iterable

logger = logging.getLogger(__name__)

# One receipt per identified CloudEvent destination. A new packet beyond
# this budget evicts old receipts only, never an observation.
MQTT_RECEIPT_LIMIT = 65_536
MQTT_RECEIPT_AGE_S = 24 * 3600
TERMINAL_STATES = frozenset({"ACKED", "QUARANTINED", "DEAD"})
# Full VACUUM copies every live page while holding the spool lock; only allow it when cheap.
VACUUM_MAX_LIVE_BYTES = 64 * 1024 * 1024
# Approximate per-row overhead (columns + 5 indexes) on top of the payload for the occupancy estimate.
ROW_OVERHEAD_BYTES = 320
# Leave free space for ACKs, checkpoint and bounded maintenance, even with an uncapped backlog.
MAINTENANCE_FREE_BYTES = 64 * 1024 * 1024

# (event_uid, tenant_id, data_epoch, observed_at, payload, config_revision, created_at, signal_id)
SpoolRow = tuple[str, str, int, str, bytes, int, str, str | None]

# C-06/C-07: safe forward-only schema upgrade definitions for pre-existing spool.sqlite files.
# Every column added via ALTER TABLE must have a constant DEFAULT compatible with SQLite.
_SPOOL_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("tenant_id", "TEXT NOT NULL DEFAULT ''"),
    ("data_epoch", "INTEGER NOT NULL DEFAULT 1"),
    ("observed_at", "TEXT NOT NULL DEFAULT ''"),
    ("payload", "BLOB NOT NULL DEFAULT X''"),
    ("config_revision", "INTEGER NOT NULL DEFAULT 0"),
    ("state", "TEXT NOT NULL DEFAULT 'PENDING'"),
    ("attempts", "INTEGER NOT NULL DEFAULT 0"),
    ("created_at", "TEXT NOT NULL DEFAULT ''"),
    ("signal_id", "TEXT"),
)


class SpoolCapacityExceeded(Exception):
    """The whole attempted spill was rolled back. The caller still owns the batch."""


class AcquisitionSpool:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.connection = sqlite3.connect(path, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        # Finalize the result before the first write even if a tracer retains the cursor.
        self.connection.execute("PRAGMA journal_mode=WAL").close()
        self.connection.execute("PRAGMA synchronous=NORMAL")
        self.connection.execute("PRAGMA cache_size=-32768")
        self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS spool (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                event_uid TEXT NOT NULL UNIQUE,
                tenant_id TEXT NOT NULL,
                data_epoch INTEGER NOT NULL DEFAULT 1,
                observed_at TEXT NOT NULL,
                payload BLOB NOT NULL,
                config_revision INTEGER NOT NULL,
                state TEXT NOT NULL DEFAULT 'PENDING',
                attempts INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                signal_id TEXT
            )
            """
        )
        self._ensure_schema_columns()
        self.connection.execute("CREATE INDEX IF NOT EXISTS spool_pending_seq_idx ON spool(seq) WHERE state = 'PENDING'")
        self.connection.execute(
            "CREATE INDEX IF NOT EXISTS spool_pending_created_idx ON spool(created_at) WHERE state = 'PENDING'"
        )
        self.connection.execute("CREATE INDEX IF NOT EXISTS spool_pending_signal_idx ON spool(signal_id, seq) WHERE state = 'PENDING'")
        self.connection.execute("CREATE INDEX IF NOT EXISTS spool_epoch_idx ON spool(tenant_id, data_epoch, seq) WHERE state = 'PENDING'")
        self.connection.execute(
            "CREATE INDEX IF NOT EXISTS spool_terminal_created_idx ON spool(created_at, seq) WHERE state IN ('ACKED', 'QUARANTINED', 'DEAD')"
        )
        self.connection.commit()
        self._pending = 0
        self._oldest_pending_created: str | None = None
        self.overflow_dropped_count = 0  # kept for metrics compatibility; pending rows are never evicted
        self.expired_count = 0
        self._count_alarm = False
        self._bytes_alarm = False
        self._page_size = int(self.connection.execute("PRAGMA page_size").fetchone()[0])
        self._wal_path = Path(str(path) + "-wal")
        self._occupied_estimate = 0
        self._newest: dict[str, int] = {}
        self._epoch_floor: dict[str, int] = {}
        self._rebuild_counters()
        self.refresh_occupancy()
        self.expire_stale()
        self._compact_if_bloated()

    def _ensure_schema_columns(self) -> list[str]:
        """Idempotently add any missing spool columns before index creation (C-06/C-07)."""
        existing = {
            str(row["name"])
            for row in self.connection.execute("PRAGMA table_info(spool)").fetchall()
        }
        added: list[str] = []
        for col_name, col_def in _SPOOL_MIGRATION_COLUMNS:
            if col_name not in existing:
                self.connection.execute(f"ALTER TABLE spool ADD COLUMN {col_name} {col_def}")
                added.append(col_name)
                logger.info("Upgraded spool.sqlite schema: added column %s", col_name)
        return added

    def expire_stale(self, max_age_hours: float | None = None) -> int:
        """Mark pending observations older than max_age_hours as DEAD to prevent backlog from starving live data."""
        if os.environ.get("FACTORIX_ENVIRONMENT") == "test":
            return 0
        if max_age_hours is None:
            raw_env = os.environ.get("FACTORIX_SPOOL_TTL_HOURS", "0")
            try:
                max_age_hours = float(raw_env)
            except ValueError:
                max_age_hours = 0.0
        if max_age_hours <= 0:
            return 0
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=max_age_hours)).isoformat()
        with self._lock:
            with self.connection:
                cur = self.connection.execute(
                    "UPDATE spool SET state = 'DEAD' WHERE state = 'PENDING' AND created_at < ?",
                    (cutoff,),
                )
                expired = max(0, cur.rowcount)
            if expired:
                self._rebuild_counters()
                self.expired_count += expired
                logger.warning(
                    "Spool retention policy: %d pending rows spilled before %s (TTL %.1f h) marked DEAD; "
                    "this is an acquisition gap for the replay history (total expired: %d)",
                    expired,
                    cutoff,
                    max_age_hours,
                    self.expired_count,
                )
            return expired

    def _rebuild_counters(self) -> None:
        with self._lock:
            self._data_version = self.connection.execute("PRAGMA data_version").fetchone()[0]
            self._pending = int(self.connection.execute("SELECT count(*) FROM spool WHERE state = 'PENDING'").fetchone()[0])
            self._newest = {
                str(row[0]): int(row[1])
                for row in self.connection.execute(
                    "SELECT signal_id, max(seq) FROM spool WHERE state = 'PENDING' AND signal_id IS NOT NULL "
                    "GROUP BY signal_id ORDER BY max(seq)"
                )
            }
            self._refresh_pending_head()

    def _refresh_pending_head(self) -> None:
        """One indexed lookup per rebuild or terminal batch, never from a heartbeat."""
        self._oldest_pending_created = None
        if self._pending:
            try:
                row = self.connection.execute(
                    "SELECT created_at FROM spool INDEXED BY spool_pending_created_idx "
                    "WHERE state = 'PENDING' ORDER BY created_at LIMIT 1"
                ).fetchone()
                if row and isinstance(row[0], str):
                    self._oldest_pending_created = row[0]
            except sqlite3.Error:
                # Diagnostics must not change the outcome of a committed ACK.
                pass

    def oldest_pending_age_s(self) -> float | None:
        """Age since SQLite admission, independent of the observation's source time."""
        stamp = self._oldest_pending_created
        if not stamp or not self._pending:
            return None
        try:
            created = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if created.tzinfo is None:
                return None
            age = (datetime.now(timezone.utc) - created).total_seconds()
            return round(age, 3) if age >= 0 else None
        except (ValueError, OverflowError):
            return None

    def _compact_if_bloated(self) -> None:
        with self._lock:
            try:
                page_count = int(self.connection.execute("PRAGMA page_count").fetchone()[0])
                freelist_count = int(self.connection.execute("PRAGMA freelist_count").fetchone()[0])
                page_size = int(self.connection.execute("PRAGMA page_size").fetchone()[0])
                live_bytes = (page_count - freelist_count) * page_size
                if page_count > 10_000 and freelist_count > page_count // 2 and live_bytes <= VACUUM_MAX_LIVE_BYTES:
                    self.connection.execute("VACUUM")
                    self._checkpoint()
            except sqlite3.Error as exc:
                logger.warning("Spool compaction skipped: %r", exc)

    def add(
        self,
        event_uid: str,
        tenant_id: str,
        data_epoch: int,
        observed_at: str,
        payload: bytes,
        config_revision: int,
        created_at: str,
        signal_id: str | None = None,
    ) -> int:
        return self.add_many([(event_uid, tenant_id, data_epoch, observed_at, payload, config_revision, created_at, signal_id)])

    def add_durable(
        self, rows: Iterable[SpoolRow], *, max_pending: int = 0, max_bytes: int = 0,
        receipts: dict[str, bytes] | None = None,
    ) -> int:
        """Commit a complete MQTT event fan-out before PUBACK, including a WAL sync."""
        with self._lock:
            self.connection.execute("PRAGMA synchronous=FULL")
            try:
                return self.add_many(rows, max_pending=max_pending, max_bytes=max_bytes, receipts=receipts)
            finally:
                self.connection.execute("PRAGMA synchronous=NORMAL")

    def _wal_bytes(self) -> int:
        try:
            return self._wal_path.stat().st_size
        except FileNotFoundError:
            return 0

    def _wal_reserve(self, rows: int, growth: int) -> int:
        # SQLite exposes the current WAL size but not the dirty-page set via
        # Python. Budget a frame per changed leaf (table plus five indexes),
        # sequence and internal pages, and all newly allocated pages.
        pages = int(self.connection.execute("PRAGMA page_count").fetchone()[0])
        frames = min(pages, 6 + 6 * rows) + (max(0, growth) + self._page_size - 1) // self._page_size
        return 32 + frames * (self._page_size + 24)

    def _reserve_bytes(self, rows: int, live: int, growth: int, limit: int) -> None:
        wal = self._wal_bytes()
        reserve = self._wal_reserve(rows, growth)
        if limit > 0 and live + wal + reserve > limit:
            self._bytes_alarm = True
            raise SpoolCapacityExceeded(f"live pages + WAL + write reserve exceed {limit} bytes")
        # A checkpoint can extend the main file before the WAL is released.
        checkpoint = max(0, live - self.path.stat().st_size)
        if shutil.disk_usage(self.path.parent).free < MAINTENANCE_FREE_BYTES + checkpoint + reserve:
            self._bytes_alarm = True
            raise SpoolCapacityExceeded("insufficient disk space for WAL and maintenance")

    def _new_rows(self, items: list[SpoolRow]) -> list[SpoolRow]:
        # Do this under BEGIN IMMEDIATE. Even INSERT OR IGNORE advances
        # sqlite_sequence on duplicates, which otherwise dirties the WAL at cap.
        unique: dict[str, SpoolRow] = {}
        for row in items:
            if int(row[2]) >= self._epoch_floor.get(str(row[1]), 1):
                unique.setdefault(row[0], row)
        uids = list(unique)
        for start in range(0, len(uids), 500):
            chunk = uids[start : start + 500]
            binds = ",".join("?" for _ in chunk)
            for existing in self.connection.execute(f"SELECT event_uid FROM spool WHERE event_uid IN ({binds})", chunk):
                del unique[existing[0]]
        return list(unique.values())

    def _unreceipted(self, rows: list[SpoolRow], receipts: dict[str, bytes], now: int) -> list[SpoolRow]:
        # Create the optional schema only on the first identified packet.
        # All DDL and writes are in the caller's BEGIN IMMEDIATE transaction.
        self.connection.execute(
            """CREATE TABLE IF NOT EXISTS mqtt_receipts (
                ordinal INTEGER PRIMARY KEY,
                receipt BLOB NOT NULL UNIQUE,
                event_uid TEXT NOT NULL UNIQUE,
                tenant_id TEXT NOT NULL,
                stored_s INTEGER NOT NULL,
                confirmed INTEGER NOT NULL DEFAULT 0
            )"""
        )
        # Keep evidence beyond ordinary pruning of ACKED rows. A missing
        # spool row alone is not proof of delivery (e.g. expired or DEAD).
        self.connection.execute(
            """CREATE TRIGGER IF NOT EXISTS mqtt_receipt_confirm
               AFTER DELETE ON spool WHEN OLD.state = 'ACKED'
               BEGIN
                 UPDATE mqtt_receipts SET confirmed = 1 WHERE event_uid = OLD.event_uid;
               END"""
        )
        fresh = []
        for row in rows:
            prior = self.connection.execute(
                """SELECT s.state, r.confirmed, r.stored_s FROM mqtt_receipts r
                   LEFT JOIN spool s ON s.event_uid = r.event_uid
                   WHERE r.receipt = ?""",
                (receipts[row[0]],),
            ).fetchone()
            if prior and 0 <= now - prior["stored_s"] < MQTT_RECEIPT_AGE_S:
                if prior["state"] in ("PENDING", "ACKED") or prior["confirmed"]:
                    continue
            fresh.append(row)
        return fresh

    def _save_receipts(self, rows: list[SpoolRow], receipts: dict[str, bytes], now: int, max_bytes: int) -> None:
        self.connection.executemany(
            """INSERT OR REPLACE INTO mqtt_receipts (receipt, event_uid, tenant_id, stored_s)
               VALUES (?, ?, ?, ?)""",
            ((receipts[row[0]], row[0], row[1], now) for row in rows),
        )
        # Small spools must leave room for payloads and WAL even at steady state.
        limit = min(MQTT_RECEIPT_LIMIT, max(1, max_bytes // 4096)) if max_bytes > 0 else MQTT_RECEIPT_LIMIT
        # Indexed range deletion. Explicit INTEGER PRIMARY KEY survives VACUUM.
        self.connection.execute(
            "DELETE FROM mqtt_receipts WHERE ordinal <= (SELECT max(ordinal) FROM mqtt_receipts) - ?",
            (limit,),
        )

    def add_many(
        self, rows: Iterable[SpoolRow], *, max_pending: int = 0, max_bytes: int = 0,
        receipts: dict[str, bytes] | None = None,
    ) -> int:
        """Admit a complete spill under the SQLite writer lock, or roll it back.

        The byte policy charges live DB pages, retained WAL and a write
        reserve. It is an admission budget, not a hard filesystem quota.
        """
        items = list(rows)
        if not items:
            return 0
        with self._lock:
            inserted_signals: dict[str, int] = {}
            if max_bytes > 0:
                wal = self._wal_bytes()
                estimate = self._wal_reserve(len(items), sum(len(row[4]) + ROW_OVERHEAD_BYTES for row in items))
                if wal and self._occupied_estimate + wal + estimate >= max_bytes:
                    # Try to release old frames outside the transaction. Do not
                    # wait for a pinned reader. Charge any WAL still present.
                    self._checkpoint()
            with self.connection:
                self.connection.execute("BEGIN IMMEDIATE")
                if self.connection.execute("PRAGMA data_version").fetchone()[0] != self._data_version:
                    self._rebuild_counters()
                fresh = self._new_rows(items)
                if receipts is not None and fresh:
                    now = int(time.time())
                    fresh = self._unreceipted(fresh, receipts, now)
                added = len(fresh)
                if not added:
                    return 0
                if max_pending > 0 and self._pending + added > max_pending:
                    raise SpoolCapacityExceeded(f"pending row limit {max_pending}")
                payload_bytes = sum(len(row[4]) for row in fresh)
                before = self._occupied_bytes()
                # Preflight large batches before SQLite can spill dirty pages.
                writes = added if receipts is None else added * 2
                estimate = payload_bytes if receipts is None else payload_bytes + added * ROW_OVERHEAD_BYTES
                self._reserve_bytes(writes, max(before, estimate), estimate, max_bytes)
                for event_uid, tenant_id, data_epoch, observed_at, payload, config_revision, created_at, signal_id in fresh:
                    cur = self.connection.execute(
                        """
                        INSERT INTO spool (event_uid, tenant_id, data_epoch, observed_at, payload, config_revision, created_at, signal_id)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (event_uid, tenant_id, int(data_epoch), observed_at, payload, int(config_revision), created_at, signal_id),
                    )
                    if signal_id is not None and cur.lastrowid is not None:
                        inserted_signals.pop(str(signal_id), None)
                        inserted_signals[str(signal_id)] = int(cur.lastrowid)
                if receipts is not None:
                    self._save_receipts(fresh, receipts, now, max_bytes)
                occupied = self._occupied_bytes()
                self._reserve_bytes(writes, occupied, occupied - before, max_bytes)
            for sig_id, seq in inserted_signals.items():
                self._newest.pop(sig_id, None)
                self._newest[sig_id] = seq
            # Spill timestamps use the same canonical UTC format as the partial index.
            # Only committed, non-duplicate rows can move the head earlier.
            earliest = min(row[6] if isinstance(row[6], str) else "" for row in fresh)
            if not self._pending:
                self._oldest_pending_created = earliest
            elif self._oldest_pending_created is not None:
                self._oldest_pending_created = min(self._oldest_pending_created, earliest)
            else:
                self._refresh_pending_head()
            self._pending += added
            self._bytes_alarm = False
            self._occupied_estimate = (
                occupied if max_bytes > 0 or receipts is not None else self._occupied_estimate + payload_bytes + added * ROW_OVERHEAD_BYTES
            )
            return added

    def pending(self, limit: int, exclude: set[int] | None = None) -> list[sqlite3.Row]:
        """FIFO without fetching payloads already selected for the latest lane."""
        if limit <= 0:
            return []
        select = "SELECT seq, event_uid, tenant_id, data_epoch, payload, attempts, signal_id FROM spool WHERE state = 'PENDING'"
        with self._lock:
            if not exclude:
                return self.connection.execute(f"{select} ORDER BY seq LIMIT ?", (limit,)).fetchall()
            if len(exclude) <= 500:
                binds = ",".join("?" for _ in exclude)
                return self.connection.execute(
                    f"{select} AND seq NOT IN ({binds}) ORDER BY seq LIMIT ?", (*exclude, limit),
                ).fetchall()
            # Avoid SQLite's parameter limit for large latest batches. The
            # partial pending index supplies just keys until we know the slice.
            keys = self.connection.execute(
                "SELECT seq FROM spool WHERE state = 'PENDING' ORDER BY seq LIMIT ?",
                (limit + len(exclude),),
            )
            try:
                wanted = islice((row[0] for row in keys if row[0] not in exclude), limit)
                result: list[sqlite3.Row] = []
                while chunk := list(islice(wanted, 500)):
                    binds = ",".join("?" for _ in chunk)
                    result.extend(self.connection.execute(f"{select} AND seq IN ({binds}) ORDER BY seq", chunk))
                return result
            finally:
                keys.close()

    def latest_pending(self, limit: int) -> list[sqlite3.Row]:
        """Read at most limit payloads, skipping newly terminal entries lazily."""
        if limit <= 0:
            return []
        with self._lock:
            # Both startup and add_many maintain ascending seq order. Never
            # re-sort or materialize payloads for the full signal population.
            candidates = iter(self._newest.items())
            stale: list[str] = []
            rows: list[sqlite3.Row] = []
            while len(rows) < limit:
                wanted = limit - len(rows)
                chunk = list(islice(candidates, 500 if stale else min(wanted, 500)))
                if not chunk:
                    break
                seqs = [seq for _, seq in chunk]
                placeholders = ",".join("?" for _ in seqs)
                page = self.connection.execute(
                    "SELECT seq, event_uid, tenant_id, data_epoch, payload, attempts, signal_id, state "
                    f"FROM spool WHERE state = 'PENDING' AND seq IN ({placeholders}) ORDER BY seq LIMIT ?",
                    (*seqs, wanted),
                ).fetchall()
                rows.extend(page)
                # SQL may stop before inspecting the tail of a chunk. Keep all
                # entries beyond that point for subsequent replay calls.
                scanned = int(page[-1]["seq"]) if len(page) == wanted else seqs[-1]
                found = {int(row["seq"]) for row in page}
                stale.extend(sid for sid, seq in chunk if seq <= scanned and seq not in found)
            for sid in stale:
                del self._newest[sid]
            return rows

    def mark_sent(self, event_uids: list[str]) -> None:
        self.mark_state(event_uids, "ACKED")

    def mark_state(self, event_uids: list[str], state: str) -> None:
        if state not in TERMINAL_STATES:
            raise ValueError(f"Invalid terminal spool state: {state!r}")
        if not event_uids:
            return
        with self._lock:
            changed: list[sqlite3.Row] = []
            with self.connection:
                for start in range(0, len(event_uids), 500):
                    chunk = event_uids[start : start + 500]
                    placeholders = ",".join("?" for _ in chunk)
                    cursor = self.connection.execute(
                        f"UPDATE spool SET state = ? WHERE state = 'PENDING' AND event_uid IN ({placeholders}) "
                        "RETURNING seq, signal_id",
                        (state, *chunk),
                    )
                    changed.extend(cursor.fetchall())
            self._remove_terminal(changed)

    def _remove_terminal(self, changed: list[sqlite3.Row]) -> None:
        """Apply committed transitions only. An ACK for an older sample must not evict its successor."""
        self._pending = max(0, self._pending - len(changed))
        if changed:
            self._refresh_pending_head()
        for seq, signal_id in changed:
            if signal_id is not None and self._newest.get(signal_id) == seq:
                del self._newest[signal_id]

    def note_attempt(self, event_uids: list[str], max_attempts: int | None = None) -> int:
        if not event_uids:
            return 0
        killed: list[sqlite3.Row] = []
        with self._lock:
            with self.connection:
                self.connection.executemany(
                    "UPDATE spool SET attempts = attempts + 1 WHERE event_uid = ?",
                    [(item,) for item in event_uids],
                )
                if max_attempts is not None:
                    for start in range(0, len(event_uids), 500):
                        chunk = event_uids[start : start + 500]
                        placeholders = ",".join("?" for _ in chunk)
                        cursor = self.connection.execute(
                            f"UPDATE spool SET state = 'DEAD' WHERE state = 'PENDING' AND attempts >= ? AND event_uid IN ({placeholders}) "
                            "RETURNING seq, signal_id",
                            (max_attempts, *chunk),
                        )
                        killed.extend(cursor.fetchall())
            self._remove_terminal(killed)
            return len(killed)

    def purge_old_epochs(self, active_epochs: dict[str, int]) -> int:
        """Delete or fence spooled rows belonging to epochs strictly older than active_epoch."""
        if not active_epochs:
            return 0
        if max((int(v) for v in active_epochs.values()), default=1) <= 1:
            return 0
        removed = 0
        with self._lock:
            # Install the fence even on an empty spool, in the same critical
            # section as the purge and add_many. A lower snapshot cannot undo it.
            for tenant_id, epoch in active_epochs.items():
                key = str(tenant_id)
                if int(epoch) > self._epoch_floor.get(key, 1):
                    self._epoch_floor[key] = int(epoch)
            has_old = False
            for tenant_id, active_epoch in active_epochs.items():
                ep = int(active_epoch)
                if ep <= 1:
                    continue
                if self.connection.execute(
                    "SELECT 1 FROM spool WHERE tenant_id = ? AND data_epoch < ? LIMIT 1",
                    (str(tenant_id), ep),
                ).fetchone():
                    has_old = True
                    break
            if not has_old:
                return 0
            with self.connection:
                for tenant_id, active_epoch in active_epochs.items():
                    ep = int(active_epoch)
                    if ep <= 1:
                        continue
                    cur = self.connection.execute(
                        "DELETE FROM spool WHERE tenant_id = ? AND data_epoch < ?",
                        (str(tenant_id), ep),
                    )
                    removed += max(0, cur.rowcount)
            if removed:
                self._rebuild_counters()
                self.refresh_occupancy()
        return removed

    def purge_tenant(self, tenant_id: str | None = None) -> int:
        """Remove all rows for one tenant (or entire spool if tenant_id is None)."""
        with self._lock:
            with self.connection:
                if tenant_id is None:
                    cur = self.connection.execute("DELETE FROM spool")
                else:
                    cur = self.connection.execute("DELETE FROM spool WHERE tenant_id = ?", (str(tenant_id),))
                removed = max(0, cur.rowcount)
                if self.connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'mqtt_receipts'"
                ).fetchone():
                    if tenant_id is None:
                        self.connection.execute("DELETE FROM mqtt_receipts")
                    else:
                        self.connection.execute("DELETE FROM mqtt_receipts WHERE tenant_id = ?", (str(tenant_id),))
            if removed:
                self._rebuild_counters()
                self.refresh_occupancy()
        return removed

    def prune(self, acked_before: str, chunk: int = 5000, max_chunks: int | None = None) -> int:
        removed = 0
        chunks = 0
        while True:
            count, more = self.prune_step(acked_before, chunk)
            removed += count
            chunks += 1
            if not more or (max_chunks is not None and chunks >= max_chunks):
                return removed

    def prune_step(self, acked_before: str, chunk: int = 5000) -> tuple[int, bool]:
        step = max(1, chunk)
        with self._lock:
            rows = self.connection.execute(
                """
                SELECT seq FROM spool
                WHERE state IN ('ACKED', 'QUARANTINED', 'DEAD') AND created_at < ?
                ORDER BY created_at ASC, seq ASC
                LIMIT ?
                """,
                (acked_before, step + 1),
            ).fetchall()
            if not rows:
                return 0, False
            more = len(rows) > step
            seqs = [int(row[0]) for row in rows[:step]]
            placeholders = ",".join("?" for _ in seqs)
            with self.connection:
                cursor = self.connection.execute(f"DELETE FROM spool WHERE seq IN ({placeholders})", seqs)
            self.refresh_occupancy()
            return max(0, cursor.rowcount), more

    def enforce_cap(self, max_pending: int) -> int:
        """Report (never evict) pending rows above the count budget.

        Pending rows are unconfirmed source data: they are never marked DEAD or deleted to make
        room. The publisher handles :class:`SpoolCapacityExceeded` and rejects *new* spills with an explicit,
        counted acquisition gap instead (plan §4.1(6) "reject and alert, never silently drop").
        Returns the number of pending rows dropped, which is always 0.
        """
        with self._lock:
            count = self.pending_count()
            over = count > max_pending
            if over and not self._count_alarm:
                logger.error(
                    "Spool holds %d pending rows (> budget %d); new outage spills are rejected until it drains",
                    count,
                    max_pending,
                )
            self._count_alarm = over
            return 0

    def db_bytes(self) -> int:
        total = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(self.path) + suffix)
            if p.exists():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
        return total

    def enforce_byte_cap(self, max_bytes: int) -> int:
        """Reclaim space from terminal rows; never evict pending observations.

        Terminal rows (ACKED/QUARANTINED/DEAD) are deleted in bounded chunks and the WAL is
        checkpointed. The file is only VACUUMed when the live data is small, so the spool lock
        is never held for a long full-database copy while emit/flush wait on it. Freed pages are
        reused by SQLite, so an un-vacuumed file does not grow further. Returns the number of
        (terminal) rows removed.
        """
        if max_bytes <= 0:
            return 0
        with self._lock:
            if self.db_bytes() <= max_bytes:
                self.refresh_occupancy()
                return 0
            self._checkpoint()
            terminal_removed = 0
            for _ in range(10):
                if self._occupied_bytes() <= max_bytes and self.path.stat().st_size <= max_bytes:
                    break
                with self.connection:
                    cur = self.connection.execute(
                        """
                        DELETE FROM spool WHERE seq IN (
                            SELECT seq FROM spool WHERE state IN ('ACKED', 'QUARANTINED', 'DEAD')
                            ORDER BY created_at, seq LIMIT 5000
                        )
                        """
                    )
                terminal_removed += max(0, cur.rowcount)
                if cur.rowcount == 0:
                    break
            occupied = self._occupied_bytes()
            if self.path.stat().st_size > max_bytes and occupied <= VACUUM_MAX_LIVE_BYTES:
                try:
                    self.connection.execute("VACUUM")
                except sqlite3.Error:
                    logger.warning("Spool VACUUM skipped during byte cap maintenance", exc_info=True)
            self._checkpoint()
            self.refresh_occupancy()
            over = self._occupied_estimate > max_bytes
            if over and not self._bytes_alarm:
                logger.error(
                    "Spool pending data occupies %d bytes (> budget %d); new outage spills are rejected until it drains",
                    self._occupied_estimate,
                    max_bytes,
                )
            self._bytes_alarm = over
            if terminal_removed:
                logger.info("Spool byte cap maintenance removed %d terminal rows", terminal_removed)
            return terminal_removed

    def _checkpoint(self) -> bool:
        try:
            timeout = int(self.connection.execute("PRAGMA busy_timeout").fetchone()[0])
            self.connection.execute("PRAGMA busy_timeout=0")
            try:
                busy = self.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
            finally:
                self.connection.execute(f"PRAGMA busy_timeout={timeout}")
        except sqlite3.Error:
            logger.warning("Spool WAL checkpoint failed", exc_info=True)
            return False
        return not busy

    def _occupied_bytes(self) -> int:
        page_size = int(self.connection.execute("PRAGMA page_size").fetchone()[0])
        page_count = int(self.connection.execute("PRAGMA page_count").fetchone()[0])
        free_pages = int(self.connection.execute("PRAGMA freelist_count").fetchone()[0])
        return page_size * (page_count - free_pages)

    def refresh_occupancy(self) -> int:
        """Re-measure bytes used by live pages (pending + not yet pruned terminal rows)."""
        with self._lock:
            try:
                self._occupied_estimate = self._occupied_bytes()
            except sqlite3.Error:
                pass
            return self._occupied_estimate

    def occupied_bytes(self) -> int:
        return self._occupied_estimate

    def is_full(self, max_pending: int, max_bytes: int) -> bool:
        """True when a new spill would exceed the count or byte budget (cheap; uses cached occupancy)."""
        if max_pending > 0 and self._pending >= max_pending:
            return True
        return max_bytes > 0 and (self._bytes_alarm or self._occupied_estimate >= max_bytes)

    def pending_count(self) -> int:
        return self._pending
    def count_by_state(self) -> dict[str, int]:
        with self._lock:
            return {row[0]: int(row[1]) for row in self.connection.execute("SELECT state, count(*) FROM spool GROUP BY state")}

    def close(self) -> None:
        with self._lock:
            self.connection.close()
