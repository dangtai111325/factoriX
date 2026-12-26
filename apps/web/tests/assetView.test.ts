import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { ResourceNode, SignalItem } from '../src/types';
import { assetView, signalOwner } from '../src/pages/04_KnowledgeGraph/assetView';

const asset = (id: string, parentId: string | null) => ({ id, parentId, name: id } as ResourceNode);
const tree = [asset('zone', null), asset('line', 'zone'), asset('machine', 'line'), asset('other', 'zone')];

test('all roots and descendants are visible by default, including wide branches', () => {
  const resources = [...tree, ...Array.from({ length: 900 }, (_, i) => asset(String(i), 'other'))];
  assert.equal(new Set(assetView(resources).map(r => r.id)).size, resources.length);
  assert.deepEqual(assetView(tree, 'line').map(r => r.id).sort(), ['line', 'machine', 'zone']);
  assert.equal(assetView(tree, 'line', 'other').length, 4);
});

test('a signal opens its exact asset at any level, never a namesake or an inaccessible origin', () => {
  const signals = tree.map(r => ({ id: 's-' + r.id, name: 'Speed', resourceId: r.id } as SignalItem));
  for (const r of tree) assert.equal(signalOwner(tree, signals, 's-' + r.id), r.id);
  assert.equal(signalOwner(tree.slice(1), signals, 's-zone'), undefined);
  assert.equal(signalOwner(tree, signals, 'Speed'), undefined);
});
