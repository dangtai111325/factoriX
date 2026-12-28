import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server.browser';
import { ModbusFields, validateModbusInputs } from '../src/pages/05_Connections/ModbusFields';
import { commissioningNextStep } from '../src/pages/05_Connections/commissioningHelp';

const valid = { modbusHost: 'plc-01.example.local', modbusPort: 502, modbusTimeout: 3000, unitId: 0, modbusRetries: 0 };

test('Modbus guidance distinguishes an empty host from a misplaced port', () => {
  const message = (modbusHost: string) => validateModbusInputs({ ...valid, modbusHost }).modbusHost;
  assert.equal(message('   '), 'Enter a host name or IP address.');
  assert.match(message('plc.local:502'), /Port field/);
  assert.equal(message('  plc.local  '), undefined);
});

test('Modbus validation preserves zero and distinguishes empty, fractional and out-of-range controls', () => {
  for (const modbusHost of ['plc-1', 'device.local', '192.0.2.10', '2001:db8::1']) {
    assert.deepEqual(validateModbusInputs({ ...valid, modbusHost }), {});
  }
  for (const modbusHost of ['', '192.0.2.10:502', 'http://plc', 'bad host', '999.1.1.1']) {
    assert.ok(validateModbusInputs({ ...valid, modbusHost }).modbusHost);
  }
  for (const [key, min, max] of [['modbusPort', 1, 65535], ['unitId', 0, 247], ['modbusTimeout', 200, 30000], ['modbusRetries', 0, 5]] as const) {
    for (const value of [min, max]) assert.deepEqual(validateModbusInputs({ ...valid, [key]: value }), {});
    for (const value of [NaN, min - 1, max + 1, min + 0.5]) assert.ok(validateModbusInputs({ ...valid, [key]: value })[key]);
  }
});

test('all five fields have unique labels, linked hints, errors and no duplicate IDs', () => {
  const values = { modbusHost: '', modbusPort: 0, modbusTimeout: 100, unitId: NaN, modbusRetries: 6 };
  const errors = validateModbusInputs(values);
  const html = renderToStaticMarkup(<ModbusFields prefix="prefix" values={values} errors={errors}
    labelClass="" inputClass="" onHost={() => {}} onNumber={() => {}} />);
  for (const key of Object.keys(values)) {
    const id = 'prefix-' + key;
    assert.ok(html.includes('for="' + id + '"'));
    assert.equal(html.split('id="' + id + '"').length - 1, 1);
    assert.ok(html.includes('aria-describedby="' + id + '-hint ' + id + '-error"'));
    assert.ok(html.includes('id="' + id + '-hint"'));
    assert.ok(html.includes('id="' + id + '-error"'));
    assert.ok(html.includes(errors[key]));
  }
  assert.equal(html.match(/aria-invalid="true"/g)?.length, 5);
  assert.doesNotMatch(html, /broker\.example|NaN/);
});

test('connection guidance separates reachability, missing auth proof, failed mapping and sample verification', () => {
  const result = { status: 'FAILED', passed: false, stages: [{ stage: 'REACH', status: 'FAILED' }], samples: {} };
  assert.match(commissioningNextStep(result), /address and port/);
  assert.match(commissioningNextStep({ ...result, stages: [{ stage: 'MAP', status: 'FAILED' }] }), /Map fields/);
  assert.match(commissioningNextStep({ ...result, passed: true, stages: [{ stage: 'AUTH', status: 'SKIPPED' }] }), /unverified/);
  assert.match(commissioningNextStep({ ...result, passed: true, stages: [{ stage: 'REACH', status: 'PASSED' }] }), /Add Data/);
  assert.equal(commissioningNextStep({ ...result, passed: true, stages: [{ stage: 'MAP', status: 'PASSED' }] }), '');
});
