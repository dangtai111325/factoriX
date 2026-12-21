import test from 'node:test';
import assert from 'node:assert/strict';
import { summarizeEdges } from '../src/features/dashboard/widgets/edgeHealth';

const signal = { id: 'a', originInstallationId: 'one', originLabel: 'Factory', quality: 'GOOD',
  freshness: 'FRESH', lastAcquiredAt: '2026-12-21T17:45:00Z', linkStatus: 'ONLINE' };

test('Edge health derives scope from current signal IDs and separates duplicate labels', () => {
  const other = { ...signal, id: 'b', originInstallationId: 'two' };
  const states = [signal, other, { ...signal, id: 'c', freshness: 'DELAYED', lastAcquiredAt: '2026-12-21T17:44:55Z' },
    { ...signal, id: 'd', quality: 'BAD', lastAcquiredAt: '' }];
  const [one, two] = summarizeEdges(states, ['a', 'a', 'c', 'b']);
  assert.deepEqual([one.id, one.fresh, one.total, one.missingTime], ['one', 1, 3, 1]);
  assert.equal(one.oldest, Date.parse('2026-12-21T17:44:55Z'));
  assert.deepEqual([two.id, two.fresh, two.total], ['two', 1, 1]);
  assert.deepEqual(summarizeEdges(states.slice(1), ['a']), []);
  assert.deepEqual(summarizeEdges([{ ...signal, originInstallationId: undefined }], ['a']), []);
});
