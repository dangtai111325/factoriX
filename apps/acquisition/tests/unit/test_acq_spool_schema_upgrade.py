"""Unit tests for C-06/C-07 safe forward-only schema upgrade on pre-existing spool.sqlite files."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from factorix_acquisition.spool import AcquisitionSpool


def test_spool_upgrades_legacy_schema_without_losing_rows(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_spool.sqlite"
    conn = sqlite3.connect(db_path)
    # Create an older spool schema missing data_epoch, signal_id, and attempts
    conn.execute(
        """
        CREATE TABLE spool (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            event_uid TEXT NOT NULL UNIQUE,
            tenant_id TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            payload BLOB NOT NULL,
            config_revision INTEGER NOT NULL,
            state TEXT NOT NULL DEFAULT 'PENDING',
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO spool (event_uid, tenant_id, observed_at, payload, config_revision, state, created_at)
        VALUES ('ev-legacy-1', 't-1', '2026-11-20T00:00:00Z', X'7B7D', 1, 'PENDING', '2026-11-20T00:00:00Z')
        """
    )
    conn.commit()
    conn.close()

    # Opening AcquisitionSpool must upgrade missing columns BEFORE creating indexes and preserve the row
    spool = AcquisitionSpool(db_path)
    try:
        cols = {row["name"] for row in spool.connection.execute("PRAGMA table_info(spool)").fetchall()}
        assert {"data_epoch", "signal_id", "attempts"}.issubset(cols)
        assert spool.pending_count() == 1
        row = spool.connection.execute("SELECT event_uid, data_epoch, attempts, signal_id FROM spool WHERE event_uid = 'ev-legacy-1'").fetchone()
        assert row is not None
        assert row["data_epoch"] == 1
        assert row["attempts"] == 0
        assert row["signal_id"] is None

        # Purging old epochs works cleanly on upgraded DB
        purged = spool.purge_old_epochs({"t-1": 2})
        assert purged == 1
        assert spool.pending_count() == 0
    finally:
        spool.close()

    # Re-opening is completely idempotent
    spool2 = AcquisitionSpool(db_path)
    try:
        assert spool2.pending_count() == 0
    finally:
        spool2.close()
