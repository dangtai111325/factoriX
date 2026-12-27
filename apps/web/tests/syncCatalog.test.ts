import test from 'node:test';
import assert from 'node:assert/strict';
import { mirrorOptions, resourcePaths, sourceMatches, upsertRule } from '../src/pages/16_Edge/syncCatalog';
import type { EdgeMirrorTabsResponse } from '../src/features/edge/types';

const catalog = {
  origin_installation_id: 'east', models: [],
  resources: [
    { name: 'Operations', code: 'OPS', center_id: 'root', origin_id: 'orig1', status: 'ACTIVE' },
    { name: 'Unit', code: 'UNIT-MAIN', center_id: 'machine', mapped_parent_id: 'root', origin_id: 'orig2', status: 'ACTIVE' },
  ],
  signals: [
    { key: 'power', mapped_resource_id: 'machine', origin_id: 'source', center_id: 'mirror', unit: 'kW', history_capable: true, status: 'ACTIVE' },
    { key: 'power', mapped_resource_id: 'root', origin_id: 'other', status: 'ARCHIVED' },
  ],
} as unknown as EdgeMirrorTabsResponse;

test('reject stale origin and show complete paths using mapped IDs but submit only source IDs', () => {
  assert.throws(() => mirrorOptions(catalog, 'west'));
  const options = mirrorOptions(catalog, 'east');
  assert.deepEqual(options.signal, [{ id: 'source', canHistory: true, label: 'Operations (OPS) / Unit (UNIT-MAIN) / power · kW' }]);
  assert.ok(sourceMatches(options.signal[0], 'unit-main POWER'));
  assert.ok(sourceMatches(options.signal[0], 'source'));
  assert.ok(!sourceMatches(options.signal[0], 'mirror'));
});

test('missing ancestor and cycle cannot hang source list', () => {
  const paths = resourcePaths([{ id: 'x', name: 'X', code: 'X', parent_id: 'x' }, { id: 'y', name: 'Y', code: 'Y', parent_id: 'gone' }]);
  assert.deepEqual([...paths.values()], ['X', 'Y']);
});

test('mode edit keeps rule identity and unrelated fields intact', () => {
  const saved = upsertRule([
    { selector_id: 'a', selector_kind: 'model', mode: 'LOCAL_ONLY', rule_id: 'known' },
    { selector_id: 'a', selector_kind: 'field', mode: 'LOCAL_ONLY', field_path: 'rate' },
  ], { selector_id: 'a', selector_kind: 'model', mode: 'LATEST' });
  assert.equal(saved.length, 2);
  assert.equal(saved[0].rule_id, 'known');
  assert.equal(saved[0].mode, 'LATEST');
  assert.equal(saved[1].mode, 'LOCAL_ONLY');
});
