import test from 'node:test';
import assert from 'node:assert/strict';
import { replicationAccess } from '../src/pages/16_Edge/replicationAccess';

test('replication writes cannot be inferred from visibility, collection, or connection operation', () => {
  for (const permissions of [undefined, [], ['metadata.read', 'config.write', 'connections.operate']]) {
    assert.deepEqual(replicationAccess(permissions), { manageSync: false, manageFleet: false, rename: false });
  }
});

test('fleet, sync and local administration controls require their own grants', () => {
  assert.deepEqual(replicationAccess(['fleet.write']), { manageFleet: true, manageSync: false, rename: false });
  assert.deepEqual(replicationAccess(['sync.write']), { manageFleet: false, manageSync: true, rename: false });
  assert.deepEqual(replicationAccess(['admin.system']), { manageFleet: false, manageSync: false, rename: true });
  assert.deepEqual(replicationAccess(['admin.system', 'sync.write', 'fleet.write']),
    { manageFleet: true, manageSync: true, rename: true });
});
