import type { BrowseNode } from '../../lib/commissioning';

export type OpcPath = Array<{ nodeId: string; label: string }>;
export interface VisitedFolder { path: OpcPath; nodes: BrowseNode[] }
export interface OpcBookmark { connection: string; version: number; path: OpcPath }
export const objectsPath: OpcPath = [{ nodeId: 'i=85', label: 'Objects' }];

export function browseNodeLabel(node: BrowseNode): string {
  const name = node.display_name || node.browse_name;
  return name && name !== node.node_id ? name + ' (' + node.node_id + ')' : node.node_id;
}

export function confirmedPath(bookmark: OpcBookmark | undefined, id: string, version?: number): OpcPath | null {
  if (!bookmark || bookmark.connection !== id || bookmark.version !== version || !Array.isArray(bookmark.path)) return null;
  if (bookmark.path[0]?.nodeId !== 'i=85' || !bookmark.path.every((p) => p && typeof p.nodeId === 'string' && typeof p.label === 'string')) return null;
  return bookmark.path;
}

export function rememberFolder(history: VisitedFolder[], next: VisitedFolder): VisitedFolder[] {
  const node = next.path[next.path.length - 1]?.nodeId;
  const existing = history.filter((entry) => entry.path[entry.path.length - 1]?.nodeId !== node);
  return [next, ...existing].slice(0, 40);
}

export function findBrowsedNodes(history: VisitedFolder[], query: string) {
  const term = query.trim().toLowerCase();
  const matches: Array<{ node: BrowseNode; path: OpcPath }> = [];
  if (!term) return matches;
  for (const folder of history) {
    for (const node of folder.nodes) {
      if ([node.node_id, node.display_name, node.browse_name].some((value) => value?.toLowerCase().includes(term))) {
        matches.push({ node, path: folder.path });
      }
    }
  }
  return matches;
}
