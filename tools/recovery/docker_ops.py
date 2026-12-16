"""Docker CLI / PostgreSQL helpers with strict synthetic-container and secret guards.

All operations in this slice only accept uniquely named synthetic containers labelled
``factorix.recovery.test=true`` (prefix ``fxrec-test-``), never publish host ports, and refuse
production/appliance names such as ``dangtai-iiot-platform``. Passwords are passed to psql,
pg_dump and pg_restore through inherited environment variables (``docker exec -e PGPASSWORD``
without a value on argv) or owner-only files; they never appear in argv or error messages.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator

from .barrier import RECOVERY_BARRIER_ADVISORY_KEY
from .errors import (
    BackupError,
    BarrierError,
    BarrierLockUnavailable,
    DockerError,
    GuardError,
    RecoveryError,
    RestoreVerificationError,
)
from .fsutil import read_secure_bytes, write_new_private
from .manifest import canonical_json_bytes, sha256_hex

_SYNTHETIC_CONTAINER_RE = re.compile(r"^fxrec-test-[a-z0-9][a-z0-9-]{3,60}$")
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$")
_DENY_TOKENS = ("dangtai", "factorix", "fxweb")
_PG_PREAMBLE = "SET TIME ZONE 'UTC'; SET bytea_output = 'hex'; SET datestyle = 'ISO, MDY'; SET extra_float_digits = 3;\n"
_STDERR_CAP = 16 * 1024
_MAX_SQL_STDERR = 2048


def docker_bin() -> str:
    return os.environ.get("FACTORIX_RECOVERY_DOCKER") or shutil.which("docker") or "docker"


def _sanitize_text(raw: bytes | str, secret: str | None = None, *, limit: int = _MAX_SQL_STDERR) -> str:
    if isinstance(raw, bytes):
        text = raw.decode("utf-8", errors="replace")
    else:
        text = raw
    if secret:
        text = text.replace(secret, "[REDACTED]")
    text = text.replace("\x00", "")
    if len(text) > limit:
        text = text[:limit] + "...[truncated]"
    return text.strip()


def validate_synthetic_container_name(name: object) -> str:
    if not isinstance(name, str) or not name:
        raise GuardError("container name is required")
    lowered = name.lower()
    if lowered == "dangtai-iiot-platform" or any(token in lowered for token in _DENY_TOKENS):
        raise GuardError(f"refusing to operate on non-synthetic/production container name: {name}")
    if not _SYNTHETIC_CONTAINER_RE.match(name):
        raise GuardError(f"container name must match the synthetic test pattern 'fxrec-test-...': {name}")
    return name


def validate_synthetic_network_name(name: object) -> str:
    if not isinstance(name, str) or not name:
        raise GuardError("network name is required")
    lowered = name.lower()
    if lowered == "dangtai-iiot-platform" or any(token in lowered for token in _DENY_TOKENS):
        raise GuardError("refusing to operate on a production network name")
    if not re.match(r"^fxrec-test-net-[a-z0-9-]{4,60}$", name):
        raise GuardError(f"network name must match synthetic test pattern 'fxrec-test-net-...': {name}")
    return name


def _docker_env(extra: dict[str, str] | None = None, *, secret: str | None = None) -> dict[str, str]:
    env = os.environ.copy()
    if extra:
        env.update(extra)
    return env


def _run_docker(
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    input_bytes: bytes | None = None,
    timeout: float = 60.0,
) -> subprocess.CompletedProcess[bytes]:
    cmd = [docker_bin(), *args]
    try:
        return subprocess.run(cmd, input=input_bytes, capture_output=True, env=_docker_env(env), timeout=timeout)
    except FileNotFoundError:
        raise DockerError("docker CLI is not available") from None
    except subprocess.TimeoutExpired:
        raise DockerError("docker command timed out") from None
    except OSError as exc:
        raise DockerError(f"docker command could not start: {type(exc).__name__}") from None


def inspect_synthetic_container(name: str, *, run_id: str | None = None) -> dict[str, Any]:
    """Inspect a container and enforce the synthetic label/port guards."""
    name = validate_synthetic_container_name(name)
    cp = _run_docker(["inspect", name], timeout=20.0)
    if cp.returncode != 0:
        raise GuardError(f"synthetic container is not inspectable: {name}")
    try:
        items = json.loads(cp.stdout.decode("utf-8"))
        data = items[0]
        config = data.get("Config") or {}
        labels = config.get("Labels") or {}
        host_config = data.get("HostConfig") or {}
        port_bindings = host_config.get("PortBindings") or {}
        if any(bool(v) for v in port_bindings.values()):
            raise GuardError(f"synthetic container must not publish host ports: {name}")
        if labels.get("factorix.recovery.test") != "true":
            raise GuardError(f"container lacks factorix.recovery.test=true label: {name}")
        if run_id is not None and labels.get("factorix.recovery.run") != run_id:
            raise GuardError(f"container label factorix.recovery.run does not match expected run id: {name}")
        state = data.get("State") or {}
        net_settings = data.get("NetworkSettings") or {}
        networks = sorted((net_settings.get("Networks") or {}).keys())
        return {
            "name": name,
            "id": str(data.get("Id") or ""),
            "image_id": str(data.get("Image") or ""),
            "image": str(config.get("Image") or ""),
            "running": bool(state.get("Running")),
            "labels": {str(k): str(v) for k, v in labels.items()},
            "networks": networks,
        }
    except GuardError:
        raise
    except Exception:
        raise GuardError(f"could not parse docker inspect output for {name}") from None


def assert_synthetic_container(name: str, *, run_id: str | None = None, require_running: bool = True) -> dict[str, Any]:
    info = inspect_synthetic_container(name, run_id=run_id)
    if require_running and not info["running"]:
        raise GuardError(f"synthetic container is not running: {name}")
    return info


@dataclass(frozen=True)
class PgEndpoint:
    container: str
    database: str
    user: str
    password: str = field(repr=False)

    def __post_init__(self) -> None:
        validate_synthetic_container_name(self.container)
        if not isinstance(self.database, str) or not _IDENT_RE.match(self.database):
            raise GuardError("PostgreSQL database name is not a safe identifier")
        if not isinstance(self.user, str) or not _IDENT_RE.match(self.user):
            raise GuardError("PostgreSQL user name is not a safe identifier")
        if not isinstance(self.password, str) or not self.password or "\x00" in self.password or len(self.password) > 1024:
            raise GuardError("PostgreSQL password is missing or malformed")


def _psql_args(endpoint: PgEndpoint) -> list[str]:
    return [
        "exec",
        "-i",
        "-e",
        "PGPASSWORD",
        endpoint.container,
        "psql",
        "-X",
        "-q",
        "-A",
        "-t",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        endpoint.user,
        "-d",
        endpoint.database,
    ]


def psql_query(endpoint: PgEndpoint, sql: str, *, timeout: float = 60.0) -> str:
    assert_synthetic_container(endpoint.container)
    if "\x00" in sql:
        raise BackupError("SQL text contains a NUL byte")
    payload = (_PG_PREAMBLE + sql.rstrip() + "\n").encode("utf-8")
    cp = _run_docker(_psql_args(endpoint), env={"PGPASSWORD": endpoint.password}, input_bytes=payload, timeout=timeout)
    if cp.returncode != 0:
        raise BackupError(f"psql failed ({cp.returncode}): {_sanitize_text(cp.stderr, endpoint.password)}")
    return cp.stdout.decode("utf-8", errors="replace")


def psql_scalar(endpoint: PgEndpoint, sql: str, *, timeout: float = 60.0) -> str:
    out = psql_query(endpoint, sql, timeout=timeout).strip()
    if not out:
        raise BackupError("psql query returned no rows")
    return out.splitlines()[0].strip()


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def pg_server_info(endpoint: PgEndpoint) -> dict[str, Any]:
    raw = psql_scalar(
        endpoint,
        "SELECT json_build_object("
        "'server_version_num', current_setting('server_version_num')::int,"
        "'server_version', current_setting('server_version'),"
        "'database_oid', (SELECT oid::int FROM pg_database WHERE datname = current_database())"
        ")::text;",
    )
    try:
        info = json.loads(raw)
        server_num = int(info["server_version_num"])
        server_version = str(info["server_version"])
        database_oid = int(info["database_oid"])
    except Exception:
        raise BackupError("could not parse PostgreSQL server info") from None
    system_identifier: str | None = None
    try:
        system_identifier = psql_scalar(endpoint, "SELECT system_identifier::text FROM pg_control_system();")
    except RecoveryError:
        system_identifier = None
    return {
        "server_version_num": server_num,
        "server_version": server_version,
        "postgres_major": server_num // 10000,
        "database_oid": database_oid,
        "system_identifier": system_identifier,
    }


def pg_target_identity(endpoint: PgEndpoint, *, run_id: str | None = None) -> dict[str, Any]:
    """Compute a redacted target fingerprint for explicit restore allow markers."""
    info = assert_synthetic_container(endpoint.container, run_id=run_id)
    server = pg_server_info(endpoint)
    identity = {
        "container_id": info["id"],
        "container_name": info["name"],
        "image_id": info["image_id"],
        "database": endpoint.database,
        "user": endpoint.user,
        "server_version_num": server["server_version_num"],
        "database_oid": server["database_oid"],
        "system_identifier": server["system_identifier"],
    }
    fingerprint = hashlib.sha256(canonical_json_bytes(identity)).hexdigest()
    return {
        "fingerprint": fingerprint,
        "postgres_major": server["postgres_major"],
        "server_version": server["server_version"],
        "target_redacted": True,
    }


def format_allow_marker(fingerprint: str) -> bytes:
    if not isinstance(fingerprint, str) or not _FINGERPRINT_RE.match(fingerprint):
        raise GuardError("target fingerprint is malformed")
    return f"restore-allow v1 {fingerprint}\n".encode("ascii")


def write_allow_marker(path: str | os.PathLike[str], fingerprint: str) -> None:
    write_new_private(path, format_allow_marker(fingerprint), mode=0o600, label="restore allow marker")


def read_allow_marker(path: str | os.PathLike[str]) -> str:
    raw = read_secure_bytes(path, max_bytes=256, require_private=True, label="restore allow marker")
    try:
        text = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        raise GuardError("restore allow marker is not ASCII") from None
    prefix = "restore-allow v1 "
    if not text.startswith(prefix):
        raise GuardError("restore allow marker format is invalid")
    fingerprint = text[len(prefix):]
    if not _FINGERPRINT_RE.match(fingerprint):
        raise GuardError("restore allow marker fingerprint is malformed")
    return fingerprint


def check_target_fresh(endpoint: PgEndpoint) -> None:
    count_raw = psql_scalar(
        endpoint,
        "SELECT count(*)::text FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname NOT IN ('pg_catalog','information_schema','pg_toast') "
        "AND c.relkind IN ('r','p','v','m','S','f') AND NOT c.relispartition;",
    )
    try:
        count = int(count_raw)
    except ValueError:
        raise GuardError("could not determine whether PostgreSQL restore target is fresh") from None
    if count != 0:
        raise GuardError(f"PostgreSQL restore target is not fresh ({count} user relation(s) exist); refusing overwrite")


def verify_restore_guard(
    endpoint: PgEndpoint,
    allow_marker_file: str | os.PathLike[str],
    *,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Require synthetic labelless container, matching allow marker and a fresh empty database."""
    assert_synthetic_container(endpoint.container, run_id=run_id)
    target = pg_target_identity(endpoint, run_id=run_id)
    marker_fp = read_allow_marker(allow_marker_file)
    if not hmac.compare_digest(marker_fp, target["fingerprint"]):
        raise GuardError("restore allow marker does not match the target fingerprint")
    check_target_fresh(endpoint)
    return target


def collect_pg_verification(endpoint: PgEndpoint, *, max_checksum_rows: int = 50000) -> dict[str, Any]:
    """Collect a deterministic schema/row/checksum/role snapshot for semantic compare."""
    if not isinstance(max_checksum_rows, int) or max_checksum_rows < 0:
        raise BackupError("max_checksum_rows must be a non-negative integer")
    server = pg_server_info(endpoint)
    tables_raw = psql_scalar(
        endpoint,
        "SELECT coalesce(json_agg(row_to_json(t) ORDER BY t.schema, t.name), '[]'::json)::text FROM ("
        "SELECT n.nspname AS schema, c.relname AS name, c.relkind::text AS kind, r.rolname AS owner "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace JOIN pg_roles r ON r.oid = c.relowner "
        "WHERE n.nspname NOT IN ('pg_catalog','information_schema','pg_toast') "
        "AND c.relkind IN ('r','p') AND NOT c.relispartition"
        ") t;",
    )
    columns_raw = psql_scalar(
        endpoint,
        "SELECT coalesce(json_agg(row_to_json(t) ORDER BY t.schema, t.name, t.ordinal), '[]'::json)::text FROM ("
        "SELECT table_schema AS schema, table_name AS name, column_name AS column, ordinal_position AS ordinal, "
        "data_type, is_nullable, coalesce(column_default, '') AS column_default "
        "FROM information_schema.columns "
        "WHERE table_schema NOT IN ('pg_catalog','information_schema','pg_toast')"
        ") t;",
    )
    roles_raw = psql_scalar(endpoint, "SELECT coalesce(json_agg(rolname ORDER BY rolname), '[]'::json)::text FROM pg_roles;")
    try:
        tables_meta = json.loads(tables_raw)
        columns_meta = json.loads(columns_raw)
        roles = json.loads(roles_raw)
    except Exception:
        raise BackupError("could not parse PostgreSQL catalog metadata") from None
    owner_roles = sorted({str(t["owner"]) for t in tables_meta})
    schema_doc = {
        "tables": tables_meta,
        "columns": columns_meta,
        "owner_roles": owner_roles,
    }
    schema_sha = sha256_hex(canonical_json_bytes(schema_doc))
    roles_sha = sha256_hex(canonical_json_bytes(roles))
    owner_roles_sha = sha256_hex(canonical_json_bytes(owner_roles))
    table_results: list[dict[str, Any]] = []
    for table in tables_meta:
        schema_name = str(table["schema"])
        table_name = str(table["name"])
        fq = f"{_quote_ident(schema_name)}.{_quote_ident(table_name)}"
        rows_raw = psql_scalar(endpoint, f"SELECT count(*)::text FROM {fq};")
        try:
            rows = int(rows_raw)
        except ValueError:
            raise BackupError("could not parse table row count") from None
        checksum: str | None
        if rows <= max_checksum_rows:
            checksum = psql_scalar(
                endpoint,
                f"SELECT md5(coalesce(string_agg(t::text, E'\\n' ORDER BY t::text COLLATE \"C\"), '')) FROM {fq} t;",
            )
            scope = "all_rows_text_order"
            reason: str | None = None
        else:
            checksum = None
            scope = "row_count_only"
            reason = f"row_count_exceeds_bound({max_checksum_rows})"
        table_results.append(
            {
                "name": f"{schema_name}.{table_name}",
                "rows": rows,
                "checksum": checksum,
                "checksum_scope": scope,
                "checksum_reason": reason,
            }
        )
    verification = {
        "server_version_num": server["server_version_num"],
        "server_version": server["server_version"],
        "postgres_major": server["postgres_major"],
        "schema_sha256": schema_sha,
        "roles_sha256": roles_sha,
        "roles_count": len(roles),
        "owner_roles_sha256": owner_roles_sha,
        "tables": table_results,
        "table_count": len(table_results),
        "max_checksum_rows": max_checksum_rows,
    }
    verification["verification_sha256"] = sha256_hex(
        canonical_json_bytes(
            {
                "schema_sha256": schema_sha,
                "roles_sha256": roles_sha,
                "tables": table_results,
            }
        )
    )
    return verification


def compare_pg_verification(source: dict[str, Any], target: dict[str, Any]) -> None:
    if source.get("schema_sha256") != target.get("schema_sha256"):
        raise RestoreVerificationError("restored PostgreSQL schema/owner fingerprint differs from manifest")
    if source.get("roles_sha256") != target.get("roles_sha256"):
        raise RestoreVerificationError("restored PostgreSQL role set differs from manifest")
    if source.get("tables") != target.get("tables"):
        raise RestoreVerificationError("restored PostgreSQL table rows/checksums differ from manifest")
    if source.get("verification_sha256") != target.get("verification_sha256"):
        raise RestoreVerificationError("restored PostgreSQL verification digest differs from manifest")


class PgDumpProcess:
    """Streaming pg_dump -Fc inside a synthetic container (password via env, never argv)."""

    def __init__(self, endpoint: PgEndpoint, *, timeout: float = 300.0) -> None:
        self.endpoint = endpoint
        self.timeout = timeout
        self.proc: subprocess.Popen[bytes] | None = None
        self._stderr_chunks: list[bytes] = []
        self._stderr_len = 0
        self._stderr_thread: threading.Thread | None = None

    def __enter__(self) -> "PgDumpProcess":
        assert_synthetic_container(self.endpoint.container)
        args = [
            "exec",
            "-e",
            "PGPASSWORD",
            self.endpoint.container,
            "pg_dump",
            "--no-password",
            "-Fc",
            "-U",
            self.endpoint.user,
            "-d",
            self.endpoint.database,
        ]
        try:
            self.proc = subprocess.Popen(
                [docker_bin(), *args],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                env=_docker_env({"PGPASSWORD": self.endpoint.password}),
            )
        except OSError as exc:
            raise DockerError(f"could not start pg_dump: {type(exc).__name__}") from None
        self._stderr_thread = threading.Thread(target=self._drain_stderr, daemon=True)
        self._stderr_thread.start()
        return self

    def _drain_stderr(self) -> None:
        proc = self.proc
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                chunk = proc.stderr.read(4096)
                if not chunk:
                    break
                if self._stderr_len < _STDERR_CAP:
                    take = chunk[: _STDERR_CAP - self._stderr_len]
                    self._stderr_chunks.append(take)
                    self._stderr_len += len(take)
        except Exception:
            pass

    def chunks(self, size: int = 64 * 1024) -> Iterator[bytes]:
        proc = self.proc
        if proc is None or proc.stdout is None:
            raise BackupError("pg_dump process is not started")
        while True:
            chunk = proc.stdout.read(size)
            if not chunk:
                break
            yield chunk

    def wait(self) -> None:
        proc = self.proc
        if proc is None:
            raise BackupError("pg_dump process is not started")
        try:
            rc = proc.wait(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise BackupError("pg_dump timed out") from None
        if self._stderr_thread is not None:
            self._stderr_thread.join(timeout=2.0)
        if rc != 0:
            stderr = _sanitize_text(b"".join(self._stderr_chunks), self.endpoint.password)
            raise BackupError(f"pg_dump failed ({rc}): {stderr}")

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        proc = self.proc
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5.0)
        except Exception:
            pass
        for stream in (proc.stdout, proc.stderr, proc.stdin):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass


def pg_restore_stream(endpoint: PgEndpoint, chunks: Iterable[bytes], *, timeout: float = 300.0) -> None:
    """Stream a custom-format dump into fresh target with pg_restore (no --clean, single transaction)."""
    assert_synthetic_container(endpoint.container)
    args = [
        "exec",
        "-i",
        "-e",
        "PGPASSWORD",
        endpoint.container,
        "pg_restore",
        "--no-password",
        "--exit-on-error",
        "--single-transaction",
        "-U",
        endpoint.user,
        "-d",
        endpoint.database,
    ]
    try:
        proc = subprocess.Popen(
            [docker_bin(), *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env=_docker_env({"PGPASSWORD": endpoint.password}),
        )
    except OSError as exc:
        raise DockerError(f"could not start pg_restore: {type(exc).__name__}") from None
    stderr_chunks: list[bytes] = []
    stderr_len = 0
    lock = threading.Lock()

    def _drain_stderr() -> None:
        nonlocal stderr_len
        assert proc.stderr is not None
        try:
            while True:
                chunk = proc.stderr.read(4096)
                if not chunk:
                    break
                with lock:
                    if stderr_len < _STDERR_CAP:
                        take = chunk[: _STDERR_CAP - stderr_len]
                        stderr_chunks.append(take)
                        stderr_len += len(take)
        except Exception:
            pass

    reader = threading.Thread(target=_drain_stderr, daemon=True)
    reader.start()
    try:
        assert proc.stdin is not None
        try:
            for chunk in chunks:
                if not isinstance(chunk, (bytes, bytearray, memoryview)):
                    raise BackupError("restore stream yielded non-bytes")
                proc.stdin.write(bytes(chunk))
            proc.stdin.flush()
            proc.stdin.close()
        except BrokenPipeError:
            pass
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=5.0)
            except Exception:
                pass
            raise
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise BackupError("pg_restore timed out") from None
    finally:
        reader.join(timeout=2.0)
        if proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=5.0)
            except Exception:
                pass
        if proc.stderr is not None:
            try:
                proc.stderr.close()
            except Exception:
                pass
    if rc != 0:
        with lock:
            stderr = _sanitize_text(b"".join(stderr_chunks), endpoint.password)
        raise BackupError(f"pg_restore failed ({rc}): {stderr}")


class PsqlSession:
    """Persistent psql session inside a synthetic container (for session advisory locks)."""

    def __init__(self, endpoint: PgEndpoint) -> None:
        self.endpoint = endpoint
        assert_synthetic_container(endpoint.container)
        args = [
            "exec",
            "-i",
            "-e",
            "PGPASSWORD",
            endpoint.container,
            "psql",
            "-X",
            "-q",
            "-A",
            "-t",
            "-U",
            endpoint.user,
            "-d",
            endpoint.database,
        ]
        try:
            self.proc = subprocess.Popen(
                [docker_bin(), *args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                env=_docker_env({"PGPASSWORD": endpoint.password}),
            )
        except OSError as exc:
            raise DockerError(f"could not start psql session: {type(exc).__name__}") from None
        self._lines: queue.Queue[str] = queue.Queue()
        self._stderr: list[str] = []
        self._stderr_lock = threading.Lock()
        self._stdout_thread = threading.Thread(target=self._read_stdout, daemon=True)
        self._stderr_thread = threading.Thread(target=self._read_stderr, daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()
        self._closed = False

    def _read_stdout(self) -> None:
        proc = self.proc
        if proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                self._lines.put(line.rstrip("\r\n"))
        except Exception:
            pass
        finally:
            self._lines.put("\x00EOF")

    def _read_stderr(self) -> None:
        proc = self.proc
        if proc.stderr is None:
            return
        try:
            for line in proc.stderr:
                with self._stderr_lock:
                    if len(self._stderr) < 200:
                        self._stderr.append(line.rstrip("\r\n"))
        except Exception:
            pass

    def _stderr_snapshot(self) -> int:
        with self._stderr_lock:
            return len(self._stderr)

    def _stderr_since(self, index: int) -> str:
        with self._stderr_lock:
            lines = self._stderr[index:]
        return _sanitize_text("\n".join(lines), self.endpoint.password)

    def query(self, sql: str, *, timeout: float = 15.0) -> str:
        if self._closed or self.proc.poll() is not None:
            raise BarrierError("psql advisory session is not running")
        if "\x00" in sql:
            raise BarrierError("SQL contains a NUL byte")
        marker = "__FXQ_" + secrets.token_hex(8) + "__"
        stderr_before = self._stderr_snapshot()
        assert self.proc.stdin is not None
        statement = sql.rstrip()
        if not statement.endswith(";"):
            statement += ";"
        try:
            self.proc.stdin.write(statement + "\n\\echo " + marker + "\n")
            self.proc.stdin.flush()
        except Exception:
            raise BarrierError("psql advisory session write failed") from None
        deadline = time.monotonic() + timeout
        output: list[str] = []
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise BarrierError("psql advisory session query timed out")
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty:
                raise BarrierError("psql advisory session query timed out") from None
            if line == "\x00EOF":
                raise BarrierError("psql advisory session ended unexpectedly")
            if line == marker:
                break
            output.append(line)
        stderr = self._stderr_since(stderr_before)
        if "ERROR" in stderr.upper():
            raise BarrierError(f"psql advisory session query failed: {stderr}")
        return "\n".join(output).strip()

    def query_bool(self, sql: str, *, timeout: float = 15.0) -> bool:
        result = self.query(sql, timeout=timeout).strip().lower()
        if result in ("t", "true", "1"):
            return True
        if result in ("f", "false", "0"):
            return False
        raise BarrierError("psql advisory session query did not return a boolean")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        proc = self.proc
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write("\\q\n")
                proc.stdin.flush()
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=3.0)
            except Exception:
                pass
        for stream in (proc.stdout, proc.stderr, proc.stdin):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass


class PgAdvisoryMutex:
    """Context manager using pg_try_advisory_lock on a persistent psql session."""

    def __init__(self, session: PsqlSession, *, lock_key: int = RECOVERY_BARRIER_ADVISORY_KEY) -> None:
        self.session = session
        if not isinstance(lock_key, int) or isinstance(lock_key, bool):
            raise BarrierError("advisory lock key must be an integer")
        self.lock_key = lock_key
        self._held = False

    def __enter__(self) -> "PgAdvisoryMutex":
        try:
            acquired = self.session.query_bool(f"SELECT pg_try_advisory_lock({self.lock_key}::bigint);")
        except Exception as exc:
            raise BarrierLockUnavailable(f"PostgreSQL advisory lock unavailable: {type(exc).__name__}") from None
        if not acquired:
            raise BarrierLockUnavailable("PostgreSQL advisory lock is held by another coordinator")
        self._held = True
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._held:
            self._held = False
            try:
                self.session.query_bool(f"SELECT pg_advisory_unlock({self.lock_key}::bigint);")
            except Exception:
                pass
