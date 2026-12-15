"""Startup schema compatibility guard and migration-job credential policy.

``FACTORIX_SECURITY_PROFILE=legacy`` keeps the historical default: run ``alembic upgrade head`` at
startup. ``managed`` (the protected profile) defaults to verify-only compatibility checking and
refuses schema-mutating startup; migrations run only through an explicit ``migrate-only`` one-shot
with distinct migrator credentials. Verify-only opens a read-only transaction and never mutates DDL.
"""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory

from factorix_core.secret_files import SecretError, resolve_database_url

PROFILES = ("legacy", "managed")
_SCHEMA_MODES = {
    "verify": "verify",
    "verify-only": "verify",
    "verify_only": "verify",
    "migrate": "migrate",
    "upgrade": "migrate",
    "migrate-only": "migrate-only",
    "migrate_only": "migrate-only",
}


class SchemaGuardError(RuntimeError):
    """Startup/migration configuration refused by the schema guard."""


class SchemaIncompatibleError(SchemaGuardError):
    """Database schema head is missing or does not match the shipped migration graph."""


def _migrations_dir() -> Path:
    return Path(__file__).resolve().parents[3] / "migrations"


def normalize_schema_mode(value: str | None) -> str:
    text = (value or "").strip().lower()
    if not text:
        return ""
    try:
        return _SCHEMA_MODES[text]
    except KeyError as exc:
        raise SchemaGuardError(f"Unsupported FACTORIX_SCHEMA_MODE={value!r}.") from exc


def resolve_startup_plan(environ: Mapping[str, str] | None = None) -> tuple[str, str]:
    """Return ``(security_profile, schema_mode)``; managed refuses schema-mutating startup."""
    env = os.environ if environ is None else environ
    profile = (env.get("FACTORIX_SECURITY_PROFILE") or "legacy").strip().lower()
    if profile not in PROFILES:
        raise SchemaGuardError(f"Unsupported FACTORIX_SECURITY_PROFILE={profile!r}.")
    requested = normalize_schema_mode(env.get("FACTORIX_SCHEMA_MODE"))
    if profile == "managed":
        if not requested:
            return profile, "verify"
        if requested == "migrate":
            raise SchemaGuardError(
                "Refusing schema-mutating migrate mode under FACTORIX_SECURITY_PROFILE=managed; "
                "use verify for runtime and an explicit migrate-only one-shot with migrator credentials."
            )
        return profile, requested
    return profile, requested or "migrate"


def _asyncpg_dsn(url: str) -> str:
    text = str(url or "").strip()
    if text.startswith("postgresql+asyncpg://"):
        return "postgresql://" + text[len("postgresql+asyncpg://") :]
    if text.startswith("postgres+asyncpg://"):
        return "postgresql://" + text[len("postgres+asyncpg://") :]
    return text


def _connection_identity(url: str) -> tuple[str, int, str]:
    parsed = urlsplit(_asyncpg_dsn(url))
    return ((parsed.hostname or "").lower(), parsed.port or 5432, parsed.username or "")


def validate_migration_configuration(environ: Mapping[str, str] | None = None) -> str:
    """Validate explicit migrator credentials for the managed one-shot migration path."""
    env = os.environ if environ is None else environ
    profile, mode = resolve_startup_plan(env)
    if profile != "managed" or mode != "migrate-only":
        return mode
    migration_url = resolve_database_url(env, prefix="FACTORIX_MIGRATION_DATABASE")
    if not migration_url:
        raise SchemaGuardError(
            "Managed migration requires FACTORIX_MIGRATION_DATABASE_URL or FACTORIX_MIGRATION_DATABASE_* credentials."
        )
    runtime_url = resolve_database_url(env, prefix="FACTORIX_DATABASE")
    if runtime_url:
        if _asyncpg_dsn(migration_url) == _asyncpg_dsn(runtime_url):
            raise SchemaGuardError("Managed migration credentials must be separate from the runtime database credentials.")
        if _connection_identity(migration_url)[2] == _connection_identity(runtime_url)[2]:
            raise SchemaGuardError("Managed migration login must be distinct from the runtime application login.")
    return mode


def expected_schema_heads(migrations_dir: Path | None = None) -> tuple[str, ...]:
    """Read the shipped Alembic graph without touching any database; fail closed unless one head exists."""
    path = migrations_dir or _migrations_dir()
    if not path.is_dir():
        raise SchemaGuardError(f"Alembic migrations directory is missing: {path.name}.")
    config = AlembicConfig()
    config.set_main_option("script_location", str(path))
    script = ScriptDirectory.from_config(config)
    heads = tuple(sorted(script.get_heads()))
    if len(heads) != 1:
        raise SchemaGuardError(f"Expected exactly one Alembic head, found {len(heads)}.")
    return heads


async def _read_current_heads(dsn: str) -> tuple[str, ...]:
    conn = await asyncpg.connect(_asyncpg_dsn(dsn), timeout=5)
    try:
        async with conn.transaction(readonly=True):
            rows = await conn.fetch("SELECT version_num FROM alembic_version")
    except asyncpg.UndefinedTableError as exc:
        raise SchemaIncompatibleError("Database schema has no alembic_version table; refusing to serve.") from exc
    finally:
        await conn.close()
    return tuple(sorted({str(row["version_num"]) for row in rows if row["version_num"]}))


def database_schema_heads(dsn: str) -> tuple[str, ...]:
    return asyncio.run(_read_current_heads(dsn))


def verify_schema(
    dsn: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    migrations_dir: Path | None = None,
) -> str:
    """Verify the database is at the single shipped head using a READ ONLY transaction only."""
    env = os.environ if environ is None else environ
    url = dsn or resolve_database_url(env, prefix="FACTORIX_DATABASE")
    if not url:
        raise SchemaGuardError("Missing runtime database URL for schema verification.")
    expected = expected_schema_heads(migrations_dir)
    current = database_schema_heads(url)
    if current != expected:
        raise SchemaIncompatibleError(
            f"Database schema head {current or ('none',)} is incompatible with expected head {expected}; refusing to serve."
        )
    return expected[0]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    command = args[0] if args else "verify"
    try:
        if command == "verify":
            head = verify_schema()
            print(f"Schema head verified: {head}")
        elif command == "validate-migration":
            validate_migration_configuration()
            print("Managed migration credentials validated.")
        else:
            raise SchemaGuardError(f"Unknown schema guard command: {command!r}.")
    except (SchemaGuardError, SecretError) as exc:
        print(f"Schema guard refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())