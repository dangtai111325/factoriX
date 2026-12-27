"""Run the gap SELECT over a deterministic in-memory fixture, no production services."""
from datetime import datetime, timedelta, timezone
import sqlite3
from uuid import UUID, uuid4

import pytest

from factorix.application.replication import delivery
from factorix.platform.errors import AppError
from factorix.transport.http.routers import sync


NOW = datetime(2026, 12, 28, 0, 0, 0, 123456, timezone.utc)
SITE = uuid4()
POINT = uuid4()


@pytest.fixture
def reader(monkeypatch):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.create_function("statement_timestamp", 0, NOW.isoformat)
    db.executescript("""
        CREATE TABLE replication_gap_ranges (
            id TEXT, tenant_id TEXT, origin_installation_id TEXT, mapped_source_id TEXT,
            stream_kind TEXT, source_epoch INTEGER, from_ts TEXT, to_ts TEXT, from_seq INTEGER,
            to_seq INTEGER, reason TEXT, estimated_count INTEGER, resolution TEXT, created_at TEXT,
            updated_at TEXT, peer_trust_id TEXT, stream_generation TEXT);
        CREATE TABLE signal_definitions (id TEXT, tenant_id TEXT, display_name TEXT, key TEXT);
        CREATE TABLE output_groups (id TEXT, tenant_id TEXT, display_name TEXT);
    """)

    async def fetch_all(_session, sql, params):
        args = {key: (value.isoformat() if isinstance(value, datetime) else
                      str(value) if isinstance(value, UUID) else value) for key, value in params.items()}
        # SQLite stores this fixture's timestamps as ISO text. Use the equivalent
        # affinity here. The migrated PG integration exercises the real cast.
        assert "CAST(:as_of AS timestamptz)" in sql
        sql = sql.replace("CAST(:as_of AS timestamptz)", "CAST(:as_of AS TEXT)")
        rows = [dict(row) for row in db.execute(sql, args).fetchall()]
        for row in rows:
            for field in ("created_at", "as_of"):
                if row[field]:
                    row[field] = datetime.fromisoformat(row[field])
        return rows

    def add(tenant, start, count, ts=NOW):
        db.executemany("""
            INSERT INTO replication_gap_ranges
            (id, tenant_id, origin_installation_id, mapped_source_id, stream_kind, source_epoch,
             reason, resolution, created_at)
            VALUES (?, ?, ?, ?, 'signal_operational', 1, 'CAPTURE_FAILED', ?, ?)""",
            [(str(UUID(int=i)), str(tenant), str(SITE), str(POINT),
              "RECOVERED" if i == 1 else "UNRESOLVED", ts.isoformat()) for i in range(start, start + count)])
        db.execute("INSERT OR IGNORE INTO signal_definitions SELECT ?,?,?,? WHERE NOT EXISTS "
                   "(SELECT 1 FROM signal_definitions WHERE tenant_id = ?)",
                   (str(POINT), str(tenant), f"Pressure {tenant}", "p", str(tenant)))

    monkeypatch.setattr(delivery, "fetch_all", fetch_all)
    try:
        yield add
    finally:
        db.close()


@pytest.mark.asyncio
async def test_gap_pages_keep_ties_ordered_and_local_during_new_capture(reader):
    tenant = uuid4()
    principal = {"tenant_id": str(tenant), "admin_id": str(uuid4())}
    reader(tenant, 1, 428)
    reader(uuid4(), 501, 1)
    page = await sync.sync_gaps(session=None, principal=principal)
    assert page["items"] == await delivery.list_gaps(None, tenant_id=tenant)
    assert page["scope"] == "LOCAL" and page["as_of"] == NOW.isoformat()
    assert page["total"] == 428 and page["unresolved"] == 427
    assert page["items"][0]["source_label"] == f"Pressure {tenant}"
    assert len(page["items"]) == 200
    ids = [row["id"] for row in page["items"]]
    reader(tenant, 429, 1, NOW + timedelta(microseconds=1))
    for expected in (200, 28):
        page = await sync.sync_gaps(session=None, principal=principal, cursor=page["next_cursor"])
        assert len(page["items"]) == expected
        assert page["total"] == 428 and page["unresolved"] == 427
        ids.extend(row["id"] for row in page["items"])
    assert page["next_cursor"] is None
    assert ids == [str(UUID(int=i)) for i in range(428, 0, -1)]
    empty = await delivery.list_gap_page(None, tenant_id=uuid4())
    assert empty["items"] == [] and empty["total"] == empty["unresolved"] == 0
    assert empty["scope"] == "LOCAL" and empty["next_cursor"] is None


@pytest.mark.asyncio
async def test_exact_page_boundary_and_cursor_timestamp_precision(reader):
    tenant = uuid4()
    reader(tenant, 1, 1)
    reader(tenant, 2, 1, NOW - timedelta(microseconds=1))
    page = await delivery.list_gap_page(None, tenant_id=tenant, limit=2)
    assert len(page["items"]) == 2 and page["next_cursor"] is None
    first = await delivery.list_gap_page(None, tenant_id=tenant, limit=1)
    second = await delivery.list_gap_page(None, tenant_id=tenant, limit=1, cursor=first["next_cursor"])
    assert [first["items"][0], second["items"][0]] == page["items"]


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [
    {"limit": 0}, {"limit": 201}, {"cursor": ""}, {"cursor": "bad"}, {"cursor": "x" * 129},
    {"cursor": f"{NOW.isoformat()}|2026-01-01|{SITE}"},
    {"cursor": f"{NOW.isoformat()}|{(NOW + timedelta(seconds=1)).isoformat()}|{SITE}"},
])
async def test_bad_gap_query_rejected_before_db(options):
    with pytest.raises(AppError) as error:
        await delivery.list_gap_page(None, tenant_id=uuid4(), **options)
    assert error.value.status == 422
