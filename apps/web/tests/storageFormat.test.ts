import test from 'node:test';
import assert from 'node:assert/strict';
import { formatBytes } from '../src/lib/format';

test('storage uses IEC units and keeps missing measurements distinct from zero', () => {
  assert.equal(formatBytes(1024 ** 3), '1.00 GiB');
  assert.equal(formatBytes(1024 ** 2), '1.00 MiB');
  assert.equal(formatBytes(0), '0 B');
  assert.equal(formatBytes(null), '—');
  assert.equal(formatBytes(undefined), '—');
  assert.equal(formatBytes(-1), '—');
});
