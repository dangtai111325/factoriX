"""Two distinct synthetic Edges sharing a display signal key on actual WSS/TLS + PostgreSQL.

Runs two independent Edge databases (origin A and a disposable origin B database) with the
actual ``run_edge_live_worker`` sender processes against the actual FastAPI Live route on
loopback :8443.  Both Edges publish the same displayed signal key/name to the same Center
tenant under separate origins, credentials and mapped source identities.

Covers concurrent committed updates without cross-origin overwrite, automatic sender
reconnect after the Center listener restarts (including committed state changes while the
listener was down), post-reconnect streaming, and fail-closed scope revocation for one
origin while the other continues.  Bounded synthetic workload only; no demo endpoint,
TDengine, broker, production database, or source checkout edit is used.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import pytest
from sqlalchemy.engine import make_url

LISTEN_PORT = 8443
LIVE_ENDPOINT = f"https://127.0.0.1:{LISTEN_PORT}"
ACTIVE_EPOCH = 2
CATALOG_REV = 1
POLICY_REV = 1
SIGNAL_DEFS = {
    "temp": ("Synthetic Temperature", "float64", "C"),
    "aux": ("Synthetic Aux", "float64", "C"),
}

_EDGE_WORKER_SCRIPT = """
import asyncio
import sys

from factorix.transport.background.live_worker import note_committed_ids, run_edge_live_worker


async def main():
    worker = asyncio.create_task(run_edge_live_worker())
    loop = asyncio.get_running_loop()
    print("EDGE_LIVE_READY", flush=True)
    try:
        while True:
            line = await loop.run_in_executor(None, sys.stdin.readline)
            if not line:
                break
            parts = line.split()
            if parts and parts[0] == "dirty" and len(parts) == 4:
                note_committed_ids(parts[1], parts[2], [parts[3]])
            elif parts and parts[0] == "stop":
                break
    finally:
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass


asyncio.run(main())
"""


def _ids() -> dict[str, dict]:
    def node(label: str) -> dict:
        return {
            "label": label,
            "tid": uuid4(),
            "inst": uuid4(),
            "trust": uuid4(),
            "credential": uuid4(),
            "site": uuid4(),
            "type": uuid4(),
            "resource": uuid4(),
            "signals": {"temp": uuid4(), "aux": uuid4()},
            "obs": {"temp": uuid4(), "aux": uuid4()},
        }

    return {
        "a": node("a"),
        "b": node("b"),
        "center": {
            "tid": uuid4(),
            "inst": uuid4(),
            "by_edge": {
                label: {
                    "fleet": uuid4(),
                    "trust": uuid4(),
                    "resource": uuid4(),
                    "signals": {"temp": uuid4(), "aux": uuid4()},
                }
                for label in ("a", "b")
            },
        },
    }


async def _prev_profile(pool: asyncpg.Pool) -> asyncpg.Record | None:
    return await pool.fetchrow(
        "SELECT installation_id, role, display_name FROM installation_profile WHERE singleton_id = 1"
    )


async def _seed_edge(
    pool: asyncpg.Pool,
    node: dict,
    *,
    fingerprint: str,
    raw_token: str,
    center_inst: UUID,
    center_tid: UUID,
    base_time: datetime,
    values: dict[str, float],
) -> None:
    from factorix.platform.security import encrypt_secret
    from factorix.platform.settings import get_settings

    source = base_time
    acquired = base_time + timedelta(milliseconds=50)
    received = base_time + timedelta(milliseconds=100)
    label = node["label"]
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "INSERT INTO tenants (id, code, display_name, created_at) VALUES ($1, $2, $3, now())",
                node["tid"], f"two-e-{label}-{node['tid'].hex[:8]}", f"Synthetic Edge {label.upper()}",
            )
            await conn.execute(
                """
                INSERT INTO installation_profile (singleton_id, installation_id, role, display_name)
                VALUES (1, $1, 'EDGE', $2)
                ON CONFLICT (singleton_id) DO UPDATE SET
                    installation_id = EXCLUDED.installation_id,
                    role = EXCLUDED.role,
                    display_name = EXCLUDED.display_name
                """,
                node["inst"], f"Synthetic Edge {label.upper()} Node",
            )
            await conn.execute(
                """
                INSERT INTO telemetry_generations (tenant_id, active_epoch, lifecycle_state, updated_at)
                VALUES ($1, $2, 'ACTIVE', now())
                """,
                node["tid"], ACTIVE_EPOCH,
            )
            await conn.execute(
                "INSERT INTO sites (id, tenant_id, code, name, timezone, created_at) "
                "VALUES ($1, $2, $3, 'Two-Edge Site', 'UTC', now())",
                node["site"], node["tid"], f"S-{label}-{node['tid'].hex[:6]}",
            )
            await conn.execute(
                "INSERT INTO resource_types (id, tenant_id, key, name, category) "
                "VALUES ($1, $2, 'machine', 'Machine', 'ASSET')",
                node["type"], node["tid"],
            )
            await conn.execute(
                """
                INSERT INTO resources (id, tenant_id, site_id, type_id, code, name, status, version, created_at, updated_at)
                VALUES ($1, $2, $3, $4, $5, $6, 'ACTIVE', 1, now(), now())
                """,
                node["resource"], node["tid"], node["site"], node["type"],
                f"M-{label.upper()}", f"Two-Edge Machine {label.upper()}",
            )
            for key, (display_name, data_type, unit) in SIGNAL_DEFS.items():
                signal_id = node["signals"][key]
                await conn.execute(
                    """
                    INSERT INTO signal_definitions (
                        id, tenant_id, resource_id, key, display_name, data_type, unit, category,
                        expected_interval_ms, status, version, created_at, updated_at
                    ) VALUES ($1, $2, $3, $4, $5, $6, $7, 'COLLECTED', 1000, 'ACTIVE', 1, now(), now())
                    """,
                    signal_id, node["tid"], node["resource"], key, display_name, data_type, unit,
                )
                await conn.execute(
                    """
                    INSERT INTO latest_signal_state (
                        tenant_id, signal_id, resource_id, observation_id, value_type, value_json,
                        unit, quality, event_time, received_time, source_time, config_revision,
                        origin, updated_at, last_acquired_at, last_value_changed_at, data_epoch,
                        source_sequence, reason_code, event_uid
                    ) VALUES ($1, $2, $3, $4, $6, $5::jsonb, $7, 'GOOD', $8, $9, $10,
                              1, 'LIVE', $9, $11, $11, $12, 1, 'OK', $13)
                    """,
                    node["tid"], signal_id, node["resource"], node["obs"][key],
                    json.dumps({"v": values[key]}), data_type, unit, acquired, received, source,
                    acquired, ACTIVE_EPOCH, f"{label}-{key}-snapshot",
                )
            await conn.execute(
                "INSERT INTO replica_catalog_revision (tenant_id, current_revision) VALUES ($1, $2)",
                node["tid"], CATALOG_REV,
            )
            await conn.execute(
                """
                INSERT INTO sync_policies (
                    id, tenant_id, origin_installation_id, revision, default_mode, rules_json, policy_hash
                ) VALUES ($1, $2, $3, $4, 'LATEST', '[]'::jsonb, 'two-edge-fixture')
                """,
                uuid4(), node["tid"], node["inst"], POLICY_REV,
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
                node["trust"], node["tid"], center_inst, center_tid, LIVE_ENDPOINT, fingerprint,
                node["credential"], encrypt_secret(get_settings().data_key, raw_token),
            )


async def _seed_center(
    pool: asyncpg.Pool,
    ids: dict,
    *,
    fingerprint: str,
) -> None:
    from factorix.platform.security import hash_token

    center = ids["center"]
    center_tid = center["tid"]
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "INSERT INTO tenants (id, code, display_name, created_at) VALUES ($1, $2, $3, now())",
                center_tid, f"two-c-{center_tid.hex[:8]}", "Synthetic Two-Edge Center",
            )
            await conn.execute(
                """
                INSERT INTO installation_profile (singleton_id, installation_id, role, display_name)
                VALUES (1, $1, 'CENTER', 'Synthetic Two-Edge Center Node')
                ON CONFLICT (singleton_id) DO UPDATE SET
                    installation_id = EXCLUDED.installation_id,
                    role = EXCLUDED.role,
                    display_name = EXCLUDED.display_name
                """,
                center["inst"],
            )
            for label in ("a", "b"):
                node = ids[label]
                mapped = center["by_edge"][label]
                await conn.execute(
                    """
                    INSERT INTO fleet_installations (
                        id, tenant_id, origin_installation_id, origin_tenant_id, label,
                        peer_endpoint, tls_fingerprint, enrollment_state, desired_paused,
                        desired_policy_revision, applied_policy_revision
                    ) VALUES ($1, $2, $3, $4, $5, $6, $7, 'CONFIRMED', FALSE, $8, $8)
                    """,
                    mapped["fleet"], center_tid, node["inst"], node["tid"],
                    f"Synthetic Edge {label.upper()}", LIVE_ENDPOINT, fingerprint, POLICY_REV,
                )
                await conn.execute(
                    """
                    INSERT INTO peer_trust (
                        id, tenant_id, fleet_installation_id, direction, peer_installation_id,
                        peer_tenant_id, peer_role, peer_label, peer_endpoint, peer_tls_fingerprint,
                        credential_id, key_version, token_hash, scopes_json, export_scope_json,
                        sync_paused, state, live_transport
                    ) VALUES ($1, $2, $3, 'CENTER_TO_EDGE', $4, $5, 'EDGE', $6, $7, $8,
                              $9, 1, $10, '["replication"]'::jsonb, '{"mode":"ALL"}'::jsonb,
                              FALSE, 'ACTIVE', 'LEGACY')
                    """,
                    mapped["trust"], center_tid, mapped["fleet"], node["inst"], node["tid"],
                    f"Synthetic Edge {label.upper()}", LIVE_ENDPOINT, fingerprint,
                    node["credential"], hash_token(node["token"]),
                )
                await conn.execute(
                    """
                    INSERT INTO sync_policies (
                        id, tenant_id, fleet_installation_id, origin_installation_id, revision,
                        default_mode, rules_json, policy_hash
                    ) VALUES ($1, $2, $3, $4, $5, 'LATEST', '[]'::jsonb, 'two-edge-fixture')
                    """,
                    uuid4(), center_tid, mapped["fleet"], node["inst"], POLICY_REV,
                )
                await conn.execute(
                    """
                    INSERT INTO replica_catalog_state (
                        tenant_id, origin_installation_id, origin_tenant_id, scope_revision, applied_revision
                    ) VALUES ($1, $2, $3, 1, $4)
                    """,
                    center_tid, node["inst"], node["tid"], CATALOG_REV,
                )
                await conn.execute(
                    """
                    INSERT INTO replica_origin_epochs (
                        tenant_id, origin_installation_id, origin_tenant_id, current_epoch
                    ) VALUES ($1, $2, $3, $4)
                    """,
                    center_tid, node["inst"], node["tid"], ACTIVE_EPOCH,
                )
                await conn.execute(
                    """
                    INSERT INTO replica_identity_map (
                        id, tenant_id, origin_installation_id, origin_tenant_id, kind, origin_id, center_id
                    ) VALUES ($1, $2, $3, $4, 'resource', $5, $6)
                    """,
                    uuid4(), center_tid, node["inst"], node["tid"],
                    node["resource"], mapped["resource"],
                )
                await conn.execute(
                    """
                    INSERT INTO replica_resources (
                        center_id, tenant_id, origin_installation_id, origin_id, type_key,
                        code, name, status, accessible
                    ) VALUES ($1, $2, $3, $4, 'machine', $5, $6, 'ACTIVE', TRUE)
                    """,
                    mapped["resource"], center_tid, node["inst"], node["resource"],
                    f"M-{label.upper()}", f"Two-Edge Machine {label.upper()}",
                )
                for key, (display_name, data_type, unit) in SIGNAL_DEFS.items():
                    await conn.execute(
                        """
                        INSERT INTO replica_identity_map (
                            id, tenant_id, origin_installation_id, origin_tenant_id, kind, origin_id, center_id
                        ) VALUES ($1, $2, $3, $4, 'signal', $5, $6)
                        """,
                        uuid4(), center_tid, node["inst"], node["tid"],
                        node["signals"][key], mapped["signals"][key],
                    )
                    await conn.execute(
                        """
                        INSERT INTO replica_signals (
                            center_id, tenant_id, origin_installation_id, origin_id, mapped_resource_id,
                            key, display_name, data_type, unit, status, accessible
                        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, 'ACTIVE', TRUE)
                        """,
                        mapped["signals"][key], center_tid, node["inst"], node["signals"][key],
                        mapped["resource"], key, display_name, data_type, unit,
                    )


async def _cleanup_center(
    pool: asyncpg.Pool, center_tid: UUID, previous: asyncpg.Record | None
) -> None:
    from apps.center.tests.integration.test_live_wss_tls_pg_e2e import _restore_profile

    async with pool.acquire() as conn:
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
                await conn.execute(statement, center_tid)
            await _restore_profile(conn, previous)


async def _cleanup_edge(pool: asyncpg.Pool, node: dict, previous: asyncpg.Record | None) -> None:
    from apps.center.tests.integration.test_live_wss_tls_pg_e2e import _restore_profile

    async with pool.acquire() as conn:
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
                await conn.execute(statement, node["tid"])
            await _restore_profile(conn, previous)


async def _create_edge_b_db(edge_url: str) -> tuple[str, str]:
    from apps.center.tests.integration.conftest import assert_isolated_test_environment
    from factorix.platform.db import to_asyncpg_dsn

    assert_isolated_test_environment()
    url = make_url(edge_url)
    db_name = f"factorix_edge_b_{uuid4().hex[:8]}_test"
    target = url.set(database=db_name).render_as_string(hide_password=False)
    maintenance = url.set(database="postgres").render_as_string(hide_password=False)
    conn = await asyncpg.connect(to_asyncpg_dsn(maintenance), timeout=5)
    try:
        await conn.execute(f'CREATE DATABASE "{db_name}"')
    finally:
        await conn.close()
    center_dir = Path(__file__).resolve().parents[2]
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head",
        cwd=center_dir, env={**os.environ, "FACTORIX_DATABASE_URL": target},
    )
    if await proc.wait() != 0:
        await _drop_edge_b_db(edge_url, db_name)
        raise AssertionError("migrating disposable second Edge database failed")
    return target, db_name


async def _drop_edge_b_db(edge_url: str, db_name: str) -> None:
    from factorix.platform.db import to_asyncpg_dsn

    if not (db_name.startswith("factorix_edge_b_") and db_name.endswith("_test")):
        raise AssertionError(f"Refusing to drop unexpected database {db_name!r}")
    maintenance = make_url(edge_url).set(database="postgres").render_as_string(hide_password=False)
    with suppress(Exception):
        conn = await asyncpg.connect(to_asyncpg_dsn(maintenance), timeout=5)
        try:
            with suppress(Exception):
                await conn.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1 AND pid <> pg_backend_pid()",
                    db_name,
                )
            await conn.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
        finally:
            await conn.close()


@asynccontextmanager
async def _edge_worker(edge_url: str, label: str):
    from apps.center.tests.integration.test_edge_review_integration import _child_python_env

    env = {
        **_child_python_env(),
        "FACTORIX_DATABASE_URL": edge_url,
        "FACTORIX_ALLOW_LOOPBACK_PEERS": "1",
    }
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-u", "-c", _EDGE_WORKER_SCRIPT,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT, env=env,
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
                        f"Edge {label} child exited before ready: "
                        + b"".join(output).decode(errors="replace")
                    )
                output.append(line)
                if line.strip() == b"EDGE_LIVE_READY":
                    break
        drain_task = asyncio.create_task(_drain())

        async def send(line: str) -> None:
            assert proc.stdin is not None
            proc.stdin.write((line + "\n").encode())
            await proc.stdin.drain()

        yield send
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


async def _commit_latest(
    pool: asyncpg.Pool,
    node: dict,
    key: str,
    *,
    value: float,
    seq: int,
    event_uid: str,
    observation_id: UUID,
    source: datetime,
    acquired: datetime,
    received: datetime,
) -> None:
    _, data_type, unit = SIGNAL_DEFS[key]
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                """
                UPDATE latest_signal_state
                SET observation_id = $1, event_uid = $2, value_json = $3::jsonb, quality = 'GOOD',
                    event_time = $4, received_time = $5, source_time = $6, updated_at = $7,
                    last_acquired_at = $8, last_value_changed_at = $8, data_epoch = $9,
                    source_sequence = $10, reason_code = 'OK'
                WHERE tenant_id = $11 AND signal_id = $12
                """,
                observation_id, event_uid, json.dumps({"v": value}), acquired, received,
                source, received, acquired, ACTIVE_EPOCH, seq, node["tid"], node["signals"][key],
            )


async def _send_dirty(send, node: dict, key: str) -> None:
    await send(f"dirty {node['tid']} signal {node['signals'][key]}")


async def _center_row(pool: asyncpg.Pool, center_tid: UUID, mapped_id: UUID) -> asyncpg.Record:
    from apps.center.tests.integration.test_live_wss_tls_pg_e2e import _latest_row_sql

    row = await pool.fetchrow(_latest_row_sql(), center_tid, mapped_id)
    assert row is not None
    return row


async def _rows_ready(
    pool: asyncpg.Pool,
    center_tid: UUID,
    expected: dict[UUID, dict],
) -> bool:
    from apps.center.tests.integration.test_live_wss_tls_pg_e2e import _latest_row_sql

    for mapped_id, checks in expected.items():
        row = await pool.fetchrow(_latest_row_sql(), center_tid, mapped_id)
        if row is None or any(row[name] != value for name, value in checks.items()):
            return False
    return True


@pytest.mark.asyncio
async def test_real_live_wss_two_edges_same_key_reconnect_scope_revocation(tmp_path, monkeypatch) -> None:
    from apps.center.tests.integration.test_edge_review_integration import _ensure_center_test_db
    from apps.center.tests.integration.test_live_wss_tls_pg_e2e import _center_live_server, _wait_until
    from factorix.application.installation.tls_identity import ensure_tls_identity
    from factorix.platform.db import to_asyncpg_dsn
    from factorix.platform.security import new_token

    edge_a_url = os.environ.get("FACTORIX_DATABASE_URL")
    if not edge_a_url:
        pytest.skip("FACTORIX_DATABASE_URL not set")
    monkeypatch.setenv("FACTORIX_ALLOW_LOOPBACK_PEERS", "1")

    ids = _ids()
    ids["a"]["token"] = new_token()
    ids["b"]["token"] = new_token()
    assert ids["a"]["token"] != ids["b"]["token"]
    center_url = await _ensure_center_test_db(edge_a_url)
    cert, key, fingerprint = ensure_tls_identity(
        tmp_path / "center-two-edge", installation_id=str(ids["center"]["inst"])
    )
    edge_b_url, edge_b_db = await _create_edge_b_db(edge_a_url)
    base_time = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=10)

    def stamp(offset_s: int) -> tuple[datetime, datetime, datetime]:
        source = base_time + timedelta(seconds=offset_s)
        return source, source + timedelta(milliseconds=50), source + timedelta(milliseconds=100)

    edge_a_pool: asyncpg.Pool | None = None
    edge_b_pool: asyncpg.Pool | None = None
    center_pool: asyncpg.Pool | None = None
    prev_edge_a = prev_edge_b = prev_center = None
    seeded_a = seeded_b = seeded_center = False
    center = ids["center"]
    node_a, node_b = ids["a"], ids["b"]
    mapped_a, mapped_b = center["by_edge"]["a"], center["by_edge"]["b"]

    async def edge_transport(pool: asyncpg.Pool, trust_id: UUID) -> str | None:
        return await pool.fetchval("SELECT live_transport FROM peer_trust WHERE id = $1", trust_id)

    try:
        edge_a_pool = await asyncpg.create_pool(to_asyncpg_dsn(edge_a_url), min_size=1, max_size=4)
        edge_b_pool = await asyncpg.create_pool(to_asyncpg_dsn(edge_b_url), min_size=1, max_size=4)
        center_pool = await asyncpg.create_pool(to_asyncpg_dsn(center_url), min_size=1, max_size=4)
        prev_edge_a = await _prev_profile(edge_a_pool)
        prev_edge_b = await _prev_profile(edge_b_pool)
        prev_center = await _prev_profile(center_pool)
        await _seed_edge(
            edge_a_pool, node_a, fingerprint=fingerprint, raw_token=node_a["token"],
            center_inst=center["inst"], center_tid=center["tid"], base_time=base_time,
            values={"temp": 11.5, "aux": 101.5},
        )
        seeded_a = True
        await _seed_edge(
            edge_b_pool, node_b, fingerprint=fingerprint, raw_token=node_b["token"],
            center_inst=center["inst"], center_tid=center["tid"], base_time=base_time,
            values={"temp": 21.5, "aux": 201.5},
        )
        seeded_b = True
        await _seed_center(center_pool, ids, fingerprint=fingerprint)
        seeded_center = True

        # Same displayed signal key/name on both Edges, but separate origin identities and
        # mapped Center identities.
        sig_rows = await center_pool.fetch(
            """
            SELECT center_id, origin_installation_id, origin_id, mapped_resource_id, key, display_name
            FROM replica_signals WHERE tenant_id = $1 AND key = 'temp'
            ORDER BY origin_installation_id
            """,
            center["tid"],
        )
        assert len(sig_rows) == 2
        assert {row["key"] for row in sig_rows} == {"temp"}
        assert {row["display_name"] for row in sig_rows} == {"Synthetic Temperature"}
        assert len({row["center_id"] for row in sig_rows}) == 2
        assert len({row["origin_id"] for row in sig_rows}) == 2
        assert len({row["origin_installation_id"] for row in sig_rows}) == 2
        assert len({row["mapped_resource_id"] for row in sig_rows}) == 2

        initial = {
            mapped_a["signals"]["temp"]: {"value": 11.5, "event_uid": "a-temp-snapshot"},
            mapped_a["signals"]["aux"]: {"value": 101.5, "event_uid": "a-aux-snapshot"},
            mapped_b["signals"]["temp"]: {"value": 21.5, "event_uid": "b-temp-snapshot"},
            mapped_b["signals"]["aux"]: {"value": 201.5, "event_uid": "b-aux-snapshot"},
        }
        source0, acquired0, received0 = stamp(0)

        async with _edge_worker(edge_a_url, "A") as send_a, _edge_worker(edge_b_url, "B") as send_b:
            async def initial_ready() -> bool:
                if not await _rows_ready(center_pool, center["tid"], initial):
                    return False
                return (
                    await edge_transport(edge_a_pool, node_a["trust"]) == "WSS_V1"
                    and await edge_transport(edge_b_pool, node_b["trust"]) == "WSS_V1"
                    and await edge_transport(center_pool, mapped_a["trust"]) == "WSS_V1"
                    and await edge_transport(center_pool, mapped_b["trust"]) == "WSS_V1"
                )

            async with _center_live_server(
                cert=cert, key=key, center_url=center_url, tmp_path=tmp_path,
            ):
                await _wait_until(
                    initial_ready, timeout=30.0,
                    failure="Concurrent two-Edge snapshots did not activate over actual WSS/TLS.",
                )
                assert await center_pool.fetchval(
                    "SELECT count(*) FROM replica_latest WHERE tenant_id = $1", center["tid"]
                ) == 4
                row_a = await _center_row(center_pool, center["tid"], mapped_a["signals"]["temp"])
                row_b = await _center_row(center_pool, center["tid"], mapped_b["signals"]["temp"])
                assert row_a["origin_installation_id"] == node_a["inst"]
                assert row_a["origin_tenant_id"] == node_a["tid"]
                assert row_b["origin_installation_id"] == node_b["inst"]
                assert row_b["origin_tenant_id"] == node_b["tid"]

                # Concurrent committed delta on the shared display key from both Edges.
                _, acquired1, received1 = stamp(1)
                await _commit_latest(
                    edge_a_pool, node_a, "temp", value=12.5, seq=2, event_uid="a-temp-delta1",
                    observation_id=uuid4(), source=source0 + timedelta(seconds=1),
                    acquired=acquired1, received=received1,
                )
                await _commit_latest(
                    edge_b_pool, node_b, "temp", value=22.5, seq=2, event_uid="b-temp-delta1",
                    observation_id=uuid4(), source=source0 + timedelta(seconds=1),
                    acquired=acquired1, received=received1,
                )
                await _send_dirty(send_a, node_a, "temp")
                await _send_dirty(send_b, node_b, "temp")
                await _wait_until(
                    lambda: _rows_ready(center_pool, center["tid"], {
                        mapped_a["signals"]["temp"]: {"value": 12.5, "event_uid": "a-temp-delta1"},
                        mapped_b["signals"]["temp"]: {"value": 22.5, "event_uid": "b-temp-delta1"},
                    }),
                    timeout=15.0, failure="Concurrent same-key deltas did not stay independent.",
                )
                row_a = await _center_row(center_pool, center["tid"], mapped_a["signals"]["temp"])
                row_b = await _center_row(center_pool, center["tid"], mapped_b["signals"]["temp"])
                assert row_a["origin_installation_id"] == node_a["inst"]
                assert row_b["origin_installation_id"] == node_b["inst"]
                assert row_a["source_sequence"] == 2 and row_b["source_sequence"] == 2
                assert await center_pool.fetchval(
                    "SELECT count(*) FROM replica_latest WHERE tenant_id = $1", center["tid"]
                ) == 4

            # Center listener is now stopped. Commit new values while senders are disconnected;
            # only a real reconnect/snapshot can deliver them after the listener returns.
            _, acquired2, received2 = stamp(2)
            await _commit_latest(
                edge_a_pool, node_a, "temp", value=13.5, seq=3, event_uid="a-temp-reconnect",
                observation_id=uuid4(), source=source0 + timedelta(seconds=2),
                acquired=acquired2, received=received2,
            )
            await _commit_latest(
                edge_b_pool, node_b, "temp", value=23.5, seq=3, event_uid="b-temp-reconnect",
                observation_id=uuid4(), source=source0 + timedelta(seconds=2),
                acquired=acquired2, received=received2,
            )

            async with _center_live_server(
                cert=cert, key=key, center_url=center_url, tmp_path=tmp_path,
            ):
                await _wait_until(
                    lambda: _rows_ready(center_pool, center["tid"], {
                        mapped_a["signals"]["temp"]: {"value": 13.5, "event_uid": "a-temp-reconnect"},
                        mapped_b["signals"]["temp"]: {"value": 23.5, "event_uid": "b-temp-reconnect"},
                    }),
                    timeout=30.0, failure="Edge senders did not reconnect and resnapshot after listener restart.",
                )
                row_a = await _center_row(center_pool, center["tid"], mapped_a["signals"]["temp"])
                row_b = await _center_row(center_pool, center["tid"], mapped_b["signals"]["temp"])
                assert row_a["origin_installation_id"] == node_a["inst"]
                assert row_b["origin_installation_id"] == node_b["inst"]
                assert row_a["source_sequence"] == 3 and row_b["source_sequence"] == 3

                # Streaming over the reconnected session.
                _, acquired3, received3 = stamp(3)
                await _commit_latest(
                    edge_a_pool, node_a, "temp", value=14.5, seq=4, event_uid="a-temp-delta3",
                    observation_id=uuid4(), source=source0 + timedelta(seconds=3),
                    acquired=acquired3, received=received3,
                )
                await _commit_latest(
                    edge_b_pool, node_b, "temp", value=24.5, seq=4, event_uid="b-temp-delta3",
                    observation_id=uuid4(), source=source0 + timedelta(seconds=3),
                    acquired=acquired3, received=received3,
                )
                await _send_dirty(send_a, node_a, "temp")
                await _send_dirty(send_b, node_b, "temp")
                await _wait_until(
                    lambda: _rows_ready(center_pool, center["tid"], {
                        mapped_a["signals"]["temp"]: {"value": 14.5, "event_uid": "a-temp-delta3"},
                        mapped_b["signals"]["temp"]: {"value": 24.5, "event_uid": "b-temp-delta3"},
                    }),
                    timeout=15.0, failure="Reconnected Live sessions did not stream post-reconnect deltas.",
                )

                # Scope revocation for origin A's shared-key signal only. Both sides receive the
                # scope change; A resyncs with its remaining authorized aux signal while B stays live.
                frozen = dict(await _center_row(center_pool, center["tid"], mapped_a["signals"]["temp"]))
                scope_json = json.dumps({
                    "mode": "ALL", "denied_signal_ids": [str(node_a["signals"]["temp"])],
                })
                await edge_a_pool.execute(
                    "UPDATE peer_trust SET export_scope_json = $1::jsonb WHERE id = $2",
                    scope_json, node_a["trust"],
                )
                await center_pool.execute(
                    "UPDATE peer_trust SET export_scope_json = $1::jsonb WHERE id = $2",
                    scope_json, mapped_a["trust"],
                )
                _, acquired4, received4 = stamp(4)
                await _commit_latest(
                    edge_a_pool, node_a, "temp", value=99.5, seq=5, event_uid="a-temp-revoked",
                    observation_id=uuid4(), source=source0 + timedelta(seconds=4),
                    acquired=acquired4, received=received4,
                )
                await _commit_latest(
                    edge_a_pool, node_a, "aux", value=102.5, seq=2, event_uid="a-aux-after-revoke",
                    observation_id=uuid4(), source=source0 + timedelta(seconds=4),
                    acquired=acquired4, received=received4,
                )
                await _commit_latest(
                    edge_b_pool, node_b, "temp", value=25.5, seq=5, event_uid="b-temp-after-revoke",
                    observation_id=uuid4(), source=source0 + timedelta(seconds=4),
                    acquired=acquired4, received=received4,
                )
                await _send_dirty(send_a, node_a, "temp")
                await _send_dirty(send_a, node_a, "aux")
                await _send_dirty(send_b, node_b, "temp")
                await _wait_until(
                    lambda: _rows_ready(center_pool, center["tid"], {
                        mapped_a["signals"]["aux"]: {"value": 102.5, "event_uid": "a-aux-after-revoke"},
                        mapped_b["signals"]["temp"]: {"value": 25.5, "event_uid": "b-temp-after-revoke"},
                    }),
                    timeout=20.0,
                    failure="Allowed scope or second Edge did not continue after origin A revocation.",
                )
                after = dict(await _center_row(center_pool, center["tid"], mapped_a["signals"]["temp"]))
                assert after["value"] == frozen["value"] == 14.5
                assert after["event_uid"] == frozen["event_uid"] == "a-temp-delta3"
                assert after["updated_at"] == frozen["updated_at"]
                assert after["origin_installation_id"] == node_a["inst"]
                assert after["origin_tenant_id"] == node_a["tid"]
                assert await center_pool.fetchval(
                    "SELECT count(*) FROM replica_latest WHERE tenant_id = $1", center["tid"]
                ) == 4
                # Bounded quiet window past worker feed + scope revalidation.
                await asyncio.sleep(1.5)
                final = await _center_row(center_pool, center["tid"], mapped_a["signals"]["temp"])
                assert final["value"] == 14.5 and final["event_uid"] == "a-temp-delta3"
                assert final["updated_at"] == frozen["updated_at"]
                row_b = await _center_row(center_pool, center["tid"], mapped_b["signals"]["temp"])
                assert row_b["value"] == 25.5 and row_b["event_uid"] == "b-temp-after-revoke"
                assert row_b["origin_installation_id"] == node_b["inst"]
                assert await edge_transport(edge_a_pool, node_a["trust"]) == "WSS_V1"
                assert await edge_transport(edge_b_pool, node_b["trust"]) == "WSS_V1"
                assert await edge_transport(center_pool, mapped_a["trust"]) == "WSS_V1"
                assert await edge_transport(center_pool, mapped_b["trust"]) == "WSS_V1"
    finally:
        try:
            if seeded_center and center_pool is not None:
                await _cleanup_center(center_pool, center["tid"], prev_center)
            if seeded_a and edge_a_pool is not None:
                await _cleanup_edge(edge_a_pool, node_a, prev_edge_a)
            if seeded_b and edge_b_pool is not None:
                await _cleanup_edge(edge_b_pool, node_b, prev_edge_b)
        finally:
            if edge_a_pool is not None:
                await edge_a_pool.close()
            if edge_b_pool is not None:
                await edge_b_pool.close()
            if center_pool is not None:
                await center_pool.close()
            await _drop_edge_b_db(edge_a_url, edge_b_db)
