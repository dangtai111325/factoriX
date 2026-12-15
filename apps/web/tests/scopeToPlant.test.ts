import test from 'node:test';
import assert from 'node:assert/strict';
import { scopeToPlant } from '../src/store/AppContext';
import type { ResourceNode } from '../src/types';

function node(id: string, type: ResourceNode['type'], parentId?: string): ResourceNode {
  return { id, code: id, name: id, type, parentId, status: 'idle' };
}

test('site scope keeps unassigned machines and excludes the other site subtree', () => {
  const resources = [
    node('enterprise', 'enterprise'), node('dn', 'site', 'enterprise'),
    node('dn-machine', 'machine', 'dn'), node('other', 'site', 'enterprise'),
    node('other-line', 'line', 'other'), node('other-machine', 'machine', 'other-line'),
    node('unassigned', 'machine'),
  ];
  assert.deepEqual(scopeToPlant(resources, 'dn').map((r) => r.id),
    ['enterprise', 'dn', 'dn-machine', 'unassigned']);
  assert.deepEqual(scopeToPlant(resources, ''), resources);
});
