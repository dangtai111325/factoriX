import test from 'node:test';
import assert from 'node:assert/strict';
import {
  ALL_PROTOCOLS,
  matchesProtocolSearch,
  categoryOfProtocol,
  PROTOCOL_GROUPS,
  connectorCapabilityLabels,
  connectorModeLabel,
  connectorProtocolKey,
} from '../protocolCatalog.ts';
import {
  buildNewProtocolConfig,
  defaultNewProtocolValues,
  loadNewProtocolValues,
  validateNewProtocolValues,
} from './protocolConfig.ts';
import { validatePollInterval } from '../pollInterval.ts';

test('protocol catalog groups 12 protocols across the 5 domains', () => {
  assert.equal(PROTOCOL_GROUPS.length, 5);
  assert.equal(ALL_PROTOCOLS.length, 12);
  assert.equal(new Set(ALL_PROTOCOLS).size, 12);
  const byCategory = Object.fromEntries(PROTOCOL_GROUPS.map((group) => [group.category, group.protocols.length]));
  assert.deepEqual(byCategory, {
    industrial_plc: 6,
    automation_bms: 2,
    messaging_iot: 2,
    web_api: 1,
    database: 1,
  });
  assert.equal(connectorProtocolKey('modbus_tcp'), 'modbus');
  assert.equal(connectorProtocolKey('sql_database'), 'sql_database');
});

test('connector rendering helpers use backend capabilities and transport mode', () => {
  const sql = {
    protocol: 'sql_database',
    label: 'SQL / Database',
    category: 'database',
    transport: 'tcp',
    default_port: null,
    help_text: 'Engine, endpoint and query.',
    default_job_mode: 'POLL',
    default_interval_ms: 5000,
    min_interval_ms: 200,
    capabilities: {
      can_test: true,
      can_poll: true,
      can_subscribe: false,
      can_batch_read: true,
      can_browse: true,
      can_discover: false,
      can_write: false,
      can_query_preview: true,
    },
  };
  assert.equal(connectorModeLabel(sql), 'Polling');
  assert.deepEqual(connectorCapabilityLabels(sql), ['Batch read', 'Schema browse', 'Query preview']);
  const mqtt = { ...sql, protocol: 'mqtt', default_job_mode: 'SUBSCRIBE', capabilities: { ...sql.capabilities, can_poll: false, can_subscribe: true } };
  assert.equal(connectorModeLabel(mqtt), 'Subscription');
  assert.ok(!connectorCapabilityLabels(mqtt).includes('Write'));
});

test('Siemens S7 validation and config follow the backend schema', () => {
  const values = defaultNewProtocolValues('siemens_s7');
  assert.equal(values.port, '102');
  assert.equal(values.rack, '0');
  assert.equal(values.slot, '1');
  let errors = validateNewProtocolValues('siemens_s7', values);
  assert.equal(errors.host, 'Host is required.');

  values.host = '192.168.10.20';
  assert.deepEqual(validateNewProtocolValues('siemens_s7', values), {});

  // connection_type PG (1), rack 0, slot 1 → remote TSAP 257
  values.remote_tsap = '257';
  assert.deepEqual(validateNewProtocolValues('siemens_s7', values), {});
  values.remote_tsap = '258';
  assert.match(validateNewProtocolValues('siemens_s7', values).remote_tsap || '', /derives the remote TSAP/);

  values.remote_tsap = '';
  values.pdu_size = '512';
  const config = buildNewProtocolConfig('siemens_s7', values);
  assert.deepEqual(config, {
    host: '192.168.10.20',
    port: 102,
    plc_family: 'S7-1200',
    rack: 0,
    slot: 1,
    connection_type: 'PG',
    timeout_ms: 3000,
    retries: 1,
    pdu_size: 512,
  });

  values.host = 's7://192.168.10.20';
  assert.equal(validateNewProtocolValues('siemens_s7', values).host, 'Enter a host name or IP address, not a URL.');
});

test('Mitsubishi MC keeps the PLC-configured port editable and validates routing ranges', () => {
  const values = defaultNewProtocolValues('mitsubishi_mc');
  assert.equal(values.port, '5007');
  assert.equal(values.frame, '3E');
  values.host = '192.168.10.30';
  values.port = '2000';
  values.plc_series = 'iQ-R';
  const config = buildNewProtocolConfig('mitsubishi_mc', values);
  assert.equal(config.port, 2000);
  assert.equal(config.plc_series, 'iQ-R');
  values.network_no = '240';
  assert.match(validateNewProtocolValues('mitsubishi_mc', values).network_no || '', /0 and 239/);
});

test('EtherNet/IP route path and CPU slot must agree', () => {
  const values = defaultNewProtocolValues('ethernet_ip');
  values.host = '192.168.10.40';
  values.route_path = '1,4';
  values.cpu_slot = '4';
  assert.deepEqual(validateNewProtocolValues('ethernet_ip', values), {});
  values.cpu_slot = '2';
  assert.match(validateNewProtocolValues('ethernet_ip', values).route_path || '', /must agree/);
  values.route_path = '';
  delete values.cpu_slot;
  values.cpu_slot = '';
  const config = buildNewProtocolConfig('ethernet_ip', values);
  assert.equal('route_path' in config, false);
  assert.equal('cpu_slot' in config, false);
  assert.equal(config.port, 44818);
});

test('Omron FINS optional node numbers are omitted when auto', () => {
  const values = defaultNewProtocolValues('omron_fins');
  values.host = '192.168.10.50';
  values.equipment_type = 'NX';
  const config = buildNewProtocolConfig('omron_fins', values);
  assert.equal(config.port, 9600);
  assert.equal(config.equipment_type, 'NX');
  assert.equal('local_node' in config, false);
  assert.equal('target_node' in config, false);
  values.local_node = '300';
  assert.ok(validateNewProtocolValues('omron_fins', values).local_node);
});

test('Beckhoff ADS validates six-octet AMS Net IDs, distinct identities and normalizes them', () => {
  const values = defaultNewProtocolValues('beckhoff_ads');
  values.host = '192.168.10.60';
  assert.ok(validateNewProtocolValues('beckhoff_ads', values).source_ams_net_id);
  values.source_ams_net_id = '192.168.10.10.1.1';
  values.target_ams_net_id = '192.168.10.10.1.1';
  assert.equal(validateNewProtocolValues('beckhoff_ads', values).target_ams_net_id, 'Source and target AMS Net IDs must differ.');
  values.target_ams_net_id = '192.168.010.060.001.001';
  assert.deepEqual(validateNewProtocolValues('beckhoff_ads', values), {});
  const config = buildNewProtocolConfig('beckhoff_ads', values);
  assert.equal(config.target_ams_net_id, '192.168.10.60.1.1');
  assert.equal(config.target_ads_port, 851);
  assert.equal('source_ads_port' in config, false);
});

test('BACnet/IP requires paired DNET/DADR and validates local identity and bind IP', () => {
  const values = defaultNewProtocolValues('bacnet_ip');
  values.host = '192.168.10.70';
  values.local_device_instance = '1001';
  assert.deepEqual(validateNewProtocolValues('bacnet_ip', values), {});
  values.dnet = '10';
  assert.match(validateNewProtocolValues('bacnet_ip', values).dadr || '', /both DNET and DADR/);
  values.dadr = '01020304';
  assert.deepEqual(validateNewProtocolValues('bacnet_ip', values), {});
  values.local_bind_ip = '192.168.10.999';
  assert.ok(validateNewProtocolValues('bacnet_ip', values).local_bind_ip);
  values.local_bind_ip = '192.168.10.10';
  const config = buildNewProtocolConfig('bacnet_ip', values);
  assert.equal(config.port, 47808);
  assert.equal(config.dadr, '01020304');
  assert.equal(config.max_apdu, 480);
});

test('SQL Database config keeps the password out of JSON and preserves a server-managed CA reference', () => {
  const values = defaultNewProtocolValues('sql_database');
  assert.equal(values.engine, 'postgresql');
  assert.equal(values.tls_mode, 'verify_full');
  values.host = '10.10.1.20';
  values.database = 'mes';
  values.username = 'factorix_ro';
  const errors = validateNewProtocolValues('sql_database', values);
  assert.deepEqual(errors, {});
  values.connect_timeout_ms = '100';
  assert.ok(validateNewProtocolValues('sql_database', values).connect_timeout_ms);

  const loaded = loadNewProtocolValues('sql_database', {
    engine: 'mariadb',
    host: '10.10.1.20',
    port: null,
    database: 'mes',
    username: 'factorix_ro',
    ca_secret_ref: 'ca-managed-1',
    password: 'must-not-load',
  });
  assert.equal(loaded.engine, 'mariadb');
  assert.equal(loaded.port, '');
  assert.equal('password' in loaded, false);

  const config = buildNewProtocolConfig('sql_database', loaded, { ca_secret_ref: 'ca-managed-1' });
  assert.equal(config.engine, 'mariadb');
  assert.equal('port' in config, false);
  assert.equal(config.ca_secret_ref, 'ca-managed-1');
  assert.equal('password' in config, false);
  assert.equal('secret_input' in config, false);
  assert.equal(config.pool_size, 2);
});

test('loadNewProtocolValues ignores unknown keys and stringifies stored numbers', () => {
  const loaded = loadNewProtocolValues('ethernet_ip', { host: '10.0.0.1', port: 44818, timeout_ms: 4000, retries: 2, bogus: 'x' });
  assert.equal(loaded.host, '10.0.0.1');
  assert.equal(loaded.port, '44818');
  assert.equal(loaded.timeout_ms, '4000');
  assert.equal(loaded.retries, '2');
  assert.equal('bogus' in loaded, false);
});

test('poll interval validation respects backend minimum overrides', () => {
  assert.equal(validatePollInterval('sql_database', 100, 200), 'Enter 200 ms or more.');
  assert.equal(validatePollInterval('sql_database', 200, 200), null);
  assert.equal(validatePollInterval('http', 500), 'HTTP sources are polled at most once per second: enter 1000 ms or more.');
  assert.equal(validatePollInterval('modbus', 199), 'Enter 200 ms or more.');
});


test('protocol catalog search finds vendor names and partial engine names', () => {
  assert.equal(matchesProtocolSearch('ethernet_ip', 'Rockwell'), true);
  assert.equal(matchesProtocolSearch('ethernet_ip', 'Allen-Bradley CIP'), true);
  assert.equal(matchesProtocolSearch('bacnet_ip', 'bms'), true);
  assert.equal(matchesProtocolSearch('sql_database', 'postgre'), true);
  assert.equal(matchesProtocolSearch('siemens_s7', 'PLc'), true);
  assert.equal(matchesProtocolSearch('opcua', 'plc'), false);
  assert.equal(matchesProtocolSearch('mqtt', 'sql'), false);
  assert.equal(categoryOfProtocol('sql_database')?.category, 'database');
});

test('new connector profiles retain their exact wire options through load and save', () => {
  for (const [protocol, variants] of [
    ['mitsubishi_mc', { transport: 'udp', frame: '4E', encoding: 'ascii' }],
    ['omron_fins', { transport: 'udp' }],
    ['ethernet_ip', { target_profile: 'generic_cip' }],
  ]) {
    const input = { ...defaultNewProtocolValues(protocol), host: '192.0.2.3', ...variants };
    assert.deepEqual(validateNewProtocolValues(protocol, input), {});
    const saved = buildNewProtocolConfig(protocol, input);
    const reloaded = loadNewProtocolValues(protocol, saved);
    for (const [key, value] of Object.entries(variants)) {
      assert.equal(saved[key], value);
      assert.equal(reloaded[key], value);
      assert.ok(validateNewProtocolValues(protocol, { ...input, [key]: 'unsupported' })[key]);
    }
  }
});
