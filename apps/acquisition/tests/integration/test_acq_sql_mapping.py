"""Snapshot mapping test on a disposable database. No table creation or mutation."""

import os
from urllib.parse import unquote, urlsplit

import asyncpg
import pytest

from factorix.domain.network import parse_allowlist
from factorix_acquisition.commissioning import Commissioner
from factorix_acquisition.config_provider import to_asyncpg_dsn


@pytest.mark.asyncio
async def test_live_snapshot_conversion_and_timestamp_before_start():
    if os.getenv("FACTORIX_ENVIRONMENT") != "test" or os.getenv("FACTORIX_ENABLE_DESTRUCTIVE_TESTS") != "YES_I_USE_EPHEMERAL_DB":
        pytest.skip("Requires the ephemeral test database.")
    dsn = to_asyncpg_dsn(os.environ["FACTORIX_DATABASE_URL"])
    parsed = urlsplit(dsn)
    assert parsed.hostname in {"127.0.0.1", "localhost", "postgres-test"} and parsed.path == "/factorix_test"
    db = await asyncpg.connect(dsn)
    try:
        user = await db.fetchval("SELECT current_user")
    finally:
        await db.close()

    results = []

    async def report(job_id, body):
        results.append(body)

    # The CI service requires password auth. Keep the fixture password out of
    # the job and resolve it through the same secret callback as the collector.
    password = unquote(parsed.password) if parsed.password is not None else None
    secret_ref = "fixture-postgres" if password is not None else None

    async def credential(ref):
        assert ref == secret_ref and password is not None
        return password

    host, port = parsed.hostname, parsed.port or 5432
    config = {
        "engine": "postgresql", "host": host, "port": port, "database": "factorix_test",
        "username": user, "tls_mode": "disable",
    }
    commissioner = Commissioner(report, lambda p, c: parse_allowlist([f"{host}:{port}"]), credential)

    async def run(value, *, timestamp="'2026-05-08T21:20:00Z'", nullable=False, native="uint8", target="int64"):
        await commissioner.run({
            "id": "job", "protocol": "sql_database", "config_json": config, "secret_ref": secret_ref,
            "fields": [{"key": "test", "data_type": target,
                        "address": {"column": "v", "native_type": native, "nullable": nullable}}],
            "source_config": {
                "query": f"SELECT {value} AS v, {timestamp} AS captured", "timestamp_column": "captured",
            },
            "mode": "FULL",
        })
        return results[-1]

    good = await run("246")
    assert good["status"] == "PASSED", good
    assert good["samples"]["test"] == 246
    assert (await run("NULL", nullable=True))["status"] == "PASSED"
    for value, reason in [("NULL", "NULL_VALUE"), ("256", "OUT_OF_RANGE"), ("-1", "OUT_OF_RANGE"), ("'abc'", "TYPE")]:
        failure = await run(value)
        assert failure["status"] == "FAILED" and reason in failure["diagnostic"], failure
    for timestamp in ("'2026-02-30'", "NULL"):
        failure = await run("246", timestamp=timestamp)
        assert failure["status"] == "FAILED" and failure["error_code"] == "SQL_TIMESTAMP_INVALID", failure
    failure = await run("246", target="bool")
    assert failure["status"] == "FAILED" and "TYPE_MISMATCH" in failure["diagnostic"]
    failure = await run("9223372036854775808", native="uint64")
    assert failure["status"] == "FAILED" and "INVALID_VALUE" in failure["diagnostic"], failure
