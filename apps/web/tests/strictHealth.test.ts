import test from 'node:test';
import assert from 'node:assert/strict';
import { strictHealth } from '../src/pages/13_DataModels/strictHealth';
import { tryParse } from '../src/pages/13_DataModels/json';

const now = Date.parse('2026-12-21T16:58:00Z');
const body = (status: string, coverage: string, reason?: string) =>
  tryParse(JSON.stringify({ status, coverage, reason, evaluated_at: new Date(now).toISOString() }));

test('strict evaluation badge follows coverage and reason even with all inputs online', () => {
  const valid = body('VALID', '2/2');
  assert.equal(strictHealth(valid, now + 5000).valid, true);
  assert.equal(strictHealth(valid, now + 5001).valid, false);
  assert.equal(strictHealth(null, now).valid, false);
  assert.match(strictHealth(body('INCOMPLETE', '2/2', 'TIME_SKEW'), now).text, /timestamps/);
  assert.equal(strictHealth(body('INCOMPLETE', '1/2', 'AGE_EXCEEDED'), now).valid, false);
  assert.equal(strictHealth(body('INCOMPLETE', '0/2'), now).valid, false);
});

test('a revoked input points to source permissions and clears after recovery', () => {
  const denied = strictHealth(body('INCOMPLETE', '1/2', 'UNAUTHORIZED'), now);
  assert.equal(denied.valid, false);
  assert.match(denied.text, /Edge sharing.*1\/2/);
  assert.equal(strictHealth(body('VALID', '2/2'), now).text, 'Valid · 2/2');
  assert.match(strictHealth(body('INCOMPLETE', '2/2', 'INVALID_DENOMINATOR'), now).text, /flow rate/);
});
