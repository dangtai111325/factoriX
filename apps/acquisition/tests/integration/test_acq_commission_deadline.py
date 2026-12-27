"""The test uses TEMP tables on an explicitly enabled private test database only."""

from datetime import datetime, timedelta, timezone
import json
import os
import time
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import pytest

from factorix.application.collector.commissioning import _set_deadline
from factorix_acquisition.config_provider import to_asyncpg_dsn
from factorix_acquisition.pg_control import PgControlPlane


@pytest.mark.asyncio
async def test_deadline_expiry_reassignment_and_terminal_status_fence_late_results():
    if os.getenv("FACTORIX_ENVIRONMENT") != "test" or os.getenv("FACTORIX_ENABLE_DESTRUCTIVE_TESTS") != "YES_I_USE_EPHEMERAL_DB":
        pytest.skip("Requires the ephemeral test database.")
    dsn = to_asyncpg_dsn(os.environ["FACTORIX_DATABASE_URL"])
    parsed = urlsplit(dsn)
    assert parsed.hostname in {"127.0.0.1", "localhost", "postgres-test"} and parsed.path == "/factorix_test"
    async with asyncpg.create_pool(dsn, min_size=1, max_size=1) as pool:
        tenant, cid = uuid4(), uuid4()
        async with pool.acquire() as db:
            await db.execute("""
                CREATE TEMP TABLE connections (
                    id uuid PRIMARY KEY, tenant_id uuid, protocol text, config_json jsonb, endpoint_redacted text, secret_ref uuid, version integer DEFAULT 1
                );
                CREATE TEMP TABLE commissioning_jobs (
                    id uuid PRIMARY KEY, connection_id uuid, started_at timestamptz, completed_at timestamptz, status text,
                    stages_json jsonb, samples_json jsonb, error_code text, diagnostic text
                );
            """)
            await db.execute("INSERT INTO connections VALUES ($1, $2, 'mqtt', '{}', 'test', NULL)", cid, tenant)
            for seconds, budget in [(5, 30), (25, 45), (30, 50), (60, 80), (0, 30)]:
                meta = {"command_type": "CAPTURE", "seconds": seconds}
                now = _set_deadline(meta)
                assert meta["timeout_seconds"] == budget
                assert datetime.fromisoformat(meta["deadline_at"]) - now == timedelta(seconds=budget)
                if not seconds:
                    meta["deadline_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
                await db.execute("""
                    INSERT INTO commissioning_jobs(id, connection_id, started_at, status, stages_json, samples_json)
                    VALUES ($1, $2, $3, 'PENDING', '[]', $4::jsonb)
                """, uuid4(), cid, now, json.dumps({"meta": meta}))
        control = PgControlPlane(pool)
        claimed = await control.claim_commissioning_jobs(limit=10)
        assert sorted(job["seconds"] for job in claimed) == [5, 25, 30, 60]
        for job in claimed:
            duration = max(30, job["seconds"] + 20)
            assert duration - 3 < job["_deadline"] - time.monotonic() <= duration
            body = {"_claimed_at": job["_claimed_at"], "status": "PASSED"}
            async with pool.acquire() as db:
                if job["seconds"] == 25:
                    await db.execute("UPDATE commissioning_jobs SET status = 'FAILED' WHERE id = $1", job["id"])
                elif job["seconds"] == 30:
                    await db.execute("UPDATE commissioning_jobs SET started_at = started_at + interval '1s' WHERE id = $1", job["id"])
                elif job["seconds"] == 60:
                    await db.execute("""
                        UPDATE commissioning_jobs
                           SET samples_json = jsonb_set(samples_json, '{meta,deadline_at}', to_jsonb(now() - interval '1s'))
                         WHERE id = $1
                    """, job["id"])
            await control.finish_commissioning(job["id"], body)
            async with pool.acquire() as db:
                status = await db.fetchval("SELECT status FROM commissioning_jobs WHERE id = $1", job["id"])
                assert status == {5: "PASSED", 25: "FAILED", 30: "RUNNING", 60: "RUNNING"}[job["seconds"]]

        # A consent given for an older POST connection cannot implicitly approve a new endpoint.
        async with pool.acquire() as db:
            new_id = uuid4()
            await db.execute("UPDATE connections SET protocol='http', version=2 WHERE id=$1", cid)
            meta = {"command_type": "CAPTURE", "seconds": 5, "approved_post_version": 1}
            now = _set_deadline(meta)
            await db.execute("""
                INSERT INTO commissioning_jobs(id, connection_id, started_at, status, stages_json, samples_json)
                VALUES ($1, $2, $3, 'PENDING', '[]', $4::jsonb)
            """, new_id, cid, now, json.dumps({"meta": meta}))
        [stale] = await control.claim_commissioning_jobs()
        assert stale["connection_version"] == 2 and stale["approved_post_version"] == 1
        from factorix_acquisition.commissioning import _check_http_approval
        from factorix_acquisition.connectors.errors import ConnectorError
        with pytest.raises(ConnectorError, match="read-only"):
            _check_http_approval(stale, {"POST"})
