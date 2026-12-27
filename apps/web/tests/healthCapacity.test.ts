import test from 'node:test';
import assert from 'node:assert/strict';
import { brokerMeasurement, capacityPercent, capacityStatus } from '../src/features/administration/healthCapacity';

test('unlimited and unknown cgroup limits do not imply pressure or a percentage', () => {
  assert.deepEqual(capacityStatus({ used: 481, limit: null, limit_state: 'UNLIMITED', pressure: 'UNKNOWN' }),
    { limit: null, state: 'UNLIMITED', percent: null, label: 'No cgroup limit set' });
  assert.deepEqual(capacityStatus({ used: 481, limit: null, limit_state: 'UNKNOWN', pressure: 'UNKNOWN' }),
    { limit: null, state: 'UNKNOWN', percent: null, label: 'Limit unknown' });
  assert.equal(capacityStatus(null).percent, null);
});

test('measured disk and memory limits retain pressure and percentages', () => {
  assert.equal(capacityStatus({ used: 810, limit: 1000, limit_state: 'LIMITED', pressure: 'WARNING' }).percent, 81);
  assert.equal(capacityStatus({ used: 0, total: 1000, pressure: 'NORMAL' }).percent, 0);
});

test('no upward rounding into warning or critical states', () => {
  for (const pct of [79.5, 79.99, 80, 94.99, 95]) {
    assert.equal(capacityStatus({ used: pct * 100, total: 10000, pressure: 'NORMAL' }).percent, pct);
  }
  assert.equal(capacityPercent(79.999), '<80%');
  assert.equal(capacityPercent(94.999), '<95%');
  assert.equal(capacityPercent(80), '80%');
  assert.equal(capacityPercent(95), '95%');
});

test('missing, stale and failed probes cannot be interpreted as measured queue depths', () => {
  const states = ['NOT_CONFIGURED', 'PENDING', 'STALE', 'FAILED', 'PARTIAL', 'MEASURED', undefined];
  assert.equal(new Set(states.map(brokerMeasurement)).size, states.length);
});
