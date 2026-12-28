"""SQL connector safety checks that do not require a live database."""

import pytest

from factorix.domain.network import parse_allowlist
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.connectors.sql_database import SqlDatabaseDriver
from factorix_core.sql_validator import SqlValidationError, validate_sql_source


@pytest.mark.parametrize('engine,port', [('postgresql', 5432), ('mysql', 3306), ('mariadb', 3306), ('sqlserver', 1433)])
@pytest.mark.asyncio
async def test_sql_requires_operator_approved_endpoint(engine, port):
    host = '192.0.2.10'
    password = 'fixture-pass-never-in-errors'
    config = {'engine': engine, 'host': host, 'port': port, 'database': 'telemetry', 'username': 'reader'}
    driver = SqlDatabaseDriver(config, parse_allowlist([f'{host}:{port + 1}']), password)
    try:
        try:
            result = await driver.test_connection()
        except ConnectorError as exc:
            assert exc.code == 'NOT_ALLOWLISTED'
            assert password not in str(exc)
        else:
            assert result.error_code == 'NOT_ALLOWLISTED'
            assert all(password not in stage.detail for stage in result.stages)
    finally:
        await driver.close()
        await driver.close()


@pytest.mark.parametrize('engine', ['postgresql', 'mysql', 'mariadb', 'sqlserver'])
def test_sql_parameter_value_is_not_part_of_query_text(engine):
    query = 'SELECT temperature FROM telemetry WHERE machine_id = :machine_id'
    value = "fixture' ; -- ordinary parameter value"
    source, expression = validate_sql_source(engine, {'query': query, 'parameters': {'machine_id': value}})
    assert expression.key == 'select'
    assert value not in source.query
    assert source.parameters == {'machine_id': value}


@pytest.mark.parametrize('query', [
    'SELECT 1; SELECT 2',
    'SELECT temperature INTO sample_copy FROM telemetry',
    'SELECT temperature FROM telemetry FOR UPDATE',
    'WITH changed AS (DELETE FROM telemetry RETURNING temperature) SELECT temperature FROM changed',
])
def test_sql_rejects_operations_that_may_change_or_lock_source(query):
    with pytest.raises(SqlValidationError):
        validate_sql_source('postgresql', {'query': query})


@pytest.mark.parametrize('engine', ['postgresql', 'mysql', 'mariadb', 'sqlserver'])
def test_sql_allows_boolean_predicates_and_case(engine):
    query = ('SELECT CASE WHEN temperature > :limit THEN 1 ELSE 0 END AS hot FROM telemetry '
             'WHERE machine_id = :machine AND (ready = 1 OR override_enabled = 1)')
    validate_sql_source(engine, {'query': query, 'parameters': {'limit': 50, 'machine': 'M-1'}})


@pytest.mark.parametrize("bits", [8, 16, 32, 64])
@pytest.mark.parametrize("signed", [True, False])
def test_snapshot_integer_boundaries_match_requested_native_type(bits, signed):
    from decimal import Decimal
    from factorix_acquisition.connectors.sql_database import _ValueReject, _field_value

    native = f"{'' if signed else 'u'}int{bits}"
    lower = -(2 ** (bits - 1)) if signed else 0
    upper = lower + 2 ** bits - 1
    for value in (lower, upper, 0):
        assert _field_value(value, native) == value
        assert _field_value(Decimal(value), native) == value
    for bad in (lower - 1, upper + 1, Decimal(upper + 1)):
        with pytest.raises(_ValueReject) as error:
            _field_value(bad, native)
        assert error.value.code == "OUT_OF_RANGE"


def test_snapshot_float32_overflow_is_rejected_before_mapping():
    from factorix_acquisition.connectors.sql_database import _ValueReject, _field_value

    assert _field_value(3.4028234663852886e38, "float32") == 3.4028234663852886e38
    assert _field_value(-4e38, "float64") == -4e38
    with pytest.raises(_ValueReject):
        _field_value(-4e38, "float32")


@pytest.mark.asyncio
async def test_sql_mapping_uses_runtime_conversion_without_preview_and_no_row_never_passes(monkeypatch):
    from factorix_acquisition.commissioning import Commissioner
    from factorix_acquisition.connectors.sql_database import _QueryResult

    config = {"engine": "postgresql", "host": "192.0.2.10", "database": "test", "username": "reader"}
    reports = []

    async def report(job_id, body):
        reports.append(body)

    async def none(*args, **kwargs):
        return None

    raw = [(66, "2026-01-01T01:00:00Z")]

    async def query(self, statement, args, timeout_ms, fetch_count):
        assert timeout_ms == 900
        return _QueryResult([("value", "int"), ("ts", "text")], raw)

    monkeypatch.setattr(SqlDatabaseDriver, "connect", none)
    monkeypatch.setattr(SqlDatabaseDriver, "_execute_query", query)
    commissioner = Commissioner(report, lambda *_: [], none)
    job = {
        "id": "test", "protocol": "sql_database", "config_json": config,
        "source_config": {"query": "SELECT value, ts FROM demo", "timestamp_column": "ts", "query_timeout_ms": 900},
        "fields": [{"key": "point", "data_type": "int64",
                    "address": {"native_type": "int8", "column": "value", "nullable": False}}],
    }
    await commissioner.run(job)
    assert reports[-1]["status"] == "PASSED" and reports[-1]["samples"] == {"point": 66}, reports
    raw[0] = (None, "2026-01-01")
    await commissioner.run(job)
    assert "NULL_VALUE" in reports[-1]["diagnostic"]
    raw[0] = (10, "2026-02-31")
    await commissioner.run(job)
    assert reports[-1]["error_code"] == "SQL_TIMESTAMP_INVALID"
    raw.clear()
    await commissioner.run(job)
    assert reports[-1]["status"] == "FAILED" and "no row" in reports[-1]["diagnostic"]
