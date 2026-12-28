import test from 'node:test';
import assert from 'node:assert/strict';
import { PROTOCOL_LABEL, STRUCTURED_PROTOCOLS, protocolFromApi, storedProtocol } from '../src/lib/protocols';
import { ADDRESS_FIELDS, describeAddressError, protocolOfSignal } from '../src/pages/08_SignalsCatalog/signalAddress';
import { ApiError } from '../src/api/client';
import { addressKindFor, buildAddress, emptyRow, validateRows } from '../src/pages/06_AddDataWizard/wizardModel';
import type { AddressSettings } from '../src/pages/06_AddDataWizard/wizardModel';
import type { SignalItem } from '../src/types';

test('bulk address rejection counts distinct rows without hiding multiple field errors', () => {
  const errors = [
    { index: 0, signal_id: 'a', path: 'address_patch.offset', code: 'OUT_OF_RANGE' },
    { index: 0, signal_id: 'a', path: 'address_patch.unit_id', code: 'INVALID' },
    { index: 1, signal_id: 'b', path: 'version', code: 'RESOURCE_VERSION_CONFLICT' },
  ];
  const describe = (size: number) => describeAddressError(
    new ApiError(422, '', 'BULK_ADDRESS_REJECTED', { item_errors: errors.slice(0, size) }),
  );
  assert.match(describe(0).message, /Check the signal addresses/);
  assert.match(describe(2).message, /1 row and/);
  assert.match(describe(3).message, /2 rows and/);
  assert.equal(describe(3).items.a, 'offset: OUT_OF_RANGE; unit_id: INVALID');
  assert.equal(describe(3).items.b, 'version: RESOURCE_VERSION_CONFLICT');
});

test('stored protocol names round trip and address editor identifies structured signals', () => {
  for (const protocol of STRUCTURED_PROTOCOLS) {
    assert.equal(protocolFromApi(storedProtocol(protocol)), protocol);
    assert.equal(addressKindFor(protocol), protocol);
    assert.equal(protocolOfSignal({ addressKind: protocol } as SignalItem), protocol);
    assert.ok(PROTOCOL_LABEL[protocol]);
    assert.ok(ADDRESS_FIELDS[protocol].some((field) => field.key === 'native_type'));
  }
  assert.equal(protocolFromApi('modbus_tcp'), 'modbus');
  assert.equal(protocolFromApi('opc_ua'), 'opcua');
  assert.equal(protocolFromApi('mqtt_client'), 'mqtt');
  assert.equal(protocolFromApi('http_pull'), 'http');
  assert.equal(protocolOfSignal({ addressKind: 'unrecognized' } as SignalItem), null);
});

test('SQL maps exact query aliases and rejects a missing address or excess rounding', () => {
  const row = emptyRow('sql_database', {
    key: 'temp', structuredAddress: { column: 'Temperature', native_type: 'float64' }, roundDigits: '2',
  });
  const settings: AddressSettings = {
    protocol: 'sql_database', mqttQos: 1, timestampMode: 'sibling', timestampPath: '', opcTimestampNodeId: '', modbusUnitId: 1,
  };
  assert.deepEqual(buildAddress(row, settings), { column: 'Temperature', native_type: 'float64', round_digits: 2, nullable: false });
  assert.equal(validateRows([row], 'sql_database', new Set()).hasError, false);
  assert.equal(validateRows([{ ...row, structuredAddress: undefined }], 'sql_database', new Set()).hasError, true);
  assert.equal(validateRows([{ ...row, roundDigits: '11' }], 'sql_database', new Set()).hasError, true);
});
