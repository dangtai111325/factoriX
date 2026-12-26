import type { Edge, Node, XYPosition } from '@xyflow/react';

// Leave room between the handles for the relation badge and its two bends.
const COLUMN = 420;
const ROW = 112;
const WIDTH = 220;
const HEIGHT = 96;
const treeRelations = new Set(['CONTAINS', 'HAS_SIGNAL', 'COLLECTED_VIA', 'USED_IN']);

/**
 * Place a forest in display order, with each subtree occupying a separate band.
 * Center each level independently, so two plants stay together even with hundreds of machines.
 * Extra relationships can connect across bands but never change the hierarchy.
 */
export function assetLayout(nodes: Node[], edges: Edge[], pinned: ReadonlyMap<string, XYPosition>) {
  const children = new Map(nodes.map(node => [node.id, [] as string[]]));
  const owned = new Set<string>();
  for (const { source, target, data } of edges) {
    if (!treeRelations.has(String(data?.relation_code)) || owned.has(target)
      || !children.has(source) || !children.has(target) || source === target) continue;
    children.get(source)!.push(target);
    owned.add(target);
  }

  const positions = new Map<string, XYPosition>();
  const seen = new Set<string>();
  const levels: string[][] = [];
  // Visit siblings in catalog order, keeping each parent's children together.
  // A second pass includes detached components without looping on malformed cycles.
  function visit(root: string) {
    if (seen.has(root)) return;
    const queue = [{ id: root, depth: 0 }];
    for (let i = 0; i < queue.length; i++) {
      const { id, depth } = queue[i];
      if (seen.has(id)) continue;
      seen.add(id);
      (levels[depth] ??= []).push(id);
      for (const child of children.get(id)!) queue.push({ id: child, depth: depth + 1 });
    }
  }
  for (const { id } of nodes) if (!owned.has(id)) visit(id);
  for (const { id } of nodes) visit(id);
  const byId = new Map(nodes.map(n => [n.id, n]));
  levels.forEach((level, depth) => {
    // An isolated telemetry column follows the expanded asset rather than jumping to the middle.
    const first = byId.get(level[0])!;
    const anchor = first.type === 'telemetryGroup' ? positions.get(String(first.data.resourceId)) : undefined;
    const center = level.length === 1 && anchor ? anchor.y : 0;
    level.forEach((id, index) => positions.set(id, {
      x: depth * COLUMN, y: center + (index - (level.length - 1) / 2) * ROW,
    }));
  });

  // A dragged node takes priority over new automatic placements.
  const reserved = nodes.flatMap(({ id }) => pinned.has(id) ? [pinned.get(id)!] : []);
  const occupied = new Set<string>();
  return nodes.map(node => {
    const position = pinned.get(node.id) ?? positions.get(node.id)!;
    if (reserved.length && !pinned.has(node.id)) {
      while (reserved.some(p => Math.abs(p.x - position.x) < WIDTH + 16 && Math.abs(p.y - position.y) < HEIGHT + 16)
        || occupied.has(`${position.x},${position.y}`)) position.y += ROW;
      occupied.add(`${position.x},${position.y}`);
    }
    return { ...node, initialWidth: WIDTH, initialHeight: HEIGHT, position };
  });
}
