"""Read-only SQL Snapshot connector for PostgreSQL, MySQL/MariaDB and SQL Server.

Product policy requires a read-only database account, AST validation, a read-only
transaction (or read-only intent plus rollback on SQL Server) and bound parameters.
The driver never logs queries, parameters or credentials and maps database failures to
safe operator codes.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as _dt
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import socket
import ssl
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, TypeVar
from uuid import UUID

from sqlglot import exp

from factorix.domain.network import AllowedEndpoint, NetworkPolicyError, assert_allowed
from factorix.domain.source_address import validate_address_patch
from factorix.modules.protocols import SqlDatabaseConfig
from factorix_core.sql_validator import SqlSourceConfig, SqlValidationError, validate_sql_source
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.driver_contract import (
    BrowseResult,
    DriverHealth,
    QueryPreviewResult,
    ReadResult,
    TestConnectionResult,
    TestStageResult,
)
from factorix_acquisition.mapping import field_address, field_key
from factorix_acquisition.timeutil import normalize_time, now_iso

__all__ = ["SqlDatabaseDriver", "MAX_PREVIEW_ROWS", "MAX_BROWSE_ROWS", "MAX_RESULT_BYTES"]

MAX_PREVIEW_ROWS = 25
MAX_BROWSE_ROWS = 500
SNAPSHOT_FETCH_ROWS = 2
MAX_RESULT_BYTES = 256 * 1024
MIN_TIMEOUT_MS = 200
MAX_TIMEOUT_MS = 30000

_ENGINE_DIALECT = {"postgresql": "postgres", "mysql": "mysql", "mariadb": "mysql", "sqlserver": "tsql"}
_INT_TYPES = frozenset({"int8", "uint8", "int16", "uint16", "int32", "uint32", "int64", "uint64"})
_FLOAT_TYPES = frozenset({"float32", "float64"})

_PG_TYPES = {
    16: "bool",
    17: "bytea",
    18: "char",
    19: "name",
    20: "int8",
    21: "int2",
    23: "int4",
    25: "text",
    26: "oid",
    114: "json",
    700: "float4",
    701: "float8",
    705: "unknown",
    1042: "bpchar",
    1043: "varchar",
    1082: "date",
    1083: "time",
    1184: "timestamptz",
    1186: "interval",
    1266: "timetz",
    1114: "timestamp",
    1700: "numeric",
    2950: "uuid",
    3802: "jsonb",
}
_MYSQL_TYPES = {
    0: "decimal",
    1: "tinyint",
    2: "smallint",
    3: "int",
    4: "float",
    5: "double",
    6: "null",
    7: "timestamp",
    8: "bigint",
    9: "mediumint",
    10: "date",
    11: "time",
    12: "datetime",
    13: "year",
    14: "date",
    15: "varchar",
    16: "bit",
    245: "json",
    246: "decimal",
    247: "enum",
    248: "set",
    249: "tinyblob",
    250: "mediumblob",
    251: "longblob",
    252: "blob",
    253: "varchar",
    254: "char",
    255: "geometry",
}
_TDS_TYPES = {
    31: "void",
    34: "image",
    35: "text",
    36: "uniqueidentifier",
    37: "varbinary",
    38: "intn",
    39: "varchar",
    40: "date",
    41: "time",
    42: "datetime2",
    43: "datetimeoffset",
    45: "binary",
    47: "char",
    48: "tinyint",
    50: "bit",
    52: "smallint",
    56: "int",
    58: "smalldatetime",
    59: "real",
    60: "money",
    61: "datetime",
    62: "float",
    98: "variant",
    99: "ntext",
    103: "nvarchar",
    104: "bit",
    106: "decimal",
    108: "numeric",
    109: "float",
    110: "money",
    111: "datetime",
    122: "smallmoney",
    127: "bigint",
    165: "varbinary",
    167: "varchar",
    173: "binary",
    175: "char",
    231: "nvarchar",
    239: "nchar",
    240: "udt",
    241: "xml",
    243: "table",
}

_SAFE_ERROR_MESSAGES = {
    "TIMEOUT": "The SQL operation timed out.",
    "NETWORK": "Could not communicate with the database server.",
    "AUTH": "The database rejected the configured credentials.",
    "SECURITY": "The database TLS connection or certificate could not be verified.",
    "SQL_PERMISSION": "The database account is not permitted to run this query.",
    "SQL_DATABASE": "The configured database is not available.",
    "SQL_PARAMETERS": "The query parameters are not compatible with the database.",
    "SQL_QUERY": "The database rejected the SQL query.",
    "PROTOCOL": "The database protocol handshake failed.",
    "CONFIG": "The SQL database configuration is incomplete or invalid.",
}

_T = TypeVar("_T")


class _ValueReject(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(slots=True)
class _QueryResult:
    columns: list[tuple[str, str]]
    rows: list[tuple[Any, ...]]


class _HostnameSSLContext(ssl.SSLContext):
    """An SSLContext that keeps the configured hostname as the TLS identity.

    Connections are always dialed on a policy-verified numeric address (see
    ``assert_allowed``).  asyncpg/asyncmy pass the dialed address as
    ``server_hostname`` to asyncio; redirecting it here to the configured host
    preserves SNI and RFC 6125 hostname validation without DNS rebinding.
    """

    _factorix_hostname: str

    @classmethod
    def build(cls, hostname: str, ca_pem: str | None) -> "_HostnameSSLContext":
        ctx = cls(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        if ca_pem:
            ctx.load_verify_locations(cadata=ca_pem)
        else:
            ctx.load_default_certs(ssl.Purpose.SERVER_AUTH)
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.check_hostname = True
        ctx._factorix_hostname = hostname
        return ctx

    def _identity(self, server_hostname: str | None) -> str:
        del server_hostname
        return self._factorix_hostname

    def wrap_bio(
        self,
        incoming: Any,
        outgoing: Any,
        server_side: bool = False,
        server_hostname: str | None = None,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        if not server_side:
            server_hostname = self._identity(server_hostname)
        return super().wrap_bio(incoming, outgoing, server_side, server_hostname, *args, **kwargs)

    def wrap_socket(
        self,
        sock: socket.socket,
        server_side: bool = False,
        do_handshake_on_connect: bool = True,
        suppress_ragged_eofs: bool = True,
        server_hostname: str | None = None,
        *args: Any,
        **kwargs: Any,
    ) -> ssl.SSLSocket:
        if not server_side:
            server_hostname = self._identity(server_hostname)
        return super().wrap_socket(
            sock,
            server_side,
            do_handshake_on_connect,
            suppress_ragged_eofs,
            server_hostname,
            *args,
            **kwargs,
        )


def _field_id(field: dict[str, Any]) -> str:
    raw = field.get("id")
    if raw not in (None, ""):
        return str(raw)
    return field_key(field)


def _elapsed_ms(started: float) -> float:
    return round((time.monotonic() - started) * 1000.0, 3)


def _system_ca_file() -> str | None:
    paths = ssl.get_default_verify_paths()
    candidates = [
        paths.cafile,
        paths.openssl_cafile,
        "/etc/ssl/certs/ca-certificates.crt",
        "/etc/pki/tls/certs/ca-bundle.crt",
    ]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.R_OK):
            return candidate
    return None


def _escape_like(text: str) -> str:
    return text.replace("!", "!!").replace("%", "!%").replace("_", "!_")


def _decode_text(value: Any, encoding: str = "utf-8") -> str:
    if isinstance(value, bytes):
        return value.decode(encoding)
    return str(value)


def _iso_temporal(value: _dt.datetime | _dt.date | _dt.time) -> str:
    if isinstance(value, _dt.datetime):
        try:
            normalized = normalize_time(value)
            if normalized:
                return normalized
        except (TypeError, ValueError, OverflowError):
            pass
    return value.isoformat()


def _preview_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            return str(value)
        try:
            return float(value)
        except (ValueError, OverflowError):
            return str(value)
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return _iso_temporal(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(value)).decode("ascii")
    if isinstance(value, (dict, list)):
        try:
            return json.loads(json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str))
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def _field_value(raw: Any, native_type: str) -> Any:
    if raw is None:
        return None
    if native_type == "bool":
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, int) and raw in (0, 1):
            return bool(raw)
        if isinstance(raw, Decimal) and raw in (Decimal(0), Decimal(1)):
            return bool(raw)
        raise _ValueReject("TYPE")
    if native_type in _INT_TYPES:
        if isinstance(raw, bool) or not isinstance(raw, (int, Decimal)):
            raise _ValueReject("TYPE")
        if isinstance(raw, Decimal) and (not raw.is_finite() or raw != raw.to_integral_value()):
            raise _ValueReject("TYPE")
        unsigned = native_type.startswith("u")
        bits = int(native_type[4 if unsigned else 3:])
        minimum = 0 if unsigned else -(1 << (bits - 1))
        if raw < minimum or raw >= minimum + (1 << bits):
            raise _ValueReject("OUT_OF_RANGE")
        return int(raw)
    if native_type in _FLOAT_TYPES:
        if isinstance(raw, bool):
            raise _ValueReject("TYPE")
        if isinstance(raw, Decimal):
            if not raw.is_finite():
                raise _ValueReject("NON_FINITE")
            value = float(raw)
        elif isinstance(raw, (int, float)):
            try:
                value = float(raw)
            except OverflowError:
                raise _ValueReject("OUT_OF_RANGE") from None
        else:
            raise _ValueReject("TYPE")
        if not math.isfinite(value):
            raise _ValueReject("NON_FINITE")
        if native_type == "float32" and abs(value) > 3.4028234663852886e38:
            raise _ValueReject("OUT_OF_RANGE")
        return value
    if native_type == "string":
        if isinstance(raw, str):
            return raw
        if isinstance(raw, bool):
            return "true" if raw else "false"
        if isinstance(raw, (int, float, Decimal)):
            return str(raw)
        if isinstance(raw, (_dt.datetime, _dt.date, _dt.time)):
            return _iso_temporal(raw)
        if isinstance(raw, UUID):
            return str(raw)
        if isinstance(raw, (bytes, bytearray, memoryview)):
            return base64.b64encode(bytes(raw)).decode("ascii")
        if isinstance(raw, (dict, list)):
            return json.dumps(raw, ensure_ascii=False, separators=(",", ":"), default=str)
        return str(raw)
    raise _ValueReject("TYPE")


def _encoded_size(value: Any) -> int:
    try:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    except (TypeError, ValueError):
        encoded = str(value).encode("utf-8")
    return len(encoded)


def _column_name(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _validate_columns(columns: list[tuple[str, str]]) -> list[tuple[str, str]]:
    exact: set[str] = set()
    folded: set[str] = set()
    for name, _type_name in columns:
        folded_name = name.casefold()
        if name in exact or folded_name in folded:
            raise ConnectorError(
                "SQL_DUPLICATE_COLUMNS",
                "The query result contains duplicate column labels; use unique aliases.",
            )
        exact.add(name)
        folded.add(folded_name)
    return columns


def _pg_columns(attributes: Any) -> list[tuple[str, str]]:
    columns: list[tuple[str, str]] = []
    for attribute in attributes or ():
        if isinstance(attribute, (tuple, list)) and len(attribute) >= 2:
            name, oid = attribute[0], attribute[1]
            try:
                oid_int = int(oid)
            except (TypeError, ValueError):
                oid_int = -1
            type_name = _PG_TYPES.get(oid_int, f"oid_{oid_int}")
        else:
            name = getattr(attribute, "name", attribute)
            type_obj = getattr(attribute, "type", None)
            type_name = getattr(type_obj, "name", None)
            if not type_name:
                oid = getattr(type_obj, "oid", None)
                try:
                    oid_int = int(oid)
                except (TypeError, ValueError):
                    oid_int = -1
                type_name = _PG_TYPES.get(oid_int, f"oid_{oid_int}")
        columns.append((_column_name(name), str(type_name)))
    return columns


def _mysql_columns(description: Any) -> list[tuple[str, str]]:
    columns: list[tuple[str, str]] = []
    for entry in description or ():
        if not entry:
            continue
        name = _column_name(entry[0])
        raw_code = entry[1] if len(entry) > 1 else None
        try:
            code = int(raw_code)
            type_name = _MYSQL_TYPES.get(code, f"type_{code}")
        except (TypeError, ValueError):
            type_name = "unknown"
        columns.append((name, type_name))
    return columns


def _tds_columns(description: Any) -> list[tuple[str, str]]:
    columns: list[tuple[str, str]] = []
    for entry in description or ():
        if not entry:
            continue
        name = _column_name(entry[0])
        raw_code = entry[1] if len(entry) > 1 else None
        try:
            code = int(raw_code)
            type_name = _TDS_TYPES.get(code, f"type_{code}")
        except (TypeError, ValueError):
            type_name = "unknown"
        columns.append((name, type_name))
    return columns


def _limit_literal(limit: Any) -> int | None:
    if limit is None:
        return None
    expression = getattr(limit, "expression", None)
    if expression is None and hasattr(limit, "args"):
        expression = limit.args.get("expression")
    if isinstance(expression, exp.Literal) and expression.is_number:
        try:
            return int(expression.this)
        except (TypeError, ValueError):
            return None
    return None


def _with_row_cap(statement: exp.Select, cap: int) -> exp.Select:
    query = statement.copy()
    existing = _limit_literal(query.args.get("limit"))
    if existing is not None and 0 <= existing <= cap:
        return query
    capped = query.limit(cap)
    return capped if capped is not None else query


def _bind_statement(
    engine: str,
    statement: exp.Select,
    parameters: dict[str, Any],
    fetch_cap: int,
) -> tuple[str, tuple[Any, ...]]:
    dialect = _ENGINE_DIALECT[engine]
    query = _with_row_cap(statement, fetch_cap)
    token_prefix = f"__fx_param_{secrets.token_hex(8)}_"
    token_names: dict[str, str] = {}
    counter = 0

    def replace_placeholder(node: exp.Expression) -> exp.Expression:
        nonlocal counter
        if isinstance(node, exp.Placeholder):
            name = node.this
            if not isinstance(name, str) or name not in parameters:
                raise ConnectorError("SQL_PARAMETERS", "Named placeholders and supplied parameters must match.")
            token = f"{token_prefix}{counter:04d}"
            counter += 1
            token_names[token] = name
            return exp.Column(this=exp.Identifier(this=token, quoted=False))
        return node

    rewritten = query.transform(replace_placeholder)
    rendered = rewritten.sql(dialect=dialect)
    pattern = re.compile(re.escape(token_prefix) + r"\d{4}")
    matches = list(pattern.finditer(rendered))
    if not matches:
        return rendered, ()
    args = tuple(parameters[token_names[match.group(0)]] for match in matches)
    parts: list[str] = []
    position = 0
    if engine == "postgresql":
        for index, match in enumerate(matches, 1):
            parts.append(rendered[position:match.start()])
            parts.append(f"${index}")
            position = match.end()
        parts.append(rendered[position:])
        return "".join(parts), args
    # asyncmy and pytds use pyformat-style %s placeholders.  Literal percent
    # characters in the SQL are doubled because both libraries apply Python %
    # formatting to the query string while binding arguments.
    for match in matches:
        parts.append(rendered[position:match.start()].replace("%", "%%"))
        parts.append("%s")
        position = match.end()
    parts.append(rendered[position:].replace("%", "%%"))
    return "".join(parts), args


def _extract_exception_codes(exc: BaseException) -> tuple[str | None, int | None, int | None]:
    sqlstate = getattr(exc, "sqlstate", None) or getattr(exc, "pgcode", None)
    if isinstance(sqlstate, int):
        sqlstate = str(sqlstate)
    errno = getattr(exc, "errno", None)
    if errno is None:
        args = getattr(exc, "args", ())
        if args and isinstance(args[0], int) and not isinstance(args[0], bool):
            errno = args[0]
    msg_no = getattr(exc, "msg_no", None) or getattr(exc, "number", None)
    state_text = str(sqlstate) if sqlstate else None
    errno_value = int(errno) if isinstance(errno, int) else None
    msg_value = int(msg_no) if isinstance(msg_no, int) else None
    return state_text, errno_value, msg_value


def _walk_exceptions(exc: BaseException) -> list[BaseException]:
    seen: set[int] = set()
    out: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(out) < 8:
        seen.add(id(current))
        out.append(current)
        cause = getattr(current, "__cause__", None) or getattr(current, "__context__", None)
        current = cause if isinstance(cause, BaseException) and cause is not current else None
    return out


def _translate_error(exc: BaseException, phase: str, engine: str) -> ConnectorError:
    del engine
    if isinstance(exc, ConnectorError):
        return exc
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return ConnectorError("TIMEOUT", _SAFE_ERROR_MESSAGES["TIMEOUT"])
    chain = _walk_exceptions(exc)
    names = {item.__class__.__name__ for item in chain}
    modules = {str(item.__class__.__module__) for item in chain}
    texts = " ".join(str(item).lower() for item in chain if str(item))
    tls_names = any(
        token in name.lower() for name in names for token in ("sslerror", "certificateverify", "certificateerror")
    )
    tls_text = any(
        phrase in texts
        for phrase in (
            "certificate verify failed",
            "certificate does not match",
            "certificate is not valid",
            "self-signed certificate",
            "hostname mismatch",
            "ssl handshake",
            "tls handshake",
        )
    )
    if (
        any(isinstance(item, ssl.SSLError) for item in chain)
        or tls_names
        or any("openssl" in module.lower() for module in modules)
        or tls_text
    ):
        return ConnectorError("SECURITY", _SAFE_ERROR_MESSAGES["SECURITY"])
    if any("timeout" in name.lower() or "querycanceled" in name.lower() for name in names):
        return ConnectorError("TIMEOUT", _SAFE_ERROR_MESSAGES["TIMEOUT"])

    sqlstates: set[str] = set()
    errnos: set[int] = set()
    msg_nos: set[int] = set()
    for item in chain:
        state, errno, msg_no = _extract_exception_codes(item)
        if state:
            sqlstates.add(state)
        if errno is not None:
            errnos.add(errno)
        if msg_no is not None:
            msg_nos.add(msg_no)

    if sqlstates & {"28P01", "28000"} or errnos & {1045, 1698} or msg_nos & {18456, 18486, 18487, 18488, 18452}:
        return ConnectorError("AUTH", _SAFE_ERROR_MESSAGES["AUTH"])
    if any(name in names for name in ("LoginError", "InvalidPasswordError", "InvalidAuthorizationSpecificationError")):
        if msg_nos & {4060}:
            return ConnectorError("SQL_DATABASE", _SAFE_ERROR_MESSAGES["SQL_DATABASE"])
        return ConnectorError("AUTH", _SAFE_ERROR_MESSAGES["AUTH"])
    if sqlstates & {"57014", "55P03"} or errnos & {3024, 1969, 1317, 1205}:
        return ConnectorError("TIMEOUT", _SAFE_ERROR_MESSAGES["TIMEOUT"])
    if "TimeoutError" in names:
        return ConnectorError("TIMEOUT", _SAFE_ERROR_MESSAGES["TIMEOUT"])
    if sqlstates & {"42501"} or errnos & {1044, 1142, 1143} or msg_nos & {229}:
        if errnos & {1044}:
            return ConnectorError("AUTH", _SAFE_ERROR_MESSAGES["AUTH"])
        return ConnectorError("SQL_PERMISSION", _SAFE_ERROR_MESSAGES["SQL_PERMISSION"])
    if sqlstates & {"3D000"} or errnos & {1049} or msg_nos & {4060}:
        return ConnectorError("SQL_DATABASE", _SAFE_ERROR_MESSAGES["SQL_DATABASE"])
    if sqlstates & {"22P02", "42P18", "42P02"} or errnos & {1366, 1264, 1292} or msg_nos & {206, 245, 8114}:
        return ConnectorError("SQL_PARAMETERS", _SAFE_ERROR_MESSAGES["SQL_PARAMETERS"])
    if any(name in names for name in ("DataError", "InvalidTextRepresentationError")) or any(
        "parameter" in name.lower() for name in names
    ):
        return ConnectorError("SQL_PARAMETERS", _SAFE_ERROR_MESSAGES["SQL_PARAMETERS"])
    network_names = (
        "ConnectionDoesNotExistError",
        "ConnectionFailureError",
        "ClosedConnectionError",
        "BrokenPipeError",
        "ConnectionRefusedError",
        "ConnectionResetError",
        "ConnectionAbortedError",
    )
    if any(name in names for name in network_names) or errnos & {2002, 2003, 2005, 2006, 2013, 2055}:
        return ConnectorError("NETWORK", _SAFE_ERROR_MESSAGES["NETWORK"])
    if isinstance(exc, (OSError, ConnectionError)) and phase in {"connect", "query"}:
        return ConnectorError("NETWORK", _SAFE_ERROR_MESSAGES["NETWORK"])
    database_names = (
        "ProgrammingError",
        "SyntaxError",
        "UndefinedTableError",
        "UndefinedColumnError",
        "OperationalError",
        "DatabaseError",
    )
    if any(name in names for name in database_names):
        code = "SQL_QUERY" if phase == "query" else "PROTOCOL"
        return ConnectorError(code, _SAFE_ERROR_MESSAGES[code])
    code = "PROTOCOL" if phase == "connect" else "SQL_QUERY"
    return ConnectorError(code, _SAFE_ERROR_MESSAGES[code])


class SqlDatabaseDriver:
    """Bounded-pool read-only SQL driver implementing the ProtocolDriver surface."""

    can_write = False
    protocol_key = "sql_database"

    def __init__(
        self,
        config: dict[str, Any],
        allowlist: list[AllowedEndpoint],
        credential: str | None = None,
        *,
        ca_pem: str | None = None,
    ) -> None:
        try:
            self.config = SqlDatabaseConfig.model_validate(config)
        except ValueError:
            raise ConnectorError("CONFIG", "Invalid SQL database connection configuration.") from None
        self._allowlist = list(allowlist or [])
        self._credential = None if credential is None else str(credential)
        if isinstance(ca_pem, (bytes, bytearray)):
            ca_pem = bytes(ca_pem).decode("utf-8")
        self._ca_pem = ca_pem if isinstance(ca_pem, str) and ca_pem.strip() else None
        self._engine = self.config.engine
        self._lock = asyncio.Lock()
        self._connected = False
        self._dial_ip: str | None = None
        self._tls_hostname: str | None = None
        self._pg_pool: Any = None
        self._my_pool: Any = None
        self._tds_executor: ThreadPoolExecutor | None = None
        self._tds_idle: list[Any] = []
        self._tds_sem: asyncio.Semaphore | None = None
        self._tds_ca_path: str | None = None
        self._ca_temp_path: str | None = None

    # ------------------------------------------------------------------ address policy and TLS

    async def _resolve_endpoint(self) -> tuple[str, str]:
        cfg = self.config
        try:
            addresses = await asyncio.to_thread(
                assert_allowed,
                cfg.host,
                cfg.port,
                self._allowlist,
                scheme=cfg.engine,
                transport="tcp",
            )
        except NetworkPolicyError as exc:
            raise ConnectorError(exc.code, str(exc)) from None
        except Exception:
            raise ConnectorError("NETWORK", "The database host could not be resolved to a verified address.") from None
        verified: list[str] = []
        for address in addresses:
            try:
                ip = ipaddress.ip_address(address)
            except ValueError:
                continue
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
                ip = ip.ipv4_mapped
            verified.append(str(ip))
        if not verified:
            raise ConnectorError("NETWORK", "The database host did not resolve to a verified numeric address.")
        ipv4 = [address for address in verified if ":" not in address]
        return (ipv4[0] if ipv4 else verified[0]), cfg.host

    def _build_ssl_context(self) -> _HostnameSSLContext | None:
        if self.config.tls_mode == "disable":
            return None
        if self.config.ca_secret_ref and not self._ca_pem:
            raise ConnectorError("CONFIG", "The configured CA certificate is not available to the SQL driver.")
        try:
            return _HostnameSSLContext.build(self._tls_hostname or self.config.host, self._ca_pem)
        except (ssl.SSLError, OSError, ValueError):
            raise ConnectorError("SECURITY", "The configured CA certificate could not be loaded.") from None

    def _sqlserver_cafile(self) -> str | None:
        if self.config.tls_mode == "disable":
            return None
        if self.config.ca_secret_ref and not self._ca_pem:
            raise ConnectorError("CONFIG", "The configured CA certificate is not available to the SQL driver.")
        if self._ca_pem:
            try:
                probe = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                probe.load_verify_locations(cadata=self._ca_pem)
            except (ssl.SSLError, OSError, ValueError):
                raise ConnectorError("SECURITY", "The configured CA certificate could not be loaded.") from None
            if self._tds_ca_path and os.path.isfile(self._tds_ca_path):
                return self._tds_ca_path
            fd, path = tempfile.mkstemp(prefix="fx-sql-ca-", suffix=".pem")
            try:
                try:
                    os.fchmod(fd, 0o600)
                except (AttributeError, OSError):
                    pass
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    fd = -1
                    handle.write(self._ca_pem)
            except BaseException:
                if fd >= 0:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                try:
                    os.unlink(path)
                except OSError:
                    pass
                raise ConnectorError("SECURITY", "The configured CA certificate could not be loaded.") from None
            self._tds_ca_path = path
            self._ca_temp_path = path
            return path
        system_ca = _system_ca_file()
        if not system_ca:
            raise ConnectorError("SECURITY", "No system CA bundle is available for SQL Server TLS verification.")
        return system_ca

    # ------------------------------------------------------------------ lifecycle

    async def _connect_locked(self) -> None:
        cfg = self.config
        dial_ip, tls_hostname = await self._resolve_endpoint()
        self._dial_ip = dial_ip
        self._tls_hostname = tls_hostname
        connect_timeout_s = max(MIN_TIMEOUT_MS / 1000.0, cfg.connect_timeout_ms / 1000.0)
        query_timeout_s = max(MIN_TIMEOUT_MS / 1000.0, cfg.query_timeout_ms / 1000.0)
        if cfg.tls_mode == "verify_full" and cfg.ca_secret_ref and not self._ca_pem:
            raise ConnectorError("CONFIG", "The configured CA certificate is not available to the SQL driver.")

        if self._engine == "postgresql":
            ssl_context = self._build_ssl_context()
            import asyncpg

            async with asyncio.timeout(connect_timeout_s + 0.25):
                pool = await asyncpg.create_pool(
                    host=dial_ip,
                    port=cfg.port,
                    user=cfg.username,
                    password=self._credential,
                    database=cfg.database,
                    ssl=ssl_context if ssl_context is not None else False,
                    timeout=connect_timeout_s,
                    command_timeout=query_timeout_s,
                    min_size=1,
                    max_size=cfg.pool_size,
                    server_settings={"application_name": "factorix-acquisition"},
                )
            self._pg_pool = pool
            self._connected = True
            return

        if self._engine in {"mysql", "mariadb"}:
            ssl_context = self._build_ssl_context()
            import asyncmy

            async with asyncio.timeout(connect_timeout_s + 0.25):
                pool = await asyncmy.create_pool(
                    minsize=1,
                    maxsize=cfg.pool_size,
                    host=dial_ip,
                    port=cfg.port,
                    user=cfg.username,
                    password=self._credential or "",
                    database=cfg.database,
                    charset="utf8mb4",
                    autocommit=False,
                    connect_timeout=connect_timeout_s,
                    ssl=ssl_context,
                    echo=False,
                    pool_recycle=300,
                )
            self._my_pool = pool
            self._connected = True
            return

        logging.getLogger("pytds").setLevel(logging.WARNING)
        cafile = self._sqlserver_cafile()
        self._tds_executor = ThreadPoolExecutor(max_workers=cfg.pool_size, thread_name_prefix="fx-sqlserver")
        self._tds_sem = asyncio.Semaphore(cfg.pool_size)
        conn = await self._tds_open(dial_ip, tls_hostname, cafile, connect_timeout_s)
        self._tds_idle.append(conn)
        self._connected = True

    async def connect(self) -> None:
        async with self._lock:
            if self._connected:
                return
            timeout_s = max(MIN_TIMEOUT_MS / 1000.0, self.config.connect_timeout_ms / 1000.0) + 0.5
            try:
                async with asyncio.timeout(timeout_s):
                    await self._connect_locked()
            except BaseException as exc:
                await self._close_locked()
                if isinstance(exc, ConnectorError):
                    raise
                if isinstance(exc, asyncio.CancelledError):
                    raise
                if isinstance(exc, TimeoutError):
                    raise ConnectorError("TIMEOUT", "Connecting to the database timed out.") from None
                if isinstance(exc, Exception):
                    raise _translate_error(exc, "connect", self._engine) from None
                raise

    async def _close_locked(self) -> None:
        self._connected = False
        pg_pool, self._pg_pool = self._pg_pool, None
        if pg_pool is not None:
            try:
                async with asyncio.timeout(2.0):
                    await pg_pool.close()
            except Exception:
                try:
                    pg_pool.terminate()
                except Exception:
                    pass
        my_pool, self._my_pool = self._my_pool, None
        if my_pool is not None:
            try:
                my_pool.close()
            except Exception:
                pass
            try:
                async with asyncio.timeout(2.0):
                    await my_pool.wait_closed()
            except Exception:
                try:
                    my_pool.terminate()
                except Exception:
                    pass
        idle, self._tds_idle = self._tds_idle, []
        for conn in idle:
            try:
                conn.close()
            except Exception:
                pass
        self._tds_sem = None
        executor, self._tds_executor = self._tds_executor, None
        if executor is not None:
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
        for path in (self._tds_ca_path, self._ca_temp_path):
            if path:
                try:
                    os.unlink(path)
                except OSError:
                    pass
        self._tds_ca_path = None
        self._ca_temp_path = None
        self._dial_ip = None
        self._tls_hostname = None

    async def close(self) -> None:
        async with self._lock:
            await self._close_locked()

    async def health(self) -> DriverHealth:
        return DriverHealth(bool(self._connected))

    # ------------------------------------------------------------------ SQL Server bounded executor/pool

    def _tds_open_sync(self, dial_ip: str, tls_hostname: str, cafile: str | None, timeout_s: float) -> Any:
        import pytds

        family = socket.AF_INET6 if ":" in dial_ip else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.settimeout(timeout_s)
        try:
            target = (dial_ip, self.config.port, 0, 0) if family == socket.AF_INET6 else (dial_ip, self.config.port)
            sock.connect(target)
        except BaseException:
            try:
                sock.close()
            except Exception:
                pass
            raise
        try:
            return pytds.connect(
                dsn=tls_hostname,
                port=self.config.port,
                database=self.config.database,
                user=self.config.username,
                password=self._credential or "",
                login_timeout=timeout_s,
                timeout=max(MIN_TIMEOUT_MS / 1000.0, self.config.query_timeout_ms / 1000.0),
                cafile=cafile,
                validate_host=True,
                sock=sock,
                readonly=True,
                autocommit=False,
                appname="factorix-acquisition",
                disable_connect_retry=True,
            )
        except BaseException:
            try:
                sock.close()
            except Exception:
                pass
            raise

    @staticmethod
    def _consume_future(future: asyncio.Future[Any]) -> None:
        try:
            future.exception()
        except BaseException:
            pass

    @staticmethod
    def _close_late_tds_connection(future: asyncio.Future[Any]) -> None:
        try:
            conn = future.result()
        except BaseException:
            return
        try:
            conn.close()
        except Exception:
            pass

    async def _tds_open(self, dial_ip: str, tls_hostname: str, cafile: str | None, timeout_s: float) -> Any:
        executor = self._tds_executor
        if executor is None:
            raise ConnectorError("NETWORK", _SAFE_ERROR_MESSAGES["NETWORK"])
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(executor, self._tds_open_sync, dial_ip, tls_hostname, cafile, timeout_s)
        try:
            async with asyncio.timeout(timeout_s + 0.25):
                return await asyncio.shield(future)
        except TimeoutError:
            future.add_done_callback(self._close_late_tds_connection)
            raise ConnectorError("TIMEOUT", "Connecting to the database timed out.") from None
        except asyncio.CancelledError:
            future.add_done_callback(self._close_late_tds_connection)
            raise

    async def _acquire_tds(self) -> Any:
        semaphore = self._tds_sem
        if semaphore is None or self._tds_executor is None or not self._connected:
            raise ConnectorError("NETWORK", _SAFE_ERROR_MESSAGES["NETWORK"])
        await semaphore.acquire()
        try:
            if not self._connected or self._tds_executor is None:
                raise ConnectorError("NETWORK", _SAFE_ERROR_MESSAGES["NETWORK"])
            if self._tds_idle:
                return self._tds_idle.pop()
            dial_ip = self._dial_ip
            tls_hostname = self._tls_hostname
            if dial_ip is None or tls_hostname is None:
                raise ConnectorError("NETWORK", _SAFE_ERROR_MESSAGES["NETWORK"])
            cafile = self._sqlserver_cafile()
            timeout_s = max(MIN_TIMEOUT_MS / 1000.0, self.config.connect_timeout_ms / 1000.0)
            return await self._tds_open(dial_ip, tls_hostname, cafile, timeout_s)
        except BaseException:
            semaphore.release()
            raise

    def _release_tds(self, conn: Any) -> None:
        semaphore = self._tds_sem
        if not self._connected or self._tds_executor is None:
            try:
                conn.close()
            except Exception:
                pass
        else:
            self._tds_idle.append(conn)
        if semaphore is not None:
            semaphore.release()

    def _discard_tds(self, conn: Any) -> None:
        try:
            conn.close()
        except Exception:
            pass
        semaphore = self._tds_sem
        if semaphore is not None:
            semaphore.release()

    def _tds_query_sync(self, conn: Any, sql: str, args: tuple[Any, ...], fetch_count: int) -> _QueryResult:
        cursor = conn.cursor()
        try:
            cursor.execute(sql, args if args else None)
            columns = _tds_columns(cursor.description)
            rows = cursor.fetchmany(fetch_count) if fetch_count > 0 else []
            return _QueryResult(columns, [tuple(row) for row in rows])
        finally:
            try:
                cursor.close()
            except Exception:
                pass
            try:
                conn.rollback()
            except Exception:
                pass

    async def _tds_query(
        self, conn: Any, sql: str, args: tuple[Any, ...], timeout_ms: int, fetch_count: int
    ) -> _QueryResult:
        executor = self._tds_executor
        if executor is None:
            raise ConnectorError("NETWORK", _SAFE_ERROR_MESSAGES["NETWORK"])
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(executor, self._tds_query_sync, conn, sql, args, fetch_count)
        try:
            async with asyncio.timeout(max(MIN_TIMEOUT_MS / 1000.0, timeout_ms / 1000.0)):
                return await asyncio.shield(future)
        except TimeoutError:
            future.add_done_callback(self._consume_future)
            try:
                conn.close()
            except Exception:
                pass
            raise ConnectorError("TIMEOUT", "The SQL query timed out.") from None
        except asyncio.CancelledError:
            future.add_done_callback(self._consume_future)
            try:
                conn.close()
            except Exception:
                pass
            raise

    # ------------------------------------------------------------------ engine query execution

    async def _pg_execute(self, sql: str, args: tuple[Any, ...], timeout_ms: int, fetch_count: int) -> _QueryResult:
        pool = self._pg_pool
        if pool is None:
            raise ConnectorError("NETWORK", _SAFE_ERROR_MESSAGES["NETWORK"])
        timeout_s = max(MIN_TIMEOUT_MS / 1000.0, timeout_ms / 1000.0)
        async with pool.acquire() as connection:
            async with connection.transaction(readonly=True):
                await connection.execute(f"SET LOCAL statement_timeout = {int(timeout_ms)}")
                statement = await connection.prepare(sql, timeout=timeout_s)
                columns = _pg_columns(statement.get_attributes())
                if args:
                    rows = await statement.fetch(*args, timeout=timeout_s)
                else:
                    rows = await statement.fetch(timeout=timeout_s)
                return _QueryResult(columns, [tuple(row) for row in rows])

    async def _my_execute(self, sql: str, args: tuple[Any, ...], timeout_ms: int, fetch_count: int) -> _QueryResult:
        pool = self._my_pool
        if pool is None:
            raise ConnectorError("NETWORK", _SAFE_ERROR_MESSAGES["NETWORK"])
        async with pool.acquire() as connection:
            cursor = None
            try:
                setup = await connection.cursor()
                try:
                    if self._engine == "mariadb":
                        await setup.execute(f"SET SESSION max_statement_time = {timeout_ms / 1000.0:.3f}")
                    else:
                        await setup.execute(f"SET SESSION MAX_EXECUTION_TIME = {int(timeout_ms)}")
                    await setup.execute("START TRANSACTION READ ONLY")
                finally:
                    try:
                        await setup.close()
                    except Exception:
                        pass
                cursor = await connection.cursor()
                await cursor.execute(sql, args if args else None)
                columns = _mysql_columns(cursor.description)
                rows = await cursor.fetchmany(fetch_count) if fetch_count > 0 else []
                return _QueryResult(columns, [tuple(row) for row in rows])
            finally:
                if cursor is not None:
                    try:
                        await cursor.close()
                    except Exception:
                        pass
                try:
                    await connection.rollback()
                except Exception:
                    pass

    async def _execute_query(self, sql: str, args: tuple[Any, ...], timeout_ms: int, fetch_count: int) -> _QueryResult:
        await self.connect()
        timeout_s = max(MIN_TIMEOUT_MS / 1000.0, timeout_ms / 1000.0)
        try:
            async with asyncio.timeout(timeout_s + 0.1):
                if self._engine == "postgresql":
                    result = await self._pg_execute(sql, args, timeout_ms, fetch_count)
                elif self._engine in {"mysql", "mariadb"}:
                    result = await self._my_execute(sql, args, timeout_ms, fetch_count)
                else:
                    conn = await self._acquire_tds()
                    healthy = False
                    try:
                        result = await self._tds_query(conn, sql, args, timeout_ms, fetch_count)
                        healthy = True
                    finally:
                        if healthy:
                            self._release_tds(conn)
                        else:
                            self._discard_tds(conn)
        except ConnectorError:
            raise
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            raise ConnectorError("TIMEOUT", "The SQL query timed out.") from None
        except Exception as exc:
            raise _translate_error(exc, "query", self._engine) from None
        columns = _validate_columns(result.columns)
        rows = result.rows[:fetch_count] if fetch_count > 0 else []
        return _QueryResult(columns, rows)

    def _effective_timeout_ms(self, source: SqlSourceConfig | None, timeout_ms: Any = None) -> int:
        values = [int(self.config.query_timeout_ms)]
        if source is not None:
            values.append(int(source.query_timeout_ms))
        if timeout_ms is not None:
            try:
                requested = int(timeout_ms)
            except (TypeError, ValueError):
                requested = 0
            if requested > 0:
                values.append(requested)
        return max(MIN_TIMEOUT_MS, min(MAX_TIMEOUT_MS, min(values)))

    # ------------------------------------------------------------------ validation & mapping

    def _validate_source(self, source_config: dict[str, Any]) -> tuple[SqlSourceConfig, exp.Select]:
        try:
            return validate_sql_source(self._engine, source_config)
        except SqlValidationError as exc:
            raise ConnectorError(exc.code, str(exc)) from None
        except Exception:
            raise ConnectorError("SQL_CONFIG", "Invalid SQL Snapshot configuration.") from None

    # ------------------------------------------------------------------ ProtocolDriver surface

    async def test_connection(self) -> TestConnectionResult:
        started = time.monotonic()
        try:
            await self.connect()
        except ConnectorError as exc:
            elapsed = _elapsed_ms(started)
            code = exc.code
            if code in {"AUTH", "SECURITY"}:
                return TestConnectionResult(
                    (
                        TestStageResult("REACH", "PASSED", elapsed, "Database endpoint reached."),
                        TestStageResult("AUTH", "FAILED", 0.0, str(exc)),
                    ),
                    error_code=code,
                )
            if code in {"PROTOCOL", "SQL_DATABASE", "CONFIG", "SQL_CONFIG"}:
                return TestConnectionResult(
                    (TestStageResult("PROTOCOL", "FAILED", elapsed, str(exc)),),
                    error_code=code,
                )
            return TestConnectionResult(
                (TestStageResult("REACH", "FAILED", elapsed, str(exc)),),
                error_code=code,
            )
        elapsed = _elapsed_ms(started)
        detail = f"SQL {self.config.engine} session established with TLS {self.config.tls_mode}."
        return TestConnectionResult(
            (
                TestStageResult("REACH", "PASSED", elapsed, detail),
                TestStageResult("AUTH", "PASSED", 0.0, "Database session authenticated."),
                TestStageResult("PROTOCOL", "PASSED", 0.0, "Read-only query interface ready."),
            )
        )

    async def read_batch(
        self,
        fields: list[dict[str, Any]],
        *,
        timeout_ms: int,
        job_source_config: dict[str, Any],
    ) -> list[ReadResult]:
        if not fields:
            return []
        source, statement = self._validate_source(job_source_config or {})
        sql, args = _bind_statement(self._engine, statement, source.parameters, SNAPSHOT_FETCH_ROWS)
        effective_timeout = self._effective_timeout_ms(source, timeout_ms)

        results: list[ReadResult | None] = [None] * len(fields)
        plans: list[tuple[int, str, dict[str, Any]]] = []
        for index, field in enumerate(fields):
            field_id = _field_id(field)
            raw_address = field_address(field)
            checked = validate_address_patch(
                "sql_database",
                None,
                raw_address,
                data_type=str(field.get("native_datatype") or ""),
            )
            native_hint = str(
                (checked.address or raw_address).get("native_type") or field.get("native_datatype") or "unknown"
            )
            if not checked.ok:
                results[index] = ReadResult(
                    field_id,
                    None,
                    native_hint,
                    now_iso(),
                    quality="BAD",
                    error_code="ADDRESS",
                )
                continue
            plans.append((index, field_id, checked.address))
        if not plans:
            return [item for item in results if item is not None]

        result = await self._execute_query(sql, args, effective_timeout, SNAPSHOT_FETCH_ROWS)
        if not result.rows:
            return []
        if len(result.rows) > 1:
            raise ConnectorError("SQL_MULTIPLE_ROWS", "The Snapshot query returned more than one row.")
        row = result.rows[0]
        acquired_at = now_iso()
        column_index = {name: idx for idx, (name, _type_name) in enumerate(result.columns)}
        source_time: str | None = None
        if source.timestamp_column is not None:
            timestamp_index = column_index.get(source.timestamp_column)
            if timestamp_index is None:
                raise ConnectorError(
                    "SQL_COLUMN_MISSING",
                    "The configured timestamp column is not present in the query result.",
                )
            if timestamp_index < len(row):
                try:
                    source_time = normalize_time(row[timestamp_index])
                except (TypeError, ValueError, OverflowError, OSError):
                    source_time = None
            if source_time is None:
                raise ConnectorError(
                    "SQL_TIMESTAMP_INVALID",
                    "The timestamp column is empty or invalid. Return a UTC timestamp or select Collector time.",
                )

        mapped_values: dict[str, Any] = {}
        for index, field_id, address in plans:
            native = str(address.get("native_type") or "string").strip().lower()
            nullable = bool(address.get("nullable", True))
            column = str(address.get("column") or "")
            target = column_index.get(column)
            if target is None or target >= len(row):
                results[index] = ReadResult(
                    field_id,
                    None,
                    native,
                    acquired_at,
                    source_time=source_time,
                    quality="BAD",
                    error_code="SQL_COLUMN_MISSING",
                )
                continue
            raw = row[target]
            if raw is None:
                if nullable:
                    results[index] = ReadResult(
                        field_id,
                        None,
                        native,
                        acquired_at,
                        source_time=source_time,
                        quality="GOOD",
                    )
                else:
                    results[index] = ReadResult(
                        field_id,
                        None,
                        native,
                        acquired_at,
                        source_time=source_time,
                        quality="BAD",
                        error_code="NULL_VALUE",
                    )
                mapped_values[field_id] = None
                continue
            try:
                value = _field_value(raw, native)
            except _ValueReject as exc:
                results[index] = ReadResult(
                    field_id,
                    None,
                    native,
                    acquired_at,
                    source_time=source_time,
                    quality="BAD",
                    error_code=exc.code,
                )
                mapped_values[field_id] = None
                continue
            results[index] = ReadResult(
                field_id,
                value,
                native,
                acquired_at,
                source_time=source_time,
                quality="GOOD",
            )
            mapped_values[field_id] = value
        if _encoded_size(mapped_values) > MAX_RESULT_BYTES:
            raise ConnectorError("SQL_RESULT_BYTES", "The SQL query result exceeds the allowed size.")
        return [item for item in results if item is not None]

    async def preview_query(self, source_config: dict[str, Any], limit: int = 10) -> QueryPreviewResult:
        source, statement = self._validate_source(source_config)
        try:
            requested = int(limit)
        except (TypeError, ValueError):
            requested = 10
        row_cap = max(1, min(MAX_PREVIEW_ROWS, requested))
        fetch_cap = row_cap + 1
        sql, args = _bind_statement(self._engine, statement, source.parameters, fetch_cap)
        timeout_ms = self._effective_timeout_ms(source)
        result = await self._execute_query(sql, args, timeout_ms, fetch_cap)
        columns = tuple({"name": name, "type": type_name} for name, type_name in result.columns)
        rows: list[dict[str, Any]] = []
        truncated = len(result.rows) > row_cap
        total_bytes = 0
        for raw_row in result.rows[:row_cap]:
            item: dict[str, Any] = {}
            for index, (name, _type_name) in enumerate(result.columns):
                item[name] = _preview_value(raw_row[index]) if index < len(raw_row) else None
            row_size = _encoded_size(item)
            if total_bytes + row_size > MAX_RESULT_BYTES:
                truncated = True
                break
            total_bytes += row_size
            rows.append(item)
        return QueryPreviewResult(columns=columns, rows=tuple(rows), truncated=truncated)

    async def browse(self, prefix: str | None = None, limit: int = 100) -> BrowseResult:
        try:
            requested = int(limit)
        except (TypeError, ValueError):
            requested = 100
        row_limit = max(1, min(MAX_BROWSE_ROWS, requested))
        raw_prefix = "" if prefix is None else str(prefix).strip()
        if len(raw_prefix) > 128:
            raise ConnectorError("CONFIG", "The browse filter is too long.")
        pattern = _escape_like(raw_prefix.lower()) + "%"
        schema_name = self.config.schema_name
        fetch_cap = row_limit + 1
        if self._engine == "postgresql":
            args: list[Any] = []
            if schema_name is None:
                schema_clause = "c.table_schema NOT IN ('pg_catalog', 'information_schema')"
            else:
                args.append(schema_name)
                schema_clause = f"c.table_schema = ${len(args)}"
            args.append(pattern)
            pattern_param = f"${len(args)}"
            args.append(fetch_cap)
            limit_param = f"${len(args)}"
            concat_expr = "LOWER(CONCAT(c.table_schema, '.', c.table_name, '.', c.column_name))"
            sql = (
                "SELECT c.table_schema, c.table_name, c.column_name, c.data_type "
                "FROM information_schema.columns AS c "
                f"WHERE {schema_clause} "
                f"AND {concat_expr} LIKE {pattern_param} ESCAPE '!' "
                "ORDER BY c.table_schema, c.table_name, c.ordinal_position "
                f"LIMIT {limit_param}"
            )
        elif self._engine in {"mysql", "mariadb"}:
            args = []
            if schema_name is None:
                schema_clause = "c.table_schema = DATABASE()"
            else:
                args.append(schema_name)
                schema_clause = "c.table_schema = %s"
            args.extend([pattern, fetch_cap])
            sql = (
                "SELECT c.table_schema, c.table_name, c.column_name, c.data_type "
                "FROM information_schema.columns AS c "
                f"WHERE {schema_clause} "
                "AND LOWER(CONCAT(c.table_schema, '.', c.table_name, '.', c.column_name)) LIKE %s ESCAPE '!' "
                "ORDER BY c.table_schema, c.table_name, c.ordinal_position "
                "LIMIT %s"
            )
        else:
            args = []
            schema_clause = "'dbo'" if schema_name is None else "%s"
            if schema_name is not None:
                args.append(schema_name)
            args.extend([pattern, fetch_cap])
            sql = (
                "SELECT c.TABLE_SCHEMA, c.TABLE_NAME, c.COLUMN_NAME, c.DATA_TYPE "
                "FROM INFORMATION_SCHEMA.COLUMNS AS c "
                f"WHERE c.TABLE_SCHEMA = {schema_clause} "
                "AND LOWER(CONCAT(c.TABLE_SCHEMA, '.', c.TABLE_NAME, '.', c.COLUMN_NAME)) LIKE %s ESCAPE '!' "
                "ORDER BY c.TABLE_SCHEMA, c.TABLE_NAME, c.ORDINAL_POSITION "
                "OFFSET 0 ROWS FETCH NEXT %s ROWS ONLY"
            )
        result = await self._execute_query(sql, tuple(args), self._effective_timeout_ms(None), fetch_cap)
        items: list[dict[str, Any]] = []
        for row in result.rows[:row_limit]:
            if len(row) < 4:
                raise ConnectorError("SQL_QUERY", _SAFE_ERROR_MESSAGES["SQL_QUERY"])
            schema_text = _column_name(row[0]) if row[0] is not None else ""
            table_text = _column_name(row[1]) if row[1] is not None else ""
            column_text = _column_name(row[2]) if row[2] is not None else ""
            data_type = _column_name(row[3]) if row[3] is not None else ""
            items.append(
                {
                    "kind": "column",
                    "schema": schema_text,
                    "table": table_text,
                    "column": column_text,
                    "name": f"{schema_text}.{table_text}.{column_text}",
                    "data_type": data_type,
                }
            )
        return BrowseResult(items=tuple(items), truncated=len(result.rows) > row_limit)
