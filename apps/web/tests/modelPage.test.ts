import assert from 'node:assert/strict';
import test from 'node:test';
import { modelPage } from '../src/pages/13_DataModels/modelPage';

test('model pages retain their index on refresh and clamp after results disappear', () => {
  const rows = Array.from({ length: 62 }, (_, i) => i);
  assert.deepEqual(modelPage(rows, 1), { page: 1, count: 3, rows: rows.slice(25, 50) });
  assert.deepEqual(modelPage(rows.slice(0, 30), 2), { page: 1, count: 2, rows: rows.slice(25, 30) });
  assert.deepEqual(modelPage([], 3), { page: 0, count: 1, rows: [] });
  assert.throws(() => modelPage(rows, 0, 0));
});
