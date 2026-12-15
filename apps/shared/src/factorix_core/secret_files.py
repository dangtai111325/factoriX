"""Runtime secret loading and DSN assembly shared by Center, Acquisition and entrypoint helpers.

Secrets may be supplied directly in the environment (legacy behaviour) or through an explicit
``<NAME>_FILE`` path. File contents are never logged, included in exceptions or placed on a
subprocess argv; conflicting direct/file values fail closed.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Mapping
from urllib.parse import quote, urlsplit

MAX_SECRET_FILE_BYTES = 64 * 1024
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

# Environment variables that carry credentials or credential-bearing DSNs. Callers may validate
# all configured inputs without needing to know each process's full settings model.
SENSITIVE_ENV_VARS: tuple[str, ...] = (
    "FACTORIX_DATABASE_URL",
    "FACTORIX_DATABASE_PASSWORD",
    "FACTORIX_DATA_KEY",
    "FACTORIX_BOOTSTRAP_TOKEN",
    "FACTORIX_RABBITMQ_URL",
    "FACTORIX_RABBITMQ_MGMT_URL",
    "FACTORIX_RABBITMQ_PASSWORD",
    "FACTORIX_TDENGINE_DSN",
    "FACTORIX_SMTP_PASSWORD",
    "FACTORIX_MIGRATION_DATABASE_URL",
    "FACTORIX_MIGRATION_DATABASE_PASSWORD",
    "FACTORIX_DB_APP_PASSWORD",
    "FACTORIX_DB_MIGRATOR_PASSWORD",
    "POSTGRES_PASSWORD",
    "POSTGRES_APP_PASSWORD",
    "POSTGRES_MIGRATOR_PASSWORD",
    "TAOS_ROOT_PASSWORD",
)


class SecretError(ValueError):
    """Fail-closed secret configuration error. Messages never contain secret values."""


class SecretConflictError(SecretError):
    """Both a direct variable and its ``_FILE`` sibling were set with different values."""


class SecretFileError(SecretError):
    """An explicit secret file is missing, empty, unreadable or malformed."""


def _file_var_name(env_name: str) -> str:
    return env_name if env_name.endswith("_FILE") else f"{env_name}_FILE"


def read_secret_file(path: str | os.PathLike[str], *, env_name: str) -> str:
    """Read one regular secret file with a bounded read. Never blocks on FIFOs or echoes content.

    Surrounding whitespace/newlines are trimmed; non-regular files, oversized files, invalid UTF-8,
    empty content and control bytes fail closed with messages that never include secret bytes.
    """
    file_var = _file_var_name(env_name)
    raw_path = os.fspath(path).strip()
    if not raw_path:
        raise SecretFileError(f"{file_var} does not name a secret file.")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(raw_path, flags)
    except OSError as exc:
        raise SecretFileError(f"{file_var} is not readable ({type(exc).__name__}).") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise SecretFileError(f"{file_var} must be a regular file.")
        if st.st_size > MAX_SECRET_FILE_BYTES:
            raise SecretFileError(f"{file_var} exceeds the maximum secret size.")
        chunks: list[bytes] = []
        remaining = MAX_SECRET_FILE_BYTES + 1
        while remaining > 0:
            try:
                chunk = os.read(fd, remaining)
            except OSError as exc:
                raise SecretFileError(f"{file_var} is not readable ({type(exc).__name__}).") from exc
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
    finally:
        os.close(fd)
    if len(data) > MAX_SECRET_FILE_BYTES:
        raise SecretFileError(f"{file_var} exceeds the maximum secret size.")
    try:
        raw = data.decode("utf-8")
    except UnicodeDecodeError:
        raise SecretFileError(f"{file_var} is not valid UTF-8.") from None
    if raw.startswith("\ufeff"):
        raw = raw[1:]
    value = raw.strip()
    if not value:
        raise SecretFileError(f"{file_var} is empty.")
    if _CONTROL.search(value):
        raise SecretFileError(f"{file_var} contains control characters.")
    return value


def resolve_secret(
    name: str,
    environ: Mapping[str, str] | None = None,
    *,
    file_var: str | None = None,
) -> str | None:
    """Resolve ``name`` or ``name_FILE``; fail closed on conflicting values or unreadable files."""
    env = os.environ if environ is None else environ
    sibling = file_var or f"{name}_FILE"
    direct_raw = env.get(name)
    direct = direct_raw.strip() if isinstance(direct_raw, str) else ""
    file_path_raw = env.get(sibling)
    file_path = file_path_raw.strip() if isinstance(file_path_raw, str) else ""
    if not direct and not file_path:
        return None
    file_value = read_secret_file(file_path, env_name=sibling) if file_path else None
    if direct and file_value is not None and direct != file_value:
        raise SecretConflictError(f"{name} and {sibling} are both set with different values.")
    return file_value if file_value is not None else direct


def resolve_database_url(
    environ: Mapping[str, str] | None = None,
    *,
    prefix: str = "FACTORIX_DATABASE",
    db_var: str | None = None,
) -> str | None:
    """Resolve ``<PREFIX>_URL``/``_FILE`` or assemble it from ``<PREFIX>_*`` components.

    Assembly percent-encodes the user and password, so a password loaded from a file never has to
    appear in an environment DSN or command line. Legacy direct URLs are returned unchanged.
    """
    env = os.environ if environ is None else environ
    direct = resolve_secret(f"{prefix}_URL", env)
    if direct:
        return direct
    user = (env.get(f"{prefix}_USER") or "").strip()
    host = (env.get(f"{prefix}_HOST") or "").strip()
    port = (env.get(f"{prefix}_PORT") or "").strip() or "5432"
    name_key = db_var or f"{prefix}_NAME"
    database = (env.get(name_key) or "").strip()
    if not database and prefix in {"FACTORIX_DATABASE", "POSTGRES"}:
        database = (env.get("POSTGRES_DB") or "").strip()
    password = resolve_secret(f"{prefix}_PASSWORD", env)
    if not any(
        (env.get(key) or "").strip()
        for key in (f"{prefix}_USER", f"{prefix}_HOST", f"{prefix}_PASSWORD", f"{prefix}_PASSWORD_FILE")
    ):
        return None
    if not user or not host or not database:
        raise SecretError(f"{prefix}_* database configuration is incomplete (USER, HOST and database name are required).")
    if not port.isdigit() or not (1 <= int(port) <= 65535):
        raise SecretError(f"{prefix}_PORT must be a valid TCP port.")
    host_part = f"[{host}]" if ":" in host and not host.startswith("[") else host
    driver = "postgresql+asyncpg"
    return f"{driver}://{quote(user, safe='')}:{quote(password or '', safe='')}@{host_part}:{int(port)}/{quote(database, safe='')}"


def database_host(url: str) -> str:
    """Hostname of a PostgreSQL URL without exposing credentials."""
    text = str(url or "").strip()
    if text.startswith("postgresql+asyncpg://"):
        text = "postgresql://" + text[len("postgresql+asyncpg://") :]
    elif text.startswith("postgres+asyncpg://"):
        text = "postgresql://" + text[len("postgres+asyncpg://") :]
    parsed = urlsplit(text)
    return (parsed.hostname or "").lower()


def database_target(url: str) -> str:
    """Safe ``host:port/database`` display target (never includes user or password)."""
    text = str(url or "").strip()
    if text.startswith("postgresql+asyncpg://"):
        text = "postgresql://" + text[len("postgresql+asyncpg://") :]
    elif text.startswith("postgres+asyncpg://"):
        text = "postgresql://" + text[len("postgres+asyncpg://") :]
    try:
        parsed = urlsplit(text)
        host = parsed.hostname or ""
        port = parsed.port or 5432
        database = parsed.path.lstrip("/") or ""
    except ValueError:
        return "invalid-database-url"
    return f"{host}:{port}/{database}"


def validate_secret_inputs(
    environ: Mapping[str, str] | None = None,
    *,
    names: tuple[str, ...] = SENSITIVE_ENV_VARS,
    database_prefixes: tuple[str, ...] = ("FACTORIX_DATABASE", "FACTORIX_MIGRATION_DATABASE"),
) -> dict[str, str]:
    """Resolve every configured secret input (fail closed) and return a mapping without logging values."""
    env = os.environ if environ is None else environ
    resolved: dict[str, str] = {}
    for name in names:
        value = resolve_secret(name, env)
        if value is not None:
            resolved[name] = value
    for prefix in database_prefixes:
        value = resolve_database_url(env, prefix=prefix)
        if value is not None:
            resolved[f"{prefix}_URL"] = value
    return resolved