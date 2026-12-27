import assert from 'node:assert/strict';
import test from 'node:test';
import { confirmCopies, copyPlan } from '../src/pages/13_DataModels/copyPlan';
import type { DuplicateOutcome } from '../src/pages/13_DataModels/types';

const row = (id: string) => ({
  targetId: id, fingerprint: id.repeat(64), createdName: 'Speed ' + id,
  replaced: 1, unmatched: [], unmatchedFields: 0, skipped: false, createdId: null,
} as DuplicateOutcome);

test('retarget approvals are bound to exact target, name and fingerprint, independent of order', () => {
  const approvals = copyPlan(['a', 'b'], [row('b'), row('a')]);
  assert.deepEqual(approvals.a, { name: 'Speed a', fingerprint: 'a'.repeat(64) });
  assert.deepEqual(approvals.b, { name: 'Speed b', fingerprint: 'b'.repeat(64) });
  for (const entries of [
    [row('a')], [row('a'), row('a')], [row('a'), row('c')],
    [row('a'), { ...row('b'), fingerprint: undefined }],
    [row('a'), { ...row('b'), targetId: null }],
  ]) assert.throws(() => copyPlan(['a', 'b'], entries));
});

test('a malformed response cannot look like a successful duplication', () => {
  const copied = { ...row('a'), createdId: 'model-a' };
  confirmCopies(['a', 'b'], [copied, { ...row('b'), skipped: true }]);
  assert.throws(() => confirmCopies(['a', 'b'], [copied]));
  assert.throws(() => confirmCopies(['a', 'b'], [copied, copied]));
  assert.throws(() => confirmCopies(['a'], [row('a')]));
});
