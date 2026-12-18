"""Bounded synthetic two-Edge WSS/TLS + PostgreSQL capacity and read-back probe.

Uses the same isolated synthetic fixture shape as the two-edge scope test: the lab Edge
database for origin A, a disposable migrated Edge database for origin B, both actual
``run_edge_live_worker`` sender processes, and the actual FastAPI Live route on loopback
``127.0.0.1:8443`` (no public ports, containers, demo endpoints, TDengine, broker, or
production database).

Profiles:
- smoke: 450 signals per Edge (900 total), 300s (5 minute) default; set
  ``FACTORIX_LIVE_CAPACITY_SMOKE_SECONDS=10`` for a short run.
- long benchmark: 500 signals per Edge (1000 total), 1800s (30 minute) default, opt-in only;
  set ``FACTORIX_LIVE_CAPACITY_LONG_SECONDS=300`` for a shorter benchmark window.

Each profile runs only with its explicit opt-in environment flag (``FACTORIX_LIVE_CAPACITY_SMOKE=1``
or ``FACTORIX_LIVE_CAPACITY_LONG=1``) so ordinary integration runs do not apply stress.
Both origins use the same key/display-name sequence with distinct origin IDs and distinct
mapped Center IDs, commit equal batches on both origins, notify the actual Edge workers,
read back canonical Center ``replica_latest`` rows, and compute per-origin and total
latency from the clocked Edge-committed sample timestamp to the observed Center read-back.

Measurement scope: the measured clock starts at the synthetic Edge committed
``latest_signal_state`` timestamp (``received_time`` stored in the Edge row) and ends at
the observer's UTC clock when a Center ``replica_latest`` polling query returned the exact
committed ``(origin, event_uid, source_sequence, value, edge_received_time)`` version. It
is a same-host loopback observation and includes the configured observer polling interval
and query time. It makes no source T0, browser T7, UI render, or subscription claims.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import math
import os
import statistics
import sys
import time
from array import array
from collections.abc import Iterable
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import pytest

LISTEN_PORT = 8443
LIVE_ENDPOINT = f"https://127.0.0.1:{LISTEN_PORT}"
ACTIVE_EPOCH = 2
CATALOG_REV = 1
POLICY_REV = 1
MAX_SIGNALS_PER_EDGE = 500
MAX_ROUNDS = 10_000
MAX_STEADY_OBSERVATIONS = 2_000_000
DEFAULT_SMOKE_SIGNALS = 450
DEFAULT_LONG_SIGNALS = 500
DEFAULT_SMOKE_SECONDS = 300.0
DEFAULT_LONG_SECONDS = 1800.0
DEFAULT_RATE_HZ = 1.0
DEFAULT_POLL_MS = 20.0
DEFAULT_ROUND_TIMEOUT_S = 30.0
DEFAULT_SNAPSHOT_TIMEOUT_S = 60.0
DEFAULT_OFFLINE_TIMEOUT_S = 60.0

_CAPACITY_WORKER_SCRIPT = """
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
            if not parts:
                continue
            if parts[0] == "dirty" and len(parts) == 4:
                note_committed_ids(parts[1], parts[2], [parts[3]])
            elif parts[0] == "dirty_batch" and len(parts) == 4:
                note_committed_ids(parts[1], parts[2], [item for item in parts[3].split(",") if item])
            elif parts[0] == "stop":
                break
    finally:
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass


asyncio.run(main())
"""


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _env_float(name: str, default: float, *, minimum: float, maximum: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    value = float(raw)
    if not math.isfinite(value) or value < minimum or value > maximum:
        raise AssertionError(f"{name} must be between {minimum} and {maximum}, got {raw!r}")
    return value


def _env_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    value = int(raw)
    if value < minimum or value > maximum:
        raise AssertionError(f"{name} must be between {minimum} and {maximum}, got {raw!r}")
    return value


def _signal_key(index: int) -> str:
    return f"cap_{index:03d}"


def _signal_display(index: int) -> str:
    return f"Synthetic Capacity {index:03d}"


def _next_clock(previous: datetime) -> datetime:
    now = datetime.now(timezone.utc)
    return max(now, previous + timedelta(microseconds=1))


def _ids(signals_per_edge: int) -> dict[str, dict]:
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
            "signals": [uuid4() for _ in range(signals_per_edge)],
            "obs": [uuid4() for _ in range(signals_per_edge)],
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
                    "signals": [uuid4() for _ in range(signals_per_edge)],
                    "identity_ids": [uuid4() for _ in range(signals_per_edge)],
                }
                for label in ("a", "b")
            },
        },
    }


def _base_catalog(ids: dict) -> dict[UUID, dict]:
    meta: dict[UUID, dict] = {}
    for label in ("a", "b"):
        node = ids[label]
        mapped = ids["center"]["by_edge"][label]
        for index, (origin_signal_id, mapped_signal_id, identity_id) in enumerate(
            zip(node["signals"], mapped["signals"], mapped["identity_ids"])
        ):
            meta[mapped_signal_id] = {
                "origin_label": label,
                "origin_installation_id": node["inst"],
                "origin_tenant_id": node["tid"],
                "origin_signal_id": origin_signal_id,
                "mapped_signal_id": mapped_signal_id,
                "identity_id": identity_id,
                "origin_resource_id": node["resource"],
                "mapped_resource_id": mapped["resource"],
                "index": index,
                "key": _signal_key(index),
                "display_name": _signal_display(index),
            }
    return meta


def _make_state(meta: dict[UUID, dict], *, seq: int, committed_at: datetime) -> dict[UUID, dict]:
    state: dict[UUID, dict] = {}
    for mapped_signal_id, info in meta.items():
        label = info["origin_label"]
        index = info["index"]
        value = float(seq * 10_000 + index * 10 + (0 if label == "a" else 5))
        state[mapped_signal_id] = {
            **info,
            "seq": seq,
            "event_uid": f"cap-{label}-{index:03d}-s{seq}",
            "value": value,
            "committed_at": committed_at,
        }
    return state


def _origin_items(state: dict[UUID, dict], ids: dict, label: str) -> list[dict]:
    node = ids[label]
    mapped = ids["center"]["by_edge"][label]
    return [state[mapped["signals"][index]] for index in range(len(node["signals"]))]


async def _seed_edge(
    pool: asyncpg.Pool,
    node: dict,
    *,
    fingerprint: str,
    raw_token: str,
    center_inst: UUID,
    center_tid: UUID,
    seed_clock: datetime,
    items: list[dict],
) -> None:
    from factorix.platform.security import encrypt_secret
    from factorix.platform.settings import get_settings

    n = len(items)
    assert n == len(node["signals"]) == len(node["obs"])
    label = node["label"]
    keys = [item["key"] for item in items]
    displays = [item["display_name"] for item in items]
    values_json = [json.dumps({"v": item["value"]}) for item in items]
    event_uids = [item["event_uid"] for item in items]
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "INSERT INTO tenants (id, code, display_name, created_at) VALUES ($1, $2, $3, now())",
                node["tid"], f"cap-e-{label}-{node['tid'].hex[:8]}", f"Capacity Edge {label.upper()}",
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
                node["inst"], f"Capacity Edge {label.upper()} Node",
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
                "VALUES ($1, $2, $3, 'Capacity Site', 'UTC', now())",
                node["site"], node["tid"], f"S-CAP-{label}-{node['tid'].hex[:6]}",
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
                f"M-CAP-{label.upper()}", f"Capacity Machine {label.upper()}",
            )
            await conn.execute(
                """
                INSERT INTO signal_definitions (
                    id, tenant_id, resource_id, key, display_name, data_type, unit, category,
                    expected_interval_ms, status, version, created_at, updated_at
                )
                SELECT s.sid, $1::uuid, $2::uuid, s.skey, s.sname, 'float64', 'C',
                       'COLLECTED', 1000, 'ACTIVE', 1, now(), now()
                FROM unnest($3::uuid[], $4::text[], $5::text[]) AS s(sid, skey, sname)
                """,
                node["tid"], node["resource"], node["signals"], keys, displays,
            )
            await conn.execute(
                """
                WITH params AS (
                    SELECT $1::uuid AS tid, $2::uuid AS rid, $3::timestamptz AS ts, $4::int AS epoch
                )
                INSERT INTO latest_signal_state (
                    tenant_id, signal_id, resource_id, observation_id, value_type, value_json,
                    unit, quality, event_time, received_time, source_time, config_revision,
                    origin, updated_at, last_acquired_at, last_value_changed_at, data_epoch,
                    source_sequence, reason_code, event_uid
                )
                SELECT p.tid, s.sid, p.rid, s.oid, 'float64', s.vjson::jsonb, 'C', 'GOOD',
                       p.ts, p.ts, p.ts, 1, 'LIVE', p.ts, p.ts, p.ts, p.epoch, 1, 'OK', s.euid
                FROM params p CROSS JOIN unnest($5::uuid[], $6::uuid[], $7::text[], $8::text[])
                     AS s(sid, oid, vjson, euid)
                """,
                node["tid"], node["resource"], seed_clock, ACTIVE_EPOCH,
                node["signals"], node["obs"], values_json, event_uids,
            )
            await conn.execute(
                "INSERT INTO replica_catalog_revision (tenant_id, current_revision) VALUES ($1, $2)",
                node["tid"], CATALOG_REV,
            )
            await conn.execute(
                """
                INSERT INTO sync_policies (
                    id, tenant_id, origin_installation_id, revision, default_mode, rules_json, policy_hash
                ) VALUES ($1, $2, $3, $4, 'LATEST', '[]'::jsonb, 'capacity-fixture')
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


async def _seed_center(pool: asyncpg.Pool, ids: dict, *, fingerprint: str) -> None:
    from factorix.platform.security import hash_token

    center = ids["center"]
    center_tid = center["tid"]
    n = len(ids["a"]["signals"])
    keys = [_signal_key(index) for index in range(n)]
    displays = [_signal_display(index) for index in range(n)]
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "INSERT INTO tenants (id, code, display_name, created_at) VALUES ($1, $2, $3, now())",
                center_tid, f"cap-c-{center_tid.hex[:8]}", "Synthetic Capacity Center",
            )
            await conn.execute(
                """
                INSERT INTO installation_profile (singleton_id, installation_id, role, display_name)
                VALUES (1, $1, 'CENTER', 'Synthetic Capacity Center Node')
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
                    f"Capacity Edge {label.upper()}", LIVE_ENDPOINT, fingerprint, POLICY_REV,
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
                    f"Capacity Edge {label.upper()}", LIVE_ENDPOINT, fingerprint,
                    node["credential"], hash_token(node["token"]),
                )
                await conn.execute(
                    """
                    INSERT INTO sync_policies (
                        id, tenant_id, fleet_installation_id, origin_installation_id, revision,
                        default_mode, rules_json, policy_hash
                    ) VALUES ($1, $2, $3, $4, $5, 'LATEST', '[]'::jsonb, 'capacity-fixture')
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
                    INSERT INTO replica_resources (
                        center_id, tenant_id, origin_installation_id, origin_id, type_key,
                        code, name, status, accessible
                    ) VALUES ($1, $2, $3, $4, 'machine', $5, $6, 'ACTIVE', TRUE)
                    """,
                    mapped["resource"], center_tid, node["inst"], node["resource"],
                    f"M-CAP-{label.upper()}", f"Capacity Machine {label.upper()}",
                )
                await conn.execute(
                    """
                    INSERT INTO replica_identity_map (
                        id, tenant_id, origin_installation_id, origin_tenant_id, kind, origin_id, center_id
                    )
                    SELECT s.iid, $1::uuid, $2::uuid, $3::uuid, 'signal', s.oid, s.cid
                    FROM unnest($4::uuid[], $5::uuid[], $6::uuid[]) AS s(iid, oid, cid)
                    """,
                    center_tid, node["inst"], node["tid"],
                    mapped["identity_ids"], node["signals"], mapped["signals"],
                )
                await conn.execute(
                    """
                    INSERT INTO replica_signals (
                        center_id, tenant_id, origin_installation_id, origin_id, mapped_resource_id,
                        key, display_name, data_type, unit, status, accessible
                    )
                    SELECT s.cid, $1::uuid, $2::uuid, s.oid, $3::uuid, s.skey, s.sname,
                           'float64', 'C', 'ACTIVE', TRUE
                    FROM unnest($4::uuid[], $5::uuid[], $6::text[], $7::text[])
                         AS s(cid, oid, skey, sname)
                    """,
                    center_tid, node["inst"], mapped["resource"],
                    mapped["signals"], node["signals"], keys, displays,
                )


async def _commit_edge_round(
    pool: asyncpg.Pool,
    node: dict,
    items: list[dict],
    *,
    seq: int,
    committed_at: datetime,
) -> None:
    n = len(node["signals"])
    assert len(items) == n
    obs_ids = [uuid4() for _ in range(n)]
    values_json = [json.dumps({"v": item["value"]}) for item in items]
    event_uids = [item["event_uid"] for item in items]
    async with pool.acquire() as conn:
        async with conn.transaction():
            rows = await conn.fetch(
                """
                WITH params AS (
                    SELECT $1::int AS seq, $2::timestamptz AS ts, $3::int AS epoch
                )
                UPDATE latest_signal_state AS l
                SET observation_id = s.oid,
                    event_uid = s.euid,
                    value_json = s.vjson::jsonb,
                    quality = 'GOOD',
                    event_time = p.ts,
                    received_time = p.ts,
                    source_time = p.ts,
                    updated_at = p.ts,
                    last_acquired_at = p.ts,
                    last_value_changed_at = p.ts,
                    data_epoch = p.epoch,
                    source_sequence = p.seq,
                    reason_code = 'OK'
                FROM params p CROSS JOIN unnest($4::uuid[], $5::uuid[], $6::text[], $7::text[])
                     AS s(sid, oid, euid, vjson)
                WHERE l.tenant_id = $8::uuid AND l.signal_id = s.sid
                RETURNING l.signal_id
                """,
                seq, committed_at, ACTIVE_EPOCH,
                node["signals"], obs_ids, event_uids, values_json, node["tid"],
            )
    assert len(rows) == n, f"Edge {node['label']} batch update matched {len(rows)} of {n} signals"
    assert {row["signal_id"] for row in rows} == set(node["signals"])


async def _send_dirty_batch(send, node: dict) -> None:
    joined = ",".join(str(signal_id) for signal_id in node["signals"])
    await send(f"dirty_batch {node['tid']} signal {joined}")


@asynccontextmanager
async def _capacity_edge_worker(edge_url: str, label: str):
    from apps.center.tests.integration.test_edge_review_integration import _child_python_env

    env = {
        **_child_python_env(),
        "FACTORIX_DATABASE_URL": edge_url,
        "FACTORIX_ALLOW_LOOPBACK_PEERS": "1",
    }
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-u", "-c", _CAPACITY_WORKER_SCRIPT,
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
        async with asyncio.timeout(30):
            assert proc.stdout is not None
            while True:
                line = await proc.stdout.readline()
                if not line:
                    raise AssertionError(
                        f"Capacity Edge {label} child exited before ready: "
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


async def _observe_round(
    center_pool: asyncpg.Pool,
    center_tid: UUID,
    expected_state: dict[UUID, dict],
    *,
    timeout_s: float,
    poll_s: float,
    failure_prefix: str,
) -> list[dict]:
    pending = dict(expected_state)
    observations: list[dict] = []
    expected_seq = next(iter(expected_state.values()))["seq"]
    assert all(entry["seq"] == expected_seq for entry in expected_state.values())
    deadline = time.monotonic() + timeout_s
    sql = """
        SELECT mapped_source_id, origin_installation_id, origin_tenant_id,
               (value_json ->> 'v')::float8 AS value,
               edge_received_time,
               source_evidence_json ->> 'event_uid' AS event_uid,
               (source_evidence_json ->> 'source_sequence')::int AS source_sequence
        FROM replica_latest
        WHERE tenant_id = $1 AND representation = 'signal'
          AND mapped_source_id = ANY($2::uuid[])
          AND (source_evidence_json ->> 'source_sequence')::int = $3
    """
    while pending:
        if time.monotonic() >= deadline:
            missing = list(pending.values())
            missing_counts = {
                "a": sum(1 for item in missing if item["origin_label"] == "a"),
                "b": sum(1 for item in missing if item["origin_label"] == "b"),
            }
            raise AssertionError(
                f"{failure_prefix}: missing={len(missing)} by_origin={missing_counts}"
            )
        rows = await center_pool.fetch(sql, center_tid, list(pending.keys()), expected_seq)
        observed_at = datetime.now(timezone.utc)
        by_id = {row["mapped_source_id"]: row for row in rows}
        for mapped_signal_id in list(pending.keys()):
            entry = pending[mapped_signal_id]
            row = by_id.get(mapped_signal_id)
            if row is None:
                continue
            same_uid = row["event_uid"] == entry["event_uid"]
            same_seq = row["source_sequence"] == entry["seq"]
            row_received = row["edge_received_time"]
            same_received = (
                row_received is not None
                and row_received.astimezone(timezone.utc) == entry["committed_at"]
            )
            if same_uid or same_seq:
                if not (
                    row["origin_installation_id"] == entry["origin_installation_id"]
                    and row["origin_tenant_id"] == entry["origin_tenant_id"]
                    and same_uid
                    and same_seq
                    and row["value"] == entry["value"]
                    and same_received
                ):
                    raise AssertionError(
                        f"{failure_prefix}: Center row mismatch for {entry['origin_label']}#"
                        f"{entry['index']} (origin={row['origin_installation_id']}/"
                        f"{row['origin_tenant_id']}, uid={row['event_uid']}, seq={row['source_sequence']})"
                    )
                latency_ms = (observed_at - entry["committed_at"]).total_seconds() * 1000.0
                observations.append({
                    "origin_label": entry["origin_label"],
                    "observed_at": observed_at,
                    "readback_ms": latency_ms,
                })
                pending.pop(mapped_signal_id)
            # Otherwise the row still holds an older round; keep polling.
        if pending:
            await asyncio.sleep(max(0.001, poll_s))
    return observations


async def _assert_edge_coverage(
    pool: asyncpg.Pool,
    node: dict,
    expected_state: dict[UUID, dict],
    *,
    stage: str,
) -> dict:
    from factorix.application.replication.catalog_export import canonical_hash

    rows = await pool.fetch(
        """
        SELECT signal_id, (value_json ->> 'v')::float8 AS value,
               source_sequence, event_uid, received_time
        FROM latest_signal_state
        WHERE tenant_id = $1
        """,
        node["tid"],
    )
    expected = {
        entry["origin_signal_id"]: entry
        for entry in expected_state.values()
        if entry["origin_label"] == node["label"]
    }
    assert len(rows) == len(expected) == len(node["signals"]), (
        f"{stage}: Edge {node['label']} latest count {len(rows)} != {len(expected)}"
    )
    actual_ids = {row["signal_id"] for row in rows}
    assert actual_ids == set(node["signals"]) == set(expected)
    for row in rows:
        entry = expected[row["signal_id"]]
        assert row["event_uid"] == entry["event_uid"], f"{stage}: Edge {node['label']} event_uid mismatch"
        assert row["source_sequence"] == entry["seq"], f"{stage}: Edge {node['label']} sequence mismatch"
        assert row["value"] == entry["value"], f"{stage}: Edge {node['label']} value mismatch"
        assert row["received_time"] is not None and (
            row["received_time"].astimezone(timezone.utc) == entry["committed_at"]
        ), f"{stage}: Edge {node['label']} committed clock mismatch"
    expected_ids = sorted(str(item) for item in expected)
    actual_ids_sorted = sorted(str(item) for item in actual_ids)
    return {
        "expected": len(expected_ids),
        "actual": len(actual_ids_sorted),
        "origin_id_sha256": {
            "expected": canonical_hash(expected_ids),
            "actual": canonical_hash(actual_ids_sorted),
        },
    }


async def _assert_coverage(
    *,
    center_pool: asyncpg.Pool,
    center_tid: UUID,
    ids: dict,
    expected_state: dict[UUID, dict],
    stage: str,
) -> dict:
    from factorix.application.replication.catalog_export import canonical_hash

    node_a, node_b = ids["a"], ids["b"]
    expected_pairs = {
        (
            entry["origin_installation_id"],
            entry["origin_tenant_id"],
            entry["origin_signal_id"],
            mapped_signal_id,
            entry["mapped_resource_id"],
            entry["key"],
            entry["display_name"],
        )
        for mapped_signal_id, entry in expected_state.items()
    }
    identity_rows = await center_pool.fetch(
        """
        SELECT m.origin_installation_id, m.origin_tenant_id, m.origin_id, m.center_id,
               r.mapped_resource_id, r.key, r.display_name, r.status, r.accessible
        FROM replica_identity_map m
        JOIN replica_signals r ON r.center_id = m.center_id AND r.tenant_id = m.tenant_id
          AND r.origin_installation_id = m.origin_installation_id AND r.origin_id = m.origin_id
        WHERE m.tenant_id = $1 AND m.kind = 'signal'
        """,
        center_tid,
    )
    actual_pairs = {
        (
            row["origin_installation_id"],
            row["origin_tenant_id"],
            row["origin_id"],
            row["center_id"],
            row["mapped_resource_id"],
            row["key"],
            row["display_name"],
        )
        for row in identity_rows
    }
    assert all(row["status"] == "ACTIVE" and row["accessible"] for row in identity_rows), (
        f"{stage}: Center replica catalog row is not active/accessible"
    )
    assert len(identity_rows) == len(expected_pairs), (
        f"{stage}: identity/catalog rows {len(identity_rows)} != expected {len(expected_pairs)}"
    )
    assert actual_pairs == expected_pairs, f"{stage}: Center catalog identities differ from expected per-origin IDs"

    latest_rows = await center_pool.fetch(
        """
        SELECT mapped_source_id, origin_installation_id, origin_tenant_id, origin_epoch,
               (value_json ->> 'v')::float8 AS value,
               edge_received_time, center_applied_at,
               source_evidence_json ->> 'event_uid' AS event_uid,
               (source_evidence_json ->> 'source_sequence')::int AS source_sequence
        FROM replica_latest
        WHERE tenant_id = $1 AND representation = 'signal'
        """,
        center_tid,
    )
    actual_latest_ids = {row["mapped_source_id"] for row in latest_rows}
    expected_latest_ids = set(expected_state)
    missing = expected_latest_ids - actual_latest_ids
    extra = actual_latest_ids - expected_latest_ids
    assert not missing and not extra, (
        f"{stage}: Center replica_latest coverage mismatch missing={len(missing)} extra={len(extra)}"
    )
    assert len(latest_rows) == len(expected_latest_ids), f"{stage}: duplicate Center replica_latest rows"
    for row in latest_rows:
        entry = expected_state[row["mapped_source_id"]]
        assert row["origin_installation_id"] == entry["origin_installation_id"], f"{stage}: cross-origin overwrite"
        assert row["origin_tenant_id"] == entry["origin_tenant_id"], f"{stage}: cross-origin tenant overwrite"
        assert row["origin_epoch"] == ACTIVE_EPOCH, f"{stage}: unexpected origin epoch"
        assert row["event_uid"] == entry["event_uid"], f"{stage}: Center event_uid mismatch"
        assert row["source_sequence"] == entry["seq"], f"{stage}: Center sequence mismatch"
        assert row["value"] == entry["value"], f"{stage}: Center value mismatch"
        assert row["edge_received_time"] is not None and (
            row["edge_received_time"].astimezone(timezone.utc) == entry["committed_at"]
        ), f"{stage}: Center edge_received_time differs from committed sample clock"

    expected_origin_a = sorted(
        str(entry["origin_signal_id"])
        for entry in expected_state.values()
        if entry["origin_label"] == "a"
    )
    expected_origin_b = sorted(
        str(entry["origin_signal_id"])
        for entry in expected_state.values()
        if entry["origin_label"] == "b"
    )
    actual_origin_a = sorted(
        str(row["origin_id"])
        for row in identity_rows
        if row["origin_installation_id"] == node_a["inst"] and row["origin_tenant_id"] == node_a["tid"]
    )
    actual_origin_b = sorted(
        str(row["origin_id"])
        for row in identity_rows
        if row["origin_installation_id"] == node_b["inst"] and row["origin_tenant_id"] == node_b["tid"]
    )
    assert actual_origin_a == expected_origin_a, f"{stage}: origin A ID coverage mismatch"
    assert actual_origin_b == expected_origin_b, f"{stage}: origin B ID coverage mismatch"
    assert len(actual_origin_a) == len(node_a["signals"]) == len(set(actual_origin_a))
    assert len(actual_origin_b) == len(node_b["signals"]) == len(set(actual_origin_b))
    assert set(actual_origin_a).isdisjoint(actual_origin_b), f"{stage}: origin IDs collide across origins"
    expected_mapped = sorted(str(mapped_id) for mapped_id in expected_state)
    actual_mapped = sorted(str(row["mapped_source_id"]) for row in latest_rows)
    assert canonical_hash(actual_mapped) == canonical_hash(expected_mapped), (
        f"{stage}: Center mapped signal ID digest mismatch"
    )
    return {
        "stage": stage,
        "expected_by_origin": {"a": len(expected_origin_a), "b": len(expected_origin_b)},
        "actual_by_origin": {"a": len(actual_origin_a), "b": len(actual_origin_b)},
        "expected_total": len(expected_latest_ids),
        "actual_total": len(actual_latest_ids),
        "missing": len(missing),
        "extra": len(extra),
        "origin_id_sha256": {
            "a_expected": canonical_hash(expected_origin_a),
            "a_actual": canonical_hash(actual_origin_a),
            "b_expected": canonical_hash(expected_origin_b),
            "b_actual": canonical_hash(actual_origin_b),
        },
        "mapped_id_sha256": {
            "expected": canonical_hash(expected_mapped),
            "actual": canonical_hash(actual_mapped),
        },
    }


def _percentile_stats(values: Iterable[float]) -> dict[str, int | float]:
    ordered = sorted(values)
    if not ordered:
        return {"n": 0}
    n = len(ordered)

    def ceil_rank(num: int, den: int) -> float:
        position = (num * n + den - 1) // den
        return ordered[max(1, position) - 1]

    return {
        "n": n,
        "min_ms": round(ordered[0], 3),
        "median_ms": round(statistics.median(ordered), 3),
        "p95_ms": round(ceil_rank(95, 100), 3),
        "p99_ms": round(ceil_rank(99, 100), 3),
        "max_ms": round(ordered[-1], 3),
        "over_5000ms": sum(1 for value in ordered if value > 5000.0),
        "over_10000ms": sum(1 for value in ordered if value > 10000.0),
    }


def _latency_group(group: dict[str, array]) -> dict[str, dict]:
    return {
        "a": _percentile_stats(group["a"]),
        "b": _percentile_stats(group["b"]),
        "total": _percentile_stats(group["total"]),
    }


def _combined_latency_group(
    steady: dict[str, array], post_offline: dict[str, array]
) -> dict[str, dict]:
    return {
        key: _percentile_stats(itertools.chain(steady[key], post_offline[key]))
        for key in ("a", "b", "total")
    }


def _record_latencies(group: dict[str, array], observations: list[dict]) -> None:
    for obs in observations:
        latency = float(obs["readback_ms"])
        group[obs["origin_label"]].append(latency)
        group["total"].append(latency)


def _build_latency_summary(
    steady: dict[str, array],
    post_offline: dict[str, array],
    *,
    poll_ms: float,
) -> dict:
    return {
        "metric": "edge_committed_sample_clock_to_observed_center_replica_latest_readback",
        "poll_interval_ms": poll_ms,
        "same_host_loopback_clock": True,
        "includes_observer_poll_and_read_query": True,
        "by_phase": {
            "steady": {"readback_ms": _latency_group(steady)},
            "post_offline_streaming": {"readback_ms": _latency_group(post_offline)},
            "combined": {"readback_ms": _combined_latency_group(steady, post_offline)},
        },
        "claims": {
            "source_t0_clock": False,
            "browser_t7_render": False,
            "ui_render_or_subscription": False,
            "scope": (
                "Synthetic loopback fixture only: Edge committed sample clock to observed Center "
                "replica_latest read-back; not a render or source-clock measurement."
            ),
        },
    }


async def _run_capacity_scenario(
    *,
    tmp_path,
    monkeypatch,
    profile: str,
    signals_per_edge: int,
    duration_s: float,
    rate_hz: float,
    poll_ms: float,
    round_timeout_s: float,
    snapshot_timeout_s: float,
    offline_timeout_s: float,
) -> None:
    from apps.center.tests.integration.test_edge_review_integration import _ensure_center_test_db
    from apps.center.tests.integration.test_live_wss_tls_pg_e2e import _center_live_server, _wait_until
    from apps.center.tests.integration.test_live_wss_two_edge_scope_e2e import (
        _cleanup_center,
        _cleanup_edge,
        _create_edge_b_db,
        _drop_edge_b_db,
        _prev_profile,
    )
    from factorix.application.installation.tls_identity import ensure_tls_identity
    from factorix.platform.db import to_asyncpg_dsn
    from factorix.platform.security import new_token

    edge_a_url = os.environ.get("FACTORIX_DATABASE_URL")
    if not edge_a_url:
        pytest.skip("FACTORIX_DATABASE_URL not set")
    rounds = max(1, int(round(duration_s * rate_hz)))
    steady_total = rounds * 2 * signals_per_edge
    if rounds > MAX_ROUNDS or steady_total > MAX_STEADY_OBSERVATIONS:
        raise AssertionError(
            f"Capacity load rounds={rounds} total_steady={steady_total} exceeds bounded caps "
            f"(max_rounds={MAX_ROUNDS}, max_steady={MAX_STEADY_OBSERVATIONS})"
        )
    monkeypatch.setenv("FACTORIX_ALLOW_LOOPBACK_PEERS", "1")

    started_utc = datetime.now(timezone.utc)
    ids = _ids(signals_per_edge)
    node_a, node_b = ids["a"], ids["b"]
    center = ids["center"]
    mapped_a, mapped_b = center["by_edge"]["a"], center["by_edge"]["b"]
    node_a["token"] = new_token()
    node_b["token"] = new_token()
    assert node_a["token"] != node_b["token"]

    center_url = await _ensure_center_test_db(edge_a_url)
    cert, key, fingerprint = ensure_tls_identity(
        tmp_path / f"center-capacity-{profile}", installation_id=str(center["inst"])
    )
    edge_b_url, edge_b_db = await _create_edge_b_db(edge_a_url)

    meta = _base_catalog(ids)
    assert len(meta) == 2 * signals_per_edge
    assert len({entry["origin_signal_id"] for entry in meta.values()}) == 2 * signals_per_edge
    assert len({entry["mapped_signal_id"] for entry in meta.values()}) == 2 * signals_per_edge
    seed_clock = datetime.now(timezone.utc)
    current_state = _make_state(meta, seq=1, committed_at=seed_clock)
    poll_s = poll_ms / 1000.0
    round_interval_s = 1.0 / rate_hz

    edge_a_pool: asyncpg.Pool | None = None
    edge_b_pool: asyncpg.Pool | None = None
    center_pool: asyncpg.Pool | None = None
    prev_edge_a = prev_edge_b = prev_center = None
    seeded_a = seeded_b = seeded_center = False

    async def _transport(pool: asyncpg.Pool, trust_id: UUID) -> str | None:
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
            center_inst=center["inst"], center_tid=center["tid"], seed_clock=seed_clock,
            items=_origin_items(current_state, ids, "a"),
        )
        seeded_a = True
        await _seed_edge(
            edge_b_pool, node_b, fingerprint=fingerprint, raw_token=node_b["token"],
            center_inst=center["inst"], center_tid=center["tid"], seed_clock=seed_clock,
            items=_origin_items(current_state, ids, "b"),
        )
        seeded_b = True
        await _seed_center(center_pool, ids, fingerprint=fingerprint)
        seeded_center = True

        steady_latencies: dict[str, array] = {"a": array("d"), "b": array("d"), "total": array("d")}
        post_offline_latencies: dict[str, array] = {"a": array("d"), "b": array("d"), "total": array("d")}
        coverage_initial: dict = {}
        coverage_offline: dict = {}
        coverage_final: dict = {}
        edge_coverage_initial: dict = {}
        edge_coverage_offline: dict = {}
        edge_coverage_final: dict = {}
        offline_summary: dict = {}
        snapshot_activation_ms = 0.0
        rounds_elapsed_s = 0.0

        async with _capacity_edge_worker(edge_a_url, "A") as send_a, _capacity_edge_worker(
            edge_b_url, "B"
        ) as send_b:
            async def _commit_and_notify(seq: int, round_state: dict, committed_at: datetime) -> None:
                await asyncio.gather(
                    _commit_edge_round(
                        edge_a_pool, node_a, _origin_items(round_state, ids, "a"),
                        seq=seq, committed_at=committed_at,
                    ),
                    _commit_edge_round(
                        edge_b_pool, node_b, _origin_items(round_state, ids, "b"),
                        seq=seq, committed_at=committed_at,
                    ),
                )
                await asyncio.gather(
                    _send_dirty_batch(send_a, node_a),
                    _send_dirty_batch(send_b, node_b),
                )

            async with _center_live_server(
                cert=cert, key=key, center_url=center_url, tmp_path=tmp_path,
            ):
                listener_ready_at = datetime.now(timezone.utc)
                initial_observations = await _observe_round(
                    center_pool, center["tid"], current_state,
                    timeout_s=snapshot_timeout_s, poll_s=poll_s,
                    failure_prefix="Initial capacity snapshot was not fully read back at Center",
                )
                assert len(initial_observations) == 2 * signals_per_edge

                async def _wss_ready() -> bool:
                    return (
                        await _transport(edge_a_pool, node_a["trust"]) == "WSS_V1"
                        and await _transport(edge_b_pool, node_b["trust"]) == "WSS_V1"
                        and await _transport(center_pool, mapped_a["trust"]) == "WSS_V1"
                        and await _transport(center_pool, mapped_b["trust"]) == "WSS_V1"
                    )

                await _wait_until(
                    _wss_ready, timeout=30.0, interval=0.02,
                    failure="Capacity snapshot ACK did not activate WSS_V1 on both origins.",
                )
                snapshot_activation_ms = (
                    max(obs["observed_at"] for obs in initial_observations) - listener_ready_at
                ).total_seconds() * 1000.0
                coverage_initial = await _assert_coverage(
                    center_pool=center_pool, center_tid=center["tid"], ids=ids,
                    expected_state=current_state, stage="initial_snapshot",
                )
                edge_coverage_initial = {
                    "a": await _assert_edge_coverage(
                        edge_a_pool, node_a, current_state, stage="initial_snapshot"
                    ),
                    "b": await _assert_edge_coverage(
                        edge_b_pool, node_b, current_state, stage="initial_snapshot"
                    ),
                }

                previous_clock = seed_clock
                online_seq = 1

                schedule_start_mono = time.monotonic()
                for round_index in range(rounds):
                    online_seq += 1
                    commit_clock = _next_clock(previous_clock)
                    previous_clock = commit_clock
                    round_state = _make_state(meta, seq=online_seq, committed_at=commit_clock)
                    await _commit_and_notify(online_seq, round_state, commit_clock)
                    observations = await _observe_round(
                        center_pool, center["tid"], round_state,
                        timeout_s=round_timeout_s, poll_s=poll_s,
                        failure_prefix=f"Online capacity round {round_index + 1}/{rounds} incomplete at Center",
                    )
                    assert len(observations) == 2 * signals_per_edge
                    _record_latencies(steady_latencies, observations)
                    current_state = round_state
                    deadline = schedule_start_mono + (round_index + 1) * round_interval_s
                    delay = deadline - time.monotonic()
                    if delay > 0:
                        await asyncio.sleep(delay)
                rounds_elapsed_s = time.monotonic() - schedule_start_mono
                assert len(steady_latencies["total"]) == rounds * 2 * signals_per_edge

            # Center listener is stopped here. Commit equal new clocked state on both Edges
            # without dirty notifications; only reconnect snapshot can reconcile it.
            offline_clock = _next_clock(previous_clock)
            previous_clock = offline_clock
            offline_seq = online_seq + 1
            offline_state = _make_state(meta, seq=offline_seq, committed_at=offline_clock)
            await asyncio.gather(
                _commit_edge_round(
                    edge_a_pool, node_a, _origin_items(offline_state, ids, "a"),
                    seq=offline_seq, committed_at=offline_clock,
                ),
                _commit_edge_round(
                    edge_b_pool, node_b, _origin_items(offline_state, ids, "b"),
                    seq=offline_seq, committed_at=offline_clock,
                ),
            )

            async with _center_live_server(
                cert=cert, key=key, center_url=center_url, tmp_path=tmp_path,
            ):
                second_ready_at = datetime.now(timezone.utc)
                offline_observations = await _observe_round(
                    center_pool, center["tid"], offline_state,
                    timeout_s=offline_timeout_s, poll_s=poll_s,
                    failure_prefix="Offline committed state was not reconciled after Center reconnect",
                )
                assert len(offline_observations) == 2 * signals_per_edge
                offline_last_observed = max(obs["observed_at"] for obs in offline_observations)
                offline_summary = {
                    "expected_total": 2 * signals_per_edge,
                    "observed_total": len(offline_observations),
                    "missing": 0,
                    "dirty_notification_sent": False,
                    "committed_utc": offline_clock.isoformat(),
                    "listener_ready_utc": second_ready_at.isoformat(),
                    "last_observed_utc": offline_last_observed.isoformat(),
                    "commit_to_observed_ms": round(
                        (offline_last_observed - offline_clock).total_seconds() * 1000.0, 3
                    ),
                    "listener_ready_to_observed_ms": round(
                        (offline_last_observed - second_ready_at).total_seconds() * 1000.0, 3
                    ),
                }
                coverage_offline = await _assert_coverage(
                    center_pool=center_pool, center_tid=center["tid"], ids=ids,
                    expected_state=offline_state, stage="offline_reconciliation",
                )
                edge_coverage_offline = {
                    "a": await _assert_edge_coverage(
                        edge_a_pool, node_a, offline_state, stage="offline_reconciliation"
                    ),
                    "b": await _assert_edge_coverage(
                        edge_b_pool, node_b, offline_state, stage="offline_reconciliation"
                    ),
                }

                # One post-reconnect streaming delta proves the resumed session still streams.
                post_seq = offline_seq + 1
                post_clock = _next_clock(previous_clock)
                previous_clock = post_clock
                post_state = _make_state(meta, seq=post_seq, committed_at=post_clock)
                await _commit_and_notify(post_seq, post_state, post_clock)
                post_observations = await _observe_round(
                    center_pool, center["tid"], post_state,
                    timeout_s=round_timeout_s, poll_s=poll_s,
                    failure_prefix="Post-offline streaming delta was not observed at Center",
                )
                assert len(post_observations) == 2 * signals_per_edge
                _record_latencies(post_offline_latencies, post_observations)
                current_state = post_state
                coverage_final = await _assert_coverage(
                    center_pool=center_pool, center_tid=center["tid"], ids=ids,
                    expected_state=post_state, stage="post_offline_streaming",
                )
                edge_coverage_final = {
                    "a": await _assert_edge_coverage(
                        edge_a_pool, node_a, post_state, stage="post_offline_streaming"
                    ),
                    "b": await _assert_edge_coverage(
                        edge_b_pool, node_b, post_state, stage="post_offline_streaming"
                    ),
                }
                assert await _transport(edge_a_pool, node_a["trust"]) == "WSS_V1"
                assert await _transport(edge_b_pool, node_b["trust"]) == "WSS_V1"
                assert await _transport(center_pool, mapped_a["trust"]) == "WSS_V1"
                assert await _transport(center_pool, mapped_b["trust"]) == "WSS_V1"

        steady_a = len(steady_latencies["a"])
        steady_b = len(steady_latencies["b"])
        post_a = len(post_offline_latencies["a"])
        post_b = len(post_offline_latencies["b"])
        assert steady_a == steady_b == rounds * signals_per_edge
        assert len(steady_latencies["total"]) == rounds * 2 * signals_per_edge
        assert post_a == post_b == signals_per_edge
        assert len(post_offline_latencies["total"]) == 2 * signals_per_edge

        finished_utc = datetime.now(timezone.utc)
        summary = {
            "profile": profile,
            "signals_per_edge": signals_per_edge,
            "expected_by_origin": {"a": signals_per_edge, "b": signals_per_edge},
            "rounds": rounds,
            "post_offline_rounds": 1,
            "rate_hz_target": rate_hz,
            "round_interval_s": round_interval_s,
            "poll_ms": poll_ms,
            "started_utc": started_utc.isoformat(),
            "finished_utc": finished_utc.isoformat(),
            "duration_wall_s": round((finished_utc - started_utc).total_seconds(), 3),
            "rounds_elapsed_s": round(rounds_elapsed_s, 3),
            "effective_round_rate_hz": round(rounds / rounds_elapsed_s, 3) if rounds_elapsed_s > 0 else None,
            "snapshot_activation_ms": round(snapshot_activation_ms, 3),
            "equal_load": {
                "signals_per_edge": {"a": signals_per_edge, "b": signals_per_edge},
                "steady_updates_per_origin": {"a": rounds * signals_per_edge, "b": rounds * signals_per_edge},
                "post_offline_updates_per_origin": {"a": signals_per_edge, "b": signals_per_edge},
                "observed_steady_per_origin": {"a": steady_a, "b": steady_b},
                "observed_steady_total": len(steady_latencies["total"]),
                "expected_steady_total": rounds * 2 * signals_per_edge,
                "observed_post_offline_per_origin": {"a": post_a, "b": post_b},
                "observed_post_offline_total": len(post_offline_latencies["total"]),
                "expected_post_offline_total": 2 * signals_per_edge,
            },
            "coverage": {
                "initial_snapshot": coverage_initial,
                "offline_reconciliation": coverage_offline,
                "post_offline_streaming": coverage_final,
            },
            "edge_coverage": {
                "initial_snapshot": edge_coverage_initial,
                "offline_reconciliation": edge_coverage_offline,
                "post_offline_streaming": edge_coverage_final,
            },
            "offline_reconciliation": offline_summary,
            "latency": _build_latency_summary(
                steady_latencies, post_offline_latencies, poll_ms=poll_ms,
            ),
            "network": {"loopback_only": True, "public_ports": False, "endpoint": LIVE_ENDPOINT},
            "claims": {
                "source_t0_clock": False,
                "browser_t7_render": False,
                "ui_render_or_subscription": False,
                "measurement_scope": (
                    "Synthetic Edge committed sample clock to observed Center replica_latest read-back."
                ),
            },
        }
        encoded = json.dumps(summary, sort_keys=True, default=str)
        print("CAPACITY_SUMMARY_JSON=" + encoded, flush=True)
        report_path = os.environ.get("FACTORIX_LIVE_CAPACITY_REPORT")
        if report_path:
            Path(report_path).write_text(
                json.dumps(summary, indent=2, sort_keys=True, default=str) + "\n",
                encoding="utf-8",
            )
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


@pytest.mark.asyncio
async def test_real_live_wss_two_edge_capacity_smoke(tmp_path, monkeypatch) -> None:
    if not os.environ.get("FACTORIX_DATABASE_URL"):
        pytest.skip("FACTORIX_DATABASE_URL not set")
    if not _env_truthy("FACTORIX_LIVE_CAPACITY_SMOKE"):
        pytest.skip("Set FACTORIX_LIVE_CAPACITY_SMOKE=1 to run bounded capacity smoke.")
    signals_per_edge = _env_int(
        "FACTORIX_LIVE_CAPACITY_SMOKE_SIGNALS",
        DEFAULT_SMOKE_SIGNALS,
        minimum=1,
        maximum=MAX_SIGNALS_PER_EDGE,
    )
    await _run_capacity_scenario(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        profile="smoke",
        signals_per_edge=signals_per_edge,
        duration_s=_env_float(
            "FACTORIX_LIVE_CAPACITY_SMOKE_SECONDS",
            DEFAULT_SMOKE_SECONDS,
            minimum=1.0,
            maximum=3600.0,
        ),
        rate_hz=_env_float(
            "FACTORIX_LIVE_CAPACITY_RATE_HZ",
            DEFAULT_RATE_HZ,
            minimum=0.05,
            maximum=10.0,
        ),
        poll_ms=_env_float(
            "FACTORIX_LIVE_CAPACITY_POLL_MS",
            DEFAULT_POLL_MS,
            minimum=5.0,
            maximum=1000.0,
        ),
        round_timeout_s=_env_float(
            "FACTORIX_LIVE_CAPACITY_ROUND_TIMEOUT_S",
            DEFAULT_ROUND_TIMEOUT_S,
            minimum=1.0,
            maximum=600.0,
        ),
        snapshot_timeout_s=_env_float(
            "FACTORIX_LIVE_CAPACITY_SNAPSHOT_TIMEOUT_S",
            DEFAULT_SNAPSHOT_TIMEOUT_S,
            minimum=5.0,
            maximum=600.0,
        ),
        offline_timeout_s=_env_float(
            "FACTORIX_LIVE_CAPACITY_OFFLINE_TIMEOUT_S",
            DEFAULT_OFFLINE_TIMEOUT_S,
            minimum=5.0,
            maximum=600.0,
        ),
    )


@pytest.mark.asyncio
async def test_real_live_wss_two_edge_capacity_long_benchmark(tmp_path, monkeypatch) -> None:
    if not os.environ.get("FACTORIX_DATABASE_URL"):
        pytest.skip("FACTORIX_DATABASE_URL not set")
    if not _env_truthy("FACTORIX_LIVE_CAPACITY_LONG"):
        pytest.skip(
            "Set FACTORIX_LIVE_CAPACITY_LONG=1 to run the 500/Edge long capacity benchmark."
        )
    signals_per_edge = _env_int(
        "FACTORIX_LIVE_CAPACITY_LONG_SIGNALS",
        DEFAULT_LONG_SIGNALS,
        minimum=1,
        maximum=MAX_SIGNALS_PER_EDGE,
    )
    await _run_capacity_scenario(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        profile="long",
        signals_per_edge=signals_per_edge,
        duration_s=_env_float(
            "FACTORIX_LIVE_CAPACITY_LONG_SECONDS",
            DEFAULT_LONG_SECONDS,
            minimum=1.0,
            maximum=7200.0,
        ),
        rate_hz=_env_float(
            "FACTORIX_LIVE_CAPACITY_RATE_HZ",
            DEFAULT_RATE_HZ,
            minimum=0.05,
            maximum=10.0,
        ),
        poll_ms=_env_float(
            "FACTORIX_LIVE_CAPACITY_POLL_MS",
            DEFAULT_POLL_MS,
            minimum=5.0,
            maximum=1000.0,
        ),
        round_timeout_s=_env_float(
            "FACTORIX_LIVE_CAPACITY_ROUND_TIMEOUT_S",
            DEFAULT_ROUND_TIMEOUT_S,
            minimum=1.0,
            maximum=600.0,
        ),
        snapshot_timeout_s=_env_float(
            "FACTORIX_LIVE_CAPACITY_SNAPSHOT_TIMEOUT_S",
            DEFAULT_SNAPSHOT_TIMEOUT_S,
            minimum=5.0,
            maximum=600.0,
        ),
        offline_timeout_s=_env_float(
            "FACTORIX_LIVE_CAPACITY_OFFLINE_TIMEOUT_S",
            DEFAULT_OFFLINE_TIMEOUT_S,
            minimum=5.0,
            maximum=600.0,
        ),
    )
