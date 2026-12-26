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

test('two origins paginate 51 siblings independently and can reveal the last matching asset without duplicates', () => {
  const node = (id: string, parentId: string | null) => ({ id, parentId, name: parentId ? 'KF-301' : id, code: id } as ResourceNode);
  const rows = [node('F01', null), node('F02', null), ...['F01', 'F02'].flatMap(origin =>
    Array.from({ length: 51 }, (_, i) => node(origin + '-' + String(i).padStart(2, '0'), origin)))];
  const children = indexChildren(rows);
  const view = (pages: Record<string, number>, reveal = '') => visibleBranch(rows, children, pages, '', reveal).map(r => r.id);
  assert.deepEqual(view({}), ['F01', 'F02']);
  const one = view({ F01: 1, F02: 1 });
  const more = view({ F01: 3, F02: 1 });
  assert.equal(new Set(more).size, 73);
  assert.deepEqual(one.filter(id => id.startsWith('F02')), more.filter(id => id.startsWith('F02')));
  assert.equal(view({ F01: 0, F02: 1 }, 'F01-50').filter(id => id.startsWith('F01-')).length, 1);
});

test('initial visible set is bounded for 900, 1800 and 3600 assets', () => {
  for (const size of [900, 1800, 3600]) {
    const tree = Array.from({ length: size }, (_, i) => ({ id: String(i), parentId: i ? '0' : null, name: String(i) } as ResourceNode));
    assert.equal(visibleBranch(tree, indexChildren(tree), {}, '', '').length, 21);
  }
});
