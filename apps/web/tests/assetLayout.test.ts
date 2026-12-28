import assert from 'node:assert/strict';
import test from 'node:test';
import type { Node, Edge } from '@xyflow/react';
import { assetLayout } from '../src/pages/04_KnowledgeGraph/assetLayout';

const node = (id: string): Node => ({ id, data: {}, position: { x: 0, y: 0 } });
const edge = (source: string, target: string, relation_code = 'CONTAINS'): Edge =>
  ({ id: source + target, source, target, data: { relation_code } });

test('sibling subtrees occupy disjoint rows and wires stay in order in every column', () => {
  const nodes: Node[] = [];
  const edges: Edge[] = [];
  for (const root of ['Edge Alpha', 'Edge Beta']) {
    nodes.push(node(root));
    for (let i = 0; i < 6; i++) {
      const line = root + '-' + i;
      nodes.push(node(line));
      edges.push(edge(root, line));
      for (let j = 0; j < 7; j++) {
        const machine = line + '-' + j;
        nodes.push(node(machine));
        edges.push(edge(line, machine));
      }
    }
  }
  const placed = assetLayout(nodes, edges, new Map());
  assert.deepEqual(placed, assetLayout(nodes, edges, new Map()));
  assert.equal(Math.abs(placed[0].position.y), 56);
  const pos = new Map(placed.map(n => [n.id, n.position]));
  for (const a of placed) for (const b of placed) {
    if (a.id !== b.id && a.position.x === b.position.x) assert.ok(Math.abs(a.position.y - b.position.y) >= 112);
  }
  for (const a of edges) for (const b of edges) {
    const p = pos.get(a.source)!;
    const q = pos.get(b.source)!;
    if (p.x !== q.x || p.y >= q.y) continue;
    assert.ok(pos.get(a.target)!.y < pos.get(b.target)!.y);
  }
});

test('opening a line and a machine respects dragged positions and ignores cross-links for ordering', () => {
  const nodes = ['line', 'machine', 'line-data', 'machine-data'].map(node);
  const links = [edge('line', 'machine'), edge('line', 'line-data', 'HAS_SIGNAL'), edge('machine', 'machine-data', 'HAS_SIGNAL')];
  const moved = new Map([['machine', { x: 420, y: 128 }]]);
  const result = assetLayout(nodes, links, moved);
  assert.deepEqual(result, assetLayout(nodes, [edge('machine', 'line', 'FEEDS'), ...links], moved));
  assert.deepEqual(result[1].position, moved.get('machine'));
  assert.notDeepEqual(result[2].position, moved.get('machine'));
  assert.equal(assetLayout(nodes, [...links, edge('machine', 'line')], new Map()).length, nodes.length);
});
