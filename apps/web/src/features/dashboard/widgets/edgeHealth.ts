import type { EdgeSignalState } from '../../../types';

interface EdgeHealth {
  id: string;
  label: string;
  link: string;
  fresh: number;
  total: number;
  oldest: number | null;
  missingTime: number;
}

/** Use the current catalog to resolve the selected signal IDs. A revoked binding
 * cannot keep an Edge on screen by way of its cached provenance or display name. */
export function summarizeEdges(states: readonly EdgeSignalState[], selected: readonly string[]): EdgeHealth[] {
  const byId = new Map(states.map(state => [state.id, state]));
  const groups = new Map<string, EdgeHealth>();
  for (const sid of selected) {
    const signal = byId.get(sid);
    const id = signal?.originInstallationId;
    if (!id || groups.has(id)) continue;
    groups.set(id, {
      id, label: signal.originLabel || id.slice(0, 8), link: signal.linkStatus || 'UNKNOWN',
      fresh: 0, total: 0, oldest: null, missingTime: 0,
    });
  }
  for (const state of states) {
    const group = groups.get(state.originInstallationId || '');
    if (!group) continue;
    group.total++;
    if (state.quality === 'NO_CONNECTION') group.link = 'UNKNOWN';
    if (state.quality === 'GOOD' && state.freshness === 'FRESH') group.fresh++;
    const time = Date.parse(state.lastAcquiredAt || state.receivedTime || '');
    if (Number.isFinite(time)) group.oldest = Math.min(group.oldest ?? time, time);
    else group.missingTime++;
  }
  return [...groups.values()];
}
