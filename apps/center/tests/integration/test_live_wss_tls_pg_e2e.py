"""Real Edge-Center Live WSS/TLS + PostgreSQL integration proof (synthetic lab only).

Runs the actual ``EdgeLiveSender`` over pinned TLS against the actual FastAPI
``/api/v1/replication/live`` route on loopback :8443, using two isolated synthetic
PostgreSQL databases (the lab Edge DB and the disposable ``factorix_center_test`` DB).

Covers a real committed ``latest_signal_state`` snapshot, post-commit snapshot ACK
activation on both peers, a committed delta over the same TLS socket, origin isolation
with transactional rollback (including transport activation), and fail-closed runtime TLS
pin/bearer authentication.  No demo endpoint, TDengine, broker, or migrated production
database is touched.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import sys
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import asyncpg
import pytest

LISTEN_PORT = 8443
LIVE_ENDPOINT = f"https://127.0.0.1:{LISTEN_PORT}"
ACTIVE_EPOCH = 2
CATALOG_REV = 1
POLICY_REV = 1

_CENTER_SERVER_SCRIPT = """
import asyncio
import sys

import uvicorn

from factorix.transport.app import app


async def main():
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=8443,
        ssl_certfile=sys.argv[1],
        ssl_keyfile=sys.argv[2],
        log_level="warning",
        access_log=False,
        lifespan="off",
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    while not server.started:
        if task.done():
            task.result()
            return
        await asyncio.sleep(0.02)
    print("CENTER_LIVE_READY", flush=True)
    await asyncio.get_running_loop().run_in_executor(None, sys.stdin.readline)
    server.should_exit = True
    await task


asyncio.run(main())
"""


def _ids() -> dict[str, UUID]:
    names = (
        "edge_tid", "center_tid", "edge_inst", "center_inst", "fleet", "credential",
        "edge_trust", "center_trust", "edge_site", "edge_type", "edge_resource",
        "edge_signal", "center_resource", "center_signal", "obs0", "obs1",
        "other_origin_inst", "other_origin_tenant",
    )
    return {name: uuid4() for name in names}


async def _restore_profile(conn: asyncpg.Connection, previous: asyncpg.Record | None) -> None:
    if previous is None:
        await conn.execute("DELETE FROM installation_profile WHERE singleton_id = 1")
        return
    await conn.execute(
        """
        INSERT INTO installation_profile (singleton_id, installation_id, role, display_name)
        VALUES (1, $1, $2, $3)
        ON CONFLICT (singleton_id) DO UPDATE SET
            installation_id = EXCLUDED.installation_id,
            role = EXCLUDED.role,
            display_name = EXCLUDED.display_name
        """,
        previous["installation_id"], previous["role"], previous["display_name"],
    )


async def _seed_pair(
    edge: asyncpg.Pool,
    center: asyncpg.Pool,
    ids: dict[str, UUID],
    *,
    fingerprint: str,
    raw_token: str,
    base_time: datetime,
) -> tuple[asyncpg.Record | None, asyncpg.Record | None]:
    from factorix.platform.security import encrypt_secret, hash_token
    from factorix.platform.settings import get_settings

    prev_edge = await edge.fetchrow(
        "SELECT installation_id, role, display_name FROM installation_profile WHERE singleton_id = 1"
    )
    prev_center = await center.fetchrow(
        "SELECT installation_id, role, display_name FROM installation_profile WHERE singleton_id = 1"
    )
    try:
        source0 = base_time
        acquired0 = base_time + timedelta(milliseconds=50)
        received0 = base_time + timedelta(milliseconds=100)

        async with edge.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO tenants (id, code, display_name, created_at) VALUES ($1, $2, $3, now())",
                    ids["edge_tid"], f"wss-e-{ids['edge_tid'].hex[:12]}", "Synthetic WSS Edge",
                )
                await conn.execute(
                    """
                    INSERT INTO installation_profile (singleton_id, installation_id, role, display_name)
                    VALUES (1, $1, 'EDGE', 'Synthetic WSS Edge Node')
                    ON CONFLICT (singleton_id) DO UPDATE SET
                        installation_id = EXCLUDED.installation_id,
                        role = EXCLUDED.role,
                        display_name = EXCLUDED.display_name
                    """,
                    ids["edge_inst"],
                )
                await conn.execute(
                    """
                    INSERT INTO telemetry_generations (tenant_id, active_epoch, lifecycle_state, updated_at)
                    VALUES ($1, $2, 'ACTIVE', now())
                    """,
                    ids["edge_tid"], ACTIVE_EPOCH,
                )
                await conn.execute(
                    "INSERT INTO sites (id, tenant_id, code, name, timezone, created_at) "
                    "VALUES ($1, $2, $3, 'WSS Site', 'UTC', now())",
                    ids["edge_site"], ids["edge_tid"], f"S-{ids['edge_tid'].hex[:6]}",
                )
                await conn.execute(
                    "INSERT INTO resource_types (id, tenant_id, key, name, category) "
                    "VALUES ($1, $2, 'machine', 'Machine', 'ASSET')",
                    ids["edge_type"], ids["edge_tid"],
                )
                await conn.execute(
                    """
                    INSERT INTO resources (id, tenant_id, site_id, type_id, code, name, status, version, created_at, updated_at)
                    VALUES ($1, $2, $3, $4, 'M-WSS', 'WSS Synthetic Machine', 'ACTIVE', 1, now(), now())
                    """,
                    ids["edge_resource"], ids["edge_tid"], ids["edge_site"], ids["edge_type"],
                )
                await conn.execute(
                    """
                    INSERT INTO signal_definitions (
                        id, tenant_id, resource_id, key, display_name, data_type, unit, category,
                        expected_interval_ms, status, version, created_at, updated_at
                    ) VALUES ($1, $2, $3, 'wss_temp', 'WSS Synthetic Temperature', 'float64', 'C',
                              'COLLECTED', 1000, 'ACTIVE', 1, now(), now())
                    """,
                    ids["edge_signal"], ids["edge_tid"], ids["edge_resource"],
                )
                await conn.execute(
                    """
                    INSERT INTO latest_signal_state (
                        tenant_id, signal_id, resource_id, observation_id, value_type, value_json,
                        unit, quality, event_time, received_time, source_time, config_revision,
                        origin, updated_at, last_acquired_at, last_value_changed_at, data_epoch,
                        source_sequence, reason_code, event_uid
                    ) VALUES ($1, $2, $3, $4, 'float64', $5::jsonb, 'C', 'GOOD', $6, $7, $8,
                              1, 'LIVE', $9, $10, $10, $11, 1, 'OK', $12)
                    """,
                    ids["edge_tid"], ids["edge_signal"], ids["edge_resource"], ids["obs0"],
                    json.dumps({"v": 10.5}), acquired0, received0, source0, received0, acquired0,
                    ACTIVE_EPOCH, "wss-snapshot-event",
                )
                await conn.execute(
                    "INSERT INTO replica_catalog_revision (tenant_id, current_revision) VALUES ($1, $2)",
                    ids["edge_tid"], CATALOG_REV,
                )
                await conn.execute(
                    """
                    INSERT INTO sync_policies (
                        id, tenant_id, origin_installation_id, revision, default_mode, rules_json, policy_hash
                    ) VALUES ($1, $2, $3, $4, 'LATEST', '[]'::jsonb, 'wss-fixture')
                    """,
                    uuid4(), ids["edge_tid"], ids["edge_inst"], POLICY_REV,
                )
                await conn.execute(
                    """
                    INSERT INTO peer_trust (
                        id, tenant_id, direction, peer_installation_id, peer_tenant_id, peer_role,
                        peer_label, peer_endpoint, peer_tls_fingerprint, credential_id, key_version,
                        encrypted_token, scopes_json, export_scope_json, sync_paused, state, live_transport
                    ) VALUES ($1, $2, 'EDGE_TO_CENTER', $3, $4, 'CENTER', 'Synthetic Center', $5, $6,
                              $7, 1, $8, '["replication"]'::jsonb, '{"mode":"ALL"}'::jsonb,
                              FALSE, 'ACTIVE', 'LEGACY')
                    """,
                    ids["edge_trust"], ids["edge_tid"], ids["center_inst"], ids["center_tid"],
                    LIVE_ENDPOINT, fingerprint, ids["credential"],
                    encrypt_secret(get_settings().data_key, raw_token),
                )

        async with center.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO tenants (id, code, display_name, created_at) VALUES ($1, $2, $3, now())",
                    ids["center_tid"], f"wss-c-{ids['center_tid'].hex[:12]}", "Synthetic WSS Center",
                )
                await conn.execute(
                    """
                    INSERT INTO installation_profile (singleton_id, installation_id, role, display_name)
                    VALUES (1, $1, 'CENTER', 'Synthetic WSS Center Node')
                    ON CONFLICT (singleton_id) DO UPDATE SET
                        installation_id = EXCLUDED.installation_id,
                        role = EXCLUDED.role,
                        display_name = EXCLUDED.display_name
                    """,
                    ids["center_inst"],
                )
                await conn.execute(
                    """
                    INSERT INTO fleet_installations (
                        id, tenant_id, origin_installation_id, origin_tenant_id, label,
                        peer_endpoint, tls_fingerprint, enrollment_state, desired_paused,
                        desired_policy_revision, applied_policy_revision
                    ) VALUES ($1, $2, $3, $4, 'Synthetic WSS Edge', $5, $6, 'CONFIRMED',
                              FALSE, $7, $7)
                    """,
                    ids["fleet"], ids["center_tid"], ids["edge_inst"], ids["edge_tid"],
                    LIVE_ENDPOINT, fingerprint, POLICY_REV,
                )
                await conn.execute(
                    """
                    INSERT INTO peer_trust (
                        id, tenant_id, fleet_installation_id, direction, peer_installation_id,
                        peer_tenant_id, peer_role, peer_label, peer_endpoint, peer_tls_fingerprint,
                        credential_id, key_version, token_hash, scopes_json, export_scope_json,
                        sync_paused, state, live_transport
                    ) VALUES ($1, $2, $3, 'CENTER_TO_EDGE', $4, $5, 'EDGE', 'Synthetic WSS Edge',
                              $6, $7, $8, 1, $9, '["replication"]'::jsonb, '{"mode":"ALL"}'::jsonb,
                              FALSE, 'ACTIVE', 'LEGACY')
                    """,
                    ids["center_trust"], ids["center_tid"], ids["fleet"], ids["edge_inst"],
                    ids["edge_tid"], LIVE_ENDPOINT, fingerprint, ids["credential"], hash_token(raw_token),
                )
                await conn.execute(
                    """
                    INSERT INTO sync_policies (
                        id, tenant_id, fleet_installation_id, origin_installation_id, revision,
                        default_mode, rules_json, policy_hash
                    ) VALUES ($1, $2, $3, $4, $5, 'LATEST', '[]'::jsonb, 'wss-fixture')
                    """,
                    uuid4(), ids["center_tid"], ids["fleet"], ids["edge_inst"], POLICY_REV,
                )
                await conn.execute(
                    """
                    INSERT INTO replica_catalog_state (
                        tenant_id, origin_installation_id, origin_tenant_id, scope_revision, applied_revision
                    ) VALUES ($1, $2, $3, 1, $4)
                    """,
                    ids["center_tid"], ids["edge_inst"], ids["edge_tid"], CATALOG_REV,
                )
                await conn.execute(
                    """
                    INSERT INTO replica_origin_epochs (
                        tenant_id, origin_installation_id, origin_tenant_id, current_epoch
                    ) VALUES ($1, $2, $3, $4)
                    """,
                    ids["center_tid"], ids["edge_inst"], ids["edge_tid"], ACTIVE_EPOCH,
                )
                await conn.execute(
                    """
                    INSERT INTO replica_identity_map (
                        id, tenant_id, origin_installation_id, origin_tenant_id, kind, origin_id, center_id
                    ) VALUES ($1, $2, $3, $4, 'signal', $5, $6)
                    """,
                    uuid4(), ids["center_tid"], ids["edge_inst"], ids["edge_tid"],
                    ids["edge_signal"], ids["center_signal"],
                )
                await conn.execute(
                    """
                    INSERT INTO replica_identity_map (
                        id, tenant_id, origin_installation_id, origin_tenant_id, kind, origin_id, center_id
                    ) VALUES ($1, $2, $3, $4, 'resource', $5, $6)
                    """,
                    uuid4(), ids["center_tid"], ids["edge_inst"], ids["edge_tid"],
                    ids["edge_resource"], ids["center_resource"],
                )
                await conn.execute(
                    """
                    INSERT INTO replica_resources (
                        center_id, tenant_id, origin_installation_id, origin_id, type_key,
                        code, name, status, accessible
                    ) VALUES ($1, $2, $3, $4, 'machine', 'M-WSS', 'WSS Synthetic Machine', 'ACTIVE', TRUE)
                    """,
                    ids["center_resource"], ids["center_tid"], ids["edge_inst"], ids["edge_resource"],
                )
                await conn.execute(
                    """
                    INSERT INTO replica_signals (
                        center_id, tenant_id, origin_installation_id, origin_id, mapped_resource_id,
                        key, display_name, data_type, unit, status, accessible
                    ) VALUES ($1, $2, $3, $4, $5, 'wss_temp', 'WSS Synthetic Temperature',
                              'float64', 'C', 'ACTIVE', TRUE)
                    """,
                    ids["center_signal"], ids["center_tid"], ids["edge_inst"], ids["edge_signal"],
                    ids["center_resource"],
                )
    except BaseException:
        await _cleanup_pair(edge, center, ids, prev_edge, prev_center)
        raise
    return prev_edge, prev_center


async def _cleanup_pair(
    edge: asyncpg.Pool,
    center: asyncpg.Pool,
    ids: dict[str, UUID],
    prev_edge: asyncpg.Record | None,
    prev_center: asyncpg.Record | None,
) -> None:
    async with center.acquire() as conn:
        async with conn.transaction():
            for statement in (
                "DELETE FROM replica_latest WHERE tenant_id = $1",
                "DELETE FROM replica_source_capabilities WHERE tenant_id = $1",
                "DELETE FROM replica_identity_map WHERE tenant_id = $1",
                "DELETE FROM replica_signals WHERE tenant_id = $1",
                "DELETE FROM replica_resources WHERE tenant_id = $1",
                "DELETE FROM replica_catalog_state WHERE tenant_id = $1",
                "DELETE FROM replica_origin_epochs WHERE tenant_id = $1",
                "DELETE FROM sync_policies WHERE tenant_id = $1",
                "DELETE FROM peer_trust WHERE tenant_id = $1",
                "DELETE FROM fleet_installations WHERE tenant_id = $1",
                "DELETE FROM tenants WHERE id = $1",
            ):
                await conn.execute(statement, ids["center_tid"])
            await _restore_profile(conn, prev_center)
    async with edge.acquire() as conn:
        async with conn.transaction():
            for statement in (
                "DELETE FROM latest_signal_state WHERE tenant_id = $1",
                "DELETE FROM signal_definitions WHERE tenant_id = $1",
                "DELETE FROM resources WHERE tenant_id = $1",
                "DELETE FROM resource_types WHERE tenant_id = $1",
                "DELETE FROM sites WHERE tenant_id = $1",
                "DELETE FROM replica_catalog_revision WHERE tenant_id = $1",
                "DELETE FROM sync_policies WHERE tenant_id = $1",
                "DELETE FROM peer_trust WHERE tenant_id = $1",
                "DELETE FROM telemetry_generations WHERE tenant_id = $1",
                "DELETE FROM tenants WHERE id = $1",
            ):
                await conn.execute(statement, ids["edge_tid"])
            await _restore_profile(conn, prev_edge)


@asynccontextmanager
async def _center_live_server(*, cert, key, center_url: str, tmp_path):
    from apps.center.tests.integration.test_edge_review_integration import _child_python_env

    center_data = tmp_path / "center-data"
    center_data.mkdir(exist_ok=True)
    env = {
        **_child_python_env(),
        "FACTORIX_DATABASE_URL": center_url,
        "FACTORIX_RUN_BACKGROUND_WORKERS": "false",
        "FACTORIX_DATA_DIR": str(center_data),
        "FACTORIX_WEB_ORIGIN": "http://localhost:8080",
        "FACTORIX_COOKIE_SECURE": "false",
    }
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-u",
        "-c",
        _CENTER_SERVER_SCRIPT,
        str(cert),
        str(key),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=env,
    )
    output: list[bytes] = []

    async def _drain() -> None:
        assert proc.stdout is not None
        while line := await proc.stdout.readline():
            output.append(line)

    drain_task: asyncio.Task[None] | None = None
    try:
        async with asyncio.timeout(20):
            assert proc.stdout is not None
            while True:
                line = await proc.stdout.readline()
                if not line:
                    raise AssertionError(
                        "Center Live child exited before ready: "
                        + b"".join(output).decode(errors="replace")
                    )
                output.append(line)
                if line.strip() == b"CENTER_LIVE_READY":
                    break
        drain_task = asyncio.create_task(_drain())
        yield
    finally:
        if proc.stdin is not None:
            with suppress(Exception):
                proc.stdin.write(b"stop\n")
                await proc.stdin.drain()
                proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), timeout=8)
        except TimeoutError:
            proc.kill()
            await proc.wait()
        if drain_task is not None:
            drain_task.cancel()
            with suppress(asyncio.CancelledError):
                await drain_task


def _sender_factory(config):
    from factorix.application.replication.live_cutover import activate_edge_after_snapshot
    from factorix.application.replication.live_sender import (
        EdgeLiveSender,
        LiveSenderCallbacks,
        load_edge_live_context,
        read_pg_committed_snapshot,
        read_pg_latest_for_keys,
    )
    from factorix.platform.db import session_factory
    from factorix_core.contracts.replication_live import LiveSessionLimits

    db = session_factory()

    async def load_context():
        async with db() as session:
            return await load_edge_live_context(session)

    async def load_latest(context, keys):
        return await read_pg_latest_for_keys(db, context=context, keys=keys)

    async def reconcile(context):
        return await read_pg_committed_snapshot(db, context=context, limits=LiveSessionLimits())

    stop = asyncio.Event()
    sender = EdgeLiveSender(
        LiveSenderCallbacks(
            load_context=load_context,
            session_factory=db,
            load_latest=load_latest,
            enumerate_latest=reconcile,
            on_snapshot_applied=activate_edge_after_snapshot,
        ),
        config=config,
        stop_event=stop,
    )
    return sender, stop, asyncio.create_task(sender.run())


async def _wait_until(predicate, *, timeout: float = 10.0, interval: float = 0.02, failure: str) -> None:
    try:
        async with asyncio.timeout(timeout):
            while True:
                value = predicate()
                if inspect.isawaitable(value):
                    value = await value
                if value:
                    return
                await asyncio.sleep(interval)
    except TimeoutError as exc:
        raise AssertionError(failure) from exc


async def _wait_fence_free(pool: asyncpg.Pool, tenant_id: UUID, origin_id: UUID) -> None:
    from factorix.application.replication.live_fence import _lock_key

    key = _lock_key(tenant_id, origin_id)
    high = (key >> 32) & 0xFFFFFFFF
    low = key & 0xFFFFFFFF
    await _wait_until(
        lambda: pool.fetchval(
            """
            SELECT NOT EXISTS (
                SELECT 1 FROM pg_locks
                WHERE locktype = 'advisory' AND classid = CAST($1 AS oid)
                  AND objid = CAST($2 AS oid) AND objsubid = 1
                  AND mode = 'ExclusiveLock' AND granted
            )
            """,
            high, low,
        ),
        timeout=5.0,
        failure="Center Live writer fence was not released after the failed session.",
    )


def _latest_row_sql() -> str:
    return """
        SELECT origin_installation_id, origin_tenant_id, origin_epoch,
               (value_json ->> 'v')::float8 AS value, unit, source_quality,
               event_time, source_time, edge_received_time, updated_at,
               source_evidence_json ->> 'live_version' AS evidence_version,
               source_evidence_json ->> 'event_uid' AS event_uid,
               (source_evidence_json ->> 'source_sequence')::int AS source_sequence,
               source_evidence_json ->> 'acquired_at' AS evidence_acquired_at
        FROM replica_latest
        WHERE tenant_id = $1 AND mapped_source_id = $2 AND representation = 'signal'
    """


@pytest.mark.asyncio
async def test_real_live_wss_tls_pg_snapshot_activation_delta_origin_rollback(tmp_path, monkeypatch) -> None:
    from apps.center.tests.integration.test_edge_review_integration import _ensure_center_test_db
    from factorix.application.installation.tls_identity import ensure_tls_identity
    from factorix.application.replication.live_sender import (
        LiveSenderConfig, signal_row_to_live_sample,
    )
    from factorix.application.replication.live_transport import connect_live_peer
    from factorix.platform.db import to_asyncpg_dsn
    from factorix.platform.errors import AppError
    from factorix.platform.security import new_token
    from websockets.exceptions import WebSocketException

    edge_url = os.environ.get("FACTORIX_DATABASE_URL")
    if not edge_url:
        pytest.skip("FACTORIX_DATABASE_URL not set")
    monkeypatch.setenv("FACTORIX_ALLOW_LOOPBACK_PEERS", "1")

    center_url = await _ensure_center_test_db(edge_url)
    ids = _ids()
    raw_token = new_token()
    cert, key, fingerprint = ensure_tls_identity(tmp_path / "center-wss", installation_id=str(ids["center_inst"]))
    base_time = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=5)
    source0 = base_time
    acquired0 = base_time + timedelta(milliseconds=50)
    received0 = base_time + timedelta(milliseconds=100)
    source1 = base_time + timedelta(seconds=1)
    acquired1 = base_time + timedelta(seconds=1, milliseconds=50)
    received1 = base_time + timedelta(seconds=1, milliseconds=100)
    conflict_time = base_time - timedelta(seconds=30)

    edge_pool = await asyncpg.create_pool(to_asyncpg_dsn(edge_url), min_size=1, max_size=4)
    center_pool = await asyncpg.create_pool(to_asyncpg_dsn(center_url), min_size=1, max_size=4)
    prev_edge = prev_center = None
    seeded = False
    active = {"stop": None, "task": None}
    config = LiveSenderConfig(
        flush_interval_ms=20,
        scope_revalidate_s=10.0,
        reconcile_interval_s=10.0,
        handshake_timeout_s=5.0,
        send_timeout_s=5.0,
        snapshot_ack_timeout_s=5.0,
        ack_timeout_s=5.0,
        heartbeat_interval_s=10.0,
        heartbeat_timeout_s=5.0,
        idle_wait_s=0.05,
        min_backoff_s=0.05,
        max_backoff_s=0.2,
        max_dirty_keys=100,
    )

    async def stop_sender() -> None:
        stop, task = active["stop"], active["task"]
        active["stop"] = active["task"] = None
        if stop is not None:
            stop.set()
        if task is not None:
            try:
                await asyncio.wait_for(task, timeout=5)
            except (TimeoutError, asyncio.CancelledError):
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    try:
        prev_edge, prev_center = await _seed_pair(
            edge_pool, center_pool, ids,
            fingerprint=fingerprint, raw_token=raw_token, base_time=base_time,
        )
        seeded = True

        async with _center_live_server(
            cert=cert, key=key, center_url=center_url, tmp_path=tmp_path,
        ):
            try:
                # Wrong TLS pin must fail before the bearer is sent.
                with pytest.raises(AppError) as wrong_pin:
                    await connect_live_peer(LIVE_ENDPOINT, "0" * 64, raw_token)
                assert wrong_pin.value.code == "TLS_FINGERPRINT_MISMATCH"
                # Wrong bearer over the real wss listener is rejected before accept.
                with pytest.raises((WebSocketException, OSError)):
                    unexpected = await connect_live_peer(LIVE_ENDPOINT, fingerprint, "wrong-live-bearer")
                    await unexpected.close()
                assert await center_pool.fetchval(
                    "SELECT live_transport FROM peer_trust WHERE id = $1", ids["center_trust"]
                ) == "LEGACY"
                assert await edge_pool.fetchval(
                    "SELECT live_transport FROM peer_trust WHERE id = $1", ids["edge_trust"]
                ) == "LEGACY"
                assert await center_pool.fetchval(
                    "SELECT count(*) FROM replica_latest WHERE tenant_id = $1", ids["center_tid"]
                ) == 0

                # Origin isolation + snapshot activation rollback: another origin already owns the
                # mapped source row. Center must reject/rollback the snapshot transaction (including
                # the WSS_V1 activation update) and never send SnapshotAck; Edge stays LEGACY.
                async with center_pool.acquire() as conn:
                    async with conn.transaction():
                        await conn.execute(
                            """
                            INSERT INTO replica_latest (
                                tenant_id, mapped_source_id, representation, origin_installation_id,
                                origin_tenant_id, origin_epoch, value_type, value_json, unit,
                                source_quality, event_time, edge_received_time, ordering_key,
                                source_evidence_json
                            ) VALUES ($1, $2, 'signal', $3, $4, $5, 'float64', $6::jsonb, 'C', 'GOOD',
                                      $7, $7, '["other-origin",1]',
                                      '{"live_version":1,"event_uid":"other-origin-event","source_sequence":1,"sample_hash":"other"}'::jsonb)
                            """,
                            ids["center_tid"], ids["center_signal"], ids["other_origin_inst"],
                            ids["other_origin_tenant"], ACTIVE_EPOCH, json.dumps({"v": -1.0}), conflict_time,
                        )
                        conflict_before = await conn.fetchrow(
                            _latest_row_sql(), ids["center_tid"], ids["center_signal"]
                        )

                sender1, stop1, task1 = _sender_factory(config)
                active["stop"], active["task"] = stop1, task1
                await _wait_until(
                    lambda: sender1.stats.resyncs >= 1,
                    timeout=10.0,
                    failure="Conflicting-origin snapshot was not rejected with RESYNC_REQUIRED.",
                )
                await stop_sender()
                assert sender1.stats.snapshots_sent >= 1
                assert sender1.stats.snapshots_applied == 0
                assert sender1.stats.frames_applied == 0
                assert sender1.stats.resyncs >= 1
                conflict_after = await center_pool.fetchrow(
                    _latest_row_sql(), ids["center_tid"], ids["center_signal"]
                )
                assert conflict_after["origin_installation_id"] == conflict_before["origin_installation_id"]
                assert conflict_after["origin_tenant_id"] == conflict_before["origin_tenant_id"]
                assert conflict_after["updated_at"] == conflict_before["updated_at"]
                assert conflict_after["origin_installation_id"] == ids["other_origin_inst"]
                assert conflict_after["origin_tenant_id"] == ids["other_origin_tenant"]
                assert conflict_after["value"] == -1.0
                assert conflict_after["event_uid"] == "other-origin-event"
                assert await center_pool.fetchval(
                    "SELECT live_transport FROM peer_trust WHERE id = $1", ids["center_trust"]
                ) == "LEGACY"
                assert await edge_pool.fetchval(
                    "SELECT live_transport FROM peer_trust WHERE id = $1", ids["edge_trust"]
                ) == "LEGACY"
                await _wait_fence_free(center_pool, ids["center_tid"], ids["edge_inst"])

                # Remove the foreign-origin row; now a fresh session must commit the real committed
                # signal snapshot, ACK it post-commit, and activate WSS_V1 on both nodes.
                async with center_pool.acquire() as conn:
                    async with conn.transaction():
                        await conn.execute(
                            "DELETE FROM replica_latest WHERE tenant_id = $1 AND mapped_source_id = $2",
                            ids["center_tid"], ids["center_signal"],
                        )

                sender2, stop2, task2 = _sender_factory(config)
                active["stop"], active["task"] = stop2, task2

                async def snapshot_committed() -> bool:
                    if sender2.stats.snapshots_applied < 1:
                        return False
                    row = await center_pool.fetchrow(_latest_row_sql(), ids["center_tid"], ids["center_signal"])
                    if row is None or row["value"] != 10.5 or row["event_uid"] != "wss-snapshot-event":
                        return False
                    edge_transport = await edge_pool.fetchval(
                        "SELECT live_transport FROM peer_trust WHERE id = $1", ids["edge_trust"]
                    )
                    center_transport = await center_pool.fetchval(
                        "SELECT live_transport FROM peer_trust WHERE id = $1", ids["center_trust"]
                    )
                    return edge_transport == "WSS_V1" and center_transport == "WSS_V1"

                await _wait_until(
                    snapshot_committed,
                    timeout=10.0,
                    failure="Snapshot ACK activation did not commit the signal and activate both peers.",
                )
                snap = await center_pool.fetchrow(_latest_row_sql(), ids["center_tid"], ids["center_signal"])
                assert snap["origin_installation_id"] == ids["edge_inst"]
                assert snap["origin_tenant_id"] == ids["edge_tid"]
                assert snap["origin_epoch"] == ACTIVE_EPOCH
                assert snap["value"] == 10.5
                assert snap["unit"] == "C" and snap["source_quality"] == "GOOD"
                assert snap["event_time"] == acquired0
                assert snap["source_time"] == source0
                assert snap["edge_received_time"] == received0
                assert snap["evidence_version"] == "1"
                assert snap["event_uid"] == "wss-snapshot-event"
                assert snap["source_sequence"] == 1
                assert snap["evidence_acquired_at"] == acquired0.isoformat()
                assert await center_pool.fetchval(
                    "SELECT count(*) FROM replica_latest WHERE tenant_id = $1", ids["center_tid"]
                ) == 1
                assert sender2.stats.successful_handshakes == 1
                assert sender2.stats.snapshots_applied == 1
                assert sender2.stats.resyncs == 0 and sender2.stats.reconnects == 0

                # Real committed delta on the same TLS session.
                async with edge_pool.acquire() as conn:
                    async with conn.transaction():
                        await conn.execute(
                            """
                            UPDATE latest_signal_state
                            SET observation_id = $1, event_uid = $2, value_json = $3::jsonb,
                                quality = 'GOOD', event_time = $4, received_time = $5,
                                source_time = $6, updated_at = $7, last_acquired_at = $8,
                                last_value_changed_at = $8, data_epoch = $9,
                                source_sequence = 2, reason_code = 'OK'
                            WHERE tenant_id = $10 AND signal_id = $11
                            """,
                            ids["obs1"], "wss-delta-event", json.dumps({"v": 25.75}), acquired1,
                            received1, source1, received1, acquired1, ACTIVE_EPOCH,
                            ids["edge_tid"], ids["edge_signal"],
                        )
                committed_row = await edge_pool.fetchrow(
                    """
                    SELECT signal_id, resource_id, observation_id, event_uid, value_json, quality,
                           received_time, last_acquired_at, source_time, data_epoch, source_sequence
                    FROM latest_signal_state WHERE tenant_id = $1 AND signal_id = $2
                    """,
                    ids["edge_tid"], ids["edge_signal"],
                )
                delta_sample = signal_row_to_live_sample(dict(committed_row))
                assert delta_sample.value == 25.75 and delta_sample.event_uid == "wss-delta-event"
                assert sender2.mark_dirty(delta_sample, resource_id=str(ids["edge_resource"])) is True

                async def delta_committed() -> bool:
                    if sender2.stats.frames_applied < 1:
                        return False
                    row = await center_pool.fetchrow(_latest_row_sql(), ids["center_tid"], ids["center_signal"])
                    return (
                        row is not None
                        and row["value"] == 25.75
                        and row["event_uid"] == "wss-delta-event"
                        and row["edge_received_time"] == received1
                    )

                await _wait_until(
                    delta_committed,
                    timeout=10.0,
                    failure="Committed delta was not applied and ACKed over the Live session.",
                )
                delta_row = await center_pool.fetchrow(_latest_row_sql(), ids["center_tid"], ids["center_signal"])
                assert delta_row["origin_installation_id"] == ids["edge_inst"]
                assert delta_row["origin_tenant_id"] == ids["edge_tid"]
                assert delta_row["origin_epoch"] == ACTIVE_EPOCH
                assert delta_row["value"] == 25.75
                assert delta_row["unit"] == "C" and delta_row["source_quality"] == "GOOD"
                assert delta_row["event_time"] == acquired1
                assert delta_row["source_time"] == source1
                assert delta_row["edge_received_time"] == received1
                assert delta_row["evidence_version"] == "1"
                assert delta_row["event_uid"] == "wss-delta-event"
                assert delta_row["source_sequence"] == 2
                assert delta_row["evidence_acquired_at"] == acquired1.isoformat()
                assert await center_pool.fetchval(
                    "SELECT count(*) FROM replica_latest WHERE tenant_id = $1", ids["center_tid"]
                ) == 1
                assert await center_pool.fetchval(
                    "SELECT live_transport FROM peer_trust WHERE id = $1", ids["center_trust"]
                ) == "WSS_V1"
                assert await edge_pool.fetchval(
                    "SELECT live_transport FROM peer_trust WHERE id = $1", ids["edge_trust"]
                ) == "WSS_V1"
                assert sender2.stats.frames_applied >= 1
                assert sender2.stats.resyncs == 0 and sender2.stats.reconnects == 0
                await stop_sender()
            finally:
                await stop_sender()
    finally:
        await stop_sender()
        if seeded:
            await _cleanup_pair(edge_pool, center_pool, ids, prev_edge, prev_center)
        await edge_pool.close()
        await center_pool.close()
