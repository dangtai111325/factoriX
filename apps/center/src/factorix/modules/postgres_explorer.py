"""PostgreSQL Explorer: Strict Read-Only Metadata & Preview Provider.

Provides:
- Schema discovery (allowlisted, non-system).
- Tables and views catalog with column counts and row count estimates.
- Detailed column definitions, primary keys, and indexes.
- Real foreign key relationships (from pg_constraint) vs inferred relationships.
- Sanitized data preview with secret/password/token masking.

Zero write operations: the explorer never accepts SQL text. Every statement is a SELECT generated
here from identifiers validated against the catalog and is refused for credential/session/audit
tables (P1-14). Enforcement (B-14 / OP-19), in this order, once per request transaction:

1. ``SET TRANSACTION READ ONLY`` before the first explorer statement, so PostgreSQL itself rejects any
   INSERT / UPDATE / DELETE / DDL (``25006 read_only_sql_transaction``) even if a statement were ever built
   wrongly. (Switching a transaction to read-only is allowed at any point; the request's earlier auth
   bookkeeping is unaffected.)
2. ``SET LOCAL ROLE factorix_explorer_ro`` (migration ``0015_explorer_ro_role``,
   ``factorix.platform.pg_explorer_role``): the role has ``SELECT`` on the non-sensitive tables only, so a
   sensitive or not-granted table is refused by PostgreSQL (``42501``, answered 403) even if the 403 list
   check below were bypassed, and it has no write privilege at all. In the legacy profile where the role
   could not be provisioned (database user without ``CREATEROLE``) the explorer keeps step 1 alone and
   ``GET /storage/pg/status`` reports ``privilege_isolation: false``. In the managed/protected profile
   (``FACTORIX_SECURITY_PROFILE=managed``) a missing/unusable role fails closed with 503
   ``EXPLORER_ROLE_REQUIRED``; it never falls back to the application role/session.
3. A statement allowlist: only ``SELECT`` / ``WITH`` text without ``;`` reaches the driver.
4. ``SET LOCAL statement_timeout`` for previews and exact counts.
5. ``SENSITIVE_TABLES`` (403 before any data is read) and tenant scoping.
"""

from __future__ import annotations

import os
import re
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from factorix.modules.common import execute, fetch_all, fetch_one
from factorix.platform.errors import AppError
from factorix.platform.pg_explorer_role import EXPLORER_ROLE, ROLE_USABLE_SQL, SENSITIVE_TABLES

# Schemas to ignore
SYSTEM_SCHEMAS = frozenset({
    "pg_catalog",
    "information_schema",
    "pg_toast",
    "pg_temp_1",
    "pg_toast_temp_1",
})

# Tables blocked entirely (hidden, 403): ``SENSITIVE_TABLES`` (imported above), defined next to the read-only role
# that is never granted them, so the 403 list and the PostgreSQL grants come from one list.
PREVIEW_TIMEOUT_MS = 5000
COUNT_TIMEOUT_MS = 10000

_READ_STATEMENT = re.compile(r"^\s*(SELECT|WITH)\b", re.IGNORECASE)
_RO_FLAG = "fx_pg_explorer_read_only"
_ROLE_FLAG = "fx_pg_explorer_role"
_STRICT_FLAG = "fx_pg_explorer_requires_role"
INSUFFICIENT_PRIVILEGE = "42501"


def assert_read_statement(sql: str) -> None:
    """Allowlist: one SELECT / WITH statement (no statement separator)."""
    if not _READ_STATEMENT.match(sql or "") or ";" in sql:
        raise AppError(500, "EXPLORER_STATEMENT_REFUSED", "The explorer only runs single SELECT statements.")


def _strict_profile() -> bool:
    """Whether the managed/protected profile requires the dedicated read-only role (fail closed)."""
    try:
        from factorix.platform.settings import get_settings

        profile = get_settings().security_profile
    except Exception:  # noqa: BLE001 - if the profile cannot be resolved, fail closed
        profile = os.environ.get("FACTORIX_SECURITY_PROFILE", "legacy").strip().lower()
    return str(profile).strip().lower() == "managed"


def _role_required_error() -> AppError:
    return AppError(
        503,
        "EXPLORER_ROLE_REQUIRED",
        f"Managed PostgreSQL explorer requires the dedicated read-only role {EXPLORER_ROLE}; "
        "refusing to run under the application role.",
    )


async def enter_read_only(session: AsyncSession, *, strict: bool | None = None) -> bool:
    """Once per request transaction: ``SET TRANSACTION READ ONLY``, then ``SET LOCAL ROLE factorix_explorer_ro``
    when the login may use it. Returns whether the privilege isolation (the role) is in force.

    ``strict`` (or the managed security profile) fails closed when the dedicated role is unavailable
    instead of running explorer queries under the application role.
    """
    info = getattr(session, "info", None)
    if strict is None:
        if isinstance(info, dict) and _STRICT_FLAG in info:
            strict = bool(info[_STRICT_FLAG])
        else:
            strict = _strict_profile()
    if isinstance(info, dict) and info.get(_RO_FLAG):
        isolated = bool(info.get(_ROLE_FLAG))
        if strict and not isolated:
            raise _role_required_error()
        return isolated
    await execute(session, "SET TRANSACTION READ ONLY", {})
    row = await fetch_one(session, ROLE_USABLE_SQL, {"role": EXPLORER_ROLE})
    isolated = bool(row and row.get("usable"))
    if isolated:
        await execute(session, f"SET LOCAL ROLE {EXPLORER_ROLE}", {})
    if isinstance(info, dict):
        info[_RO_FLAG] = True
        info[_ROLE_FLAG] = isolated
    if strict and not isolated:
        raise _role_required_error()
    return isolated


def _sqlstate(exc: BaseException) -> str | None:
    """SQLSTATE of a driver error, whether wrapped by SQLAlchemy (``.orig``) and its asyncpg adapter or not."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        code = getattr(cur, "sqlstate", None) or getattr(cur, "pgcode", None)
        if isinstance(code, str) and code:
            return code
        cur = getattr(cur, "orig", None) or cur.__cause__
    return None


def _privilege_denied(exc: BaseException) -> AppError | None:
    if _sqlstate(exc) != INSUFFICIENT_PRIVILEGE:
        return None
    return AppError(
        403,
        "EXPLORER_NOT_GRANTED",
        f"PostgreSQL refused this read: the table is not granted to the explorer's read-only role {EXPLORER_ROLE}.",
    )


async def _ro_fetch_all(session: AsyncSession, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    await enter_read_only(session)
    assert_read_statement(sql)
    try:
        return await fetch_all(session, sql, params)
    except Exception as exc:
        denied = _privilege_denied(exc)
        if denied is not None:
            raise denied from exc
        raise


async def _ro_fetch_one(session: AsyncSession, sql: str, params: dict[str, Any]) -> dict[str, Any] | None:
    await enter_read_only(session)
    assert_read_statement(sql)
    try:
        return await fetch_one(session, sql, params)
    except Exception as exc:
        denied = _privilege_denied(exc)
        if denied is not None:
            raise denied from exc
        raise


def _assert_not_sensitive(table: str, action: str) -> None:
    if table.lower() in SENSITIVE_TABLES:
        raise AppError(403, "ACCESS_DENIED", f"Table '{table}' cannot be {action}.")

# Columns whose values MUST be masked in data preview
SENSITIVE_COLUMN_PATTERNS = re.compile(
    r"(password|passwd|secret|token|hash|credential|auth_token|salt|private_key)",
    re.IGNORECASE,
)


def _mask_nested_secrets(obj: Any) -> Any:
    """Recursively mask sensitive keys in nested dictionaries and lists."""
    if isinstance(obj, dict):
        masked: dict[str, Any] = {}
        for k, v in obj.items():
            if SENSITIVE_COLUMN_PATTERNS.search(str(k)):
                masked[k] = "********" if v is not None else None
            else:
                masked[k] = _mask_nested_secrets(v)
        return masked
    elif isinstance(obj, list):
        return [_mask_nested_secrets(item) for item in obj]
    return obj

_IDENT_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,62}$")


def _validate_ident(name: str, kind: str = "identifier") -> str:
    if not isinstance(name, str) or not _IDENT_RE.fullmatch(name):
        raise AppError(400, "INVALID_IDENTIFIER", f"Invalid {kind}: {name!r}")
    return name


class PostgresExplorerService:
    """Read-only introspection and data preview for PostgreSQL."""

    def __init__(self, *, strict: bool | None = None) -> None:
        self.strict = strict

    def _bind_session(self, session: AsyncSession) -> None:
        info = getattr(session, "info", None)
        if isinstance(info, dict) and self.strict is not None:
            info[_STRICT_FLAG] = bool(self.strict)

    async def status(self, session: AsyncSession) -> dict[str, Any]:
        """How the explorer is confined (legacy reports a missing role; managed fails closed)."""
        self._bind_session(session)
        isolated = await enter_read_only(session)
        return {
            "read_only_transaction": True,
            "privilege_isolation": isolated,
            "role": EXPLORER_ROLE if isolated else None,
            "detail": (
                f"Queries run as the read-only role {EXPLORER_ROLE} (SELECT on non-sensitive tables only) "
                "inside a read-only transaction."
                if isolated
                else f"The read-only role {EXPLORER_ROLE} is not available to the application database user "
                "(it needs CREATEROLE to provision it); queries run in a read-only transaction under the "
                "application role, and sensitive tables are refused by the explorer."
            ),
        }

    async def list_schemas(self, session: AsyncSession) -> list[dict[str, Any]]:
        """Return non-system schemas."""
        self._bind_session(session)
        rows = await _ro_fetch_all(
            session,
            """
            SELECT schema_name
            FROM information_schema.schemata
            WHERE schema_name NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
              AND schema_name NOT LIKE 'pg_temp_%'
              AND schema_name NOT LIKE 'pg_toast_temp_%'
            ORDER BY schema_name
            """,
            {},
        )
        counts = await _ro_fetch_all(
            session,
            """
            SELECT table_schema, COUNT(*) FILTER (WHERE table_type = 'BASE TABLE') AS tables,
                   COUNT(*) FILTER (WHERE table_type = 'VIEW') AS views
            FROM information_schema.tables GROUP BY table_schema
            """,
            {},
        )
        by_schema = {str(c["table_schema"]): c for c in counts}
        return [
            {
                "name": str(r["schema_name"]),
                "schema_name": str(r["schema_name"]),
                "table_count": int((by_schema.get(str(r["schema_name"])) or {}).get("tables") or 0),
                "view_count": int((by_schema.get(str(r["schema_name"])) or {}).get("views") or 0),
            }
            for r in rows
        ]

    async def list_tables(
        self,
        session: AsyncSession,
        schema: str = "public",
    ) -> list[dict[str, Any]]:
        """Return tables and views in the schema with row estimates."""
        self._bind_session(session)
        _validate_ident(schema, "schema name")
        rows = await _ro_fetch_all(
            session,
            """
            SELECT
                t.table_name,
                t.table_type,
                c.reltuples::bigint AS estimated_rows,
                (
                    SELECT count(*)
                    FROM information_schema.columns col
                    WHERE col.table_schema = t.table_schema
                      AND col.table_name = t.table_name
                ) AS column_count
            FROM information_schema.tables t
            LEFT JOIN pg_namespace n ON n.nspname = t.table_schema
            LEFT JOIN pg_class c ON c.relname = t.table_name AND c.relnamespace = n.oid
            WHERE t.table_schema = :schema
            ORDER BY t.table_name
            """,
            {"schema": schema},
        )
        return [
            {
                "schema": schema,
                "schema_name": schema,
                "name": str(r["table_name"]),
                "table_name": str(r["table_name"]),
                "type": "VIEW" if "VIEW" in str(r["table_type"]).upper() else "BASE TABLE",
                "table_type": "VIEW" if "VIEW" in str(r["table_type"]).upper() else "TABLE",
                # reltuples is -1 until the table is analyzed: report "unknown", not 0 (R1-35)
                "estimated_rows": int(r["estimated_rows"]) if r["estimated_rows"] is not None and int(r["estimated_rows"]) >= 0 else None,
                "row_count_estimate": int(r["estimated_rows"]) if r["estimated_rows"] is not None and int(r["estimated_rows"]) >= 0 else None,
                "column_count": int(r["column_count"] or 0),
            }
            for r in rows
            if str(r["table_name"]) not in SENSITIVE_TABLES
        ]

    async def get_table_details(
        self,
        session: AsyncSession,
        table: str,
        schema: str = "public",
    ) -> dict[str, Any] | None:
        """Return columns, primary keys, and indexes for a table."""
        self._bind_session(session)
        _validate_ident(schema, "schema name")
        _validate_ident(table, "table name")
        _assert_not_sensitive(table, "inspected")

        # 1. Columns
        col_rows = await _ro_fetch_all(
            session,
            """
            SELECT
                column_name,
                data_type,
                is_nullable,
                column_default,
                character_maximum_length,
                ordinal_position
            FROM information_schema.columns
            WHERE table_schema = :schema AND table_name = :table
            ORDER BY ordinal_position
            """,
            {"schema": schema, "table": table},
        )
        if not col_rows:
            return None

        # 2. Primary key & foreign key columns
        pk_rows = await _ro_fetch_all(
            session,
            """
            SELECT kcu.column_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name = kcu.constraint_name
             AND tc.table_schema = kcu.table_schema
            WHERE tc.constraint_type = 'PRIMARY KEY'
              AND tc.table_schema = :schema
              AND tc.table_name = :table
            """,
            {"schema": schema, "table": table},
        )
        pk_cols = {str(r["column_name"]) for r in pk_rows}

        fk_rows = await _ro_fetch_all(
            session,
            """
            SELECT
                src_att.attname AS column_name,
                tgt_cls.relname AS foreign_table,
                tgt_att.attname AS foreign_column
            FROM pg_constraint con
            JOIN pg_namespace nsp ON nsp.oid = con.connamespace
            JOIN pg_class src_cls ON src_cls.oid = con.conrelid
            JOIN pg_class tgt_cls ON tgt_cls.oid = con.confrelid
            JOIN pg_attribute src_att ON src_att.attrelid = con.conrelid
                                      AND src_att.attnum = ANY(con.conkey)
            JOIN pg_attribute tgt_att ON tgt_att.attrelid = con.confrelid
                                      AND tgt_att.attnum = ANY(con.confkey)
            WHERE con.contype = 'f'
              AND nsp.nspname = :schema
              AND src_cls.relname = :table
            """,
            {"schema": schema, "table": table},
        )
        fk_map: dict[str, tuple[str, str]] = {}
        for r in fk_rows:
            ft = str(r["foreign_table"])
            if ft.lower() in SENSITIVE_TABLES:
                continue
            fk_map[str(r["column_name"])] = (ft, str(r["foreign_column"]))

        columns = []
        for r in col_rows:
            cname = str(r["column_name"])
            fk = fk_map.get(cname)
            columns.append({
                "name": cname,
                "column_name": cname,
                "data_type": str(r["data_type"]),
                "is_nullable": str(r["is_nullable"]).upper() == "YES",
                "default": str(r["column_default"]) if r.get("column_default") else None,
                "column_default": str(r["column_default"]) if r.get("column_default") else None,
                "max_length": r.get("character_maximum_length"),
                "is_primary_key": cname in pk_cols,
                "is_foreign_key": fk is not None,
                "foreign_table": fk[0] if fk else None,
                "foreign_column": fk[1] if fk else None,
                "is_sensitive": bool(SENSITIVE_COLUMN_PATTERNS.search(cname)),
            })

        # 3. Indexes (ordered key columns via unnest WITH ORDINALITY)
        idx_rows = await _ro_fetch_all(
            session,
            """
            SELECT
                i.relname AS index_name,
                ix.indisunique AS is_unique,
                ix.indisprimary AS is_primary,
                pg_get_indexdef(ix.indexrelid) AS index_definition,
                ARRAY(
                    SELECT a.attname
                    FROM unnest(ix.indkey) WITH ORDINALITY AS k(attnum, ord)
                    JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
                    WHERE k.attnum > 0
                    ORDER BY k.ord
                ) AS index_columns
            FROM pg_class t
            JOIN pg_namespace n ON n.oid = t.relnamespace
            JOIN pg_index ix ON t.oid = ix.indrelid
            JOIN pg_class i ON i.oid = ix.indexrelid
            WHERE n.nspname = :schema AND t.relname = :table
            ORDER BY i.relname
            """,
            {"schema": schema, "table": table},
        )
        indexes = []
        for r in idx_rows:
            raw_cols = r.get("index_columns")
            cols = [str(c) for c in raw_cols] if isinstance(raw_cols, (list, tuple)) else []
            defn = str(r["index_definition"])
            if not cols and "(" in defn and defn.endswith(")"):
                inner = defn[defn.rfind("(") + 1 : -1]
                cols = [c.strip() for c in inner.split(",") if c.strip()]
            indexes.append({
                "name": str(r["index_name"]),
                "index_name": str(r["index_name"]),
                "is_unique": bool(r["is_unique"]),
                "is_primary": bool(r["is_primary"]),
                "definition": defn,
                "columns": cols,
            })

        return {
            "schema": schema,
            "schema_name": schema,
            "name": table,
            "table_name": table,
            "columns": columns,
            "relationships": [],
            "indexes": indexes,
            "primary_key": sorted(pk_cols),
        }

    async def list_relationships(
        self,
        session: AsyncSession,
        schema: str = "public",
    ) -> list[dict[str, Any]]:
        """Return real FK constraints and inferred foreign keys."""
        self._bind_session(session)
        _validate_ident(schema, "schema name")

        # 1. Real FK constraints from pg_constraint
        real_fk_rows = await _ro_fetch_all(
            session,
            """
            SELECT
                con.conname AS constraint_name,
                src_cls.relname AS from_table,
                src_att.attname AS from_column,
                tgt_cls.relname AS to_table,
                tgt_att.attname AS to_column
            FROM pg_constraint con
            JOIN pg_namespace nsp ON nsp.oid = con.connamespace
            JOIN pg_class src_cls ON src_cls.oid = con.conrelid
            JOIN pg_class tgt_cls ON tgt_cls.oid = con.confrelid
            JOIN pg_attribute src_att ON src_att.attrelid = con.conrelid
                                      AND src_att.attnum = ANY(con.conkey)
            JOIN pg_attribute tgt_att ON tgt_att.attrelid = con.confrelid
                                      AND tgt_att.attnum = ANY(con.confkey)
            WHERE con.contype = 'f' AND nsp.nspname = :schema
            ORDER BY src_cls.relname, con.conname
            """,
            {"schema": schema},
        )

        relationships = []
        real_pairs = set()
        for r in real_fk_rows:
            from_t = str(r["from_table"])
            from_c = str(r["from_column"])
            to_t = str(r["to_table"])
            to_c = str(r["to_column"])
            if from_t.lower() in SENSITIVE_TABLES or to_t.lower() in SENSITIVE_TABLES:
                continue
            real_pairs.add((from_t, from_c, to_t))
            relationships.append({
                "constraint_name": str(r["constraint_name"]),
                "from_table": from_t,
                "from_column": from_c,
                "to_table": to_t,
                "to_column": to_c,
                "source_table": from_t,
                "source_column": from_c,
                "target_table": to_t,
                "target_column": to_c,
                "inferred": False,
                "is_inferred": False,
                "kind": "FOREIGN_KEY",
            })

        # 2. Inferred relationships (naming convention: e.g. <entity>_id -> <entity>s.id)
        cols_rows = await _ro_fetch_all(
            session,
            """
            SELECT table_name, column_name
            FROM information_schema.columns
            WHERE table_schema = :schema AND column_name LIKE '%_id'
            ORDER BY table_name, column_name
            """,
            {"schema": schema},
        )
        all_tables_rows = await _ro_fetch_all(
            session,
            "SELECT table_name FROM information_schema.tables WHERE table_schema = :schema",
            {"schema": schema},
        )
        existing_tables = {
            str(r["table_name"]) for r in all_tables_rows if str(r["table_name"]).lower() not in SENSITIVE_TABLES
        }

        for c in cols_rows:
            tname = str(c["table_name"])
            if tname.lower() in SENSITIVE_TABLES:
                continue
            cname = str(c["column_name"])
            prefix = cname[:-3]  # strip '_id'
            # candidate target table: prefix or prefix + 's' (e.g. tenant -> tenants, resource -> resources)
            candidates = [prefix, f"{prefix}s", f"{prefix}es"]
            target = next((cand for cand in candidates if cand in existing_tables and cand != tname), None)
            if target and (tname, cname, target) not in real_pairs:
                relationships.append({
                    "constraint_name": f"inferred_{tname}_{cname}",
                    "from_table": tname,
                    "from_column": cname,
                    "to_table": target,
                    "to_column": "id",
                    "source_table": tname,
                    "source_column": cname,
                    "target_table": target,
                    "target_column": "id",
                    "inferred": True,
                    "is_inferred": True,
                    "kind": "INFERRED_FK",
                })

        return relationships

    async def preview_data(
        self,
        session: AsyncSession,
        table: str,
        schema: str = "public",
        limit: int = 50,
        offset: int = 0,
        tenant_id: UUID | str | None = None,
    ) -> dict[str, Any]:
        """Read paginated rows from table with sensitive values masked and tenant filtering."""
        self._bind_session(session)
        _validate_ident(schema, "schema name")
        _validate_ident(table, "table name")

        _assert_not_sensitive(table, "previewed")

        # Get column list first
        col_rows = await _ro_fetch_all(
            session,
            """
            SELECT column_name, data_type
            FROM information_schema.columns
            WHERE table_schema = :schema AND table_name = :table
            ORDER BY ordinal_position
            """,
            {"schema": schema, "table": table},
        )
        if not col_rows:
            raise AppError(404, "NOT_FOUND", f"Table '{schema}.{table}' not found.")

        column_names = [str(r["column_name"]) for r in col_rows]
        safe_limit = min(max(1, int(limit)), 200)
        safe_offset = max(0, int(offset))

        # Enforce tenant isolation if the table contains a tenant_id column
        params: dict[str, Any] = {}
        where_clause = ""
        if "tenant_id" in column_names:
            if tenant_id:
                where_clause = ' WHERE "tenant_id" = CAST(:tenant_id AS uuid)'
                params["tenant_id"] = str(tenant_id)
            else:
                raise AppError(403, "TENANT_REQUIRED", f"Table '{table}' requires tenant context to preview.")

        # Build SELECT with quoted columns
        quoted_cols = ", ".join(f'"{c}"' for c in column_names)
        sql = f'SELECT {quoted_cols} FROM "{schema}"."{table}"{where_clause} LIMIT {safe_limit} OFFSET {safe_offset}'

        await enter_read_only(session)
        await execute(session, f"SET LOCAL statement_timeout = {int(PREVIEW_TIMEOUT_MS)}", {})
        rows = await _ro_fetch_all(session, sql, params)
        json_cols = {str(r["column_name"]) for r in col_rows if str(r.get("data_type") or "").lower() in ("json", "jsonb")}

        # Mask sensitive columns and nested secrets in JSON
        masked_rows = []
        for r in rows:
            row_dict: dict[str, Any] = {}
            for col in column_names:
                val = r.get(col)
                if col in json_cols and isinstance(val, str):
                    import json as _json

                    try:
                        val = _json.loads(val)
                    except ValueError:
                        pass
                if SENSITIVE_COLUMN_PATTERNS.search(col):
                    row_dict[col] = "********" if val is not None else None
                elif isinstance(val, (dict, list)):
                    row_dict[col] = _mask_nested_secrets(val)
                elif isinstance(val, (bytes, bytearray)):
                    row_dict[col] = f"<binary {len(val)} bytes>"
                elif hasattr(val, "isoformat"):
                    row_dict[col] = val.isoformat()
                elif isinstance(val, UUID):
                    row_dict[col] = str(val)
                else:
                    row_dict[col] = val
            masked_rows.append(row_dict)

        # Total rows count / estimate with tenant scope applied
        count_row = await _ro_fetch_one(
            session,
            f'SELECT count(*) AS total FROM "{schema}"."{table}"{where_clause}',
            params,
        )
        total = int(count_row["total"]) if count_row else len(masked_rows)

        return {
            "schema": schema,
            "table": table,
            "columns": column_names,
            "rows": masked_rows,
            "total": total,
            "limit": safe_limit,
            "offset": safe_offset,
        }

    async def count_rows(
        self,
        session: AsyncSession,
        table: str,
        schema: str = "public",
        tenant_id: UUID | str | None = None,
    ) -> dict[str, Any]:
        """"Count exactly" (R1-35): ``count(*)`` under ``COUNT_TIMEOUT_MS``, tenant-scoped like the preview.

        For tables whose estimate is "unknown, never analyzed" (``reltuples = -1``). A count that does not
        finish in time answers 504 ``COUNT_TIMEOUT`` (PostgreSQL cancels the statement).
        """
        self._bind_session(session)
        _validate_ident(schema, "schema name")
        _validate_ident(table, "table name")
        _assert_not_sensitive(table, "counted")
        col_rows = await _ro_fetch_all(
            session,
            "SELECT column_name FROM information_schema.columns WHERE table_schema = :schema AND table_name = :table",
            {"schema": schema, "table": table},
        )
        if not col_rows:
            raise AppError(404, "NOT_FOUND", f"Table '{schema}.{table}' not found.")
        params: dict[str, Any] = {}
        where_clause = ""
        if "tenant_id" in {str(r["column_name"]) for r in col_rows}:
            if not tenant_id:
                raise AppError(403, "TENANT_REQUIRED", f"Table '{table}' requires tenant context to count.")
            where_clause = ' WHERE "tenant_id" = CAST(:tenant_id AS uuid)'
            params["tenant_id"] = str(tenant_id)
        await enter_read_only(session)
        await execute(session, f"SET LOCAL statement_timeout = {int(COUNT_TIMEOUT_MS)}", {})
        try:
            row = await _ro_fetch_one(session, f'SELECT count(*) AS total FROM "{schema}"."{table}"{where_clause}', params)
        except Exception as exc:  # noqa: BLE001 - asyncpg QueryCanceledError arrives wrapped by SQLAlchemy
            if "statement timeout" in str(exc).lower() or "QueryCanceled" in type(getattr(exc, "orig", exc)).__name__:
                raise AppError(
                    504, "COUNT_TIMEOUT",
                    f"Counting '{schema}.{table}' took longer than {COUNT_TIMEOUT_MS // 1000} s; try again later.",
                    retryable=True,
                ) from exc
            raise
        return {
            "schema": schema,
            "table": table,
            "exact_rows": int(row["total"]) if row else 0,
            "tenant_scoped": bool(where_clause),
            "timeout_ms": COUNT_TIMEOUT_MS,
        }
