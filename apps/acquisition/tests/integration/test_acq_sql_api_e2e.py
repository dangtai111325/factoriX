"""Full-stack SQL Snapshot verification: Center HTTP API -> Acquisition -> PG17 -> RabbitMQ."""

from __future__ import annotations

import asyncio
import os
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient

from acq_int_helpers import (
    TwoLaneConsumer,
    assert_isolated_test_env,
    cleanup_broker_topology,
    delivered_observations,
    isolated_broker_cfg,
    start_runtime,
    stop_runtime,
)
from factorix.domain.canonical import CanonicalObservation
from factorix.platform.broker import ConsumeOutcome, RabbitMQPublisher
from factorix.platform.security import decrypt_secret
from factorix_acquisition.config_provider import (
    ConfigProvider,
    LkgSnapshotStore,
    PgLeaderLock,
    PgNotifyListener,
    PgSecretStore,
)
from factorix_acquisition.pg_control import PgControlPlane
from factorix_acquisition.publisher import ObservationPublisher
from factorix_acquisition.runtime import AcquisitionRuntime
from factorix_acquisition.spool import AcquisitionSpool

_ADMIN_LOGIN = "sqladmin"
_ADMIN_PASSWORD = "Sql-E2E-Pass-9!"


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


async def _poll_commission(client: AsyncClient, headers: dict[str, str], job_id: str) -> dict:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 20.0
    while True:
        response = await client.get(f"/api/v1/commissioning/{job_id}", headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        if body["status"] in {"COMPLETED", "FAILED", "CANCELLED", "TIMEOUT"}:
            return body
        assert loop.time() < deadline, f"commissioning job {job_id} stayed {body['status']}"
        await asyncio.sleep(0.1)


@pytest.mark.asyncio
async def test_sql_snapshot_center_api_to_acquisition_rabbitmq_e2e(pg_pool, tmp_path):
    pool, dsn = pg_pool
    _, amqp_url, mgmt_url, data_key = assert_isolated_test_env()
    parsed = urlparse(dsn)
    pg_host = parsed.hostname or "postgres-test"
    pg_port = parsed.port or 5432
    db_name = parsed.path.lstrip("/")
    bootstrap_token = os.environ["FACTORIX_BOOTSTRAP_TOKEN"]

    table = "public.fx_sql_e2e_snapshot"
    reader_role = f"fx_sql_reader_{secrets.token_hex(6)}"
    reader_password = secrets.token_hex(24)
    observed_at = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(seconds=5)
    single_query = f"SELECT temperature, observed_at AS recorded_at FROM {table} WHERE machine_id = :machine_id"
    multi_query = f"SELECT temperature, humidity, observed_at AS recorded_at FROM {table} ORDER BY machine_id"

    broker_config = isolated_broker_cfg(amqp_url, mgmt_url)
    broker = RabbitMQPublisher(broker_config)
    consumer: TwoLaneConsumer | None = None
    runtime_task: asyncio.Task[None] | None = None
    center_db = None
    observations: list[CanonicalObservation] = []
    good_seen = asyncio.Event()
    multi_failed = asyncio.Event()

    async def receive(message):
        for observation in delivered_observations(message):
            observations.append(observation)
            if observation.quality.value == "GOOD" and observation.value == 31.75:
                good_seen.set()
            if observation.quality.value == "BAD" and observation.quality_reason == "SQL_MULTIPLE_ROWS":
                multi_failed.set()
        return ConsumeOutcome.ACK

    try:
        async with pool.acquire() as pg:
            await pg.execute(
                f"CREATE TABLE {table} ("
                "machine_id TEXT PRIMARY KEY, temperature DOUBLE PRECISION NOT NULL, "
                "humidity DOUBLE PRECISION NOT NULL, observed_at TIMESTAMPTZ NOT NULL)"
            )
            await pg.execute(
                f"INSERT INTO {table} (machine_id, temperature, humidity, observed_at) VALUES ($1,$2,$3,$4), ($5,$6,$7,$8)",
                "fixture-1", 31.75, 61.5, observed_at,
                "fixture-2", 42.5, 62.25, observed_at + timedelta(seconds=1),
            )
            await pg.execute(f"CREATE ROLE {reader_role} LOGIN PASSWORD '{reader_password}'")
            await pg.execute(f"GRANT USAGE ON SCHEMA public TO {reader_role}")
            await pg.execute(f"GRANT SELECT ON {table} TO {reader_role}")

        consumer = TwoLaneConsumer(broker_config, receive)
        spool = AcquisitionSpool(tmp_path / "sql-spool.sqlite")
        publisher = ObservationPublisher(broker, spool)
        runtime = AcquisitionRuntime(
            config_provider=ConfigProvider(pool, PgSecretStore(data_key, pool), LkgSnapshotStore(tmp_path / "sql-lkg.json")),
            control_plane=PgControlPlane(pool, instance_id="sql-e2e-acq-1"),
            publisher=publisher,
            allowlist=[f"{pg_host}:{pg_port}"],
            leader_lock=PgLeaderLock(dsn, lock_key=910_001_001),
            notify_listener=PgNotifyListener(dsn),
            health_path=tmp_path / "sql-health.json",
            heartbeat_s=0.3,
            config_s=1.0,
            commands_s=0.3,
            leader_probe_s=0.2,
            min_degrade_s=0.0,
        )
        await broker.start()
        await consumer.start()
        runtime_task = await start_runtime(runtime)

        from factorix.platform.settings import get_settings

        get_settings.cache_clear()
        from factorix.transport.app import app
        import factorix.platform.db as center_db_module

        center_db = center_db_module
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://localhost") as client:
            boot = await client.post(
                "/api/v1/auth/bootstrap",
                headers={"X-Bootstrap-Token": bootstrap_token},
                json={
                    "login": _ADMIN_LOGIN,
                    "email": "sqladmin@example.test",
                    "password": _ADMIN_PASSWORD,
                    "display_name": "SQL E2E",
                    "tenant_code": "sqle2e",
                },
            )
            assert boot.status_code == 201, boot.text
            login = await client.post("/api/v1/auth/login", json={"login": _ADMIN_LOGIN, "password": _ADMIN_PASSWORD})
            assert login.status_code == 200, login.text
            csrf = client.cookies.get("fx_csrf")
            assert csrf
            headers = {"X-CSRF-Token": csrf}
            assert (await client.get("/api/v1/auth/me", headers=headers)).json()["login"] == _ADMIN_LOGIN
            async with AsyncClient(transport=transport, base_url="http://localhost") as anonymous:
                assert (await anonymous.get("/api/v1/connections")).status_code == 401

            no_csrf = await client.post("/api/v1/sites", json={"code": "NOCSRF", "name": "No CSRF", "timezone": "UTC"})
            assert no_csrf.status_code == 403 and no_csrf.json()["error"]["code"] == "CSRF"

            site = await client.post(
                "/api/v1/sites", headers=headers, json={"code": "SQLE2E", "name": "SQL E2E Site", "timezone": "UTC"}
            )
            assert site.status_code == 201, site.text
            site_id = site.json()["id"]
            machine = await client.post(
                "/api/v1/resources",
                headers=headers,
                json={"type_key": "machine", "code": "SQL-M1", "name": "SQL Machine 1", "site_id": site_id},
            )
            assert machine.status_code == 201, machine.text
            resource_id = machine.json()["id"]

            connection_response = await client.post(
                "/api/v1/connections",
                headers=headers,
                json={
                    "name": "SQL E2E PG17",
                    "site_id": site_id,
                    "protocol": "sql_database",
                    "config": {
                        "engine": "postgresql",
                        "host": pg_host,
                        "port": pg_port,
                        "database": db_name,
                        "username": reader_role,
                        "tls_mode": "disable",
                        "connect_timeout_ms": 3000,
                        "query_timeout_ms": 3000,
                        "pool_size": 1,
                    },
                    "secret_input": reader_password,
                },
            )
            assert connection_response.status_code == 201, connection_response.text
            connection = connection_response.json()
            connection_id = connection["id"]
            assert connection["protocol_key"] == "sql_database"
            assert connection["secret_configured"] is True
            assert reader_password not in connection_response.text

            secret_row = await pool.fetchrow(
                "SELECT c.secret_ref, s.ciphertext FROM connections c JOIN secret_store s ON s.id = c.secret_ref "
                "WHERE c.id = $1 AND c.tenant_id = $2",
                UUID(connection_id),
                UUID(boot.json()["tenant_id"]),
            )
            assert secret_row is not None
            ciphertext = bytes(secret_row["ciphertext"])
            assert reader_password.encode() not in ciphertext
            assert decrypt_secret(data_key, ciphertext) == reader_password

            connectivity = await client.post(
                f"/api/v1/connections/{connection_id}/tests", headers=headers, json={"mode": "CONNECTIVITY"}
            )
            assert connectivity.status_code == 202, connectivity.text
            connectivity_job = await _poll_commission(client, headers, connectivity.json()["job_id"])
            assert connectivity_job["status"] == "COMPLETED", connectivity_job
            stages = {stage["stage"]: stage["status"] for stage in connectivity_job["stages_json"]}
            assert stages["REACH"] == "PASSED" and stages["AUTH"] == "PASSED" and stages["PROTOCOL"] == "PASSED"

            async def preview(query: str, parameters: dict, *, preview_limit: int = 10) -> dict:
                response = await client.post(
                    f"/api/v1/connections/{connection_id}/query-preview",
                    headers=headers,
                    json={
                        "source_config": {
                            "kind": "sql_query",
                            "mode": "SNAPSHOT",
                            "query": query,
                            "parameters": parameters,
                            "timestamp_column": "recorded_at",
                            "max_rows": 1,
                            "query_timeout_ms": 3000,
                        },
                        "preview_limit": preview_limit,
                    },
                )
                assert response.status_code == 202, response.text
                job = await _poll_commission(client, headers, response.json()["job_id"])
                assert job["status"] == "COMPLETED", job
                return job["samples_json"]["preview"]

            preview_zero = await preview(single_query, {"machine_id": "fixture-missing"})
            assert preview_zero["rows"] == [] and preview_zero["truncated"] is False
            assert {column["name"] for column in preview_zero["columns"]} == {"temperature", "recorded_at"}

            preview_one = await preview(single_query, {"machine_id": "fixture-1"})
            assert len(preview_one["rows"]) == 1 and preview_one["truncated"] is False
            assert preview_one["rows"][0]["temperature"] == 31.75
            assert _parse_time(preview_one["rows"][0]["recorded_at"]) == observed_at

            preview_multi = await preview(multi_query, {})
            assert len(preview_multi["rows"]) == 2 and preview_multi["truncated"] is False
            assert {row["temperature"] for row in preview_multi["rows"]} == {31.75, 42.5}

            for unsafe in (
                f"DELETE FROM {table}",
                f"UPDATE {table} SET temperature = 0",
                f"SELECT temperature FROM {table} FOR UPDATE",
                "SELECT 1; SELECT 2",
            ):
                denied = await client.post(
                    f"/api/v1/connections/{connection_id}/query-preview",
                    headers=headers,
                    json={
                        "source_config": {
                            "kind": "sql_query",
                            "mode": "SNAPSHOT",
                            "query": unsafe,
                            "parameters": {},
                            "timestamp_column": None,
                            "max_rows": 1,
                            "query_timeout_ms": 3000,
                        },
                        "preview_limit": 10,
                    },
                )
                assert denied.status_code == 422, (unsafe, denied.text)
                assert denied.json()["error"]["code"] == "SQL_READ_ONLY", (unsafe, denied.text)
            assert await pool.fetchval(f"SELECT count(*) FROM {table}") == 2

            unsafe_job = await client.post(
                "/api/v1/jobs",
                headers=headers,
                json={
                    "connection_id": connection_id,
                    "name": "Unsafe SQL Job",
                    "mode": "POLL",
                    "interval_ms": 300,
                    "timeout_ms": 3000,
                    "enabled": True,
                    "source_config_json": {
                        "kind": "sql_query",
                        "mode": "SNAPSHOT",
                        "query": f"DELETE FROM {table}",
                        "parameters": {},
                        "timestamp_column": None,
                        "max_rows": 1,
                        "query_timeout_ms": 3000,
                    },
                },
            )
            assert unsafe_job.status_code == 422 and unsafe_job.json()["error"]["code"] == "SQL_READ_ONLY"

            single_source = {
                "kind": "sql_query",
                "mode": "SNAPSHOT",
                "query": single_query,
                "parameters": {"machine_id": "fixture-1"},
                "timestamp_column": "recorded_at",
                "max_rows": 1,
                "query_timeout_ms": 3000,
            }
            single_job_response = await client.post(
                "/api/v1/jobs",
                headers=headers,
                json={
                    "connection_id": connection_id,
                    "name": "SQL Snapshot Single",
                    "mode": "POLL",
                    "interval_ms": 300,
                    "timeout_ms": 3000,
                    "enabled": True,
                    "source_config_json": single_source,
                },
            )
            assert single_job_response.status_code == 200, single_job_response.text
            single_job_id = single_job_response.json()["id"]
            single_bulk = await client.post(
                "/api/v1/signals/bulk",
                headers=headers,
                json={
                    "resource_id": resource_id,
                    "atomic": True,
                    "items": [
                        {
                            "key": "sql_temp",
                            "name": "SQL Temperature",
                            "data_type": "float64",
                            "unit": "C",
                            "expected_interval_ms": 300,
                            "source_field": {
                                "acquisition_job_id": single_job_id,
                                "address_kind": "sql_database",
                                "address": {"column": "temperature", "native_type": "float64"},
                            },
                        }
                    ],
                },
            )
            assert single_bulk.status_code == 201, single_bulk.text
            single_signal_id = single_bulk.json()["created"][0]

            multi_source = {
                "kind": "sql_query",
                "mode": "SNAPSHOT",
                "query": multi_query,
                "parameters": {},
                "timestamp_column": "recorded_at",
                "max_rows": 1,
                "query_timeout_ms": 3000,
            }
            multi_job_response = await client.post(
                "/api/v1/jobs",
                headers=headers,
                json={
                    "connection_id": connection_id,
                    "name": "SQL Snapshot MultiRow",
                    "mode": "POLL",
                    "interval_ms": 300,
                    "timeout_ms": 3000,
                    "enabled": True,
                    "source_config_json": multi_source,
                },
            )
            assert multi_job_response.status_code == 200, multi_job_response.text
            multi_job_id = multi_job_response.json()["id"]
            multi_bulk = await client.post(
                "/api/v1/signals/bulk",
                headers=headers,
                json={
                    "resource_id": resource_id,
                    "atomic": True,
                    "items": [
                        {
                            "key": "sql_multi_temp",
                            "name": "SQL Multi Temperature",
                            "data_type": "float64",
                            "unit": "C",
                            "expected_interval_ms": 300,
                            "source_field": {
                                "acquisition_job_id": multi_job_id,
                                "address_kind": "sql_database",
                                "address": {"column": "temperature", "native_type": "float64"},
                            },
                        },
                        {
                            "key": "sql_multi_humidity",
                            "name": "SQL Multi Humidity",
                            "data_type": "float64",
                            "unit": "%",
                            "expected_interval_ms": 300,
                            "source_field": {
                                "acquisition_job_id": multi_job_id,
                                "address_kind": "sql_database",
                                "address": {"column": "humidity", "native_type": "float64"},
                            },
                        },
                    ],
                },
            )
            assert multi_bulk.status_code == 201, multi_bulk.text
            multi_signal_ids = set(multi_bulk.json()["created"])
            assert len(multi_signal_ids) == 2

            detail = await client.get(f"/api/v1/connections/{connection_id}", headers=headers)
            assert detail.status_code == 200, detail.text
            jobs = {job["name"]: job for job in detail.json()["jobs"]}
            assert jobs["SQL Snapshot Single"]["enabled"] is True
            assert jobs["SQL Snapshot Single"]["field_count"] == 1
            assert jobs["SQL Snapshot Single"]["source_config_json"]["query"] == single_query
            assert jobs["SQL Snapshot MultiRow"]["enabled"] is True
            assert jobs["SQL Snapshot MultiRow"]["field_count"] == 2

            binding = await pool.fetchrow(
                "SELECT j.name AS job_name, sf.address_json->>'column' AS column_name, sf.native_datatype "
                "FROM signal_bindings b JOIN source_fields sf ON sf.id = b.source_field_id "
                "JOIN acquisition_jobs j ON j.id = sf.acquisition_job_id "
                "WHERE b.signal_id = $1 AND b.enabled = TRUE AND b.valid_to IS NULL",
                UUID(single_signal_id),
            )
            assert binding is not None
            assert binding["job_name"] == "SQL Snapshot Single"
            assert binding["column_name"] == "temperature"
            assert binding["native_datatype"] == "float64"

            await asyncio.wait_for(good_seen.wait(), 20.0)
            await asyncio.wait_for(multi_failed.wait(), 20.0)

            loop = asyncio.get_running_loop()
            deadline = loop.time() + 10.0
            while True:
                bad_signals = {
                    str(obs.signal_id)
                    for obs in observations
                    if str(obs.signal_id) in multi_signal_ids
                    and obs.quality.value == "BAD"
                    and obs.quality_reason == "SQL_MULTIPLE_ROWS"
                }
                if bad_signals >= multi_signal_ids:
                    break
                assert loop.time() < deadline, f"missing BAD multi-row observations: {bad_signals}"
                await asyncio.sleep(0.1)

            good_for_valid = [
                obs
                for obs in observations
                if str(obs.signal_id) == single_signal_id and obs.quality.value == "GOOD" and obs.value == 31.75
            ]
            assert good_for_valid, observations
            observation = good_for_valid[0]
            assert observation.value == 31.75
            assert observation.value_type == "float64"
            assert observation.unit == "C"
            assert observation.quality.value == "GOOD"
            assert observation.acquired_at.tzinfo is not None
            assert observation.source_time == observed_at
            assert observation.provenance is not None
            assert observation.provenance.protocol == "sql_database"
            assert observation.provenance.connection_id == UUID(connection_id)
            assert observation.provenance.job_id == UUID(single_job_id)
            assert observation.source_field_id is not None
            assert observation.source_sequence is not None and observation.source_sequence >= 1

            multi_observations = [obs for obs in observations if str(obs.signal_id) in multi_signal_ids]
            assert multi_observations
            assert {str(obs.signal_id) for obs in multi_observations} == multi_signal_ids
            assert all(
                obs.quality.value == "BAD" and obs.quality_reason == "SQL_MULTIPLE_ROWS" and obs.value is None
                for obs in multi_observations
            )
            assert runtime.job_health[multi_job_id].last_error_code == "SQL_MULTIPLE_ROWS"
    finally:
        if runtime_task is not None:
            await stop_runtime(runtime_task)
        if consumer is not None:
            await consumer.stop(drain_timeout_s=5.0)
        await broker.close()
        try:
            await cleanup_broker_topology(broker_config)
        finally:
            if center_db is not None and center_db._engine is not None:
                engine = center_db._engine
                center_db._engine = None
                center_db._session_factory = None
                await engine.dispose()
            async with pool.acquire() as pg:
                await pg.execute(f"DROP TABLE IF EXISTS {table}")
                exists = await pg.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", reader_role)
                if exists:
                    await pg.execute(f"DROP OWNED BY {reader_role}")
                    await pg.execute(f"DROP ROLE {reader_role}")
