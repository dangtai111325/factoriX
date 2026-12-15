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
