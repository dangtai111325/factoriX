"""Prove all twelve protocols reach the existing confirmed RabbitMQ pipeline."""

from __future__ import annotations

import asyncio
import json
from contextlib import AsyncExitStack
from datetime import datetime, timezone
from urllib.parse import urlparse
from uuid import uuid4

import pytest

from acq_int_helpers import (
    TwoLaneConsumer, assert_isolated_test_env, cleanup_broker_topology, delivered_observations,
    isolated_broker_cfg, seed_5_protocols, start_runtime, stop_runtime,
)
from factorix.domain.network import parse_allowlist
from factorix.platform.broker import ConsumeOutcome, RabbitMQPublisher
from factorix.platform.security import encrypt_secret
from factorix_acquisition.config_provider import ConfigProvider, LkgSnapshotStore, PgSecretStore
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.connectors.sql_database import SqlDatabaseDriver
from factorix_acquisition.pg_control import PgControlPlane
from factorix_acquisition.publisher import ObservationPublisher
from factorix_acquisition.runtime import AcquisitionRuntime
from factorix_acquisition.spool import AcquisitionSpool
from tests.simulators.protocol_simulators import ads_tcp, bacnet_udp, classic_s7, ethernet_ip_tcp, fins_tcp, mc3e


async def _seed(pool, baseline, entries, data_key):
    now = datetime.now(timezone.utc)
    outputs = {}
    job_pairs = []
    async with pool.acquire() as pg, pg.transaction():
        secret = uuid4()
        await pg.execute('INSERT INTO secret_store (id, tenant_id, ciphertext, created_at) VALUES ($1,$2,$3,$4)', secret, baseline['tenant_id'], encrypt_secret(data_key, 'fx-sim-read-only'), now)
        await pg.execute('CREATE TABLE public.fx_protocol_snapshot (machine_id TEXT PRIMARY KEY, temperature DOUBLE PRECISION NOT NULL)')
        await pg.execute('INSERT INTO public.fx_protocol_snapshot VALUES ($1,$2), ($3,$4)', 'fixture-1', 31.75, 'fixture-2', 42.5)
        await pg.execute("CREATE ROLE fx_protocol_reader LOGIN PASSWORD 'fx-sim-read-only'")
        await pg.execute('GRANT SELECT ON public.fx_protocol_snapshot TO fx_protocol_reader')
        for proto, config, address, expected, source in entries:
            cid = uuid4()
            await pg.execute('''INSERT INTO connections
              (id,tenant_id,site_id,protocol,name,endpoint_redacted,secret_ref,config_json,status,created_at,updated_at)
              VALUES ($1,$2,$3,$4,$4,'fixture',$5,$6::jsonb,'ACTIVE',$7,$7)''', cid, baseline['tenant_id'], baseline['site_id'], proto, secret if source else None, json.dumps(config), now)
            ids = []
            for idx in range(2 if proto == 'siemens_s7' else 1):
                job, field, signal, bind = (uuid4() for _ in range(4))
                ids.append(str(job))
                await pg.execute('''INSERT INTO acquisition_jobs
                    (id, connection_id, name, mode, interval_ms, source_config_json)
                    VALUES ($1,$2,$3,'POLL',$4,$5::jsonb)''', job, cid, f'Fixture {idx}', 300 + idx * 300, json.dumps(source or {}))
                dtype = 'float64' if isinstance(expected, float) else 'int64'
                await pg.execute('''INSERT INTO source_fields (id, acquisition_job_id, address_kind,address_json,native_datatype)
                                VALUES ($1,$2,$3,$4::jsonb,$5)''', field, job, proto, json.dumps(address), address['native_type'])
                await pg.execute('''INSERT INTO signal_definitions
                  (id,tenant_id,resource_id,key,display_name,data_type,category,status,created_at,updated_at)
                  VALUES ($1,$2,$3,$4,$4,$5,'COLLECTED','ACTIVE',$6,$6)''', signal, baseline['tenant_id'], baseline['resource_id'], f'{proto}_{idx}', dtype, now)
                await pg.execute('''INSERT INTO signal_bindings (id,signal_id,source_field_id,enabled,revision,valid_from)
                                   VALUES ($1,$2,$3,TRUE,1,$4)''', bind, signal, field, now)
                outputs[str(signal)] = expected
            if len(ids) == 2:
                job_pairs.append(ids)
    return outputs, job_pairs


@pytest.mark.asyncio
async def test_new_and_existing_sources_share_the_confirmed_pipeline(pg_pool, sim_suite, tmp_path):
    pool, dsn = pg_pool
    suite, endpoints = sim_suite
    suite.http.expected_api_key = 'sim-bearer-secret-01'
    _, amqp, management, key = assert_isolated_test_env()
    namespace = await suite.opcua.server.get_namespace_index('urn:factorix:sim:opcua')
    baseline = await seed_5_protocols(pool, endpoints, data_key=key, opcua_ns=namespace)
    async with AsyncExitStack() as stack:
        s7 = stack.enter_context(classic_s7())
        mc = await stack.enter_async_context(mc3e())
        fins = await stack.enter_async_context(fins_tcp())
        ads = await stack.enter_async_context(ads_tcp())
        eip = await stack.enter_async_context(ethernet_ip_tcp())
        bac = await stack.enter_async_context(bacnet_udp())
        h = lambda endpoint: {'host': endpoint[0], 'port': endpoint[1]}
        pg = urlparse(dsn)
        entries = [
            ('siemens_s7', h(s7) | {'plc_family': 'S7-300'}, {'area': 'DB', 'db_number': 1, 'byte_offset': 0, 'native_type': 'int16'}, -150, None),
            ('mitsubishi_mc', h(mc) | {'plc_series': 'Q'}, {'device_code': 'D', 'device_number': 100, 'device_radix': 'decimal', 'native_type': 'uint16'}, 600, None),
            ('omron_fins', h(fins) | {'equipment_type': 'CJ'}, {'memory_area': 'D', 'word_address': 100, 'native_type': 'uint16'}, 356, None),
            ('beckhoff_ads', h(ads) | {'source_ams_net_id': '192.0.2.10.1.1', 'target_ams_net_id': '192.0.2.20.1.1'}, {'address_mode': 'symbol', 'symbol': 'GVL.Speed', 'native_type': 'float32'}, 12.5, None),
            ('ethernet_ip', h(eip), {'tag_path': 'MotorSpeed', 'native_type': 'real'}, 18.25, None),
            ('bacnet_ip', h(bac) | {'local_bind_ip': '127.0.0.1', 'local_device_instance': 100, 'target_device_instance': 1234}, {'object_type': 'analog-value', 'object_instance': 1, 'property': 'present-value', 'native_type': 'float32'}, 21.25, None),
            ('sql_database', {'host': pg.hostname, 'port': pg.port or 5432, 'database': pg.path.lstrip('/'), 'engine': 'postgresql', 'username': 'fx_protocol_reader', 'tls_mode': 'disable'}, {'column': 'temperature', 'native_type': 'float64'}, 31.75, {'kind': 'sql_query', 'mode': 'SNAPSHOT', 'query': 'SELECT temperature FROM public.fx_protocol_snapshot WHERE machine_id = :machine_id', 'parameters': {'machine_id': 'fixture-1'}}),
        ]
        expected, pairs = await _seed(pool, baseline, entries, key)
        ids = set(expected) | {str(signal) for subset in baseline['signals_by_protocol'].values() for signal in subset}
        allow = [('udp://' if protocol == 'bacnet_ip' else '') + f"{config['host']}:{config['port']}" for protocol, config, *_ in entries]
        seen = {}
        done = asyncio.Event()

        async def receive(message):
            for obs in delivered_observations(message):
                if obs.quality.value == 'GOOD' and obs.value is not None:
                    seen[str(obs.signal_id)] = obs.value
            if ids <= seen.keys():
                done.set()
            return ConsumeOutcome.ACK

        broker_config = isolated_broker_cfg(amqp, management)
        broker = RabbitMQPublisher(broker_config)
        consumer = TwoLaneConsumer(broker_config, receive)
        spool = AcquisitionSpool(tmp_path / 'protocol-spool.sqlite')
        publisher = ObservationPublisher(broker, spool)
        worker = AcquisitionRuntime(config_provider=ConfigProvider(pool, PgSecretStore(key, pool), LkgSnapshotStore(tmp_path / 'config.json')), control_plane=PgControlPlane(pool), publisher=publisher, allowlist=allow)
        task = None
        try:
            _, sql_config, sql_address, _, source = entries[-1]
            sql = SqlDatabaseDriver(sql_config, parse_allowlist(allow), 'fx-sim-read-only')
            try:
                query = await sql.preview_query(source, limit=2)
                assert query.rows == ({'temperature': 31.75},)
                fields = [{'id': 'snapshot', 'address': sql_address}]
                missing = {**source, 'parameters': {'machine_id': 'fixture-missing'}}
                assert await sql.read_batch(fields, timeout_ms=3000, job_source_config=missing) == []
                multiple = {'query': 'SELECT temperature FROM public.fx_protocol_snapshot'}
                with pytest.raises(ConnectorError) as exc:
                    await sql.read_batch(fields, timeout_ms=3000, job_source_config=multiple)
                assert exc.value.code == 'SQL_MULTIPLE_ROWS'
            finally:
                await sql.close()
            await broker.start()
            await consumer.start()
            task = await start_runtime(worker)
            await asyncio.wait_for(done.wait(), 30)
            for signal, value in expected.items():
                assert seen[signal] == value
            twin = [worker.specs[job] for job in pairs[0]]
            assert twin[0].interval_ms != twin[1].interval_ms
            assert await worker.connector(twin[0]) is await worker.connector(twin[1])
            publisher.set_broker(None)
            async with asyncio.timeout(6):
                while spool.pending_count() == 0:
                    await asyncio.sleep(0.1)
            assert publisher.spilled > 0
            publisher.set_broker(broker)
            async with asyncio.timeout(10):
                while spool.pending_count() or not publisher.published_replay:
                    await asyncio.sleep(0.1)
        finally:
            if task is not None:
                await stop_runtime(task)
            await consumer.stop(drain_timeout_s=5.0)
            await broker.close()
            try:
                await cleanup_broker_topology(broker_config)
            finally:
                async with pool.acquire() as connection, connection.transaction():
                    await connection.execute('DROP TABLE public.fx_protocol_snapshot')
                    await connection.execute('DROP ROLE fx_protocol_reader')
