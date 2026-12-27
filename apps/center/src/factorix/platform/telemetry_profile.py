"""Runtime limits shared by the two appliance processes and their direct constructors."""

from __future__ import annotations

import hashlib
import json
from logging import Logger

INGESTION_BATCH_SIZE = 2_000
INGESTION_FLUSH_MS = 100
INGESTION_REPLAY_BATCH_OBS = 500
INGESTION_CONSUMER_CONCURRENCY = 128
REPLAY_MAX_OBS_S = 2_000.0
REPLAY_INITIAL_OBS_S = 500.0
SPOOL_MAX_PENDING = 1_000_000
SPOOL_MAX_BYTES = 512 * 1024 * 1024
SPOOL_MAX_ATTEMPTS = 10


def log_profile(logger: Logger, process: str, **limits: int | float) -> None:
    """Only pass numeric effective limits, never Settings, endpoints or credential strings."""
    body = json.dumps(limits, separators=(",", ":"), sort_keys=True, allow_nan=False)
    digest = hashlib.sha256(body.encode()).hexdigest()[:16]
    logger.info("telemetry_profile process=%s fingerprint=%s limits=%s", process, digest, body)
