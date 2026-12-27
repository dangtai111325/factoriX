"""Long-running standalone Acquisition entrypoint.

Connects directly to PostgreSQL (asyncpg pool + LISTEN/NOTIFY + advisory lock) and
RabbitMQ Quorum Queue (persistent publisher confirms), with a bounded SQLite WAL outage
spool and stripped LKG snapshot fallback.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
from pathlib import Path

import asyncpg

from factorix.platform import telemetry_profile as profile
from factorix.platform.broker import BrokerConfig, RabbitMQPublisher
from factorix.platform.settings import BrokerSettings
from factorix_core.secret_files import (
    resolve_database_url,
    resolve_secret,
    validate_secret_inputs,
)
from factorix_acquisition.config_provider import (
    DEFAULT_LOCK_KEY,
    LEADER_TAKEOVER_DELAY_S,
    ConfigProvider,
    LkgSnapshotStore,
    PgLeaderLock,
    PgNotifyListener,
    PgSecretStore,
    to_asyncpg_dsn,
)
from factorix_acquisition.pg_control import PgControlPlane
from factorix_acquisition.publisher import ObservationPublisher
from factorix_acquisition.runtime import AcquisitionRuntime
from factorix_acquisition.spool import AcquisitionSpool

logger = logging.getLogger("factorix_acquisition")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _runtime_leader_lock(dsn: str, lock_key: int) -> PgLeaderLock:
    # A new process may find a free database lock while its predecessor still polls.
    # Preserve the explicit zero-delay opt-out used by single-worker installations.
    delay = _takeover_delay_s()
    default = "always" if delay else "contended"
    policy = os.environ.get("FACTORIX_ACQUISITION_TAKEOVER_POLICY", default).strip().lower()
    return PgLeaderLock(dsn, lock_key=lock_key, takeover_delay_s=delay, takeover_policy=policy)


def _takeover_delay_s() -> int:
    raw = os.environ.get("FACTORIX_ACQUISITION_TAKEOVER_DELAY_S")
    if raw is None:
        return LEADER_TAKEOVER_DELAY_S
    try:
        delay = int(raw)
    except ValueError:
        delay = -1
    if 0 <= delay <= 60:
        return delay
    logger.warning("Invalid FACTORIX_ACQUISITION_TAKEOVER_DELAY_S. Using %d s", LEADER_TAKEOVER_DELAY_S)
    return LEADER_TAKEOVER_DELAY_S


def resolve_runtime_secrets() -> tuple[str, str, str]:
    """Resolve required secret inputs (direct env, *_FILE or assembled DSNs); values are never logged."""
    dsn = (resolve_database_url() or "").strip()
    if not dsn:
        raise SystemExit("Missing FACTORIX_DATABASE_URL.")
    data_key = (resolve_secret("FACTORIX_DATA_KEY") or "").strip()
    if not data_key:
        raise SystemExit("Missing FACTORIX_DATA_KEY.")
    amqp_url = (resolve_secret("FACTORIX_RABBITMQ_URL") or "").strip()
    if not amqp_url:
        raise SystemExit("Missing FACTORIX_RABBITMQ_URL.")
    return dsn, data_key, amqp_url


async def _run_until_stopped(runtime: AcquisitionRuntime) -> None:
    """Run runtime until a single requested SIGTERM/SIGINT cancellation or normal completion."""
    loop = asyncio.get_running_loop()
    main_task = asyncio.current_task()
    stop_requested = False
    installed: list[int] = []

    def request_stop() -> None:
        nonlocal stop_requested
        if stop_requested:
            return
        stop_requested = True
        if main_task is not None and not main_task.done():
            main_task.cancel()

    for sig in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGINT", None)):
        if sig is not None:
            try:
                loop.add_signal_handler(sig, request_stop)
                installed.append(sig)
            except NotImplementedError:
                pass
    try:
        try:
            await runtime.run()
        except asyncio.CancelledError:
            if not stop_requested:
                raise
    finally:
        for sig in installed:
            try:
                loop.remove_signal_handler(sig)
            except (NotImplementedError, RuntimeError):
                pass


def _build_publisher(
    broker: RabbitMQPublisher, spool: AcquisitionSpool, cfg: BrokerConfig,
) -> ObservationPublisher:
    publisher = ObservationPublisher(
        broker,
        spool,
        max_attempts=_env_int("FACTORIX_SPOOL_MAX_ATTEMPTS", profile.SPOOL_MAX_ATTEMPTS),
        max_pending=_env_int("FACTORIX_SPOOL_MAX_PENDING", profile.SPOOL_MAX_PENDING),
        max_spool_bytes=_env_int("FACTORIX_SPOOL_MAX_BYTES", profile.SPOOL_MAX_BYTES),
    )
    profile.log_profile(
        logger, "acquisition",
        envelope_batch_obs=cfg.batch_max_obs if cfg.envelope_mode == "batch" else 1,
        envelope_batch_bytes=cfg.batch_max_bytes, max_inflight=cfg.max_inflight_publishes,
        ram_observations=publisher.max_memory_queue, spool_rows=publisher.max_pending,
        spool_bytes=publisher.max_spool_bytes, replay_max_obs_s=publisher.replay_max_obs_s,
        replay_initial_obs_s=publisher.replay.controller.rate,
    )
    return publisher


async def build_and_run() -> None:
    dsn, data_key, amqp_url = resolve_runtime_secrets()

    allow = [
        item.strip()
        for name in ("FACTORIX_OT_ALLOWLIST", "FACTORIX_OT_ALLOWLIST_EXTRA")
        for item in os.environ.get(name, "").split(",")
        if item.strip()
    ]
    data_dir = Path(os.environ.get("FACTORIX_ACQUISITION_DIR", os.environ.get("FACTORIX_DATA_DIR", "acq-data")))
    spool_path = Path(os.environ.get("FACTORIX_SPOOL_PATH", str(data_dir / "spool.sqlite")))
    lkg_path = Path(os.environ.get("FACTORIX_LKG_CONFIG_PATH", str(data_dir / "lkg-config.json")))
    health_path = Path(os.environ.get("FACTORIX_ACQUISITION_HEALTH", os.environ.get("FACTORIX_EDGE_HEALTH", str(data_dir / "acquisition-health.json"))))
    instance_id = os.environ.get("FACTORIX_ACQUISITION_INSTANCE_ID", "local-acquisition-1")
    lock_key = _env_int("FACTORIX_ACQUISITION_LOCK_KEY", DEFAULT_LOCK_KEY)

    asyncpg_dsn = to_asyncpg_dsn(dsn)
    # Validate the takeover policy before opening the pool, broker or spool.
    leader_lock = _runtime_leader_lock(asyncpg_dsn, lock_key)
    # Lazy pool: a cold start with PostgreSQL down must still run the
    # bounded leader probes. No OT job starts before the lock is acquired.
    pool = await asyncpg.create_pool(asyncpg_dsn, min_size=0, max_size=8, timeout=5.0)

    # R2-E C9 / CT-08: the same RabbitMQ settings section as ingestion (same FACTORIX_RABBITMQ_* names and
    # defaults); the publisher does not declare the topology (ingestion owns it), it checks it passively.
    broker_cfg = BrokerConfig.from_settings(BrokerSettings(), declare_topology=False)
    broker = RabbitMQPublisher(broker_cfg)
    try:
        await broker.start()
    except Exception as exc:  # noqa: BLE001 - runtime reconnects & spills to spool during startup outages
        logger.warning("Initial RabbitMQ connection unavailable (%r); will retry and buffer in spool", exc)

    spool = AcquisitionSpool(spool_path)
    publisher = _build_publisher(broker, spool, broker_cfg)
    secrets = PgSecretStore(data_key, pool)
    config_provider = ConfigProvider(pool, secrets, LkgSnapshotStore(lkg_path))
    control_plane = PgControlPlane(pool, instance_id=instance_id)
    notify_listener = PgNotifyListener(asyncpg_dsn)

    runtime = AcquisitionRuntime(
        config_provider=config_provider,
        control_plane=control_plane,
        publisher=publisher,
        allowlist=allow,
        leader_lock=leader_lock,
        notify_listener=notify_listener,
        health_path=health_path,
    )

    try:
        await _run_until_stopped(runtime)
    finally:
        await broker.close()
        await pool.close()


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("FACTORIX_ACQUISITION_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        validate_secret_inputs()
    except Exception as exc:  # noqa: BLE001 - fail closed without logging secret values
        raise SystemExit(f"Invalid runtime secret configuration: {exc}") from None
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("aio_pika").setLevel(logging.WARNING)
    try:
        asyncio.run(build_and_run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
