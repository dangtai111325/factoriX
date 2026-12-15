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
