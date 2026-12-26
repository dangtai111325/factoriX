import type { ConnectionItem, ResourceNode, SignalItem } from '../../types';
import { indexResources, type SortKey } from './signalCatalog';

export type CatalogReturn = {
  key: string;
  search: string;
  kind: 'all' | 'number' | 'integer' | 'boolean' | 'text';
  quality: 'all' | 'good' | 'uncertain' | 'bad' | 'stale' | 'paused' | 'no_data' | 'disabled';
  tree: string;
  sortKey: SortKey | null;
  sortDir: 'asc' | 'desc';
  page: number;
};

// Only the latest drill-down is retained. The authenticated session object is
// replaced on login. Never persist signal values, drafts, selections or search text.
const returns = new WeakMap<object, CatalogReturn>();

export function rememberCatalog(session: object, view: CatalogReturn) {
  returns.set(session, view);
}

export function previousCatalog(session: object | null, key: string) {
  const view = session ? returns.get(session) : undefined;
  return view?.key === key ? view : undefined;
}

/** Keep parent headings in the tree without adding the parents' own data to a factory. */
export function factoryBranch(resources: ResourceNode[], factoryId: string) {
  if (!factoryId) return { resources, members: null };
  const { byId, ancestors } = indexResources(resources);
  const factory = byId.get(factoryId);
  if (!factory || !['plant', 'site'].includes(factory.type)) return { resources: [], members: new Set<string>() };
  const parents = ancestors.get(factoryId);
  const members = new Set(resources.filter(row => ancestors.get(row.id)?.has(factoryId)).map(row => row.id));
  return { resources: resources.filter(row => members.has(row.id) || parents?.has(row.id)), members };
}

export function factoryCatalog(signals: SignalItem[], connections: ConnectionItem[], members: Set<string> | null) {
  if (members === null) return { signals, connections };
  const matching = signals.filter(signal => members.has(signal.resourceId));
  const linked = new Set(matching.flatMap(signal => [signal.sourceConnectionId, signal.connectionId]).filter(Boolean));
  return { signals: matching, connections: connections.filter(connection => linked.has(connection.id)) };
}

export function changeFactory(previous: URLSearchParams, nextId: string) {
  const params = new URLSearchParams(previous);
  if (nextId) params.set('factoryId', nextId);
  else params.delete('factoryId');
  for (const key of ['resourceId', 'connectionId', 'signalId']) params.delete(key);
  return params;
}
