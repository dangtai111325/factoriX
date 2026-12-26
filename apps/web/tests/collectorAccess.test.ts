import { test } from 'node:test';
import assert from 'node:assert/strict';
import { collectorAccess } from '../src/features/collector/collectorAccess';

const edge = { can_collect_ot: true, can_permanent_delete: true };
const center = { can_collect_ot: false, can_permanent_delete: false };

test('viewer may inspect Edge signals and connections without configuration or operation', () => {
  assert.deepEqual(collectorAccess(['metadata.read', 'history.read'], edge), {
    canRead: true, canConfigure: false, canOperate: false, canDelete: false,
  });
});

test('operator can operate connections but cannot add or edit data', () => {
  assert.deepEqual(collectorAccess(['metadata.read', 'connections.operate'], edge), {
    canRead: true, canConfigure: false, canOperate: true, canDelete: false,
  });
});

test('configuration and operation require explicit permission and Edge capability', () => {
  const permissions = ['metadata.read', 'config.write', 'connections.operate'];
  assert.deepEqual(collectorAccess(permissions, edge), {
    canRead: true, canConfigure: true, canOperate: true, canDelete: true,
  });
  assert.deepEqual(collectorAccess(permissions, center), {
    canRead: true, canConfigure: false, canOperate: false, canDelete: false,
  });
  assert.equal(collectorAccess(permissions, { can_collect_ot: true }).canDelete, false);
  assert.equal(collectorAccess(undefined, edge).canRead, false);
  assert.equal(collectorAccess(['config.write', 'connections.operate'], edge).canConfigure, false);
});
