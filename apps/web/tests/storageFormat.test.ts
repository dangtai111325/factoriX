import test from 'node:test';
import assert from 'node:assert/strict';
import { formatBytes } from '../src/lib/format';
import { isSystemStorageName } from '../src/lib/storagePhysicalApi';

test('storage uses IEC units and keeps missing measurements distinct from zero', () => {
  assert.equal(formatBytes(1024 ** 3), '1.00 GiB');
  assert.equal(formatBytes(1024 ** 2), '1.00 MiB');
  assert.equal(formatBytes(0), '0 B');
  assert.equal(formatBytes(null), '—');
  assert.equal(formatBytes(undefined), '—');
  assert.equal(formatBytes(-1), '—');
});


test('storage breakdown can use the same decimals for total and components', () => {
  assert.equal(formatBytes(21 * 1024 ** 3, 2), '21.00 GiB');
  assert.equal(formatBytes(1024 ** 2, 2), '1.00 MiB');
  assert.equal(formatBytes(0, 2), '0 B');
  assert.equal(formatBytes(null, 2), '—');
});

test('replica history is read-only without reserving all user-defined rep_ names', () => {
  for (const type of ['bool', 'int64', 'float64', 'string', 'json']) {
    assert.ok(isSystemStorageName(`rep_${type}`));
    assert.ok(isSystemStorageName(`rep_signal_operational_${type}_${'a'.repeat(32)}`));
  }
  assert.equal(isSystemStorageName('rep_daily'), false);
});
