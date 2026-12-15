"""Alembic environment. The database URL comes from the process environment."""

from __future__ import annotations

import asyncio
import os
from logging.config import fileConfig
from urllib.parse import urlsplit

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from factorix_core.secret_files import resolve_database_url

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

profile = (os.environ.get("FACTORIX_SECURITY_PROFILE") or "legacy").strip().lower()
migration_url = resolve_database_url(prefix="FACTORIX_MIGRATION_DATABASE")
runtime_url = resolve_database_url(prefix="FACTORIX_DATABASE")
if profile == "managed":
    if not migration_url:
        raise RuntimeError(
            "Managed migration requires FACTORIX_MIGRATION_DATABASE_URL or FACTORIX_MIGRATION_DATABASE_* credentials."
        )
    if runtime_url:
        def _identity(value: str) -> tuple[str, str]:
            parsed = urlsplit(value.replace("postgresql+asyncpg://", "postgresql://", 1))
            return (parsed.hostname or "", parsed.username or "")

        if _identity(migration_url) == _identity(runtime_url):
            raise RuntimeError("Managed migration login must be distinct from the runtime application login.")

url = migration_url or runtime_url
if not url:
    raise RuntimeError("Missing FACTORIX_DATABASE_URL (or FACTORIX_MIGRATION_DATABASE_URL) for migrations.")
config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
target_metadata = None


def run_migrations_offline() -> None:
    context.configure(url=url, literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
