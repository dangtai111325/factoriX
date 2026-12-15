"""Protocol metadata, structured inputs, and transport policy contracts."""

import pytest

from factorix.domain.network import NetworkPolicyError, assert_allowed, parse_allowlist
from factorix.domain.source_address import validate_address_patch
from factorix.modules.protocols import parse_config, redacted_endpoint
from factorix.platform.errors import AppError
from factorix_core.protocol_catalog import PROTOCOL_CATALOG
from factorix_core.sql_validator import SqlValidationError, validate_sql_source


@pytest.mark.parametrize(('key', 'config', 'address'), [
    ('siemens_s7', {'plc_family': 'S7-1200'}, {'area': 'DB', 'db_number': 1, 'byte_offset': 2, 'native_type': 'int16'}),
    ('mitsubishi_mc', {'plc_series': 'Q'}, {'device_code': 'X', 'device_number': '1F', 'device_radix': 'hex', 'native_type': 'bool'}),
    ('ethernet_ip', {}, {'tag_path': 'Program:Main.Speed[0]', 'native_type': 'real'}),
    ('omron_fins', {'equipment_type': 'CJ'}, {'memory_area': 'D', 'word_address': 100, 'native_type': 'int16'}),
    ('beckhoff_ads', {'source_ams_net_id': '192.0.2.10.1.1', 'target_ams_net_id': '192.0.2.11.1.1'}, {'address_mode': 'symbol', 'symbol': 'GVL.Speed[0]', 'native_type': 'float32'}),
    ('bacnet_ip', {'local_device_instance': 1}, {'object_type': 'analog-input', 'object_instance': 1, 'property': 'present-value'}),
    ('sql_database', {'engine': 'sqlserver', 'username': 'read_only', 'database': 'telemetry'}, {'column': 'temperature', 'native_type': 'float64'}),
])
def test_structured_inputs(key, config, address):
    assert not PROTOCOL_CATALOG[key].capabilities.can_write
    parsed = parse_config(key, {'host': '192.0.2.3', **config})
    assert redacted_endpoint(key, parsed).endswith(f":{parsed['port']}")
    with pytest.raises(AppError):
        parse_config(key, {**parsed, 'port': '47808'})
    with pytest.raises(AppError):
        parse_config(key, {**parsed, 'password': 'not allowed in config'})
    assert validate_address_patch(key, None, address, data_type='float64').ok
    assert not validate_address_patch(key, None, {**address, 'unexpected': 1}, data_type='float64').ok


def test_transport_must_match_explicit_entry():
    host = '192.0.2.3'
    udp = parse_allowlist([f'udp://{host}:47808'])
    assert_allowed(host, 47808, udp, transport='udp', scheme='bacnet')
    for transport, allow in [('udp', parse_allowlist([f'{host}:47808'])), ('tcp', udp)]:
        with pytest.raises(NetworkPolicyError) as exc:
            assert_allowed(host, 47808, allow, transport=transport)
        assert exc.value.code == 'NOT_ALLOWLISTED'


@pytest.mark.parametrize('host', ('224.0.0.1', '255.255.255.255', '169.254.169.254', '::ffff:169.254.169.254'))
def test_blocked_literals_stay_blocked_even_with_allowlist(host):
    with pytest.raises(NetworkPolicyError) as exc:
        assert_allowed(host, 47808, parse_allowlist([f'udp://[{host}]:47808'] if ':' in host else [f'udp://{host}:47808']), transport='udp')
    assert exc.value.code == 'BLOCKED'


@pytest.mark.parametrize('engine', ['postgresql', 'mysql', 'mariadb', 'sqlserver'])
def test_sql_snapshot_requires_and_accepts_named_parameters(engine):
    query = 'SELECT temperature FROM machine_status WHERE machine_id = :machine_id'
    config, parsed = validate_sql_source(engine, {'query': query, 'parameters': {'machine_id': 'M-01'}})
    assert config.parameters == {'machine_id': 'M-01'}
    assert parsed.key == 'select'
    with pytest.raises(SqlValidationError) as exc:
        validate_sql_source(engine, {'query': query})
    assert exc.value.code == 'SQL_PARAMETERS'


@pytest.mark.parametrize('query', ['UPDATE machine_status SET temperature = 3', 'SELECT 1; SELECT 2', 'SELECT * INTO copy FROM machine_status'])
def test_sql_snapshot_rejects_non_read_only_queries_at_validation(query):
    with pytest.raises(SqlValidationError):
        validate_sql_source('postgresql', {'query': query})


def test_new_driver_cannot_authorize_itself_from_a_saved_or_draft_connection():
    from types import SimpleNamespace
    from factorix_acquisition.runtime import AcquisitionRuntime

    host = '192.0.2.3'
    policy = SimpleNamespace(
        env_allowlist=parse_allowlist(['udp://192.0.2.4:47808']),
        allowlist=parse_allowlist([f'udp://{host}:47808', f'{host}:102']),
    )
    for protocol, port, transport in [('bacnet_ip', 47808, 'udp'), ('siemens_s7', 102, 'tcp')]:
        allowed = AcquisitionRuntime.allowlist_for(policy, protocol, {'host': host, 'port': port})
        with pytest.raises(NetworkPolicyError) as exc:
            assert_allowed(host, port, allowed, transport=transport)
        assert exc.value.code == 'NOT_ALLOWLISTED'
    assert_allowed('192.0.2.4', 47808, AcquisitionRuntime.allowlist_for(policy, 'bacnet_ip', {}), transport='udp')


def test_extended_read_only_profiles_keep_legacy_defaults_and_explicit_modes():
    host = '192.0.2.3'
    base = parse_config('mitsubishi_mc', {'host': host, 'plc_series': 'Q'})
    assert (base['transport'], base['frame'], base['encoding']) == ('tcp', '3E', 'binary')
    mc = parse_config('mitsubishi_mc', {**base, 'frame': '4E', 'encoding': 'ascii', 'transport': 'udp'})
    assert redacted_endpoint('mitsubishi_mc', mc) == 'mc+udp://192.0.2.3:5007'
    fins = parse_config('omron_fins', {'host': host, 'equipment_type': 'CJ', 'transport': 'udp'})
    assert redacted_endpoint('omron_fins', fins) == 'fins+udp://192.0.2.3:9600'
    assert parse_config('ethernet_ip', {'host': host, 'target_profile': 'generic_cip'})['mode'] == 'explicit'
    for key, config in [('mitsubishi_mc', {**mc, 'frame': '1E'}), ('ethernet_ip', {'host': host, 'mode': 'implicit'})]:
        with pytest.raises(AppError):
            parse_config(key, config)


def test_cip_object_address_validates_exclusive_selectors():
    access = dict(address_mode='cip_object', class_id=4, instance_id=100, attribute_id=3, byte_offset=2, native_type='float32')
    assert validate_address_patch('ethernet_ip', None, access, data_type='float64').ok
    for invalid in (dict(tag_path='A'), dict(array_index=0), dict(attribute_id=None), dict(bit_offset=2), dict(string_length=8)):
        assert not validate_address_patch('ethernet_ip', None, access | invalid, data_type='float64').ok
    assert not validate_address_patch('ethernet_ip', None, dict(tag_path='A', class_id=1, native_type='uint16'), data_type='float64').ok
