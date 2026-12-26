import type { ResourceNode } from '../../types';
import { ancestorPath, compareResourcesByName } from '../../utils/resourceHierarchy';

export const BRANCH_PAGE = 20;

export function indexChildren(resources: ResourceNode[]): Map<string, ResourceNode[]> {
  const ids = new Set(resources.map(item => item.id));
  const children = new Map<string, ResourceNode[]>();
  for (const item of resources) {
    const parent = item.parentId && ids.has(item.parentId) ? item.parentId : '';
    const siblings = children.get(parent) ?? [];
    siblings.push(item);
    children.set(parent, siblings);
  }
  for (const siblings of children.values()) siblings.sort(compareResourcesByName);
  return children;
}

export function visibleBranch(resources: ResourceNode[], children: Map<string, ResourceNode[]>,
  pages: Readonly<Record<string, number>>, focusId: string, revealId: string): ResourceNode[] {
  const byId = new Map(resources.map(r => [r.id, r]));
  const roots = children.get('') ?? [];
  const visible = new Map<string, ResourceNode>();
  const add = (r: ResourceNode) => { visible.set(r.id, r); };
  const pinned = [focusId, revealId].filter(id => id && byId.has(id));
  if (focusId && byId.has(focusId)) {
    for (const id of ancestorPath(resources, focusId)) { const node = byId.get(id); if (node) add(node); }
  } else {
    roots.slice(0, (pages[''] ?? 1) * BRANCH_PAGE).forEach(add);
  }
  for (const id of pinned) {
    for (const ancestor of ancestorPath(resources, id)) { const node = byId.get(ancestor); if (node) add(node); }
    add(byId.get(id)!);
  }
  const queue = [...visible.values()];
  const visited = new Set<string>();
  for (let i = 0; i < queue.length; i += 1) {
    const item = queue[i];
    if (visited.has(item.id)) continue;
    visited.add(item.id);
    const openByDefault = item.id === focusId || (!focusId && roots.length === 1 && item.id === roots[0].id);
    const page = pages[item.id] ?? (openByDefault ? 1 : 0);
    for (const child of (children.get(item.id) ?? []).slice(0, BRANCH_PAGE * page)) {
      if (!visible.has(child.id)) { add(child); queue.push(child); }
    }
  }
  return [...visible.values()];
}
