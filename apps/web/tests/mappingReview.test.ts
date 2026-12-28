import assert from 'node:assert/strict';
import test from 'node:test';
import { reviewMapping, sourceIdentity } from '../src/pages/06_AddDataWizard/mappingReview';
import { buildAddress, emptyRow, type AddressSettings, validateRows } from '../src/pages/06_AddDataWizard/wizardModel';

const settings: AddressSettings = { protocol: 'opcua', mqttQos: 1, timestampMode: 'none', timestampPath: '', opcTimestampNodeId: '', modbusUnitId: 1 };
const point = emptyRow('opcua', { key: 'speed', nodeId: 'i=2', sample: '246', dataType: 'float64' });
const alias = { ...point, id: 'second', key: 'tachometer', nodeId: 'ns=0;i=2', unit: 'rpm' };
const saved = { name: 'saved', resourcePath: 'Pump A', sourceConnectionId: 'one', addressJson: { node_id: point.nodeId } };
const target = (rows = [point]) => ({ target: 'Pump B', rows, addresses: rows.map((row) => buildAddress(row, settings)) });

test('reading 246 cannot prove units or alias intent, saved duplicates remain visible', () => {
  const review = reviewMapping('one', settings, [target([point, alias])], [saved]);
  assert.deepEqual(review.missingUnits, [point]);
  assert.deepEqual(review.aliases[0].labels, ['Pump B / speed', 'Pump B / tachometer', 'Pump A / saved (saved)']);
  assert.equal(validateRows([point, alias], 'opcua', new Set()).hasError, false);
  assert.equal(validateRows([point, { ...alias, key: point.key }], 'opcua', new Set()).hasError, true);
  const fixed = reviewMapping('one', settings, [target([{ ...point, unit: 'rpm', nodeId: 'i=3' }])], [saved]);
  assert.equal(fixed.aliases.length + fixed.missingUnits.length, 0);
  assert.notEqual(review.aliasKey, fixed.aliasKey);
  assert.notEqual(review.unitKey, fixed.unitKey);
});

test('exclude unrelated connections, replicas and nonnumeric fields', () => {
  const review = reviewMapping('other', settings, [target([{ ...point, dataType: 'bool' }])], [saved, { ...saved, mirrored: true, sourceConnectionId: 'other' }]);
  assert.equal(review.aliases.length + review.missingUnits.length, 0);
});

test('compare exact protocol locations without confusing displayed labels, units or paths', () => {
  const mod = { ...settings, protocol: 'modbus' as const };
  const first = { unit_id: 1, register_area: 'holding', offset: 1, register_count: 1 };
  assert.equal(sourceIdentity(mod, first), sourceIdentity(mod, { ...first, nullable: true, native_type: 'uint16' }));
  for (const patch of [{ unit_id: 2 }, { offset: 2 }, { register_area: 'input' }, { register_count: 2 }]) {
    assert.notEqual(sourceIdentity(mod, first), sourceIdentity(mod, { ...first, ...patch }));
  }
  const http = { ...settings, protocol: 'http' as const };
  assert.notEqual(sourceIdentity(http, { path: '/a' }), sourceIdentity(http, { path: '/a', method: 'POST' }));
  const mqtt = { ...settings, protocol: 'mqtt' as const };
  assert.notEqual(sourceIdentity(mqtt, { topic: 'a', jsonpath: '$.v' }), sourceIdentity(mqtt, { topic: 'b', jsonpath: '$.v' }));
});
