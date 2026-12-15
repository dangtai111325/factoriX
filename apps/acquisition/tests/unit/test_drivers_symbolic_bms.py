"""Symbolic read drivers exercised on loopback wire protocol fixtures."""

import struct

import pytest

from factorix.domain.network import parse_allowlist
from factorix_acquisition.connectors.beckhoff_ads import BeckhoffAdsDriver
from tests.simulators.protocol_simulators import ads_tcp


def _ads_config(host, port, **overrides):
    return {'host': host, 'port': port, 'source_ams_net_id': '192.0.2.10.1.1',
            'target_ams_net_id': '192.0.2.20.1.1', **overrides}


@pytest.mark.asyncio
async def test_ads_reads_symbols_and_indices_batched_no_write():
    async with ads_tcp() as (host, port, calls, state):
        ads = BeckhoffAdsDriver(_ads_config(host, port), parse_allowlist([f'{host}:{port}']))
        args = [
            {'id': 'speed', 'address': {'address_mode': 'symbol', 'symbol': 'GVL.Speed', 'native_type': 'float32'}},
            {'id': 'counter', 'address': {'address_mode': 'index_offset', 'index_group': 0x4020, 'index_offset': 8, 'native_type': 'uint32'}},
        ]
        try:
            assert not (await ads.test_connection()).error_code
            assert (await ads.browse(prefix='GVL.', limit=1)).truncated
            read = await ads.read_batch(args, timeout_ms=2000, job_source_config={})
            assert {row.field_id: row.value for row in read} == {'speed': 12.5, 'counter': 73}
            state['fault_offset'] = 8
            read = {row.field_id: row for row in await ads.read_batch(args, timeout_ms=2000, job_source_config={})}
            assert read['counter'].error_code == 'ADS_ERROR' and read['speed'].value == 12.5
            state['version'] += 1
            await ads.read_batch(args, timeout_ms=2000, job_source_config={})
            groups = [struct.unpack_from('<I', payload)[0] for cmd, payload in calls if cmd == 9]
            assert groups.count(0xF009) == 2
            assert groups.count(0xF080) == 3
            assert {cmd for cmd, _ in calls} == {1, 2, 4, 9}
        finally:
            await ads.close()
            await ads.close()


@pytest.mark.asyncio
async def test_ads_denial_and_route_error_are_distinct():
    async with ads_tcp() as (host, port, calls, _):
        denied = BeckhoffAdsDriver(_ads_config(host, port), parse_allowlist([f'{host}:{port + 1}']))
        assert (await denied.test_connection()).error_code in {'BLOCKED', 'NOT_ALLOWLISTED'}
        assert not calls
        wrong = BeckhoffAdsDriver(_ads_config(host, port, target_ads_port=852), parse_allowlist([f'{host}:{port}']))
        assert (await wrong.test_connection()).error_code == 'ADS_ROUTE'
        assert not (await wrong.health()).connected


@pytest.mark.asyncio
async def test_eip_explicit_batch_and_browse_no_write():
    from factorix_acquisition.connectors.ethernet_ip import EthernetIpDriver
    from tests.simulators.protocol_simulators import ethernet_ip_tcp

    async with ethernet_ip_tcp() as (host, port, calls):
        driver = EthernetIpDriver({'host': host, 'port': port}, parse_allowlist([f'{host}:{port}']))
        try:
            assert not (await driver.test_connection()).error_code
            fields = [
                {'id': 'speed', 'address': {'tag_path': 'MotorSpeed', 'native_type': 'real'}},
                {'id': 'count', 'address': {'tag_path': 'FixedCount', 'native_type': 'dint'}},
                {'id': 'temp', 'address': {'tag_path': 'Program:Main.Temp', 'native_type': 'real'}},
                {'id': 'missing', 'address': {'tag_path': 'UnknownVariable', 'native_type': 'bool'}},
            ]
            reads = {row.field_id: row for row in await driver.read_batch(fields, timeout_ms=3000, job_source_config={})}
            assert [reads[key].value for key in ('speed', 'count', 'temp')] == [18.25, 73, 25.5]
            assert reads['missing'].quality == 'BAD'
            assert (await driver.browse(prefix='Motor', limit=2)).items
            services = {service for service, _, _ in calls}
            assert {0x0A, 0x4C, 0x55} <= services <= {0x01, 0x0E, 0x0A, 0x4C, 0x55}
        finally:
            await driver.close()


@pytest.mark.asyncio
async def test_eip_backplane_route_failure_and_direct_reads_remain_isolated():
    from factorix_acquisition.connectors.ethernet_ip import EthernetIpDriver
    from tests.simulators.protocol_simulators import ethernet_ip_tcp

    async with ethernet_ip_tcp() as (host, port, _):
        allowed = parse_allowlist([f'{host}:{port}'])
        fail = EthernetIpDriver({'host': host, 'port': port, 'cpu_slot': 2}, allowed)
        good = EthernetIpDriver({'host': host, 'port': port, 'cpu_slot': 0}, allowed)
        try:
            assert (await fail.test_connection()).error_code
            assert not (await good.test_connection()).error_code
        finally:
            await fail.close()
            await good.close()


@pytest.mark.asyncio
async def test_generic_cip_attribute_reads_identity_browse_and_no_write():
    from factorix_acquisition.connectors.ethernet_ip import EthernetIpDriver
    from tests.simulators.protocol_simulators import ethernet_ip_tcp

    def obj(class_id, instance_id, attribute_id, native_type, **extra):
        return {'address_mode': 'cip_object', 'class_id': class_id, 'instance_id': instance_id,
                'attribute_id': attribute_id, 'native_type': native_type, **extra}

    async with ethernet_ip_tcp() as (host, port, calls):
        driver = EthernetIpDriver(
            {'host': host, 'port': port, 'target_profile': 'generic_cip'},
            parse_allowlist([f'{host}:{port}']),
        )
        try:
            tested = await driver.test_connection()
            assert not tested.error_code
            assert any('vendor 1' in stage.detail for stage in tested.stages)
            fields = [
                {'id': 'vendor', 'address': obj(1, 1, 1, 'uint16')},
                {'id': 'serial', 'address': obj(1, 1, 6, 'uint32')},
                {'id': 'product', 'address': obj(1, 1, 7, 'string')},
                {'id': 'assembly', 'address': obj(4, 100, 3, 'int16')},
                {'id': 'pressure', 'address': obj(4, 100, 3, 'real', byte_offset=2)},
                {'id': 'flag', 'address': obj(4, 100, 3, 'uint16', byte_offset=0, bit_offset=2)},
                {'id': 'wide', 'address': obj(0x1234, 0x5678, 0x9ABC, 'uint16')},
                {'id': 'fixed_ab', 'address': obj(100, 1, 1, 'string', string_length=2)},
                {'id': 'fixed_cd', 'address': obj(100, 1, 1, 'string', string_length=2, byte_offset=4)},
                {'id': 'missing', 'address': obj(1, 1, 99, 'uint16')},
            ]
            reads = {row.field_id: row for row in await driver.read_batch(fields, timeout_ms=3000, job_source_config={})}
            assert [reads[key].value for key in ('vendor', 'serial', 'product', 'assembly', 'wide', 'fixed_ab', 'fixed_cd')] == [
                1, 42, 'FactoriXSim', 420, 33, 'AB', 'CD',
            ]
            assert reads['pressure'].value == pytest.approx(27.5)
            assert reads['flag'].value is True and reads['flag'].native_type == 'bool'
            assert reads['missing'].quality == 'BAD' and reads['missing'].error_code == 'EIP_CIP_STATUS'
            assert driver.can_write is False

            browse = await driver.browse(limit=10)
            assert not browse.truncated
            assert [item['attribute_id'] for item in browse.items] == [1, 2, 3, 5, 6, 7]
            assert [item['value'] for item in browse.items] == [1, 14, 1, 0, 42, 'FactoriXSim']
            assert all(item['address']['address_mode'] == 'cip_object' for item in browse.items)
            assert browse.items[-1]['native_type'] == 'string'
            filtered = await driver.browse(prefix='S', limit=1)
            assert [item['name'] for item in filtered.items] == ['Status'] and filtered.truncated

            assert {service for service, _, _ in calls} == {0x0E}
            paths = [path for _, path, _ in calls]
            assert bytes.fromhex('200124013001') in paths
            assert bytes.fromhex('21003412250078563100bc9a') in paths
        finally:
            await driver.close()


@pytest.mark.asyncio
async def test_generic_cip_bounded_decoding_mode_gating_and_authorization():
    from factorix_acquisition.connectors.ethernet_ip import EthernetIpDriver
    from tests.simulators.protocol_simulators import ethernet_ip_tcp

    def obj(class_id, instance_id, attribute_id, native_type, **extra):
        return {'address_mode': 'cip_object', 'class_id': class_id, 'instance_id': instance_id,
                'attribute_id': attribute_id, 'native_type': native_type, **extra}

    async with ethernet_ip_tcp() as (host, port, calls):
        allowed = parse_allowlist([f'{host}:{port}'])
        generic = EthernetIpDriver({'host': host, 'port': port, 'target_profile': 'generic_cip'}, allowed)
        logix = EthernetIpDriver({'host': host, 'port': port}, allowed)
        try:
            generic_tag = {'id': 'tag_on_generic', 'address': {'tag_path': 'MotorSpeed', 'native_type': 'real'}}
            logix_object = {'id': 'object_on_logix', 'address': obj(1, 1, 1, 'uint16')}
            rows = await generic.read_batch([generic_tag], timeout_ms=2000, job_source_config={})
            assert rows[0].quality == 'BAD' and rows[0].error_code == 'ADDRESS'
            rows = await logix.read_batch([logix_object], timeout_ms=2000, job_source_config={})
            assert rows[0].quality == 'BAD' and rows[0].error_code == 'ADDRESS'
            assert not calls

            fields = [
                {'id': 'short_prefix_misuse', 'address': obj(100, 1, 1, 'string')},
                {'id': 'fixed_too_long', 'address': obj(100, 1, 1, 'string', string_length=9)},
                {'id': 'offset_past_end', 'address': obj(4, 100, 3, 'uint16', byte_offset=7)},
                {'id': 'bit_past_width', 'address': obj(4, 100, 3, 'uint16', bit_offset=16)},
                {'id': 'float_bit', 'address': obj(4, 100, 3, 'real', bit_offset=1)},
                {'id': 'non_string_length', 'address': obj(4, 100, 3, 'uint16', string_length=2)},
            ]
            rows = {row.field_id: row for row in await generic.read_batch(fields, timeout_ms=3000, job_source_config={})}
            assert rows['short_prefix_misuse'].error_code == 'DECODE'
            assert rows['fixed_too_long'].error_code == 'DECODE'
            assert rows['offset_past_end'].error_code == 'DECODE'
            assert rows['bit_past_width'].error_code == 'DECODE'
            assert rows['float_bit'].error_code == 'ADDRESS'
            assert rows['non_string_length'].error_code == 'ADDRESS'
            assert {service for service, _, _ in calls} == {0x0E}

            before = len(calls)
            denied = EthernetIpDriver(
                {'host': host, 'port': port, 'target_profile': 'generic_cip'},
                parse_allowlist([f'{host}:{port + 1}']),
            )
            try:
                assert (await denied.test_connection()).error_code in {'BLOCKED', 'NOT_ALLOWLISTED'}
                assert not (await denied.health()).connected
                assert len(calls) == before
            finally:
                await denied.close()
        finally:
            await generic.close()
            await logix.close()


@pytest.mark.asyncio
async def test_bacnet_udp_reads_and_browses_from_an_explicit_endpoint():
    from factorix_acquisition.connectors.bacnet_ip import BacnetIpDriver
    from tests.simulators.protocol_simulators import bacnet_udp

    async with bacnet_udp() as (host, port):
        config = {'host': host, 'port': port, 'local_bind_ip': host, 'local_device_instance': 100, 'target_device_instance': 1234}
        driver = BacnetIpDriver(config, parse_allowlist([f'udp://{host}:{port}']))
        try:
            assert not (await driver.test_connection()).error_code
            addr = {'object_type': 'analog-value', 'object_instance': 1, 'property': 'present-value', 'native_type': 'float32'}
            fields = [{'id': 'temp', 'address': addr}, {'id': 'invalid', 'address': {**addr, 'object_instance': 100}}]
            rows = {r.field_id: r for r in await driver.read_batch(fields, timeout_ms=3000, job_source_config={})}
            assert rows['temp'].value == pytest.approx(21.25)
            assert rows['invalid'].quality == 'BAD'
            assert (await driver.browse(prefix=None, limit=5)).items
        finally:
            await driver.close()
        denied = BacnetIpDriver(config, parse_allowlist([f'{host}:{port}']))
        try:
            assert (await denied.test_connection()).error_code
            assert not (await denied.health()).connected
        finally:
            await denied.close()
