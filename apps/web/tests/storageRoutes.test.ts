import assert from 'node:assert/strict';
import test from 'node:test';
import { createPath, matchRoutes } from 'react-router-dom';
import { legacyCatalogTarget, storageObjectPath } from '../src/lib/storageRoutes';

test('legacy catalog bookmarks resolve the same storage ID with exactly one encoding', () => {
  const query = { search: '?from=historian&tag=A%26B&tag=B%C3%ACnh', hash: '#ddl' };
  for (const [segment, id] of [
    ['stable%3Aprocess_realtime.analog_samples', 'stable:process_realtime.analog_samples'],
    ['stable:process_summary.unit_balance', 'stable:process_summary.unit_balance'],
    ['db%3Aplant%20one', 'db:plant one'],
    ['subtable%3Adb.%C4%91i%E1%BB%87n%231%3Fx', 'subtable:db.điện#1?x'],
    ['db%3Avery%2520literal', 'db:very%20literal'],
  ]) {
    const bookmark = { pathname: '/historian/catalog/' + segment, ...query };
    const match = matchRoutes([{ path: '/historian/catalog/:id' }], bookmark);
    assert.equal(match?.[0].params.id, id);
    const target = legacyCatalogTarget(match[0].params.id, bookmark);
    assert.equal(createPath(target), storageObjectPath(id) + query.search + query.hash);
    const resolved = matchRoutes([{ path: '/historian/storage/object/:objectId' }], target);
    assert.equal(resolved?.[0].params.objectId, id);
  }
});

test('an absent catalog object ID returns to Storage without a phantom object', () => {
  assert.equal(createPath(legacyCatalogTarget(undefined, { search: '?tab=objects', hash: '' })),
    '/historian/storage?tab=objects');
});
