import type { ResourceNode } from '../types';

export type ResourceOption = { id: string; code: string; name: string };
type PathNode = ResourceOption & Partial<Pick<ResourceNode, 'parentId' | 'originLabel' | 'edgeLabel'
  | 'mountAlias' | 'originInstallationId' | 'mirrored' | 'siteId'>>;

export function searchResource(value: string) {
  return value.toLowerCase().replace(/[\s_\-‐‑–]+/g, '');
}

function named(item: ResourceOption) {
  return item.code && item.code !== item.name ? item.name + ' (' + item.code + ')' : item.name || item.code;
}

/** Resolve IDs against one authorized tree only. Broken or cyclic ancestors
 * must not hide the resource or attach it to a guessed site. */
export function resourceChoices(options: ResourceOption[], tree: PathNode[], localLabel: string) {
  const nodes = new Map(tree.map(r => [r.id, r]));
  const counts = new Map<string, number>();
  const choices = options.map(item => {
    const match = nodes.get(item.id);
    const parts = [named(item)];
    const seen = new Set([item.id]);
    let parent = match?.parentId;
    while (parent) {
      const node = nodes.get(parent);
      if (!node || seen.has(parent) || seen.size >= 64) { parts.unshift('…'); break; }
      seen.add(parent);
      parts.unshift(named(node));
      parent = node.parentId;
    }
    const edge = match?.originLabel || match?.edgeLabel;
    const mirror = match?.mirrored || match?.originInstallationId || edge;
    const origin = !match ? 'Path unavailable'
      : mirror ? [match.mountAlias, edge && edge !== match.mountAlias ? edge : null].filter(Boolean).join(' · ')
        || 'Edge ' + (match.originInstallationId?.slice(0, 8) || 'unknown')
      : localLabel;
    const site = match?.siteId && !seen.has(match.siteId) && nodes.get(match.siteId);
    const label = [origin, site && named(site), parts.join(' / ')].filter(Boolean).join(' · ');
    counts.set(label, (counts.get(label) || 0) + 1);
    return { id: item.id, label, missing: !match };
  });
  return choices.map(({ id, label, missing }) => ({
    id, label: missing || (counts.get(label) || 0) > 1 ? label + ' · ' + id : label,
  }));
}
