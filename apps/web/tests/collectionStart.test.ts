import assert from 'node:assert/strict';
import test from 'node:test';
import { collectionFieldIssue, collectionRequestId, verifyCollectionReceipt } from '../src/pages/06_AddDataWizard/collectionStart';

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

test('a rejected field links to its editor only on the unmodified target', () => {
  const targets = ['M1', 'M2', 'M3'].map((name) => ({ name, rows: [{ id: 'first', key: 'temperature' }, { id: 'second', key: 'rpm' }] }));
  const issue = collectionFieldIssue([{ path: 'targets[2].items[1].key', code: 'DUPLICATE' }], targets);
  assert.match(issue!.message, /M3 \/ rpm/);
  assert.match(issue!.message, /Signals/);
  assert.equal(issue!.editor, undefined);
  for (const [suffix, cell] of [['key', 'key'], ['unit', 'unit'], ['data_type', 'type'], ['source_field.address', 'address']]) {
    const primary = collectionFieldIssue([{ path: 'targets[0].items[1].' + suffix, code: 'INVALID' }], targets);
    assert.deepEqual(primary?.editor, { id: 'second', key: 'rpm', cell });
  }
  for (const path of ['targets[3].items[1].key', 'targets[0].items[9]', 'unrelated', 'targets[0].items[1]key']) {
    assert.equal(collectionFieldIssue([{ path, code: 'DUPLICATE' }], targets), undefined);
  }
  assert.equal(collectionFieldIssue([], targets), undefined);
});
