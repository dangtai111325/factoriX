import assert from 'node:assert/strict';
import { test } from 'node:test';
import { indexChildren, visibleBranch } from '../src/pages/04_KnowledgeGraph/progressiveTree';
import type { ResourceNode } from '../src/types';

test('a collapsed 900-resource branch reveals only the requested path', () => {
  const node = (id: string, parentId: string | null) => ({ id, parentId, name: id } as ResourceNode);
  const tree = [node('root', null), ...Array.from({ length: 900 }, (_, i) => node('asset-' + i, 'root')),
    node('machine', 'asset-899')];
  const children = indexChildren(tree);
  const initial = visibleBranch(tree, children, {}, '', '');
  assert.equal(initial.length, 21);
  assert.equal(visibleBranch(tree, children, {root: 2}, '', '').length, 41);
  const selected = visibleBranch(tree, children, {root: 0}, '', 'machine');
  assert.deepEqual(selected.map(r => r.id).sort(), ['asset-899', 'machine', 'root']);
});
