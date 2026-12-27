"""Runtime settings. Secrets come from the environment, never from source."""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from typing import Any, ClassVar, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from factorix.platform import telemetry_profile as profile

from factorix_core.secret_files import resolve_database_url, resolve_secret

_PLACEHOLDERS = {"", "change-me", "changeme", "password", "postgres", "secret"}

logger = logging.getLogger(__name__)

# C-05: settings that were declared here but never read by any process. Setting the variable has never had an
# effect (the acquisition spool reads FACTORIX_SPOOL_PATH / FACTORIX_SPOOL_MAX_BYTES in
# ``factorix_acquisition.__main__``); the field is gone and a leftover variable only logs this warning.
REMOVED_ENV_VARS: dict[str, str] = {
    "FACTORIX_ACQUISITION_SPOOL_PATH": "FACTORIX_SPOOL_PATH",
    "FACTORIX_ACQUISITION_SPOOL_MAX_BYTES": "FACTORIX_SPOOL_MAX_BYTES",
}


class _SecretFileSettings(BaseSettings):
    """Settings base that resolves explicit ``*_FILE`` secret inputs before Pydantic validation.

    Explicit ``__init__`` values keep their normal highest precedence; a direct environment value and
    a conflicting ``*_FILE`` value fail closed. Nothing is logged or written back to ``os.environ``.
    """

    SECRET_ENV_FIELDS: ClassVar[dict[str, str]] = {}
    DATABASE_URL_FIELDS: ClassVar[dict[str, str]] = {}

    def __init__(self, **values: Any) -> None:
        env = os.environ
        resolved: dict[str, Any] = {}
        for field_name, env_name in type(self).SECRET_ENV_FIELDS.items():
            if field_name in values:
                continue
            value = resolve_secret(env_name, env)
            if value is not None:
                resolved[field_name] = value
        for field_name, prefix in type(self).DATABASE_URL_FIELDS.items():
            if field_name in values:
                continue
            value = resolve_database_url(env, prefix=prefix)
            if value is not None:
                resolved[field_name] = value
        if resolved:
            values = {**resolved, **values}
        super().__init__(**values)


class BrokerSettings(_SecretFileSettings):
    """RabbitMQ section (§4), shared by every process (R2-E C9 / CT-08, CT-09).

    Acquisition builds its ``BrokerConfig`` from this section too, so both sides read the same
    ``FACTORIX_RABBITMQ_*`` variables with the same defaults (one definition of the topology arguments).
    It needs no database / key variables, unlike ``Settings``.
    """

    model_config = SettingsConfigDict(env_prefix="FACTORIX_", env_file=".env", extra="ignore", hide_input_in_errors=True)
    SECRET_ENV_FIELDS: ClassVar[dict[str, str]] = {
        "rabbitmq_url": "FACTORIX_RABBITMQ_URL",
        "rabbitmq_mgmt_url": "FACTORIX_RABBITMQ_MGMT_URL",
    }

    rabbitmq_url: str = ""
    rabbitmq_mgmt_url: str = ""
    rabbitmq_exchange: str = "factorix.telemetry.ingress"
    rabbitmq_queue: str = "factorix.telemetry.ingest.q"
    # Empty (default) = derived from ``rabbitmq_queue`` by ``BrokerConfig`` (``factorix.telemetry.live.q``
    # for the default ingest queue), so ingest and live lanes of one topology always share a prefix.
    rabbitmq_live_queue: str = ""
    rabbitmq_dlx: str = "factorix.telemetry.dlx"
    rabbitmq_dlq: str = "factorix.telemetry.dlq"
    rabbitmq_binding_pattern: str = "telemetry.v1.*"
    rabbitmq_live_binding_pattern: str = "telemetry.live.v1.*"
    rabbitmq_max_length_bytes: int = Field(default=512 * 1024 * 1024, ge=65536)
    rabbitmq_live_max_length_bytes: int = Field(default=256 * 1024 * 1024, ge=65536)
    rabbitmq_delivery_limit: int = Field(default=5, ge=1, le=100)
    # Small on purpose: Center's backlog must stay visible (ready) to the replay depth probe.
    rabbitmq_prefetch: int = Field(default=8, ge=1, le=4096)
    rabbitmq_live_prefetch: int = Field(default=32, ge=1, le=4096)
    rabbitmq_publisher_max_inflight: int = Field(default=64, ge=1, le=2048)
    rabbitmq_confirm_timeout_s: float = Field(default=10.0, ge=0.5, le=120.0)
    rabbitmq_freshness_window_s: float = Field(default=12.0, gt=0.0, le=3600.0)
    ingestion_consumer_concurrency: int = Field(default=profile.INGESTION_CONSUMER_CONCURRENCY, ge=1, le=2048)
    ingestion_live_consumer_concurrency: int = Field(default=256, ge=1, le=2048)
    publish_envelope: Literal["batch", "single"] = "batch"
    publish_batch_max_obs: int = Field(default=500, ge=1)
    publish_batch_max_bytes: int = Field(default=192 * 1024, ge=4096)

    @field_validator("publish_envelope", mode="before")
    @classmethod
    def _publish_envelope(cls, value: Any) -> Any:
        if isinstance(value, str):
            cleaned = value.strip().lower()
            return cleaned or "batch"
        return value

    @field_validator("rabbitmq_url")
    @classmethod
    def _rmq(cls, value: str) -> str:
        text = value.strip()
        if not text:
            return ""
        if not text.startswith(("amqp://", "amqps://")):
            raise ValueError("FACTORIX_RABBITMQ_URL must start with amqp:// or amqps://.")
        return text


class Settings(BrokerSettings):
    model_config = SettingsConfigDict(env_prefix="FACTORIX_", env_file=".env", extra="ignore", hide_input_in_errors=True)
    SECRET_ENV_FIELDS: ClassVar[dict[str, str]] = {
        **BrokerSettings.SECRET_ENV_FIELDS,
        "data_key": "FACTORIX_DATA_KEY",
        "bootstrap_token": "FACTORIX_BOOTSTRAP_TOKEN",
        "smtp_password": "FACTORIX_SMTP_PASSWORD",
        "tdengine_dsn": "FACTORIX_TDENGINE_DSN",
    }
    DATABASE_URL_FIELDS: ClassVar[dict[str, str]] = {"database_url": "FACTORIX_DATABASE"}

    environment: Literal["development", "test", "production"] = "production"
    permanent_delete_enabled: bool = False
    # legacy = compatibility fallback; managed = protected path (verify-only schema, fail-closed explorer).
    security_profile: Literal["legacy", "managed"] = "legacy"
    database_url: str
    data_key: str
    bootstrap_token: str = ""
    session_ttl_minutes: int = Field(default=480, ge=15, le=1440)
    web_origin: str = "http://localhost:8080"
    cookie_secure: bool | None = None
    log_level: str = "INFO"
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    # No personal mailbox as default: mail stays MAIL_UNAVAILABLE until the installation configures it.
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    appliance: bool = False
    data_dir: str = ""
    web_dist: str = ""

    # RabbitMQ transport (§4): fields inherited from ``BrokerSettings``.

    # TDengine data plane & exports (§5)
    tdengine_dsn: str = ""
    tdengine_db: str = "factorix_ts"
    tdengine_db_prefix: str = "fx_t_"
    tdengine_default_keep_days: int = Field(default=30, ge=1, le=3650)
    tdengine_default_cache_mb: int = Field(default=16, ge=0, le=4096)
    tdengine_pool_size: int = Field(default=4, ge=1, le=64)
    tdengine_vgroups: int | None = Field(default=1, ge=1, le=64)
    tdengine_query_timeout_s: float = Field(default=15.0, ge=1.0, le=120.0)
    tdengine_ddl_timeout_s: float = Field(default=45.0, ge=5.0, le=300.0)
    archive_retention_days: int = Field(default=30, ge=1, le=3650)
    operational_history_days: int = Field(default=7, ge=1, le=3650)
    storage_export_dir: str = ""

    # Ingestion & local acquisition (§3, §4, §7)
    # Keep the legacy observation override readable from the environment and .env.
    ingestion_batch_obs: str | None = None
    ingestion_batch_size: int = Field(default=profile.INGESTION_BATCH_SIZE, ge=1, le=4096)
    ingestion_flush_ms: int = Field(default=profile.INGESTION_FLUSH_MS, ge=10, le=5000)
    ingestion_shadow_pg: bool = False
    # Read the legacy PostgreSQL ``observations`` table as a history fallback (R2-E C3). Unset = only in
    # Edge mode (which still writes it); the appliance (acquisition mode) no longer writes that table.
    pg_telemetry_fallback: bool | None = None
    # CT-14: the appliance default (Dockerfile / compose / entrypoint agree); FACTORIX_COLLECTOR_MODE=edge overrides.
    collector_mode: str = "acquisition"
    ot_allowlist: str = ""
    enable_destructive_tests: str = ""
    run_background_workers: bool = True

    @field_validator("database_url")
    @classmethod
    def _db(cls, value: str) -> str:
        if not value.startswith("postgresql+asyncpg://"):
            raise ValueError("FACTORIX_DATABASE_URL phải dùng driver postgresql+asyncpg.")
        return value

    @field_validator("data_key")
    @classmethod
    def _key(cls, value: str) -> str:
        if value.strip().lower() in _PLACEHOLDERS or len(value) < 32:
            raise ValueError("FACTORIX_DATA_KEY không hợp lệ.")
        return value

    @field_validator("tdengine_dsn")
    @classmethod
    def _td(cls, value: str) -> str:
        text = value.strip()
        if not text:
            return ""
        if not text.startswith(("ws://", "wss://", "http://", "https://", "taos://", "taos+ws://")):
            raise ValueError("FACTORIX_TDENGINE_DSN must use ws://, wss://, or taos+ws://.")
        return text

    @property
    def secure_cookies(self) -> bool:
        if self.cookie_secure is not None:
            return self.cookie_secure
        return self.environment == "production"


def warn_removed_env_vars(environ: dict[str, str] | None = None) -> list[str]:
    """Log one warning per removed variable that is still set (it never configured anything); returns them."""
    env = os.environ if environ is None else environ
    found = [name for name in REMOVED_ENV_VARS if name in env]
    for name in found:
        logger.warning(
            "%s is not used by FactoriX and is ignored; the acquisition spool is configured by %s.",
            name,
            REMOVED_ENV_VARS[name],
        )
    return found


def managed_profile_enabled(environ: dict[str, str] | None = None) -> bool:
    """Whether the managed/protected security profile is active (explicit env wins over cached settings)."""
    env = os.environ if environ is None else environ
    raw = env.get("FACTORIX_SECURITY_PROFILE")
    if raw is not None and raw.strip():
        profile = raw.strip().lower()
        return profile == "managed" or profile not in {"legacy", "managed"}
    try:
        return get_settings().security_profile == "managed"
    except Exception:  # noqa: BLE001 - if the profile cannot be resolved, fail closed
        return True


@lru_cache
def get_settings() -> Settings:
    warn_removed_env_vars()
    return Settings()
