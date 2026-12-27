"""Isolated synthetic proof of W11 Raw off/on + formula/model D + Managed INTERVAL same-body.

Uses the existing integration fixtures (isolated PostgreSQL/RabbitMQ/TDengine, integration guard,
test topology prefix) to exercise real services end to end:

* direct signals A/B start with Raw inherit on; a versioned bulk update turns A/B Raw off and back on;
* formula signal D = A + B has Raw inherit off from creation (formula live/model output only);
* a Data Model body (a, b, d) writes one Managed INTERVAL atomic same-body row per UTC bucket via
  ``storage_model_recorder`` + ``RecordingDispatcher`` into a real TDengine subtable;
* old Raw rows for A/B stay queryable, the Raw-off bucket leaves no Raw row/backfill, and no
  fabricated replication capture rows are created.

Synthetic tenant only; all PG/TDengine/broker resources created here are removed in ``finally``.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import aio_pika
import asyncpg
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from factorix.modules.recording_overview import list_streams

from factorix.application.collector.schemas import SignalBulkPropertiesIn
from factorix.application.collector.signal_bulk import bulk_properties_signals
from factorix.domain import body as B
from factorix.domain.canonical import CanonicalObservation, CanonicalProvenance, derive_event_uid
from factorix.domain.quality import Origin, Quality
from factorix.modules import models_engine
from factorix.modules import storage_model_recorder as REC
from factorix.modules.history_repository import (
    configure_model_snapshot_provider,
    get_model_snapshot_provider,
)
from factorix.modules.ingestion_worker import IngestionWorker, PgIngestionStore
from factorix.modules.live_state import configure_live_state_provider, get_live_state_provider
from factorix.platform.broker import BrokerConfig, RabbitMQPublisher
from factorix.platform.tdengine import (
    TDEngineClient,
    op_subtable_name,
    tenant_database_name,
    to_td_timestamp_us,
)
from tests.integration_guard import isolated_topology_names

INTERVAL_MS = 5000
SUBTABLE = "qa_abd_interval"
MODEL_KEY = "qa_abd"


def _pg_dsn() -> str:
    return os.environ["FACTORIX_DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://")


def _pg_sa_dsn() -> str:
    url = os.environ["FACTORIX_DATABASE_URL"]
    return url if "asyncpg" in url else url.replace("postgresql://", "postgresql+asyncpg://")


def _td_dsn() -> str:
    return os.environ["FACTORIX_TDENGINE_DSN"]


def _broker_cfg(suffix: str) -> BrokerConfig:
    return BrokerConfig(
        amqp_url=os.environ["FACTORIX_RABBITMQ_URL"],
        mgmt_url=os.environ.get("FACTORIX_RABBITMQ_MGMT_URL", "http://127.0.0.1:15672"),
        **isolated_topology_names("s11raw", suffix),
        delivery_limit=2,
        prefetch_count=64,
        consumer_concurrency=16,
        confirm_timeout_s=5.0,
    )


async def _cleanup_broker(cfg: BrokerConfig) -> None:
    conn = await aio_pika.connect(cfg.amqp_url, timeout=5.0)
    try:
        ch = await conn.channel()
        for qname in (cfg.queue_name, cfg.live_queue_name, cfg.dlq_name):
            try:
                await ch.queue_delete(qname, if_unused=False, if_empty=False)
            except Exception:
                pass
        for xname in (cfg.exchange_name, cfg.dlx_name):
            try:
                await ch.exchange_delete(xname, if_unused=False)
            except Exception:
                pass
    finally:
        await conn.close()


async def _cleanup_tenant(pg_pool: asyncpg.Pool, td: TDEngineClient, tenant_id: UUID, worker_prefix: str) -> None:
    try:
        await td.drop_database(tenant_database_name(tenant_id), confirm=True)
    except Exception:
        pass
    async with pg_pool.acquire() as conn:
        for sql in (
            "DELETE FROM storage_record_outbox WHERE tenant_id = $1",
            "DELETE FROM storage_field_state WHERE tenant_id = $1",
            "DELETE FROM storage_bindings WHERE tenant_id = $1",
            "DELETE FROM storage_objects WHERE tenant_id = $1",
            "DELETE FROM storage_physical_registry WHERE tenant_id = $1",
            "DELETE FROM model_state WHERE tenant_id = $1",
            "DELETE FROM model_snapshots WHERE tenant_id = $1",
            "DELETE FROM model_refs WHERE tenant_id = $1",
            "DELETE FROM output_groups WHERE tenant_id = $1",
            "DELETE FROM replication_outbox WHERE tenant_id = $1",
            "DELETE FROM replication_capture_intents WHERE tenant_id = $1",
            "DELETE FROM replica_catalog_changes WHERE tenant_id = $1",
            "DELETE FROM replica_catalog_revision WHERE tenant_id = $1",
            "DELETE FROM audit_events WHERE tenant_id = $1",
            "DELETE FROM observation_quarantine WHERE tenant_id = $1",
            "DELETE FROM latest_signal_state WHERE tenant_id = $1",
            "DELETE FROM observations WHERE tenant_id = $1",
            "DELETE FROM ingest_dedup WHERE tenant_id = $1",
        ):
            await conn.execute(sql, tenant_id)
        await conn.execute(
            "DELETE FROM formula_dependencies WHERE formula_id IN (SELECT f.id FROM formula_definitions f "
            "JOIN signal_definitions s ON s.id = f.signal_id WHERE s.tenant_id = $1)",
            tenant_id,
        )
        await conn.execute(
            "DELETE FROM formula_definitions WHERE signal_id IN (SELECT id FROM signal_definitions WHERE tenant_id = $1)",
            tenant_id,
        )
        await conn.execute(
            "DELETE FROM signal_bindings WHERE signal_id IN (SELECT id FROM signal_definitions WHERE tenant_id = $1)",
            tenant_id,
        )
        await conn.execute("DELETE FROM signal_definitions WHERE tenant_id = $1", tenant_id)
        await conn.execute(
            "DELETE FROM source_fields WHERE acquisition_job_id IN (SELECT j.id FROM acquisition_jobs j "
            "JOIN connections c ON c.id = j.connection_id WHERE c.tenant_id = $1)",
            tenant_id,
        )
        await conn.execute(
            "DELETE FROM acquisition_jobs WHERE connection_id IN (SELECT id FROM connections WHERE tenant_id = $1)",
            tenant_id,
        )
        await conn.execute("DELETE FROM connections WHERE tenant_id = $1", tenant_id)
        await conn.execute("DELETE FROM resources WHERE tenant_id = $1", tenant_id)
        await conn.execute("DELETE FROM resource_types WHERE tenant_id = $1", tenant_id)
        await conn.execute("DELETE FROM sites WHERE tenant_id = $1", tenant_id)
        await conn.execute("DELETE FROM telemetry_generations WHERE tenant_id = $1", tenant_id)
        await conn.execute("DELETE FROM collector_runtime_status WHERE instance_id LIKE $1", f"{worker_prefix}%")
        await conn.execute("DELETE FROM tenants WHERE id = $1", tenant_id)


async def _seed_tenant(
    pg_pool: asyncpg.Pool, td: TDEngineClient, *, computed_only: bool = False,
) -> dict[str, Any]:
    tenant_id = uuid4()
    site_id = uuid4()
    rtype_id = uuid4()
    res_id = uuid4()
    conn_id = uuid4()
    job_id = uuid4()
    sig_a, fld_a = uuid4(), uuid4()
    sig_b, fld_b = uuid4(), uuid4()
    sig_c, fld_c = uuid4(), uuid4()
    sig_d, formula_id, model_id = uuid4(), uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    valid_from = now - timedelta(hours=1)
    spec = {
        "version": 2,
        "root": {
            "type": "object",
            "children": [
                {"type": "field", "key": "a", "mode": "mapping", "ref": {"signal_id": str(sig_a)}, "value_type": "float"},
                {"type": "field", "key": "b", "mode": "mapping", "ref": {"signal_id": str(sig_b)}, "value_type": "float"},
                {"type": "field", "key": "d", "mode": "mapping", "ref": {"signal_id": str(sig_d)}, "value_type": "float"},
            ],
        },
    }
    async with pg_pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "INSERT INTO tenants (id, code, display_name, created_at) VALUES ($1, $2, 'W11 Raw Model QA', $3)",
                tenant_id, f"w11raw-{tenant_id.hex[:8]}", now,
            )
            await conn.execute(
                "INSERT INTO telemetry_generations (tenant_id, active_epoch, lifecycle_state, updated_at) "
                "VALUES ($1, 1, 'ACTIVE', $2)",
                tenant_id, now,
            )
            await conn.execute(
                "INSERT INTO sites (id, tenant_id, code, name, timezone, created_at) VALUES ($1, $2, 'S1', 'Site 1', 'UTC', $3)",
                site_id, tenant_id, now,
            )
            await conn.execute(
                "INSERT INTO resource_types (id, tenant_id, key, name, category) VALUES ($1, $2, 'machine', 'Machine', 'ASSET')",
                rtype_id, tenant_id,
            )
            await conn.execute(
                "INSERT INTO resources (id, tenant_id, site_id, type_id, code, name, status, version, created_at, updated_at) "
                "VALUES ($1, $2, $3, $4, 'M01', 'QA Machine 01', 'ACTIVE', 1, $5, $5)",
                res_id, tenant_id, site_id, rtype_id, now,
            )
            await conn.execute(
                "INSERT INTO connections (id, tenant_id, site_id, edge_id, protocol, name, endpoint_redacted, config_json, "
                "status, health, version, created_at, updated_at) "
                "VALUES ($1, $2, $3, NULL, 'modbus_tcp', 'QA Modbus', '127.0.0.1:15020', '{}'::jsonb, 'ACTIVE', 'UNKNOWN', 1, $4, $4)",
                conn_id, tenant_id, site_id, now,
            )
            await conn.execute(
                "INSERT INTO acquisition_jobs (id, connection_id, mode, interval_ms, timeout_ms, enabled, concurrency_limit, "
                "config_revision, version) VALUES ($1, $2, 'POLL', 1000, 3000, TRUE, 1, 1, 1)",
                job_id, conn_id,
            )
            for idx, (sid, fid, key, category, raw_inherit) in enumerate(
                [
                    (sig_a, fld_a, "qa_a", "COLLECTED", True),
                    (sig_b, fld_b, "qa_b", "COLLECTED", True),
                    (sig_c, fld_c, "qa_c", "COLLECTED", True),
                    (sig_d, None, "qa_d", "CALCULATED", False),
                ]
            ):
                if fid is not None:
                    await conn.execute(
                        "INSERT INTO source_fields (id, acquisition_job_id, address_kind, address_json, native_datatype, "
                        "decode_json, ordinal) VALUES ($1, $2, 'modbus_register', $3::jsonb, 'float64', '{}'::jsonb, $4)",
                        fid, job_id, json.dumps({"offset": idx + 1, "native_type": "float64"}), idx,
                    )
                await conn.execute(
                    "INSERT INTO signal_definitions (id, tenant_id, resource_id, key, display_name, data_type, unit, category, "
                    "expected_interval_ms, raw_inherit, status, version, created_at, updated_at) "
                    "VALUES ($1, $2, $3, $4, $4, 'float64', 'kW', $5, 1000, $6, 'ACTIVE', 1, $7, $7)",
                    sid, tenant_id, res_id, key, category, raw_inherit, now,
                )
                if fid is not None:
                    await conn.execute(
                        "INSERT INTO signal_bindings (id, signal_id, source_field_id, enabled, revision, valid_from) "
                        "VALUES ($1, $2, $3, TRUE, 1, $4)",
                        uuid4(), sid, fid, valid_from,
                    )
            await conn.execute(
                "INSERT INTO formula_definitions (id, signal_id, expression_source, ast_json, unit, temporal_policy_json, "
                "revision, status) VALUES ($1, $2, 'a + b', '{}'::jsonb, 'kW', '{\"mode\":\"LATEST\"}'::jsonb, 1, 'PUBLISHED')",
                formula_id, sig_d,
            )
            await conn.execute(
                "INSERT INTO formula_dependencies (formula_id, variable_alias, dependency_signal_id) "
                "VALUES ($1, 'a', $2), ($1, 'b', $3)",
                formula_id, sig_a, sig_b,
            )
            await conn.execute(
                "INSERT INTO output_groups (id, tenant_id, key, display_name, topic_template, projection_policy_json, version, "
                "status, kind, emit_policy_json, spec_json, sample_ms, state, created_at, updated_at) "
                "VALUES ($1, $2, $3, 'QA ABD', '', '{}'::jsonb, 1, 'ACTIVE', 'STATE', '{}'::jsonb, CAST($4 AS jsonb), 1000, 'RUNNING', $5, $5)",
                model_id, tenant_id, MODEL_KEY, json.dumps(spec), now,
            )

    db_name = tenant_database_name(tenant_id)
    await td.ensure_operational_schema(tenant_id)
    await td.execute_sql(
        f"CREATE TABLE IF NOT EXISTS `{db_name}`.`{SUBTABLE}` ("
        "`ts` TIMESTAMP, `event_key` VARCHAR(64), `value_a` DOUBLE, `value_b` DOUBLE, `value_d` DOUBLE)"
    )
    recording = {"mode": "INTERVAL", "row_assembly": "ATOMIC_EVENT", "interval_ms": INTERVAL_MS}
    policy = {"mode": "INTERVAL", "interval_ms": INTERVAL_MS}
    obj_id = uuid4()
    async with pg_pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "INSERT INTO storage_objects (id, tenant_id, object_type, physical_db, physical_name, parent_name, display_name, "
                "description, status, schema_json, tags_json, recording_json, binding_revision, revision, created_at, updated_at) "
                "VALUES ($1, $2, 'subtable', $3, $4, 'st_qa_abd', $4, '', 'ACTIVE', '{}'::jsonb, '{}'::jsonb, CAST($5 AS jsonb), 1, 1, $6, $6)",
                obj_id, tenant_id, db_name, SUBTABLE, json.dumps(recording), now,
            )
            for path in (("d",) if computed_only else ("a", "b", "d")):
                col = f"value_{path}"
                await conn.execute(
                    "INSERT INTO storage_bindings (id, tenant_id, subtable_id, physical_db, physical_subtable, canonical_source_id, "
                    "source_kind, target_column, model_id, model_field_path, row_assembly_policy, policy_config_json, "
                    "binding_revision, status, source_data_type, created_at, updated_at) "
                    "VALUES ($1, $2, $3, $4, $5, $6, 'model_field', $7, $8, $9, 'ATOMIC_EVENT', CAST($10 AS jsonb), 1, 'ACTIVE', 'float', $11, $11)",
                    uuid4(), tenant_id, obj_id, db_name, SUBTABLE, f"model:{model_id}:{path}", col, model_id, path,
                    json.dumps(policy), now,
                )
    return {
        "tenant_id": tenant_id,
        "site_id": site_id,
        "resource_id": res_id,
        "connection_id": conn_id,
        "job_id": job_id,
        "sig_a": sig_a,
        "fld_a": fld_a,
        "sig_b": sig_b,
        "fld_b": fld_b,
        "sig_c": sig_c,
        "fld_c": fld_c,
        "sig_d": sig_d,
        "model_id": model_id,
        "model_spec": spec,
        "db_name": db_name,
    }


def _make_obs(
    seeded: dict[str, Any], *, sig_id: UUID, field_id: UUID, value: float, acquired_at: datetime, seq: int, key: str
) -> CanonicalObservation:
    return CanonicalObservation(
        event_uid=derive_event_uid(
            tenant_id=seeded["tenant_id"],
            connection_id=seeded["connection_id"],
            source_field_id=field_id,
            signal_id=sig_id,
            acquired_at=acquired_at,
            sequence_or_key=f"{key}-{seq}",
            data_epoch=1,
        ),
        tenant_id=seeded["tenant_id"],
        site_id=seeded["site_id"],
        connection_id=seeded["connection_id"],
        acquisition_job_id=seeded["job_id"],
        source_field_id=field_id,
        signal_id=sig_id,
        resource_id=seeded["resource_id"],
        source_time=acquired_at,
        acquired_at=acquired_at,
        value_type="float64",
        value=value,
        unit="kW",
        quality=Quality.GOOD,
        origin=Origin.LIVE,
        data_epoch=1,
        config_revision=1,
        source_sequence=seq,
        provenance=CanonicalProvenance(
            protocol="modbus_tcp",
            connection_id=seeded["connection_id"],
            source_field_id=field_id,
            config_revision=1,
        ),
    )


async def _wait(predicate: Any, timeout: float, label: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if await predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"Timed out waiting for {label}")


async def _latest_values(pg_pool: asyncpg.Pool, tenant_id: UUID, ids: list[UUID]) -> dict[UUID, Any]:
    rows = await pg_pool.fetch(
        "SELECT signal_id, value_json FROM latest_signal_state WHERE tenant_id = $1 AND signal_id = ANY($2::uuid[])",
        tenant_id, ids,
    )
    out: dict[UUID, Any] = {}
    for row in rows:
        raw = row["value_json"]
        body = json.loads(raw) if isinstance(raw, str) else raw
        out[UUID(str(row["signal_id"]))] = body.get("v") if isinstance(body, dict) else body
    return out


async def _direct_targets(pg: asyncpg.Pool, td: TDEngineClient, seed: dict[str, Any]) -> None:
    """Bind one signal to independent targets in the same user STABLE."""
    db, tenant, signal = seed["db_name"], seed["tenant_id"], seed["sig_a"]
    await td.execute_sql(
        f"CREATE STABLE `{db}`.`st_input` (ts TIMESTAMP, event_key VARCHAR(64), "
        "source_event_uid VARCHAR(256), quality VARCHAR(16), input_a DOUBLE) TAGS (line_no INT)"
    )
    columns = [{"name": name} for name in ("ts", "event_key", "source_event_uid", "quality", "input_a")]
    async with pg.acquire() as conn, conn.transaction():
        await conn.execute(
            """INSERT INTO storage_objects
               (id, tenant_id, object_type, physical_db, physical_name, display_name, description, status,
                schema_json, tags_json, recording_json, binding_revision, revision, created_at, updated_at)
               VALUES ($1, $2, 'stable', $3, 'st_input', 'Inputs', '', 'ACTIVE', $4, $5, '{}', 1, 1, now(), now())""",
            uuid4(), tenant, db, json.dumps(columns), json.dumps([{"name": "line_no"}]),
        )
        for index, (table, config) in enumerate((
            ("input_all", {"mode": "EVERY_ACQUISITION"}),
            ("input_interval", {"mode": "INTERVAL", "interval_ms": INTERVAL_MS}),
        ), 1):
            obj = uuid4()
            await td.execute_sql(f"CREATE TABLE `{db}`.`{table}` USING `{db}`.`st_input` TAGS ({index})")
            await conn.execute(
                """INSERT INTO storage_objects
                   (id, tenant_id, object_type, physical_db, physical_name, parent_name, display_name,
                    description, status, schema_json, tags_json, recording_json, binding_revision, revision, created_at, updated_at)
                   VALUES ($1, $2, 'subtable', $3, $4, 'st_input', $4, '', 'ACTIVE',
                           '{}', $5, $6, 1, 1, now(), now())""",
                obj, tenant, db, table, json.dumps({"line_no": index}), json.dumps(config),
            )
            await conn.execute(
                """INSERT INTO storage_bindings
                   (id, tenant_id, subtable_id, physical_db, physical_subtable, canonical_source_id, source_kind,
                    signal_id, target_column, policy_config_json, status, source_data_type, binding_revision)
                   VALUES ($1, $2, $3, $4, $5, $6, 'signal', $7, 'input_a', $8, 'ACTIVE', 'float', 1)""",
                uuid4(), tenant, obj, db, table, f"sig:{signal}", signal, json.dumps(config),
            )


async def _publish_bucket(
    pub: RabbitMQPublisher,
    worker: IngestionWorker,
    pg_pool: asyncpg.Pool,
    seeded: dict[str, Any],
    *,
    expected_acked: int,
    t_bucket: datetime,
    a_val: float,
    b_val: float,
    seq: int,
) -> None:
    obs_a = _make_obs(
        seeded, sig_id=seeded["sig_a"], field_id=seeded["fld_a"], value=a_val,
        acquired_at=t_bucket + timedelta(milliseconds=100), seq=seq, key="a",
    )
    obs_b = _make_obs(
        seeded, sig_id=seeded["sig_b"], field_id=seeded["fld_b"], value=b_val,
        acquired_at=t_bucket + timedelta(milliseconds=200), seq=seq + 1, key="b",
    )
    await pub.publish_observation(obs_a)
    await pub.publish_observation(obs_b)
    # A separate control source stays on Raw throughout both A/B policy changes.
    await pub.publish_observation(_make_obs(
        seeded, sig_id=seeded["sig_c"], field_id=seeded["fld_c"], value=float(seq),
        acquired_at=t_bucket + timedelta(milliseconds=300), seq=seq + 2, key="c",
    ))

    async def _acked() -> bool:
        return worker.metrics.acked_total >= expected_acked

    await _wait(_acked, 30.0, "ingestion ACK")
    expected = {
        seeded["sig_a"]: a_val, seeded["sig_b"]: b_val,
        seeded["sig_c"]: float(seq), seeded["sig_d"]: a_val + b_val,
    }
    await _wait(
        lambda: _latest_match(pg_pool, seeded["tenant_id"], expected),
        15.0,
        f"latest state {expected}",
    )


async def _latest_match(pg_pool: asyncpg.Pool, tenant_id: UUID, expected: dict[UUID, float]) -> bool:
    values = await _latest_values(pg_pool, tenant_id, list(expected))
    return all(sid in values and values[sid] == val for sid, val in expected.items())


async def _set_raw_inherit(
    session_factory: async_sessionmaker[AsyncSession],
    tenant_id: UUID,
    actor_id: UUID,
    versions: dict[UUID, int],
    raw_inherit: bool,
) -> dict[UUID, int]:
    async with session_factory() as session:
        result = await bulk_properties_signals(
            session,
            tenant_id,
            actor_id,
            SignalBulkPropertiesIn(
                items=[{"signal_id": str(sid), "version": version} for sid, version in versions.items()],
                raw_inherit=raw_inherit,
            ),
            f"w11raw-{raw_inherit}",
        )
        await session.commit()
    assert result["count"] == len(versions)
    assert all(u["changed"] == ["raw_inherit"] for u in result["updated"])
    return {UUID(u["signal_id"]): int(u["version"]) for u in result["updated"]}


async def _wait_catalog_invalidated(worker: IngestionWorker, tenant_id: UUID) -> None:
    async def _invalidated() -> bool:
        cat = worker._catalogs.get(tenant_id)
        return cat is not None and cat.loaded_at == 0.0

    await _wait(_invalidated, 5.0, "PG config notify catalog invalidation")


async def _sample_model_and_dispatch(
    session_factory: async_sessionmaker[AsyncSession],
    td: TDEngineClient,
    model_def: models_engine.ModelDef,
    sampled_at: datetime,
) -> None:
    engine = models_engine.ModelEngine(session_factory=session_factory, live_provider=None)
    async with session_factory() as session:
        processed = await engine.process(session, [model_def], sampled_at)
        await session.commit()
    assert processed == 1
    dispatcher = REC.RecordingDispatcher(td_client=td, session_factory=session_factory)
    assert await dispatcher.run_once() == 1


def _utc(value: Any) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert isinstance(value, datetime)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _json_obj(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


@pytest.mark.asyncio
@pytest.mark.parametrize("computed_only", [False, True], ids=["atomic-abd", "only-computed-d"])
async def test_raw_on_off_ab_formula_d_managed_interval_same_body_readback(computed_only: bool) -> None:
    suffix = uuid4().hex[:8]
    cfg = _broker_cfg(suffix)
    pg_pool = await asyncpg.create_pool(_pg_dsn(), min_size=1, max_size=4)
    sa_engine = create_async_engine(_pg_sa_dsn())
    sa_maker = async_sessionmaker(sa_engine, expire_on_commit=False, class_=AsyncSession)
    td = TDEngineClient(_td_dsn())
    worker_prefix = f"test-s11raw-{suffix}"
    tenant_id = uuid4()
    worker: IngestionWorker | None = None
    prev_live_provider = get_live_state_provider()
    prev_snapshot_provider = get_model_snapshot_provider()
    configure_live_state_provider(None)
    configure_model_snapshot_provider(None)
    try:
        seeded = await _seed_tenant(pg_pool, td, computed_only=computed_only)
        if not computed_only:
            await _direct_targets(pg_pool, td, seeded)
        tenant_id = seeded["tenant_id"]
        REC.invalidate_bindings(tenant_id)
        model_def = models_engine.ModelDef(
            id=str(seeded["model_id"]),
            tenant_id=str(tenant_id),
            name="QA ABD",
            version=1,
            sample_ms=1000,
            state="RUNNING",
            compiled=B.compile_spec(seeded["model_spec"]),
        )
        wall = datetime.now(timezone.utc).replace(microsecond=0)
        t0 = wall - timedelta(seconds=wall.second % 5) - timedelta(seconds=25)
        buckets = [t0 + timedelta(seconds=5 * i) for i in range(4)]
        sig_a, sig_b, sig_d = seeded["sig_a"], seeded["sig_b"], seeded["sig_d"]
        db_name, sub = seeded["db_name"], SUBTABLE

        worker = IngestionWorker(
            pg_store=PgIngestionStore(_pg_dsn(), min_pool=1, max_pool=4),
            tdengine=td,
            broker_cfg=cfg,
            instance_id=worker_prefix,
            batch_size=50,
            flush_ms=15,
            enable_gap_sweep=False,
            db_dsn_for_notify=_pg_dsn(),
        )
        await worker.start()

        async def _notify_ready() -> bool:
            return worker._notify_conn is not None

        await _wait(_notify_ready, 5.0, "PG notify listener")

        async with RabbitMQPublisher(cfg) as pub:
            # Baseline: A/B Raw inherit on (buckets 0 and 1); formula/model D = A + B (Raw off from creation).
            await _publish_bucket(pub, worker, pg_pool, seeded, expected_acked=3, t_bucket=buckets[0], a_val=1.0, b_val=2.0, seq=10)
            await _sample_model_and_dispatch(sa_maker, td, model_def, buckets[0] + timedelta(seconds=1))
            await _publish_bucket(pub, worker, pg_pool, seeded, expected_acked=6,
                                  t_bucket=buckets[0] + timedelta(seconds=2), a_val=4.0, b_val=5.0, seq=15)
            # An additional acquisition inside the five-second interval updates Raw and Live.
            await _publish_bucket(pub, worker, pg_pool, seeded, expected_acked=9, t_bucket=buckets[1], a_val=10.0, b_val=20.0, seq=20)
            await _sample_model_and_dispatch(sa_maker, td, model_def, buckets[1] + timedelta(seconds=1))

            cat = worker._catalogs[tenant_id]
            assert cat.raw_inherit[sig_a] is True and cat.raw_inherit[sig_b] is True and cat.raw_inherit[sig_d] is False
            old_a = await _raw_values(td, db_name, sig_a, t0 - timedelta(seconds=1), t0 + timedelta(seconds=9))
            old_b = await _raw_values(td, db_name, sig_b, t0 - timedelta(seconds=1), t0 + timedelta(seconds=9))
            assert old_a == [1.0, 4.0, 10.0] and old_b == [2.0, 5.0, 20.0]

            # Versioned bulk Raw OFF for A/B only.
            actor = uuid4()
            versions = await _set_raw_inherit(sa_maker, tenant_id, actor, {sig_a: 1, sig_b: 1}, False)
            await _wait_catalog_invalidated(worker, tenant_id)
            await _publish_bucket(pub, worker, pg_pool, seeded, expected_acked=12, t_bucket=buckets[2], a_val=100.0, b_val=200.0, seq=30)
            await _sample_model_and_dispatch(sa_maker, td, model_def, buckets[2] + timedelta(seconds=1))

            cat = worker._catalogs[tenant_id]
            assert cat.raw_inherit[sig_a] is False and cat.raw_inherit[sig_b] is False and cat.raw_inherit[sig_d] is False
            assert await _raw_values(td, db_name, sig_a, t0 + timedelta(seconds=10), t0 + timedelta(seconds=14)) == []
            assert await _raw_values(td, db_name, sig_b, t0 + timedelta(seconds=10), t0 + timedelta(seconds=14)) == []
            # Old Raw rows are preserved while off.
            assert await _raw_values(td, db_name, sig_a, t0 - timedelta(seconds=1), t0 + timedelta(seconds=14)) == [1.0, 4.0, 10.0]
            assert await _raw_values(td, db_name, sig_b, t0 - timedelta(seconds=1), t0 + timedelta(seconds=14)) == [2.0, 5.0, 20.0]

            # Versioned bulk Raw ON for A/B: new Raw rows resume; the Off bucket stays a gap.
            async with sa_maker() as session:
                off = await list_streams(session, tenant_id, lane="raw", state="OFF")
                assert {str(sig_a), str(sig_b)} <= {row["token"] for row in off["items"]}
                assert all(row["state"] == "OFF" for row in off["items"])
                control = await list_streams(session, tenant_id, lane="raw", search="qa_c")
                assert [(r["token"], r["state"]) for r in control["items"]] == [(str(seeded["sig_c"]), "INHERIT")]
                assert await list_streams(session, tenant_id, lane="raw", state="OFF", page=999) == {
                    **off, "page": 999, "items": [],
                }

            await _set_raw_inherit(sa_maker, tenant_id, actor, versions, True)
            await _wait_catalog_invalidated(worker, tenant_id)
            await _publish_bucket(pub, worker, pg_pool, seeded, expected_acked=15, t_bucket=buckets[3], a_val=1000.0, b_val=2000.0, seq=40)
            await _sample_model_and_dispatch(sa_maker, td, model_def, buckets[3] + timedelta(seconds=1))
            cat = worker._catalogs[tenant_id]
            assert cat.raw_inherit[sig_a] is True and cat.raw_inherit[sig_b] is True and cat.raw_inherit[sig_d] is False

        await worker.stop(drain_timeout_s=5.0)
        assert worker.metrics.tdengine_writes == 13
        assert await _raw_values(
            td, db_name, seeded["sig_c"], t0 - timedelta(seconds=1), t0 + timedelta(seconds=20),
        ) == [10.0, 15.0, 20.0, 30.0, 40.0]
        assert worker.metrics.formula_writes == 0
        worker = None
        assert await _raw_values(td, db_name, sig_a, t0 - timedelta(seconds=1), t0 + timedelta(seconds=20)) == [1.0, 4.0, 10.0, 1000.0]
        assert await _raw_values(td, db_name, sig_b, t0 - timedelta(seconds=1), t0 + timedelta(seconds=20)) == [2.0, 5.0, 20.0, 2000.0]
        assert op_subtable_name(sig_d, "float64") not in await td.list_subtables(db_name)

        if not computed_only:
            for table, values in (
                ("input_all", [1.0, 4.0, 10.0, 100.0, 1000.0]),
                ("input_interval", [1.0, 10.0, 100.0, 1000.0]),
            ):
                rows = await td.query_range(
                    db_name, table, start=t0 - timedelta(seconds=1), end=t0 + timedelta(seconds=20),
                    columns=("ts", "input_a", "quality", "source_event_uid"),
                )
                assert [r["input_a"] for r in rows] == values, table
                assert all(r["quality"] == "GOOD" for r in rows)
                assert len({r["source_event_uid"] for r in rows}) == len(values)

            from factorix.application.dashboards.sources import _recorded_signals
            from factorix.modules.historian_service import query_historian
            from factorix.modules.history_repository import TDengineHistoryRepository
            from sqlalchemy import text

            async with sa_maker() as session:
                assert await _recorded_signals(session, tenant_id, [sig_a, sig_b]) == {str(sig_a)}
                payload = {
                    "sources": [str(sig_a)], "mode": "recorded", "resolution": "raw",
                    "start": (t0 - timedelta(seconds=1)).isoformat(),
                    "end": (t0 + timedelta(seconds=20)).isoformat(),
                }

                async def read(**overrides):
                    data = await query_historian(
                        session, tenant_id, {**payload, **overrides}, history_provider=TDengineHistoryRepository(td),
                    )
                    return data["series_list"][0]

                ambiguous = await read()
                assert ambiguous["status"] == "NO_DATA" and not ambiguous["points"]
                assert {t["label"] for t in ambiguous["recorded_in"]} == {
                    "input_all", "input_interval", "qa_abd_interval",
                }
                # This transaction is rolled back on session close. Only the interval target remains visible.
                await session.execute(text(
                    "UPDATE storage_bindings SET status='RETIRED' WHERE tenant_id=:tid AND physical_subtable='input_all'"
                ), {"tid": tenant_id})
                recorded = await read()
                assert recorded["fidelity"] == "managed_recorded"
                assert [p["value"] for p in recorded["points"]] == [1, 10, 100, 1000]
                raw = await read(mode="operational")
                assert [p["value"] for p in raw["points"]] == [1, 4, 10, 1000]
                empty = await read(end=t0.isoformat())
                assert empty["status"] == "NO_DATA" and not empty["points"]

        # Managed INTERVAL atomic same-body readback: exactly one row per bucket with a, b, d from one body.
        md_rows = await td.query_range(
            db_name, sub,
            start=t0 - timedelta(seconds=1), end=t0 + timedelta(seconds=20),
            columns=("ts", "value_a", "value_b", "value_d"),
        )
        assert [_utc(r["ts"]) for r in md_rows] == buckets
        assert [float(r["value_d"]) for r in md_rows] == [3.0, 30.0, 300.0, 3000.0]
        if computed_only:
            assert all(r["value_a"] is None and r["value_b"] is None for r in md_rows)
        else:
            assert [[float(r["value_a"]), float(r["value_b"]), float(r["value_d"])] for r in md_rows] == [
                [1.0, 2.0, 3.0], [10.0, 20.0, 30.0], [100.0, 200.0, 300.0], [1000.0, 2000.0, 3000.0],
            ]
            assert all(float(r["value_d"]) == pytest.approx(float(r["value_a"]) + float(r["value_b"])) for r in md_rows)

        outbox = await pg_pool.fetch(
            "SELECT status, event_key FROM storage_record_outbox WHERE tenant_id = $1 AND physical_subtable = $2",
            tenant_id, sub,
        )
        assert len(outbox) == 4 and all(r["status"] == "CONFIRMED" for r in outbox)
        last_bucket_idx = to_td_timestamp_us(buckets[3]) // (INTERVAL_MS * 1000)
        state_row = await pg_pool.fetchrow(
            "SELECT last_identity, sequence FROM storage_field_state WHERE tenant_id = $1 AND binding_key = $2",
            tenant_id, f"{db_name}.{sub}:interval",
        )
        assert state_row is not None and state_row["last_identity"] == f"bucket:{last_bucket_idx}" and int(state_row["sequence"]) == 4

        # No fabricated Raw rows or capture rows.
        assert await pg_pool.fetchval("SELECT count(*) FROM replication_outbox WHERE tenant_id = $1", tenant_id) == 0
        assert await pg_pool.fetchval("SELECT count(*) FROM replication_capture_intents WHERE tenant_id = $1", tenant_id) == 0
        model_state = await pg_pool.fetchrow(
            "SELECT body_text FROM model_state WHERE tenant_id = $1 AND group_id = $2", tenant_id, seeded["model_id"],
        )
        assert model_state is not None
        body = json.loads(model_state["body_text"])
        assert body == {"a": 1000.0, "b": 2000.0, "d": 3000.0}

        # Exact Raw off/on audit + changed timestamp in the real PG control plane.
        audits = await pg_pool.fetch(
            "SELECT before_json, after_json FROM audit_events WHERE tenant_id = $1 AND entity_id = $2 "
            "AND event_type = 'SIGNAL_UPDATE' ORDER BY (after_json->>'version')::int ASC",
            tenant_id, sig_a,
        )
        assert [
            (_json_obj(r["before_json"])["raw_inherit"], _json_obj(r["after_json"])["raw_inherit"]) for r in audits
        ] == [(True, False), (False, True)]
        policy_row = await pg_pool.fetchrow(
            "SELECT raw_inherit, raw_policy_changed_at FROM signal_definitions WHERE tenant_id = $1 AND id = $2",
            tenant_id, sig_a,
        )
        assert policy_row is not None and policy_row["raw_inherit"] is True and policy_row["raw_policy_changed_at"] is not None
    finally:
        if worker is not None:
            await worker.stop(drain_timeout_s=5.0)
        REC.invalidate_bindings(tenant_id)
        await _cleanup_tenant(pg_pool, td, tenant_id, worker_prefix)
        await _cleanup_broker(cfg)
        configure_live_state_provider(prev_live_provider)
        configure_model_snapshot_provider(prev_snapshot_provider)
        await td.close()
        await sa_engine.dispose()
        await pg_pool.close()


async def _raw_values(td: TDEngineClient, db_name: str, sig_id: UUID, start: datetime, end: datetime) -> list[float]:
    rows = await td.query_range(db_name, op_subtable_name(sig_id, "float64"), start=start, end=end, columns=("ts", "val"))
    return [float(r["val"]) for r in rows]


async def _trust_edge(conn, tid, fleet, origin, origin_tenant):
    """A confirmed installation needs a matching active trust for Center reads."""
    await conn.execute(
        """
        INSERT INTO peer_trust (
            id, tenant_id, fleet_installation_id, direction, peer_installation_id, peer_tenant_id,
            peer_role, peer_endpoint, peer_tls_fingerprint, credential_id
        ) VALUES ($1, $2, $3, 'CENTER_TO_EDGE', $4, $5, 'EDGE', 'https://edge.invalid', $6, $7)
        """,
        uuid4(), tid, fleet, origin, origin_tenant, "a" * 64, uuid4(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("signal_mode", ["ON_CHANGE", "INTERVAL"])
async def test_live_model_outbox_atomic_commit_and_physical_interval_readback(signal_mode):
    from factorix.application.replication.live_apply import persist_live_latest
    from factorix_core.contracts.replication_live import LiveSample
    pg = await asyncpg.create_pool(_pg_dsn(), min_size=1, max_size=4)
    engine = create_async_engine(_pg_sa_dsn())
    maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    td = TDEngineClient(_td_dsn())
    seeded = None
    origin, otid, source, mapped = (uuid4() for _ in range(4))
    try:
        seeded = await _seed_tenant(pg, td)
        tid = seeded['tenant_id']
        from factorix.modules.storage_revisions import StorageRevisionService, subtable_spec_from, stable_spec_from
        from factorix.modules.storage_bindings import bound_model_fields
        from sqlalchemy import text
        fleet = uuid4()
        db = seeded['db_name']
        stable, sub = 'st_live_mirror', 'qa_live_mirror'
        fields = [{'path': path, 'data_type': 'float64'} for path in ('a','b','d')]
        async with pg.acquire() as conn:
            await conn.execute("INSERT INTO fleet_installations (id,tenant_id,origin_installation_id,origin_tenant_id,label,peer_endpoint,tls_fingerprint,enrollment_state) VALUES ($1,$2,$3,$4,'Test Edge','https://edge.invalid','fixture','CONFIRMED')",fleet,tid,origin,otid)
            await _trust_edge(conn, tid, fleet, origin, otid)
            await conn.execute("INSERT INTO replica_identity_map (id,tenant_id,origin_installation_id,origin_tenant_id,kind,origin_id,center_id) VALUES ($1,$2,$3,$4,'model',$5,$6)",uuid4(),tid,origin,otid,source,mapped)
            await conn.execute("INSERT INTO replica_models (center_id,tenant_id,origin_installation_id,origin_id,name,fields_json) VALUES ($1,$2,$3,$4,'Live test model',$5::jsonb)",mapped,tid,origin,source,json.dumps(fields))
        stable_spec = {'database':db,'name':stable,'columns':[{'name':'ts','td_type':'TIMESTAMP'},{'name':'event_key','td_type':'VARCHAR','length':64,'primary_key':True}]+[{'name':f'value_{path}','td_type':'DOUBLE'} for path in ('a','b','d')]}
        spec = {'database':db,'stable':stable,'name':sub,'recording':{'mode':'INTERVAL','interval_ms':5000,'row_assembly':'ATOMIC_EVENT','start_recording':True},'bindings':[{'source_kind':'model_field','model_id':str(mapped),'field_path':path,'target_column':f'value_{path}'} for path in ('a','b','d')]}
        service = StorageRevisionService(td)
        async with maker() as session, session.begin():
            await service._register(session,tid,'stable',stable_spec,{},db,stable,'fixture-stable')
            bindings = await service.resolve_bindings(session,tid,subtable_spec_from(spec),stable_spec_from(stable_spec).columns,spec)
            await service._register(session,tid,'subtable',spec,{'bindings':bindings},db,sub,'fixture-subtable')
            owners = await bound_model_fields(session,tid)
            assert all((str(mapped),path) in owners for path in ('a','b','d'))
        await td.execute_sql(f"CREATE TABLE `{db}`.`{sub}` (`ts` TIMESTAMP, `event_key` VARCHAR(64), `value_a` DOUBLE, `value_b` DOUBLE, `value_d` DOUBLE)")
        assert await pg.fetchval("SELECT count(*) FROM storage_bindings WHERE tenant_id=$1 AND physical_subtable=$2 AND model_id IS NULL AND policy_config_json->>'source_origin'='REPLICA'",tid,sub)==3
        REC.invalidate_bindings(tid)
        now = datetime.now(timezone.utc).replace(microsecond=0)
        sample = LiveSample('model',str(source),1,1,'live-model-1',now,now,now,{'a':125.,'b':150.,'d':275.},'GOOD')
        async def apply(session):
            return await persist_live_latest(session,tenant_id=tid,origin_id=origin,origin_tenant_id=otid,authorized=[(mapped,sample,'json',None)],received_at=now)
        with pytest.raises(RuntimeError,match='fixture rollback'):
            async with maker() as session, session.begin():
                assert await apply(session)==(mapped,)
                raise RuntimeError('fixture rollback')
        assert await pg.fetchval('SELECT count(*) FROM storage_record_outbox WHERE tenant_id=$1',tid)==0
        assert await pg.fetchval('SELECT count(*) FROM replica_latest WHERE tenant_id=$1',tid)==0
        async with maker() as session, session.begin():
            assert await apply(session)==(mapped,)
        async with maker() as session, session.begin():
            assert await apply(session)==()
        assert await pg.fetchval('SELECT count(*) FROM storage_record_outbox WHERE tenant_id=$1',tid)==1
        dispatcher=REC.RecordingDispatcher(td_client=td,session_factory=maker)
        assert await dispatcher.run_once()==1
        rows=await td.query_rows(f"SELECT value_a,value_b,value_d FROM `{seeded['db_name']}`.`{sub}`")
        assert [(float(r['value_a']),float(r['value_b']),float(r['value_d'])) for r in rows]==[(125.,150.,275.)]
        assert await pg.fetchval("SELECT count(*) FROM storage_record_outbox WHERE tenant_id=$1 AND status='CONFIRMED'",tid)==1
        sig_oid, sig_mapped, rid, roid = (uuid4() for _ in range(4))
        await pg.execute("INSERT INTO replica_resources (center_id,tenant_id,origin_installation_id,origin_id,type_key,code,name) VALUES ($1,$2,$3,$4,'machine','EQ-7','EQ-7')",rid,tid,origin,roid)
        await pg.execute("INSERT INTO replica_identity_map (id,tenant_id,origin_installation_id,origin_tenant_id,kind,origin_id,center_id) VALUES ($1,$2,$3,$4,'resource',$5,$6)",uuid4(),tid,origin,otid,roid,rid)
        await pg.execute("INSERT INTO replica_identity_map (id,tenant_id,origin_installation_id,origin_tenant_id,kind,origin_id,center_id) VALUES ($1,$2,$3,$4,'signal',$5,$6)",uuid4(),tid,origin,otid,sig_oid,sig_mapped)
        await pg.execute("INSERT INTO replica_signals (center_id,tenant_id,origin_installation_id,origin_id,mapped_resource_id,key,display_name,data_type) VALUES ($1,$2,$3,$4,$5,'power','Power','float64')",sig_mapped,tid,origin,sig_oid,rid)
        sigstable, sigsub = 'st_live_signal', 'qa_live_signal'
        sigcols = [{'name':'ts','td_type':'TIMESTAMP'}, {'name':'event_key','td_type':'VARCHAR','length':64,'primary_key':True}, {'name':'value_f64','td_type':'DOUBLE'}, {'name':'quality','td_type':'VARCHAR','length':16}]
        sspec = {'database':db,'name':sigstable,'columns':sigcols}
        bspec = {'database':db,'stable':sigstable,'name':sigsub,'recording':{'mode':signal_mode,'start_recording':True,**({'interval_ms':5000} if signal_mode=='INTERVAL' else {})},'bindings':[{'source_kind':'signal','signal_id':str(sig_mapped),'target_column':'value_f64'}]}
        async with maker() as session, session.begin():
            await service._register(session,tid,'stable',sspec,{},db,sigstable,'fixture-sig-stable')
            bindings=await service.resolve_bindings(session,tid,subtable_spec_from(bspec),stable_spec_from(sspec).columns,bspec)
            await service._register(session,tid,'subtable',bspec,{'bindings':bindings},db,sigsub,'fixture-sig-subtable')
        await td.execute_sql(f"CREATE TABLE `{db}`.`{sigsub}` (`ts` TIMESTAMP, `event_key` VARCHAR(64), `value_f64` DOUBLE, `quality` VARCHAR(16))")
        assert await pg.fetchval("SELECT count(*) FROM storage_bindings WHERE tenant_id=$1 AND physical_subtable=$2 AND signal_id IS NULL AND canonical_source_id=$3",tid,sigsub,f'sig:{sig_mapped}')==1
        base=now.replace(second=now.second-now.second%5)
        offsets=(0,1,5) if signal_mode=='INTERVAL' else (0,1,2)
        for i,val in enumerate((10.,10.,20.)):
            at=base+timedelta(seconds=offsets[i])
            observed=LiveSample('signal',str(sig_oid),1,i+1,f'live-signal-{i}',at,at,at,val,'GOOD')
            async with maker() as session, session.begin():
                assert await persist_live_latest(session,tenant_id=tid,origin_id=origin,origin_tenant_id=otid,authorized=[(sig_mapped,observed,'float64',None)],received_at=at)==(sig_mapped,)
        async with maker() as session, session.begin():
            assert await persist_live_latest(session,tenant_id=tid,origin_id=origin,origin_tenant_id=otid,authorized=[(sig_mapped,observed,'float64',None)],received_at=at)==()
        # A quality transition must record even when the value and interval bucket are unchanged.
        for seq,quality in ((4,'BAD'),(5,'GOOD')):
            at=base+timedelta(seconds=offsets[-1]+seq-3)
            transition=LiveSample('signal',str(sig_oid),1,seq,f'quality-{seq}',at,at,at,20.,quality)
            async with maker() as session, session.begin():
                assert await persist_live_latest(session,tenant_id=tid,origin_id=origin,origin_tenant_id=otid,authorized=[(sig_mapped,transition,'float64',None)],received_at=at)==(sig_mapped,)
        await pg.execute("UPDATE storage_objects SET status='PAUSED' WHERE tenant_id=$1 AND physical_name=$2",tid,sigsub)
        at=base+timedelta(seconds=10)
        paused=LiveSample('signal',str(sig_oid),1,6,'paused-signal',at,at,at,30.,'GOOD')
        async with maker() as session, session.begin():
            assert await persist_live_latest(session,tenant_id=tid,origin_id=origin,origin_tenant_id=otid,authorized=[(sig_mapped,paused,'float64',None)],received_at=at)==(sig_mapped,)
        assert await dispatcher.run_once()==4
        rows=await td.query_rows(f"SELECT value_f64, quality FROM `{db}`.`{sigsub}` ORDER BY ts")
        assert [float(r['value_f64']) for r in rows]==[10.,20.,20.,20.]
        assert [r['quality'] for r in rows]==['GOOD','GOOD','BAD','GOOD']
        from factorix.modules.historian_service import query_historian
        from factorix.modules.history_repository import TDengineHistoryRepository
        async with maker() as session:
            result=await query_historian(session,tid,{'sources':[str(sig_mapped)],'start':(base-timedelta(seconds=1)).isoformat(),'end':(base+timedelta(seconds=15)).isoformat(),'mode':'recorded','resolution':'raw'},history_provider=TDengineHistoryRepository(td))
            series=result['series_list'][0]
            assert [float(point['value']) for point in series['points']]==[10.,20.,20.,20.]
            assert [point['quality'] for point in series['points']]==['GOOD','GOOD','BAD','GOOD']
            assert all(point['record_kind']=='MANAGED_RECORDED' for point in series['points'])
            assert series['recorded_in'][0]['token']==f'subtable:{db}.{sigsub}:value_f64'
            payload={'sources':[f'subtable:{db}.{sigsub}:value_f64'],'start':(base-timedelta(seconds=1)).isoformat(),'end':(base+timedelta(seconds=15)).isoformat(),'mode':'recorded','resolution':'raw'}
            explicit=await query_historian(session,tid,payload,history_provider=TDengineHistoryRepository(td))
            assert [float(point['value']) for point in explicit['series_list'][0]['points']]==[10.,20.,20.,20.]
            assert [point['quality'] for point in explicit['series_list'][0]['points']]==['GOOD','GOOD','BAD','GOOD']
            missing=await query_historian(session,tid,{**payload,'sources':[f'subtable:{db}.{sigsub}:missing_column']},history_provider=TDengineHistoryRepository(td))
            assert not missing['series_list'][0]['points']
            assert missing['series_list'][0]['status']=='NO_VALUE_COLUMN'
        alternate='qa_live_signal_alternate'
        alt_spec={**bspec,'name':alternate}
        async with maker() as session, session.begin():
            alt_bindings=await service.resolve_bindings(session,tid,subtable_spec_from(alt_spec),stable_spec_from(sspec).columns,alt_spec)
            await service._register(session,tid,'subtable',alt_spec,{'bindings':alt_bindings},db,alternate,'fixture-alternate')
        await td.execute_sql(f"CREATE TABLE `{db}`.`{alternate}` (`ts` TIMESTAMP, `event_key` VARCHAR(64), `value_f64` DOUBLE, `quality` VARCHAR(16))")
        async with maker() as session:
            overview = await list_streams(session, tid, lane="managed", kind="signal", search="Test Edge")
            assert overview["total"] == 2
            assert {r["subtable"] for r in overview["items"]} == {sigsub, alternate}
            assert all(r["raw_policy"] is None for r in overview["items"])
            assert all(r["origin_installation_id"] == str(origin) for r in overview["items"])
            assert all(r["mode"] == signal_mode for r in overview["items"])
            assert not (await list_streams(session, tid, lane="managed", search="missing_column"))["items"]
            ambiguous=await query_historian(session,tid,{**payload,'sources':[str(sig_mapped)]},history_provider=TDengineHistoryRepository(td))
            assert not ambiguous['series_list'][0]['points']
            assert len(ambiguous['series_list'][0]['recorded_in'])==2
            explicit=await query_historian(session,tid,payload,history_provider=TDengineHistoryRepository(td))
            assert [float(point['value']) for point in explicit['series_list'][0]['points']]==[10.,20.,20.,20.]
        await pg.execute("UPDATE fleet_installations SET enrollment_state='REVOKED' WHERE id=$1",fleet)
        from factorix.platform.errors import AppError
        async with maker() as session:
            with pytest.raises(AppError) as denied:
                await query_historian(session,tid,payload,history_provider=TDengineHistoryRepository(td))
            assert denied.value.code=='NOT_FOUND'
            hidden = await list_streams(session, tid, lane="managed", search="Test Edge")
            assert hidden["total"] == 0 and hidden["items"] == []
            payload['sources']=[str(sig_mapped)]
            revoked=await query_historian(session,tid,payload,history_provider=TDengineHistoryRepository(td))
            assert revoked['series_list'][0]['points']==[]
            assert not revoked['series_list'][0].get('recorded_in')
    finally:
        if seeded is not None:
            tid=seeded['tenant_id']; REC.invalidate_bindings(tid)
            await pg.execute('DELETE FROM replica_latest WHERE tenant_id=$1',tid)
            await pg.execute('DELETE FROM replica_signals WHERE tenant_id=$1',tid)
            await pg.execute('DELETE FROM replica_resources WHERE tenant_id=$1',tid)
            await pg.execute('DELETE FROM replica_models WHERE tenant_id=$1',tid)
            await pg.execute('DELETE FROM replica_identity_map WHERE tenant_id=$1',tid)
            await pg.execute('DELETE FROM peer_trust WHERE tenant_id=$1', tid)
            await pg.execute('DELETE FROM fleet_installations WHERE tenant_id=$1',tid)
            await _cleanup_tenant(pg,td,tid,'test-w08-live-model')
        await td.close(); await engine.dispose(); await pg.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("readings", [
    ((125., 4500.), (150., 5200.)),
    ((70., 840.), (65., 650.), (15., 85.)),
])
async def test_strict_center_model_physical_stored_rows(readings):
    from factorix.application.replication.live_apply import persist_live_latest
    from factorix.application.dashboards.sources import resolve_sources
    from factorix.modules.storage_revisions import StorageRevisionService, stable_spec_from, subtable_spec_from
    from factorix.modules.common import fetch_one
    from factorix_core.contracts.replication_live import LiveSample
    pg = await asyncpg.create_pool(_pg_dsn(), min_size=1, max_size=4)
    engine = create_async_engine(_pg_sa_dsn())
    maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    td = TDEngineClient(_td_dsn())
    seeded = None
    try:
        seeded = await _seed_tenant(pg, td)
        tid, db = seeded['tenant_id'], seeded['db_name']
        now = datetime.now(timezone.utc).replace(microsecond=0)
        cfgs, children, fleets = [], [], []
        for number, values in enumerate(readings, 1):
            origin,otid,fleet,rid,roid = (uuid4() for _ in range(5))
            await pg.execute("INSERT INTO fleet_installations (id,tenant_id,origin_installation_id,origin_tenant_id,label,peer_endpoint,tls_fingerprint,enrollment_state,link_status,last_seen_at) VALUES ($1,$2,$3,$4,$5,'https://edge.invalid','fixture','CONFIRMED','ONLINE',$6)",fleet,tid,origin,otid,f'Edge {number}',now)
            await _trust_edge(pg, tid, fleet, origin, otid)
            await pg.execute("INSERT INTO replica_resources (center_id,tenant_id,origin_installation_id,origin_id,type_key,code,name) VALUES ($1,$2,$3,$4,'machine','EQ-7','EQ-7')",rid,tid,origin,roid)
            await pg.execute("INSERT INTO replica_identity_map (id,tenant_id,origin_installation_id,origin_tenant_id,kind,origin_id,center_id) VALUES ($1,$2,$3,$4,'resource',$5,$6)",uuid4(),tid,origin,otid,roid,rid)
            factory={'key':f'source_{number}','origin_installation_id':str(origin)}
            samples=[]
            for key,val,unit in zip(('production_rate','power'),values,('units/h','kW')):
                sid,mapped=uuid4(),uuid4()
                await pg.execute("INSERT INTO replica_identity_map (id,tenant_id,origin_installation_id,origin_tenant_id,kind,origin_id,center_id) VALUES ($1,$2,$3,$4,'signal',$5,$6)",uuid4(),tid,origin,otid,sid,mapped)
                await pg.execute("INSERT INTO replica_signals (center_id,tenant_id,origin_installation_id,origin_id,mapped_resource_id,key,display_name,data_type,unit) VALUES ($1,$2,$3,$4,$5,$6,$6,'float64',$7)",mapped,tid,origin,sid,rid,key,unit)
                at=now-timedelta(milliseconds=500)
                samples.append((mapped,LiveSample('signal',str(sid),1,1,str(uuid4()),at,at,at,val,'GOOD'),'float64',unit))
                factory[f'{key}_signal_id']=str(mapped)
                children.append({'type':'field','mode':'mapping','key':f'{factory["key"]}_{key}','value_type':'float','ref':{'signal_id':str(mapped)}})
            async with maker() as session, session.begin():
                await persist_live_latest(session,tenant_id=tid,origin_id=origin,origin_tenant_id=otid,authorized=samples,received_at=now)
            cfgs.append(factory);fleets.append(fleet)
        rates = [f'{{{{sig:{f["production_rate_signal_id"]}}}}}' for f in cfgs]
        powers = [f'{{{{sig:{f["power_signal_id"]}}}}}' for f in cfgs]
        missing = " or ".join(f"isnull({key})" for key in rates + powers)
        count = " + ".join(f"if(isnull({rate}) or isnull({power}), 0, 1)" for rate, power in zip(rates, powers))
        formulas = [
            ("total_production_rate", "float", "+".join(rates)),
            ("total_power", "float", "+".join(powers)),
            ("specific_energy_rate", "float", f"({'+'.join(powers)})/({'+'.join(rates)})"),
            ("status", "string", f"if({missing}, 'INCOMPLETE', 'VALID')"),
            ("reason", "string", f"if({missing}, 'STRICT_INCOMPLETE', null)"),
            ("coverage", "string", f"concat(str({count}), '/{len(cfgs)}')"),
        ]
        children.extend({'type':'field','mode':'calculated','key':key,'value_type':vt,'expr':expr} for key,vt,expr in formulas)
        spec,issues=B.normalize_spec({'version':2,'root':{'type':'object','children':children},'strict':{'mode':'multi_edge_summary','production_unit':'units/h','power_unit':'kW','specific_energy_unit':'kWh/unit','factories':cfgs}})
        assert not issues,issues
        model_id=uuid4()
        await pg.execute("INSERT INTO output_groups (id,tenant_id,key,display_name,topic_template,projection_policy_json,version,status,kind,emit_policy_json,spec_json,sample_ms,state,created_at,updated_at) VALUES ($1,$2,'strict_summary','Strict summary','','{}'::jsonb,1,'ACTIVE','STATE','{}'::jsonb,$3::jsonb,1000,'RUNNING',$4,$4)",model_id,tid,json.dumps(spec),now)
        stable,sub='st_strict_summary','qa_strict_summary'
        columns=[{'name':'ts','td_type':'TIMESTAMP'},{'name':'event_key','td_type':'VARCHAR','length':64,'primary_key':True}]+[{'name':key,'td_type':'DOUBLE' if typ=='float' else 'VARCHAR','length':128} for key,typ,_ in formulas]
        stable_spec={'database':db,'name':stable,'columns':columns}
        requested={'database':db,'stable':stable,'name':sub,'recording':{'mode':'INTERVAL','interval_ms':1000,'row_assembly':'ATOMIC_EVENT','start_recording':True},'bindings':[{'source_kind':'model_field','model_id':str(model_id),'field_path':key,'target_column':key} for key,_,_ in formulas]}
        svc=StorageRevisionService(td)
        async with maker() as session,session.begin():
            await svc._register(session,tid,'stable',stable_spec,{},db,stable,'fixture-stable')
            resolved=await svc.resolve_bindings(session,tid,subtable_spec_from(requested),stable_spec_from(stable_spec).columns,requested)
            await svc._register(session,tid,'subtable',requested,{'bindings':resolved},db,sub,'fixture-sub')
        await td.execute_sql(f"CREATE TABLE `{db}`.`{sub}` (`ts` TIMESTAMP, `event_key` VARCHAR(64), `total_production_rate` DOUBLE, `total_power` DOUBLE, `specific_energy_rate` DOUBLE, `status` VARCHAR(128), `reason` VARCHAR(128), `coverage` VARCHAR(128), `quality` VARCHAR(16), `source_timestamp` TIMESTAMP)")
        REC.invalidate_bindings(tid)
        model=models_engine.ModelDef(id=str(model_id),tenant_id=str(tid),name='Strict summary',version=1,sample_ms=1000,state='RUNNING',compiled=B.compile_spec(spec))
        runtime=models_engine.ModelEngine(session_factory=maker)
        dispatcher=REC.RecordingDispatcher(td_client=td,session_factory=maker)
        for tick in (now,now+timedelta(seconds=6)):
            async with maker() as session,session.begin():
                assert await runtime.process(session,[model],tick)==1
            assert await dispatcher.run_once()==1
        async with maker() as session:
            refs=[{'kind':'model_field','model_id':str(model_id),'field_path':key} for key,_,_ in formulas]
            resolved=await resolve_sources(session,tid,None,refs)
            assert len(resolved)==len(refs) and all(row['ok'] for row in resolved)
        rows=await td.query_rows(f"SELECT total_production_rate,total_power,specific_energy_rate,status,reason,coverage,quality,source_timestamp FROM `{db}`.`{sub}` ORDER BY ts")
        assert len(rows)==2
        good,stale=rows
        rate_total = sum(rate for rate, _ in readings)
        power_total = sum(power for _, power in readings)
        assert float(good["total_production_rate"]) == rate_total and float(good["total_power"]) == power_total
        assert float(good["specific_energy_rate"]) == pytest.approx(power_total / rate_total)
        assert good["coverage"] == f"{len(cfgs)}/{len(cfgs)}"
        assert good["quality"] == "GOOD" and good["source_timestamp"] is not None
        assert stale["total_power"] is None and stale["reason"] and stale["coverage"] == f"0/{len(cfgs)}"
        assert stale["quality"] != "GOOD"
    finally:
        if seeded is not None:
            tid=seeded['tenant_id'];REC.invalidate_bindings(tid)
            for table in ('replica_latest','replica_signals','replica_resources','replica_identity_map','peer_trust','fleet_installations'):
                await pg.execute(f'DELETE FROM {table} WHERE tenant_id=$1',tid)
            await _cleanup_tenant(pg,td,tid,'test-strict-stored')
        await td.close();await engine.dispose();await pg.close()
