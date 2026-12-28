import type { ResourceTreeNode } from '../../../components/tree/resourceTree';
import type { CatalogIndex } from '../rules';
import type { CatalogResource, CatalogSignal } from '../types';

type Node = ResourceTreeNode<CatalogResource>;

/** Match the equipment catalog's treatment of spaces, underscores and hyphens. */
export function modelSearchTerm(value: string) {
  return value.trim().toLowerCase().replace(/[\s_\-‐‑–]+/g, '');
}

/** A matching resource exposes its full subtree, a matching signal only its ancestors. */
export function searchModelSources(roots: Node[], index: CatalogIndex, query: string) {
  const text = modelSearchTerm(query);
  if (!text) return { roots, signals: index.signalsOf, count: index.catalog.signals.length };
  const signals = new Map<string, CatalogSignal[]>();
  const matches = (...values: string[]) => values.some(value => modelSearchTerm(value).includes(text));
  let count = 0;
  const filter = (nodes: Node[], parentMatched: boolean): Node[] => {
    const visible: Node[] = [];
    for (const { resource, children } of nodes) {
      const found = parentMatched || matches(resource.name, resource.code, resource.id);
      const own = index.signalsOf.get(resource.id) ?? [];
      const selected = found ? own : own.filter(s => matches(s.name, s.key, s.id));
      const descendants = filter(children, found);
      if (found || selected.length || descendants.length) {
        visible.push({ resource, children: descendants });
        signals.set(resource.id, selected);
        count += selected.length;
      }
    }
    return visible;
  };
  const visible = filter(roots, false);
  return { roots: visible, signals, count };
}
