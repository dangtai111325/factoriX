import test from 'node:test';
import assert from 'node:assert/strict';
import { capacityStatus } from '../src/features/administration/healthCapacity';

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
