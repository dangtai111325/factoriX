import test from 'node:test';
import assert from 'node:assert/strict';
import { viewStorageSearch } from '../src/components/shell/storageSearch';

const page = { query: 'plant', items: [{ id: '1', physical_name: 'plant', object_type: 'database' }], total: 14 };

test('a previous page cannot be selected during debounce or after a late response', () => {
  const waiting = { items: [], total: 0, loading: true };
  assert.deepEqual(viewStorageSearch('other', page), waiting);
  assert.deepEqual(viewStorageSearch('other', null), waiting);
  assert.deepEqual(viewStorageSearch('plant', page), { items: page.items, total: 14, loading: false });
});

test('short, closed and completed empty searches expose no stale rows or counts', () => {
  const idle = { items: [], total: 0, loading: false };
  for (const query of ['', 'x']) assert.deepEqual(viewStorageSearch(query, page), idle);
  assert.deepEqual(viewStorageSearch('other', { query: 'other', items: [], total: 0 }), idle);
});
