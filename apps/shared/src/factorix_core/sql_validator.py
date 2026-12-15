"""Validate the query contract for an external, read-only database source."""

from __future__ import annotations

import math
import re
from typing import Literal

import sqlglot
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlglot import exp
from sqlglot.errors import SqlglotError

DIALECTS = {"postgresql": "postgres", "mysql": "mysql", "mariadb": "mysql", "sqlserver": "tsql"}
_NAMES = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
_FORBIDDEN = {
    "alter", "command", "copy", "create", "delete", "drop", "execute", "grant", "insert", "into", "load_data",
    "lock", "merge", "parameter", "pragma", "revoke", "set", "transaction", "truncate_table", "update", "use",
    "hint", "queryoption", "sessionparameter", "varmap", "formatproperty", "directory", "lateral", "table_sample",
    "nextvaluefor", "assignment", "propertyeq",
}
_SAFE_FUNCTIONS = {
    "ABS", "AVG", "CAST", "CEIL", "COALESCE", "COUNT", "FLOOR", "LOWER", "MAX", "MIN", "NULLIF", "ROUND",
    "SUBSTRING", "SUM", "TRIM", "UPPER", "CURRENT_DATE", "CURRENT_TIMESTAMP", "LENGTH", "CHAR_LENGTH", "DATE_TRUNC", "IF",
}


class SqlValidationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class SqlSourceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["sql_query"] = "sql_query"
    mode: Literal["SNAPSHOT"] = "SNAPSHOT"
    query: str = Field(min_length=1, max_length=16384)
    parameters: dict[str, str | int | float | bool | None] = Field(default_factory=dict, max_length=64)
    timestamp_column: str | None = Field(default=None, max_length=128)
    max_rows: Literal[1] = 1
    query_timeout_ms: int = Field(default=5000, ge=200, le=30000)


def validate_sql_source(engine: str, source: dict) -> tuple[SqlSourceConfig, exp.Select]:
    try:
        dialect = DIALECTS[engine]
        config = SqlSourceConfig.model_validate(source)
    except (KeyError, ValidationError):
        raise SqlValidationError("SQL_CONFIG", "Invalid SQL Snapshot configuration.") from None
    for name, value in config.parameters.items():
        if (not _NAMES.fullmatch(name) or isinstance(value, str) and len(value.encode()) > 4096
                or isinstance(value, float) and not math.isfinite(value)
                or type(value) is int and not -(2**63) <= value < 2**63):
            raise SqlValidationError("SQL_PARAMETERS", "Invalid parameter name or value.")
    if config.timestamp_column is not None and not _NAMES.fullmatch(config.timestamp_column):
        raise SqlValidationError("SQL_CONFIG", "Invalid timestamp column alias.")
    try:
        parsed = sqlglot.parse(config.query, read=dialect)
    except (SqlglotError, RecursionError):
        raise SqlValidationError("SQL_SYNTAX", "The query could not be parsed for this database engine.") from None
    if len(parsed) != 1 or not isinstance(parsed[0], exp.Select):
        raise SqlValidationError("SQL_READ_ONLY", "Supply one read-only SELECT statement.")
    statement = parsed[0]
    names = set()
    for node in statement.walk():
        if node.key in _FORBIDDEN or isinstance(node, exp.CTE) and not isinstance(node.this, exp.Select):
            raise SqlValidationError("SQL_READ_ONLY", "This SQL operation is not allowed for acquisition.")
        if isinstance(node, exp.Table) and not isinstance(node.this, exp.Identifier):
            raise SqlValidationError("SQL_READ_ONLY", "Only named tables and views may be selected.")
        if (isinstance(node, exp.Func) and not isinstance(node, (exp.And, exp.Or, exp.Case))
                and (node.sql_name() not in _SAFE_FUNCTIONS or isinstance(node.parent, exp.Dot))):
            raise SqlValidationError("SQL_READ_ONLY", "This SQL function is not allowed for acquisition.")
        if isinstance(node, exp.Placeholder):
            if not isinstance(node.this, str) or not _NAMES.fullmatch(node.this):
                raise SqlValidationError("SQL_PARAMETERS", "Use named placeholders such as :machine_id.")
            names.add(node.this)
    if names != set(config.parameters):
        raise SqlValidationError("SQL_PARAMETERS", "Named placeholders and supplied parameters must match.")
    return config, statement
