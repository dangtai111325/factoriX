import type { ResourceNode, SignalItem } from '../../types';
import { ancestorPath, compareResourcesByName, descendantIds } from '../../utils/resourceHierarchy';

/** Keep every visible asset. A user-initiated focus retains its ancestry for context. */
export function assetView(resources: ResourceNode[], focusId?: string, revealId?: string): ResourceNode[] {
  if (!focusId) return [...resources].sort(compareResourcesByName);
  const keep = descendantIds(resources, focusId);
  for (const id of ancestorPath(resources, focusId)) keep.add(id);
  if (revealId) for (const id of ancestorPath(resources, revealId)) keep.add(id);
  return resources.filter(r => keep.has(r.id)).sort(compareResourcesByName);
}

/** Resolve the authorized signal by local catalog ID, never by its reused display name. */
export function signalOwner(resources: ResourceNode[], signals: Pick<SignalItem, 'id' | 'resourceId'>[], pointId: string) {
  if (!pointId) return undefined;
  const owner = signals.find(signal => signal.id === pointId)?.resourceId;
  return owner && resources.some(resource => resource.id === owner) ? owner : undefined;
}
