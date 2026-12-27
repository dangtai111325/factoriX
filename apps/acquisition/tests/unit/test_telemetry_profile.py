"""An Edge started from code, Compose or a managed appliance must use the same limits."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import pytest

from factorix.application.ingestion.worker import IngestionWorker
from factorix.ingestion import __main__ as ingestion
from factorix.platform.broker import BrokerConfig
from factorix.platform.settings import Settings
from factorix_acquisition import __main__ as acquisition


ROOT = Path(__file__).resolve().parents[4]
DEFAULTS = {
    "FACTORIX_INGESTION_BATCH_SIZE": 2000,
    "FACTORIX_INGESTION_REPLAY_BATCH_OBS": 500,
    "FACTORIX_INGESTION_FLUSH_MS": 100,
    "FACTORIX_REPLAY_MAX_OBS_S": 2000,
    "FACTORIX_REPLAY_INITIAL_OBS_S": 500,
    "FACTORIX_SPOOL_MAX_PENDING": 1_000_000,
    "FACTORIX_SPOOL_MAX_BYTES": 536870912,
    "FACTORIX_SPOOL_MAX_ATTEMPTS": 10,
}


@pytest.fixture(autouse=True)
def _controlled_limits(monkeypatch):
    for name in tuple(os.environ):
        if name.startswith(("FACTORIX_INGESTION_", "FACTORIX_REPLAY_", "FACTORIX_SPOOL_MAX_",
                            "FACTORIX_RABBITMQ_", "FACTORIX_PUBLISH_")):
            monkeypatch.delenv(name)


def _settings():
    return Settings(_env_file=None, data_key="x" * 44, database_url="postgresql+asyncpg://localhost/lab",
                    rabbitmq_url="amqp://do-not-log.invalid/")


def test_packed_and_source_defaults_match_direct_constructors():
    example = (ROOT / ".env.example").read_text()
    compose = (ROOT / "docker-compose.yml").read_text()
    template = (ROOT / "infrastructure/distribution/compose.template.yaml").read_text()
    for key, value in DEFAULTS.items():
        assert f"{key}={value}" in example.splitlines()
        # The managed template inherits both Python entrypoints without direct overrides.
        assert key not in template
        assert f"      - {key}=${{{key}:-{value}}}" in compose.splitlines()
    assert "FACTORIX_INGESTION_BATCH_OBS" not in template
    assert "FACTORIX_INGESTION_BATCH_OBS=${FACTORIX_INGESTION_BATCH_OBS:-}" in compose
    settings = _settings()
    direct = IngestionWorker(pg_store=object(), tdengine=object())
    assert direct.batch_size == ingestion._live_batch_size(settings) == 2000
    assert direct.flush_interval_s * 1000 == settings.ingestion_flush_ms == 100
    assert direct.replay_batch_size == 500
    cfg = BrokerConfig.from_settings(settings)
    assert cfg.consumer_concurrency == BrokerConfig(amqp_url="").consumer_concurrency == 128
    publisher = acquisition._build_publisher(object(), object(), cfg)
    assert (publisher.max_pending, publisher.max_spool_bytes, publisher.max_attempts) == (1_000_000, 536870912, 10)
    assert publisher.replay_max_obs_s == 2000 and publisher.replay.controller.rate == 500


@pytest.mark.parametrize("legacy,expected", [(None, 256), ("", 256), ("400", 400), ("75", 75), ("bad-input", 256),
                                             ("0", 256), ("-9", 256), ("9999999", 5000)])
def test_no_hidden_floor_alias_priority_and_actual_logged_limits(monkeypatch, caplog, legacy, expected):
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("FACTORIX_INGESTION_BATCH_SIZE", "256")
    monkeypatch.setenv("FACTORIX_INGESTION_FLUSH_MS", "301")
    monkeypatch.setenv("FACTORIX_RABBITMQ_PREFETCH", "3")
    if legacy is not None:
        monkeypatch.setenv("FACTORIX_INGESTION_BATCH_OBS", legacy)
    settings = _settings()
    cfg = BrokerConfig.from_settings(settings)
    worker = IngestionWorker(pg_store=object(), tdengine=object(), broker_cfg=cfg,
                             batch_size=ingestion._live_batch_size(settings), flush_ms=settings.ingestion_flush_ms)
    ingestion._log_profile(worker, cfg)
    payload = json.loads(caplog.messages[-1].split(" limits=")[1])
    assert payload["live_batch_obs"] == expected
    assert payload["replay_batch_obs"] == min(expected, 500)
    assert payload["flush_ms"] == 301 and payload["replay_prefetch_messages"] == 3
    assert "bad-input" not in caplog.text and "do-not-log" not in caplog.text


def test_effective_quotas_log_after_clamps_and_small_replay_cap_survives_outage(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("FACTORIX_SPOOL_MAX_PENDING", "8")
    monkeypatch.setenv("FACTORIX_SPOOL_MAX_BYTES", "1000000")
    monkeypatch.setenv("FACTORIX_REPLAY_MAX_OBS_S", "7")
    cfg = BrokerConfig.from_settings(_settings())
    publisher = acquisition._build_publisher(object(), object(), cfg)
    controller = publisher.replay.controller
    assert controller.tokens == controller.rate == 7
    controller.note_live_failure("timeout")
    assert controller.rate <= 7
    controller.paused_until = 0
    controller.queue_depths = {"live": 500}
    assert controller.allowance(publisher, 500) == 0
    assert controller.rate <= 7
    payload = json.loads(next(m for m in caplog.messages if " limits=" in m).split(" limits=")[1])
    assert payload["spool_rows"] == 100 and payload["spool_bytes"] == 1_000_000
    assert payload["replay_max_obs_s"] == payload["replay_initial_obs_s"] == 7
    assert "do-not-log" not in caplog.text
    monkeypatch.setenv("FACTORIX_REPLAY_MAX_OBS_S", "inf")
    assert acquisition._build_publisher(object(), object(), cfg).replay_max_obs_s == 2000
