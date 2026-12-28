"""Run the RabbitMQ -> TDengine + PostgreSQL IngestionWorker as ``python -m factorix.ingestion``."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
from dataclasses import replace

from factorix.modules.ingestion_worker import DEFAULT_INSTANCE_ID, IngestionWorker, PgIngestionStore
from factorix.modules.live_state import TDengineLiveStateProvider, configure_live_state_provider
from factorix.platform.broker import BrokerConfig
from factorix.platform import telemetry_profile as profile
from factorix.platform.settings import Settings, get_settings
from factorix.platform.tdengine import TDEngineClient, TDEngineConfig

logger = logging.getLogger("factorix.ingestion")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _live_batch_size(settings: Settings) -> int:
    override = settings.ingestion_batch_obs
    if override and override.strip():
        try:
            batch_size = int(override)
        except ValueError:
            batch_size = 0
        if batch_size > 0:
            logger.info("FACTORIX_INGESTION_BATCH_OBS overrides FACTORIX_INGESTION_BATCH_SIZE")
            return batch_size
        logger.warning("Ignoring invalid FACTORIX_INGESTION_BATCH_OBS; using FACTORIX_INGESTION_BATCH_SIZE")
    if settings.ingestion_batch_size < profile.INGESTION_BATCH_SIZE:
        logger.warning(
            "Honoring FACTORIX_INGESTION_BATCH_SIZE=%d observations. Previous versions applied a "
            "default floor of %d. Set the larger size explicitly to preserve old batching.",
            settings.ingestion_batch_size, profile.INGESTION_BATCH_SIZE,
        )
    return settings.ingestion_batch_size


def _log_profile(worker: IngestionWorker, cfg: BrokerConfig) -> None:
    profile.log_profile(
        logger, "ingestion",
        live_batch_obs=worker.batch_size,
        replay_batch_obs=min(worker.batch_size, worker.replay_batch_size),
        flush_ms=round(worker.flush_interval_s * 1000),
        replay_prefetch_messages=cfg.prefetch_count, live_prefetch_messages=cfg.live_prefetch_count,
        replay_concurrency=cfg.consumer_concurrency, live_concurrency=cfg.live_consumer_concurrency,
        replay_queue_bytes=cfg.max_length_bytes, live_queue_bytes=cfg.live_max_length_bytes,
    )


async def run_forever() -> None:
    logging.basicConfig(
        level=os.environ.get("FACTORIX_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = get_settings()
    if not settings.tdengine_dsn:
        raise RuntimeError("FACTORIX_TDENGINE_DSN must be configured to run factorix.ingestion.")
    if not settings.rabbitmq_url:
        raise RuntimeError("FACTORIX_RABBITMQ_URL must be configured to run factorix.ingestion.")

    broker_cfg = BrokerConfig.from_settings(settings)
    # Prefetch counts are AMQP *messages*; with v2 envelopes one message carries up to ~500
    # observations. Keep the replay lane's in-flight window small (replay must not flood the
    # shared event loop) and the live window moderate.
    broker_cfg = replace(
        broker_cfg,
        prefetch_count=max(1, min(broker_cfg.prefetch_count, _env_int("FACTORIX_INGESTION_REPLAY_PREFETCH", 16))),
        live_prefetch_count=max(1, min(broker_cfg.live_prefetch_count, _env_int("FACTORIX_INGESTION_LIVE_PREFETCH", 64))),
    )
    td_client = TDEngineClient(
        TDEngineConfig(
            dsn=settings.tdengine_dsn,
            db_prefix=settings.tdengine_db_prefix,
            default_keep_days=settings.tdengine_default_keep_days,
            default_cache_mb=settings.tdengine_default_cache_mb,
            default_vgroups=settings.tdengine_vgroups,
            max_workers=settings.tdengine_pool_size,
            query_timeout_s=settings.tdengine_query_timeout_s,
            ddl_timeout_s=settings.tdengine_ddl_timeout_s,
        )
    )
    # Two lane batchers each hold at most one commit at a time, plus catalog/heartbeat/quarantine.
    pg_store = PgIngestionStore(
        settings.database_url,
        min_pool=2,
        max_pool=max(4, min(32, _env_int("FACTORIX_INGESTION_PG_POOL", 8))),
    )
    live_provider = TDengineLiveStateProvider(td_client)
    configure_live_state_provider(live_provider)
    worker = IngestionWorker(
        pg_store=pg_store,
        tdengine=td_client,
        broker_cfg=broker_cfg,
        instance_id=os.environ.get("FACTORIX_INGESTION_INSTANCE_ID", DEFAULT_INSTANCE_ID),
        batch_size=_live_batch_size(settings),
        flush_ms=settings.ingestion_flush_ms,
        shadow_pg=settings.ingestion_shadow_pg,
        live_provider=live_provider,
        db_dsn_for_notify=settings.database_url,
        # Acquisition owns source health through its direct connection reports.
        update_connection_liveness=settings.collector_mode != "acquisition",
        replay_batch_size=max(1, _env_int("FACTORIX_INGESTION_REPLAY_BATCH_OBS", profile.INGESTION_REPLAY_BATCH_OBS)),
    )

    stop_ev = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                loop.add_signal_handler(sig, stop_ev.set)
            except (NotImplementedError, RuntimeError):
                pass

    await worker.start()
    _log_profile(worker, broker_cfg)
    logger.info(
        "IngestionWorker %s started (queue=%s, concurrency=%d, batch_size=%d, flush_ms=%d, shadow_pg=%s)",
        worker.instance_id,
        broker_cfg.queue_name,
        broker_cfg.consumer_concurrency,
        worker.batch_size,
        int(worker.flush_interval_s * 1000),
        worker.shadow_pg,
    )
    try:
        await stop_ev.wait()
    finally:
        logger.info("Stopping IngestionWorker cleanly...")
        try:
            if not await worker.stop(drain_timeout_s=15.0):
                raise RuntimeError("Ingestion shutdown incomplete. Check worker errors and verify pending live and replay deliveries after recovery.")
        finally:
            async with asyncio.timeout(2.0):
                await td_client.close()
        logger.info("IngestionWorker shutdown complete.")


def main() -> int:
    try:
        asyncio.run(run_forever())
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception:
        logger.exception("IngestionWorker exited with fatal error")
        return 1


if __name__ == "__main__":
    sys.exit(main())
