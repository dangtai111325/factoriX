import assert from 'node:assert/strict';
import test from 'node:test';
import { collectionFieldHint, collectionRequestId, verifyCollectionReceipt } from '../src/pages/06_AddDataWizard/collectionStart';

test('one request ID survives a lost response and matches complete target counts', () => {
  const id = collectionRequestId();
  assert.match(id, /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/);
  assert.equal(collectionRequestId(id), id);
  assert.notEqual(collectionRequestId(), id);
  const receipt = { request_id: id, job_id: 'job', resource_id: 'first', counts: [2, 1, 3], count: 6 };
  verifyCollectionReceipt(receipt, id, [2, 1, 3]);
  verifyCollectionReceipt(receipt, id);
  assert.throws(() => verifyCollectionReceipt(receipt, 'other'));
  assert.throws(() => verifyCollectionReceipt(receipt, id, [1, 2, 3]));
  assert.throws(() => verifyCollectionReceipt({ ...receipt, count: 5 }, id));
  assert.throws(() => verifyCollectionReceipt({ ...receipt, counts: [6, 0] }, id));
});

test('a failed target identifies the specific machine and duplicate field', () => {
  const targets = ['M1', 'M2', 'M3'].map((name) => ({ name, rows: [{ key: 'temperature' }, { key: 'rpm' }] }));
  const hint = collectionFieldHint([{ path: 'targets[2].items[1].key', code: 'DUPLICATE' }], targets);
  assert.match(hint, /M3 \/ rpm/);
  assert.match(hint, /Signals/);
  assert.equal(collectionFieldHint([], targets), '');
});
