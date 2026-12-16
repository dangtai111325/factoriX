"""Provision managed PostgreSQL owner/migrator/runtime roles idempotently.

Credentials are loaded from direct env or explicit ``*_FILE`` inputs and are passed to ``psql`` only
through its environment (and SQL stdin), never through argv or logs. Legacy embedded bootstrap keeps
using ``bootstrap_db.py``; this helper is the managed/external provisioning one-shot.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

_SHARED = Path(__file__).resolve().parents[2] / "apps" / "shared" / "src"
if _SHARED.is_dir() and str(_SHARED) not in sys.path:
    sys.path.insert(0, str(_SHARED))

from factorix_core.secret_files import (  # noqa: E402
    SecretConflictError,
    SecretError,
    resolve_database_url,
    resolve_secret,
)

DEFAULT_OWNER_ROLE = "factorix_owner"
DEFAULT_APP_USER = "factorix_app"
DEFAULT_MIGRATOR_USER = "factorix_migrator"
DEFAULT_EXPLORER_ROLE = "factorix_explorer_ro"
_ROLENAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
DEFAULT_SQL_PATH = Path(__file__).resolve().parents[1] / "postgres" / "002_managed_roles.sql"
DEFAULT_GRANTS_SQL_PATH = Path(__file__).resolve().parents[1] / "postgres" / "003_managed_grants.sql"


class ProvisioningError(RuntimeError):
    """Managed role provisioning refused or failed; message never includes credential values."""


@dataclass(frozen=True)
class ManagedRoles:
    owner_role: str
    app_user: str
    app_password: str
    migrator_user: str
    migrator_password: str
    explorer_role: str
    database: str
    admin_user: str
    admin_password: str
    admin_host: str
    admin_port: str


def _first_text(env: Mapping[str, str], *names: str, default: str = "") -> str:
    for name in names:
        value = env.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return default


def _resolve_alias_secret(env: Mapping[str, str], *names: str) -> str:
    found: list[tuple[str, str]] = []
    for name in names:
        value = resolve_secret(name, env)
        if value is not None:
            found.append((name, value))
    if not found:
        raise SecretError(f"Missing managed role password ({' or '.join(names)} or their _FILE inputs).")
    if len({value for _, value in found}) > 1:
        raise SecretConflictError("Conflicting managed role passwords were provided.")
    return found[0][1]


def _validate_role_name(value: str, kind: str) -> str:
    if not _ROLENAME.fullmatch(value):
        raise SecretError(f"{kind} must be a lowercase PostgreSQL identifier.")
    return value


def _validate_password(value: str, kind: str) -> str:
    if not value or _CONTROL.search(value):
        raise SecretError(f"{kind} must be a non-empty single-line secret.")
    return value


def _parse_admin_url(url: str) -> tuple[str, str, str, str, str]:
    text = url.strip()
    if text.startswith("postgresql+asyncpg://"):
        text = "postgresql://" + text[len("postgresql+asyncpg://") :]
    elif text.startswith("postgres+asyncpg://"):
        text = "postgresql://" + text[len("postgres+asyncpg://") :]
    parsed = urlsplit(text)
    host = parsed.hostname or ""
    port = str(parsed.port or 5432)
    user = unquote(parsed.username or "")
    password = unquote(parsed.password or "")
    database = unquote(parsed.path.lstrip("/"))
    if not host or not user or not database:
        raise SecretError("Admin PostgreSQL URL is incomplete.")
    return host, port, user, password, database


def load_managed_roles(environ: Mapping[str, str] | None = None) -> ManagedRoles:
    env = os.environ if environ is None else environ
    admin_env = dict(env)
    if not any((admin_env.get(k) or "").strip() for k in ("POSTGRES_URL", "POSTGRES_URL_FILE")) and any(
        (admin_env.get(k) or "").strip()
        for k in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_PASSWORD_FILE", "POSTGRES_DB")
    ):
        admin_env.setdefault("POSTGRES_HOST", _first_text(env, "PGHOST", default="127.0.0.1"))
        admin_env.setdefault("POSTGRES_PORT", _first_text(env, "PGPORT", default="5432"))
    admin_url = resolve_database_url(admin_env, prefix="POSTGRES") or resolve_database_url(
        env, prefix="FACTORIX_ADMIN_DATABASE"
    )
    if admin_url:
        admin_host, admin_port, admin_user, admin_password, admin_database = _parse_admin_url(admin_url)
    else:
        admin_host = _first_text(env, "POSTGRES_HOST", "PGHOST", default="127.0.0.1")
        admin_port = _first_text(env, "POSTGRES_PORT", "PGPORT", default="5432")
        admin_user = _first_text(env, "POSTGRES_USER", "PGUSER")
        admin_database = _first_text(env, "POSTGRES_DB", "PGDATABASE")
        admin_password = resolve_secret("POSTGRES_PASSWORD", env) or ""
        if not admin_user or not admin_password or not admin_database:
            raise SecretError("Managed provisioning requires POSTGRES_USER, POSTGRES_PASSWORD/_FILE and POSTGRES_DB.")
        if not admin_port.isdigit():
            raise SecretError("POSTGRES_PORT must be a valid TCP port.")

    owner_role = _validate_role_name(
        _first_text(env, "FACTORIX_DB_OWNER_ROLE", "POSTGRES_OWNER_ROLE", default=DEFAULT_OWNER_ROLE), "owner role"
    )
    app_user = _validate_role_name(
        _first_text(env, "FACTORIX_DB_APP_USER", "POSTGRES_APP_USER", default=DEFAULT_APP_USER), "application login"
    )
    migrator_user = _validate_role_name(
        _first_text(env, "FACTORIX_DB_MIGRATOR_USER", "POSTGRES_MIGRATOR_USER", default=DEFAULT_MIGRATOR_USER),
        "migration login",
    )
    explorer_role = _validate_role_name(
        _first_text(env, "FACTORIX_EXPLORER_ROLE", "POSTGRES_EXPLORER_ROLE", default=DEFAULT_EXPLORER_ROLE),
        "explorer role",
    )
    app_password = _validate_password(
        _resolve_alias_secret(env, "FACTORIX_DB_APP_PASSWORD", "POSTGRES_APP_PASSWORD"), "application password"
    )
    migrator_password = _validate_password(
        _resolve_alias_secret(env, "FACTORIX_DB_MIGRATOR_PASSWORD", "POSTGRES_MIGRATOR_PASSWORD"),
        "migration password",
    )
    names = [owner_role, app_user, migrator_user, explorer_role]
    if len(set(names)) != len(names):
        raise SecretError("Managed PostgreSQL role names must be distinct.")
    if admin_user in {app_user, migrator_user, explorer_role}:
        raise SecretError("Managed application/migration logins must be distinct from the bootstrap admin login.")
    return ManagedRoles(
        owner_role=owner_role,
        app_user=app_user,
        app_password=app_password,
        migrator_user=migrator_user,
        migrator_password=migrator_password,
        explorer_role=explorer_role,
        database=admin_database,
        admin_user=admin_user,
        admin_password=admin_password,
        admin_host=admin_host,
        admin_port=admin_port,
    )


def psql_command() -> list[str]:
    """psql invocation with the SQL delivered on stdin; no credential or SQL appears in argv."""
    return ["psql", "-X", "-v", "ON_ERROR_STOP=1", "-f", "-"]


def build_psql_environment(roles: ManagedRoles, base_env: Mapping[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base_env is None else base_env)
    env.update(
        {
            "PGHOST": roles.admin_host,
            "PGPORT": roles.admin_port,
            "PGUSER": roles.admin_user,
            "PGPASSWORD": roles.admin_password,
            "PGDATABASE": roles.database,
            "POSTGRES_DB": roles.database,
            "POSTGRES_OWNER_ROLE": roles.owner_role,
            "POSTGRES_APP_USER": roles.app_user,
            "POSTGRES_APP_PASSWORD": roles.app_password,
            "POSTGRES_MIGRATOR_USER": roles.migrator_user,
            "POSTGRES_MIGRATOR_PASSWORD": roles.migrator_password,
            "POSTGRES_EXPLORER_ROLE": roles.explorer_role,
        }
    )
    return env


def run_managed_provisioning(
    environ: Mapping[str, str] | None = None,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    sql_path: Path | None = None,
    base_env: Mapping[str, str] | None = None,
) -> None:
    roles = load_managed_roles(environ)
    path = sql_path or DEFAULT_SQL_PATH
    try:
        sql = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProvisioningError(f"Managed roles SQL is not readable ({type(exc).__name__}).") from exc
    result = runner(
        psql_command(),
        input=sql,
        text=True,
        capture_output=True,
        env=build_psql_environment(roles, base_env),
    )
    if result.returncode != 0:
        raise ProvisioningError(f"psql failed with exit code {result.returncode}; output withheld.")


@dataclass(frozen=True)
class MigrationConnection:
    host: str
    port: str
    user: str
    password: str
    database: str
    owner_role: str
    app_user: str
    explorer_role: str


def load_migration_connection(environ: Mapping[str, str] | None = None) -> MigrationConnection:
    """Load the separate migration login used by the post-migration maintenance matrix."""
    env = os.environ if environ is None else environ
    url = resolve_database_url(env, prefix="FACTORIX_MIGRATION_DATABASE")
    if not url:
        raise SecretError(
            "Managed grants require FACTORIX_MIGRATION_DATABASE_URL or FACTORIX_MIGRATION_DATABASE_* credentials."
        )
    host, port, user, password, database = _parse_admin_url(url)
    if not password:
        raise SecretError("Managed migration URL must include the migrator password.")
    owner_role = _validate_role_name(
        _first_text(env, "FACTORIX_DB_OWNER_ROLE", "POSTGRES_OWNER_ROLE", default=DEFAULT_OWNER_ROLE), "owner role"
    )
    app_user = _validate_role_name(
        _first_text(env, "FACTORIX_DB_APP_USER", "POSTGRES_APP_USER", default=DEFAULT_APP_USER), "application login"
    )
    explorer_role = _validate_role_name(
        _first_text(env, "FACTORIX_EXPLORER_ROLE", "POSTGRES_EXPLORER_ROLE", default=DEFAULT_EXPLORER_ROLE),
        "explorer role",
    )
    if user in {app_user, explorer_role}:
        raise SecretError("Post-migration grants must run as the migration/owner login, not the runtime login.")
    if len({owner_role, app_user, explorer_role}) != 3:
        raise SecretError("Managed PostgreSQL role names must be distinct.")
    return MigrationConnection(
        host=host,
        port=port,
        user=user,
        password=password,
        database=database,
        owner_role=owner_role,
        app_user=app_user,
        explorer_role=explorer_role,
    )


def build_grants_psql_environment(conn: MigrationConnection, base_env: Mapping[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base_env is None else base_env)
    env.update(
        {
            "PGHOST": conn.host,
            "PGPORT": conn.port,
            "PGUSER": conn.user,
            "PGPASSWORD": conn.password,
            "PGDATABASE": conn.database,
            "POSTGRES_DB": conn.database,
            "POSTGRES_OWNER_ROLE": conn.owner_role,
            "POSTGRES_APP_USER": conn.app_user,
            "POSTGRES_EXPLORER_ROLE": conn.explorer_role,
        }
    )
    return env


def run_managed_grants(
    environ: Mapping[str, str] | None = None,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    sql_path: Path | None = None,
    base_env: Mapping[str, str] | None = None,
) -> None:
    """Apply 003_managed_grants.sql as the migration login (no secrets in argv/logs)."""
    conn = load_migration_connection(environ)
    path = sql_path or DEFAULT_GRANTS_SQL_PATH
    try:
        sql = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProvisioningError(f"Managed grants SQL is not readable ({type(exc).__name__}).") from exc
    result = runner(
        psql_command(),
        input=sql,
        text=True,
        capture_output=True,
        env=build_grants_psql_environment(conn, base_env),
    )
    if result.returncode != 0:
        raise ProvisioningError(f"psql failed with exit code {result.returncode}; output withheld.")


def run_managed_migration(
    environ: Mapping[str, str] | None = None,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    cwd: Path | None = None,
) -> None:
    """Run Alembic and grants using only the distinct migrator credential and exact target."""
    env = dict(os.environ if environ is None else environ)
    profile = (env.get("FACTORIX_SECURITY_PROFILE") or "").strip().lower()
    mode = (env.get("FACTORIX_SCHEMA_MODE") or "").strip().lower()
    if profile != "managed" or mode != "migrate-only":
        raise ProvisioningError("Managed migration requires FACTORIX_SECURITY_PROFILE=managed and FACTORIX_SCHEMA_MODE=migrate-only.")
    unexpected = [
        key for key in env
        if key.startswith("FACTORIX_DATABASE")
        or (key.startswith("FACTORIX_MIGRATION_DATABASE") and key != "FACTORIX_MIGRATION_DATABASE_URL")
    ]
    if unexpected:
        raise ProvisioningError("Managed migration environment contains runtime or alternate credential inputs.")
    migration_url = (env.get("FACTORIX_MIGRATION_DATABASE_URL") or "").strip()
    expected_host = _first_text(env, "POSTGRES_HOST")
    expected_port = _first_text(env, "POSTGRES_PORT")
    expected_database = _first_text(env, "POSTGRES_DB")
    if not expected_host or not expected_port or not expected_database or not expected_port.isdigit():
        raise ProvisioningError("Managed migration requires an explicit expected PostgreSQL host, port and database.")
    if not migration_url.startswith("postgresql+asyncpg://"):
        raise ProvisioningError("Managed migration requires an async PostgreSQL migration URL.")
    try:
        parsed = urlsplit(migration_url)
        parsed_port = parsed.port
    except ValueError:
        raise ProvisioningError("Managed migration URL is malformed.") from None
    if (
        parsed.scheme != "postgresql+asyncpg"
        or parsed.query
        or parsed.fragment
        or parsed.username != DEFAULT_MIGRATOR_USER
        or (parsed.hostname or "").lower() != expected_host.lower()
        or parsed_port != int(expected_port)
        or parsed.path != "/" + expected_database
    ):
        raise ProvisioningError("Managed migration URL does not match the registered PostgreSQL target or migrator identity.")
    conn = load_migration_connection(env)
    if (conn.host.lower(), conn.port, conn.database, conn.user) != (
        expected_host.lower(), expected_port, expected_database, DEFAULT_MIGRATOR_USER
    ):
        raise ProvisioningError("Managed migration URL does not match the registered PostgreSQL target or migrator identity.")
    if conn.user in {conn.owner_role, conn.app_user, conn.explorer_role}:
        raise ProvisioningError("Managed migration login must be distinct from owner, runtime and explorer identities.")
    migration_cwd = cwd or Path("/opt/factorix/apps/center")
    try:
        result = runner(
            ["alembic", "upgrade", "head"],
            cwd=str(migration_cwd),
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
        )
    except OSError as exc:
        raise ProvisioningError(f"Alembic could not start ({type(exc).__name__}); output withheld.") from None
    if result.returncode != 0:
        raise ProvisioningError(f"Alembic failed with exit code {result.returncode}; output withheld.")
    run_managed_grants(env, runner=runner, base_env=env)


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    command = args[0] if args else "provision"
    try:
        if command in {"provision", "roles"}:
            run_managed_provisioning()
            print("Managed PostgreSQL roles provisioned.")
        elif command in {"apply-grants", "grants"}:
            run_managed_grants()
            print("Managed PostgreSQL grant matrix applied.")
        elif command == "migrate-managed":
            if len(args) != 1:
                raise ProvisioningError("Managed migration command takes no extra arguments.")
            run_managed_migration()
            print("Managed PostgreSQL migration and grants applied.")
        else:
            raise ProvisioningError(f"Unknown managed DB command: {command!r}.")
    except (SecretError, ProvisioningError, ValueError) as exc:
        print(f"Managed PostgreSQL maintenance refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())