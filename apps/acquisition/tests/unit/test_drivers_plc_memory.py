"""Read-only PLC driver contract tests with real protocol frames on loopback."""

import pytest

from factorix.domain.network import parse_allowlist
from factorix_acquisition.connectors._plc_codec import decode_scalar, plan_contiguous_spans
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.connectors.siemens_s7 import SiemensS7Driver
from tests.simulators.protocol_simulators import classic_s7


def test_binary_scalar_inputs_and_bounded_contiguous_plan():
    assert decode_scalar(b'\x00\x80', 'bool', bit_offset=7) is True
    assert decode_scalar(b'\x00\x02\x00\x01', 'uint32', word_order='CDAB') == 65538
    with pytest.raises(ValueError):
        decode_scalar(b'\x7f\x80\x00\x00', 'float32')
    assert [(start, count) for start, count, _ in plan_contiguous_spans([(0, 2, 'a'), (2, 2, 'b'), (4, 2, 'c')], 4)] == [(0, 4), (4, 2)]


def _s7_field(field_id, offset, native, **address):
    return {'id': field_id, 'address': {'area': 'DB', 'db_number': 1, 'byte_offset': offset, 'native_type': native, **address}}


@pytest.mark.asyncio
async def test_classic_s7_wire_reads_and_field_error_isolation():
    with classic_s7() as (host, port):
        cfg = {'host': host, 'port': port, 'plc_family': 'S7-300'}
        driver = SiemensS7Driver(cfg, parse_allowlist([f'{host}:{port}']))
        try:
            result = await driver.test_connection()
            assert result.stages[0].stage == 'PROTOCOL'
            fields = [_s7_field('signed', 0, 'int16'), _s7_field('positive', 2, 'uint16'),
                      _s7_field('flag', 4, 'bool', bit_offset=2), _s7_field('text', 6, 'string', string_length=5),
                      _s7_field('missing', 0, 'int16', db_number=5)]
            read = {row.field_id: row for row in await driver.read_batch(fields, timeout_ms=3000, job_source_config={})}
            assert [read[key].value for key in ('signed', 'positive', 'flag', 'text')] == [-150, 987, True, 'PLC']
            assert read['missing'].quality == 'BAD'
            assert (await driver.health()).connected
        finally:
            await driver.close()
            await driver.close()
    assert not (await driver.health()).connected


@pytest.mark.asyncio
async def test_classic_s7_requires_policy_and_rejects_nonclassic_remote_tsap():
    with pytest.raises(ConnectorError, match='remote TSAP'):
        SiemensS7Driver({'host': '127.0.0.1', 'plc_family': 'S7-300', 'remote_tsap': 1}, [])
    driver = SiemensS7Driver({'host': '192.0.2.10', 'plc_family': 'S7-300'}, parse_allowlist(['192.0.2.10:103']))
    with pytest.raises(ConnectorError) as exc:
        await driver.connect()
    assert exc.value.code == 'NOT_ALLOWLISTED'


@pytest.mark.asyncio
async def test_mc3e_wire_identity_contiguous_read_and_radix():
    from factorix_acquisition.connectors.mitsubishi_mc import MitsubishiMcDriver
    from tests.simulators.protocol_simulators import mc3e

    async with mc3e() as (host, port, requests):
        driver = MitsubishiMcDriver({'host': host, 'port': port, 'plc_series': 'Q'}, parse_allowlist([f'{host}:{port}']))
        try:
            assert not (await driver.test_connection()).error_code
            fields = [
                {'id': 'first', 'address': {'device_code': 'D', 'device_number': 100, 'device_radix': 'decimal', 'native_type': 'uint16'}},
                {'id': 'second', 'address': {'device_code': 'D', 'device_number': 101, 'device_radix': 'decimal', 'native_type': 'uint16'}},
                {'id': 'bit', 'address': {'device_code': 'X', 'device_number': '1F', 'device_radix': 'hex', 'native_type': 'bool'}},
                {'id': 'missing', 'address': {'device_code': 'D', 'device_number': 401, 'device_radix': 'decimal', 'native_type': 'uint16'}},
            ]
            reads = {row.field_id: row for row in await driver.read_batch(fields, timeout_ms=3000, job_source_config={})}
            assert [reads[key].value for key in ('first', 'second', 'bit')] == [600, 601, True]
            assert reads['missing'].quality == 'BAD'
            assert any(command == 0x0401 and sub == 0 and data[-2:] == b'\x02\x00' for command, sub, data in requests)
            assert set(command for command, _, _ in requests) == {0x0101, 0x0401}
        finally:
            await driver.close()


@pytest.mark.asyncio
async def test_fins_tcp_wire_auto_node_contiguous_read_and_partial_error():
    from factorix_acquisition.connectors.omron_fins import OmronFinsDriver
    from tests.simulators.protocol_simulators import fins_tcp

    async with fins_tcp() as (host, port, requests):
        driver = OmronFinsDriver({'host': host, 'port': port, 'equipment_type': 'CJ'}, parse_allowlist([f'{host}:{port}']))
        try:
            assert not (await driver.test_connection()).error_code
            fields = [
                {'id': 'first', 'address': {'memory_area': 'D', 'word_address': 100, 'native_type': 'uint16'}},
                {'id': 'second', 'address': {'memory_area': 'D', 'word_address': 101, 'native_type': 'uint16'}},
                {'id': 'missing', 'address': {'memory_area': 'D', 'word_address': 501, 'native_type': 'uint16'}},
            ]
            reads = {row.field_id: row for row in await driver.read_batch(fields, timeout_ms=3000, job_source_config={})}
            assert [reads[key].value for key in ('first', 'second')] == [356, 357]
            assert reads['missing'].quality == 'BAD'
            assert requests[0] == (0, b'\0' * 4)
            assert any(command == 2 and data[-2:] == b'\0\x02' for command, data in requests)
            assert all(command == 0 or command == 2 and data[10:12] == b'\x01\x01' for command, data in requests)
        finally:
            await driver.close()


@pytest.mark.asyncio
async def test_classic_s7_serializes_concurrent_jobs_and_reopens_after_close():
    import asyncio

    with classic_s7() as (host, port):
        driver = SiemensS7Driver({'host': host, 'port': port, 'plc_family': 'S7-300'}, parse_allowlist([f'{host}:{port}']))
        try:
            left, right = await asyncio.gather(
                driver.read_batch([_s7_field('left', 0, 'int16')], timeout_ms=3000, job_source_config={}),
                driver.read_batch([_s7_field('right', 2, 'uint16')], timeout_ms=3000, job_source_config={}),
            )
            assert left[0].value == -150 and right[0].value == 987
            await driver.close()
            assert not (await driver.health()).connected
            reads = await driver.read_batch([_s7_field('restart', 0, 'int16')], timeout_ms=3000, job_source_config={})
            assert reads[0].value == -150
        finally:
            await driver.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('frame', ['3E', '4E'])
@pytest.mark.parametrize('encoding', ['binary', 'ascii'])
@pytest.mark.parametrize('transport', ['tcp', 'udp'])
async def test_mc_wire_modes(frame, encoding, transport):
    from factorix_acquisition.connectors.mitsubishi_mc import MitsubishiMcDriver
    from tests.simulators.protocol_simulators import mc_fixture

    async with mc_fixture(frame=frame, encoding=encoding, transport=transport) as (host, port, calls):
        cfg = dict(host=host, port=port, plc_series='Q', frame=frame, encoding=encoding, transport=transport)
        if transport == 'udp':
            denied = MitsubishiMcDriver(cfg, parse_allowlist([f'{host}:{port}']))
            try:
                with pytest.raises(ConnectorError) as exc:
                    await denied.connect()
                assert exc.value.code == 'NOT_ALLOWLISTED'
                assert not calls
            finally:
                await denied.close()
        driver = MitsubishiMcDriver(cfg, parse_allowlist([f'{transport}://{host}:{port}']))
        try:
            assert not (await driver.test_connection()).error_code
            fields = [
                {'id': 'word', 'address': dict(device_code='D', device_number=100, device_radix='decimal', native_type='uint16')},
                {'id': 'bit', 'address': dict(device_code='X', device_number='1F', device_radix='hex', native_type='bool')},
                {'id': 'missing', 'address': dict(device_code='D', device_number=401, device_radix='decimal', native_type='uint16')},
            ]
            result = {row.field_id: row for row in await driver.read_batch(fields, timeout_ms=3000, job_source_config={})}
            assert [result[key].value for key in ('word', 'bit')] == [600, True]
            assert [result[key].quality for key in ('word', 'bit', 'missing')] == ['GOOD', 'GOOD', 'BAD']
            assert {cmd for cmd, _, _ in calls} == {0x0101, 0x0401}
            if encoding == 'ascii':
                assert (0x0401, 0, b'D*0001000001') in calls
                assert (0x0401, 1, b'X*00001F0001') in calls
        finally:
            await driver.close()


@pytest.mark.asyncio
async def test_fins_udp_wire_commands_and_transport_policy():
    from factorix_acquisition.connectors.omron_fins import OmronFinsDriver
    from tests.simulators.protocol_simulators import fins_udp

    async with fins_udp() as (host, port, calls):
        cfg = dict(host=host, port=port, equipment_type='CJ', transport='udp', local_node=1, target_node=2)
        denied = OmronFinsDriver(cfg, parse_allowlist([f'{host}:{port}']))
        try:
            with pytest.raises(ConnectorError) as exc:
                await denied.connect()
            assert exc.value.code == 'NOT_ALLOWLISTED' and not calls
        finally:
            await denied.close()
        driver = OmronFinsDriver(cfg, parse_allowlist([f'udp://{host}:{port}']))
        try:
            assert not (await driver.test_connection()).error_code
            fields = [{'id': 'word', 'address': dict(memory_area='D', word_address=100, native_type='uint16')}]
            reads = await driver.read_batch(fields, timeout_ms=3000, job_source_config={})
            assert reads[0].value == 356 and reads[0].quality == 'GOOD'
            assert [command for command, _ in calls] == [b'\x05\x01', b'\x01\x01']
            assert all(packet[4] == 2 and packet[7] == 1 for _, packet in calls)
        finally:
            await driver.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('encoding', ['binary', 'ascii'])
async def test_mc4e_rejects_other_request_serial(encoding):
    from factorix_acquisition.connectors.mitsubishi_mc import MitsubishiMcDriver
    from tests.simulators.protocol_simulators import mc_fixture

    async with mc_fixture(frame='4E', encoding=encoding, wrong_serial=True) as (host, port, calls):
        config = dict(host=host, port=port, plc_series='Q', frame='4E', encoding=encoding, timeout_ms=250, retries=0)
        driver = MitsubishiMcDriver(config, parse_allowlist([f'{host}:{port}']))
        try:
            assert (await driver.test_connection()).error_code
            assert any(command == 0x0101 for command, _, _ in calls)
        finally:
            await driver.close()


@pytest.mark.asyncio
async def test_fins_udp_rejects_other_request_sid():
    from factorix_acquisition.connectors.omron_fins import OmronFinsDriver
    from tests.simulators.protocol_simulators import fins_udp

    async with fins_udp(wrong_sid=True) as (host, port, calls):
        config = dict(host=host, port=port, equipment_type='CJ', transport='udp', timeout_ms=250, retries=0)
        driver = OmronFinsDriver(config, parse_allowlist([f'udp://{host}:{port}']))
        try:
            assert (await driver.test_connection()).error_code
            assert [command for command, _ in calls] == [b'\x05\x01']
        finally:
            await driver.close()
