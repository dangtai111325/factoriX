"""Startup schema compatibility guard and migration-job credential policy.

``FACTORIX_SECURITY_PROFILE=legacy`` keeps the historical default: run ``alembic upgrade head`` at
startup. ``managed`` (the protected profile) defaults to verify-only compatibility checking and
refuses schema-mutating startup; migrations run only through an explicit ``migrate-only`` one-shot
with distinct migrator credentials. Verify-only opens a read-only transaction and never mutates DDL.

Ops-only legacy compatibility: while a protected legacy deployment at an older shipped head is
being served without an implicit migration, ``FACTORIX_SECURITY_PROFILE=legacy`` with
``FACTORIX_SCHEMA_MODE=verify`` may explicitly name one approved legacy head through
``FACTORIX_LEGACY_SCHEMA_HEAD``. This flag is refused under ``managed`` and can never list arbitrary
revisions.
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
# Exact, ops-only revisions accepted by FACTORIX_LEGACY_SCHEMA_HEAD. Never widen this to a list
# supplied by the environment or an arbitrary range; managed verify never accepts it.
LEGACY_SCHEMA_COMPAT_HEADS = frozenset({"0026_archive_retention"})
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


def _legacy_schema_head(profile: str, mode: str, env: Mapping[str, str]) -> str | None:
    """Validate the explicit ops-only legacy head compatibility setting, if present."""
    raw = env.get("FACTORIX_LEGACY_SCHEMA_HEAD")
    if raw is None or raw == "":
        return None
    if profile != "legacy" or mode != "verify":
        raise SchemaGuardError(
            "FACTORIX_LEGACY_SCHEMA_HEAD compatibility is allowed only with "
            "FACTORIX_SECURITY_PROFILE=legacy and FACTORIX_SCHEMA_MODE=verify; refusing."
        )
    if raw not in LEGACY_SCHEMA_COMPAT_HEADS:
        allowed = ", ".join(sorted(LEGACY_SCHEMA_COMPAT_HEADS))
        raise SchemaGuardError(
            f"Unsupported FACTORIX_LEGACY_SCHEMA_HEAD={raw!r}; allowed exact revision(s): {allowed}."
        )
    return raw


def resolve_startup_plan(environ: Mapping[str, str] | None = None) -> tuple[str, str]:
    """Return ``(security_profile, schema_mode)``; managed refuses schema-mutating startup."""
    env = os.environ if environ is None else environ
    profile = (env.get("FACTORIX_SECURITY_PROFILE") or "legacy").strip().lower()
    if profile not in PROFILES:
        raise SchemaGuardError(f"Unsupported FACTORIX_SECURITY_PROFILE={profile!r}.")
    requested = normalize_schema_mode(env.get("FACTORIX_SCHEMA_MODE"))
    if profile == "managed":
        if not requested:
            mode = "verify"
        elif requested == "migrate":
            raise SchemaGuardError(
                "Refusing schema-mutating migrate mode under FACTORIX_SECURITY_PROFILE=managed; "
                "use verify for runtime and an explicit migrate-only one-shot with migrator credentials."
            )
        else:
            mode = requested
    else:
        mode = requested or "migrate"
    _legacy_schema_head(profile, mode, env)
    return profile, mode


def accepted_schema_heads(
    expected: tuple[str, ...], environ: Mapping[str, str] | None = None
) -> tuple[str, ...]:
    """Return the exact heads accepted for verify; managed always requires the shipped head only."""
    env = os.environ if environ is None else environ
    profile, mode = resolve_startup_plan(env)
    compat = _legacy_schema_head(profile, mode, env)
    if compat is None:
        return expected
    # Explicit ops-only compatibility is an exact pin: a DB at the shipped head must be
    # explicitly verified without the flag, while an unknown or multi-head graph is refused.
    return (compat,)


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
    """Verify the database is at an accepted single head using a READ ONLY transaction only."""
    env = os.environ if environ is None else environ
    profile, mode = resolve_startup_plan(env)
    url = dsn or resolve_database_url(env, prefix="FACTORIX_DATABASE")
    if not url:
        raise SchemaGuardError("Missing runtime database URL for schema verification.")
    expected = expected_schema_heads(migrations_dir)
    accepted = accepted_schema_heads(expected, env)
    current = database_schema_heads(url)
    if len(current) != 1 or current[0] not in accepted:
        hint = ""
        if profile == "legacy" and mode == "verify" and not env.get("FACTORIX_LEGACY_SCHEMA_HEAD"):
            hint = (
                " Legacy verify of an existing database at an approved older revision requires "
                "explicit FACTORIX_LEGACY_SCHEMA_HEAD=0026_archive_retention."
            )
        raise SchemaIncompatibleError(
            f"Database schema head {current or ('none',)} is incompatible with expected head {accepted}; refusing to serve.{hint}"
        )
    return current[0]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    command = args[0] if args else "verify"
    try:
        if command == "verify":
            head = verify_schema()
            print(f"Schema head verified: {head}")
        elif command == "verify-stdin":
            if resolve_startup_plan() != ("managed", "verify"):
                raise SchemaGuardError("Isolated verification requires managed verify mode.")
            raw = sys.stdin.buffer.read(4097)
            if not 0 < len(raw) <= 4096 or not all(33 <= byte <= 126 for byte in raw):
                raise SchemaGuardError("Invalid runtime database URL input.")
            try:
                head = verify_schema(dsn=raw.decode("ascii"))
            except Exception:
                # Never include connection details from the driver in the host logs.
                raise SchemaGuardError("Runtime database verification failed.") from None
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