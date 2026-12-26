import type { Edge, Node, XYPosition } from '@xyflow/react';

// Leave room between the handles for the relation badge and its two bends.
const COLUMN = 420;
const ROW = 128;
const WIDTH = 220;
const HEIGHT = 96;
const treeRelations = new Set(['CONTAINS', 'HAS_SIGNAL', 'COLLECTED_VIA', 'USED_IN']);

/**
 * Place a forest in display order, with each subtree occupying a separate band.
 * An asset stays level with its middle child so the branch is legible at normal zoom.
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
  let nextRow = 0;
  // Explicit post-order traversal also handles a deep tree or a malformed cycle.
  const visit = (root: string) => {
    if (seen.has(root)) return;
    const stack = [{ id: root, depth: 0, returning: false }];
    while (stack.length) {
      const { id, depth, returning } = stack.pop()!;
      const branch = children.get(id)!;
      if (returning) {
        const middle = branch[Math.floor(branch.length / 2)];
        const row = positions.get(middle)?.y ?? nextRow++ * ROW;
        positions.set(id, { x: depth * COLUMN, y: row });
      } else if (!seen.has(id)) {
        seen.add(id);
        stack.push({ id, depth, returning: true });
        for (let i = branch.length - 1; i >= 0; --i) {
          stack.push({ id: branch[i], depth: depth + 1, returning: false });
        }
      }
    }
    nextRow += 1;
  };
  for (const { id } of nodes) if (!owned.has(id)) visit(id);
  for (const { id } of nodes) visit(id);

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
