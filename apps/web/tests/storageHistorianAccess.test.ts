import assert from 'node:assert/strict';
import test from 'node:test';
import { canSaveHistoryViews } from '../src/pages/historian/access';
import { canWriteStorage, storageActions } from '../src/pages/storage-management/access';

test('storage and saved views require their own explicit write permissions', () => {
  for (const permissions of [
    undefined,
    [],
    ['storage.read', 'history.read'],
    ['storage.read', 'history.read', 'connections.operate', 'models.operate'],
    ['admin.system', 'config.write'],
    ['audit.read'],
  ]) {
    assert.equal(canWriteStorage(permissions), false);
    assert.equal(canSaveHistoryViews(permissions), false);
  }
  assert.equal(canWriteStorage(['storage.write']), true);
  assert.equal(canSaveHistoryViews(['storage.write']), false);
  assert.equal(canSaveHistoryViews(['history.write']), true);
  assert.equal(canWriteStorage(['history.write']), false);
});

test('read-only storage menus retain detail and Historian links but never editing controls', () => {
  const items = ['view', 'edit', 'hist', 'dup', 'newst', 'newsub', 'bulk', 'dupst', 'sep1', 'life', 'future']
    .map(key => ({ key }));
  assert.deepEqual(storageActions(items, false).map(item => item.key), ['view', 'hist']);
  assert.deepEqual(storageActions(items, true), items);
});
