// @ts-nocheck
import test from 'node:test';
import assert from 'node:assert/strict';
import {
  addressCapabilities,
  addressSummary,
  browseItemToAddress,
  defaultAddress,
  mergeProtocolAddress,
  normalizeAddress,
  parseQuickAddress,
  QUICK_PARSE_EXAMPLES,
  sqlNativeType,
  validateAddress,
  ADDRESS_PROTOCOLS,
} from './addressModel.ts';

test('every structured protocol has a default and valid quick-parse examples', () => {
  assert.equal(ADDRESS_PROTOCOLS.length, 7);
  for (const protocol of ADDRESS_PROTOCOLS) {
    assert.equal(typeof addressSummary(protocol, defaultAddress(protocol)), 'string');
    for (const example of QUICK_PARSE_EXAMPLES[protocol]) {
      const parsed = parseQuickAddress(protocol, example);
      assert.equal(parsed.ok, true, `${protocol} example failed: ${example} -> ${parsed.error}`);
      const checked = validateAddress(protocol, parsed.address);
      assert.equal(checked.ok, true, `${protocol} parsed invalid: ${example} -> ${JSON.stringify(checked.errors)}`);
    }
  }
});

test('S7 validation mirrors backend relations and range rules', () => {
  assert.equal(validateAddress('siemens_s7', { area: 'DB', db_number: 1, byte_offset: 2, native_type: 'int16' }).ok, true);
  assert.equal(validateAddress('siemens_s7', { area: 'DB', byte_offset: 2, native_type: 'int16' }).ok, false);
  assert.equal(validateAddress('siemens_s7', { area: 'M', db_number: 1, byte_offset: 2, native_type: 'int16' }).ok, false);
  assert.equal(validateAddress('siemens_s7', { area: 'DB', db_number: 1, byte_offset: 2, native_type: 'bool' }).ok, false);
  assert.equal(validateAddress('siemens_s7', { area: 'DB', db_number: 1, byte_offset: 2, native_type: 'bool', bit_offset: 8 }).ok, false);
  assert.equal(validateAddress('siemens_s7', { area: 'DB', db_number: 1, byte_offset: 2, native_type: 'bool', bit_offset: 7 }).ok, true);
  assert.equal(validateAddress('siemens_s7', { area: 'T', byte_offset: 0, native_type: 'float32' }).ok, false);
  assert.equal(validateAddress('siemens_s7', { area: 'T', byte_offset: 0, native_type: 'uint16' }).ok, true);
  assert.equal(validateAddress('siemens_s7', { area: 'DB', db_number: 1, byte_offset: 2, native_type: 'string' }).ok, false);
  assert.equal(validateAddress('siemens_s7', { area: 'DB', db_number: 1, byte_offset: 2, native_type: 'string', string_length: 20 }).ok, true);
  assert.equal(validateAddress('siemens_s7', { area: 'DB', db_number: 1, byte_offset: 2, native_type: 'int16', unknown: 1 }).ok, false);
  assert.equal(addressSummary('siemens_s7', { area: 'DB', db_number: 1, byte_offset: 10, bit_offset: 0, native_type: 'bool' }), 'DB1.DBX10.0');
  assert.equal(parseQuickAddress('siemens_s7', 'DB1.DBW2 REAL').ok, false);
  assert.equal(parseQuickAddress('siemens_s7', '%DB10.DBD4').ok, true);
  const badBit = parseQuickAddress('siemens_s7', 'DB10.DBX3.8');
  assert.equal(badBit.ok, false);
  assert.match(badBit.error || '', /0 and 7/);
  assert.equal(addressSummary('siemens_s7', { area: 'DB', db_number: 10, byte_offset: 20, native_type: 'string', string_length: 20 }), 'DB10.DBB20 STRING[20]');
});

test('Mitsubishi radix, bit devices and word bit offsets are handled explicitly', () => {
  assert.equal(validateAddress('mitsubishi_mc', { device_code: 'D', device_number: '1F', device_radix: 'hex', native_type: 'int16' }).ok, true);
  const hex = normalizeAddress('mitsubishi_mc', { device_code: 'D', device_number: '1F', device_radix: 'hex', native_type: 'int16' });
  assert.equal(hex.device_number, 31);
  assert.equal(addressSummary('mitsubishi_mc', hex), 'D1Fh');
  assert.equal(validateAddress('mitsubishi_mc', { device_code: 'D', device_number: 'XYZ', device_radix: 'hex', native_type: 'int16' }).ok, false);
  assert.equal(validateAddress('mitsubishi_mc', { device_code: 'M', device_number: 100, device_radix: 'decimal', native_type: 'int16' }).ok, false);
  assert.equal(validateAddress('mitsubishi_mc', { device_code: 'M', device_number: 100, device_radix: 'decimal', native_type: 'bool' }).ok, true);
  assert.equal(validateAddress('mitsubishi_mc', { device_code: 'D', device_number: 100, device_radix: 'decimal', native_type: 'bool' }).ok, false);
  assert.equal(validateAddress('mitsubishi_mc', { device_code: 'D', device_number: 100, device_radix: 'decimal', native_type: 'bool', bit_offset: 15 }).ok, true);
  assert.equal(validateAddress('mitsubishi_mc', { device_code: 'D', device_number: 100, device_radix: 'decimal', native_type: 'int16', bit_offset: 1 }).ok, false);
  assert.equal(parseQuickAddress('mitsubishi_mc', 'X1Fh').ok, true);
  assert.equal(parseQuickAddress('mitsubishi_mc', 'D200.3').address?.native_type, 'bool');
});

test('EtherNet/IP, FINS, ADS, BACnet and SQL validators mirror backend rules', () => {
  assert.equal(validateAddress('ethernet_ip', { tag_path: 'Program:Main.Speed[0]', native_type: 'real' }).ok, true);
  assert.equal(validateAddress('ethernet_ip', { tag_path: 'Speed[0]', array_index: 0, native_type: 'dint' }).ok, false);
  assert.equal(validateAddress('ethernet_ip', { tag_path: 'Speed', native_type: 'real', bit_offset: 0 }).ok, false);
  assert.equal(validateAddress('ethernet_ip', { tag_path: 'Speed', native_type: 'dint', bit_offset: 63 }).ok, true);

  assert.equal(validateAddress('omron_fins', { memory_area: 'D', word_address: 100, native_type: 'int16' }).ok, true);
  assert.equal(validateAddress('omron_fins', { memory_area: 'D', word_address: 65536, native_type: 'int16' }).ok, false);
  assert.equal(validateAddress('omron_fins', { memory_area: 'CIO', word_address: 10, bit_offset: 2, native_type: 'bool' }).ok, true);
  assert.equal(addressSummary('omron_fins', { memory_area: 'CIO', word_address: 10, bit_offset: 2, native_type: 'bool' }), 'CIO10.02');

  assert.equal(validateAddress('beckhoff_ads', { address_mode: 'symbol', symbol: 'GVL.Speed[0]', native_type: 'float32' }).ok, true);
  assert.equal(validateAddress('beckhoff_ads', { address_mode: 'symbol', symbol: 'GVL.Speed', index_group: 1, native_type: 'float32' }).ok, false);
  assert.equal(validateAddress('beckhoff_ads', { address_mode: 'index_offset', index_group: 16448, index_offset: 51029, native_type: 'uint32' }).ok, true);
  assert.equal(validateAddress('beckhoff_ads', { address_mode: 'index_offset', index_group: 16448, native_type: 'uint32' }).ok, false);

  assert.equal(validateAddress('bacnet_ip', { object_type: 'analog-input', object_instance: 1, property: 'present-value' }).ok, true);
  assert.equal(validateAddress('bacnet_ip', { object_type: 'analog-input', object_instance: 4194303, property: 'present-value' }).ok, false);
  assert.equal(addressSummary('bacnet_ip', { object_type: 'analog-input', object_instance: 1, property: 'present-value' }), 'analog-input,1 / present-value');

  assert.equal(validateAddress('sql_database', { column: 'temperature', native_type: 'float64' }).ok, true);
  assert.equal(validateAddress('sql_database', { column: 'bad-alias', native_type: 'float64' }).ok, false);
  assert.equal(validateAddress('sql_database', { column: 'temperature', native_type: 'float64', nullable: 'yes' }).ok, false);
  assert.equal(validateAddress('sql_database', { column: 'temperature', native_type: 'float64', round_digits: 11 }).ok, false);
  assert.equal(validateAddress('sql_database', { column: 'temperature', native_type: 'float64', round_digits: 10, nullable: false }).ok, true);
  assert.equal(sqlNativeType('BIGINT'), 'int64');
  assert.equal(sqlNativeType('double precision'), 'float64');
  assert.equal(sqlNativeType('varchar(50)'), 'string');
});

test('browse item mapping and capabilities are capability-driven', () => {
  assert.equal(browseItemToAddress('ethernet_ip', { tag_path: 'MotorSpeed', native_type: 'real' })?.tag_path, 'MotorSpeed');
  assert.equal(browseItemToAddress('beckhoff_ads', { symbol: 'GVL.Temp', native_type: 'float32' })?.symbol, 'GVL.Temp');
  assert.equal(browseItemToAddress('bacnet_ip', { object_type: 'analog-input', object_instance: 1, property: 'present-value' })?.object_instance, 1);
  assert.equal(browseItemToAddress('sql_database', { column: 'temperature', data_type: 'DOUBLE' })?.native_type, 'float64');
  assert.equal(browseItemToAddress('siemens_s7', { tag_path: 'DB1.DBD0' }), null);

  assert.equal(addressCapabilities('siemens_s7', { capabilities: { can_browse: true } }).canBrowse, true);
  assert.equal(addressCapabilities('ethernet_ip', { capabilities: { can_browse: false } }).canBrowse, false);
  assert.equal(addressCapabilities('sql_database', { can_query_preview: false }).canQueryPreview, false);
  assert.equal(addressCapabilities('sql_database', { capabilities: { can_browse: true, can_query_preview: true } }).canQueryPreview, true);
});

test('merging replaces protocol keys but preserves common address fields', () => {
  const merged = mergeProtocolAddress(
    'siemens_s7',
    { area: 'DB', db_number: 1, byte_offset: 2, native_type: 'int16', nullable: false, round_digits: 2 },
    { area: 'M', byte_offset: 4, native_type: 'uint16' },
  );
  assert.deepEqual(merged, { nullable: false, round_digits: 2, area: 'M', byte_offset: 4, native_type: 'uint16' });
});
