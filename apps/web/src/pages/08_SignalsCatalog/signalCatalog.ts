import type { ResourceNode, SignalItem } from '../../types';
import { normalizeQuality } from '../../lib/format';

export type SortKey = 'signal' | 'resource' | 'value' | 'quality' | 'read' | 'change';

/** Sort order of the Quality column: problems first when descending. */
const QUALITY_ORDER = ['GOOD', 'UNCERTAIN', 'PAUSED', 'DISABLED', 'NO_DATA', 'STALE', 'BAD', 'NO_CONNECTION'];

type Resource = Pick<ResourceNode, 'id' | 'name' | 'code' | 'parentId'>;

export function sortSignals(
  filteredSignals: readonly SignalItem[],
  resources: ReadonlyMap<string, Resource>,
  sortKey: SortKey,
  sortDir: 'asc' | 'desc',
) {
  const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });
  const keyOf = (sig: SignalItem): string | number => {
    switch (sortKey) {
      case 'signal':
        return sig.key || sig.tag || sig.name || '';
      case 'resource':
        return resources.get(sig.resourceId)?.name || resources.get(sig.resourceId)?.code || sig.resourcePath || '';
      case 'value':
        return typeof sig.value === 'number' ? sig.value : String(sig.value ?? '');
      case 'quality':
        return QUALITY_ORDER.indexOf(normalizeQuality(sig.quality));
      case 'read':
        return Date.parse(sig.lastAcquiredAt || sig.receivedTime || sig.lastUpdated || '') || 0;
      case 'change':
        return Date.parse(sig.lastValueChangedAt || '') || 0;
      default:
        return '';
    }
  };
  const factor = sortDir === 'asc' ? 1 : -1;
  // Derive timestamps, quality and resource labels once per snapshot, not per comparison.
  const keyed = filteredSignals.map(signal => ({ signal, key: keyOf(signal) }));
  keyed.sort(({ key: a }, { key: b }) => {
    const cmp = typeof a === 'number' && typeof b === 'number' ? a - b : collator.compare(String(a), String(b));
    return cmp * factor;
  });
  return keyed.map(entry => entry.signal);
}

// Build ancestry once per catalog revision. A broken parent chain must not block Live.
export function indexResources<T extends Resource>(resources: readonly T[]) {
  const byId = new Map(resources.map(resource => [resource.id, resource]));
  const ancestors = new Map<string, Set<string>>();
  for (const resource of resources) {
    const chain = new Set<string>();
    let current: T | undefined = resource;
    while (current && !chain.has(current.id)) {
      chain.add(current.id);
      current = current.parentId ? byId.get(current.parentId) : undefined;
    }
    ancestors.set(resource.id, chain);
  }
  return { byId, ancestors };
}

export function matchesSignal(signal: SignalItem, resource: Resource | undefined,
  match: (label: string | undefined, text: string) => boolean) {
  return match(signal.originLabel, [resource?.name, signal.key, signal.displayName, signal.name, signal.tag,
    resource?.code, signal.resourcePath, signal.sourceConnectionName]
    .filter(Boolean).join(' '));
}

export function exportSelection(signals: SignalItem[], selected: ReadonlySet<string>) {
  return selected.size ? signals.filter(signal => selected.has(signal.id)) : signals;
}

function cell(value: unknown) {
  let text = value == null ? '' : typeof value === 'object' ? JSON.stringify(value) : String(value);
  // Preserve numeric measurements, including negatives. Escape spreadsheet formulas in text.
  if (typeof value !== 'number' && /^(?:[\t\r\n]|\s*[=+@-])/.test(text)) text = "'" + text;
  return '"' + text.replace(/"/g, '""') + '"';
}

export function signalCsv(signals: readonly SignalItem[], resources: ReadonlyMap<string, Resource>) {
  const header = ['signal_key', 'display_name', 'resource', 'value', 'unit', 'quality', 'last_read', 'last_change',
    'edge', 'connection', 'resource_code', 'signal_id', 'origin_installation_id', 'origin_signal_id'];
  const rows = signals.map(s => {
    const resource = resources.get(s.resourceId);
    return [
      s.key || s.tag || '', s.displayName || s.name || '', resource?.name || s.resourcePath || '',
      s.value, s.unit, normalizeQuality(s.quality), s.lastAcquiredAt || s.receivedTime || s.lastUpdated,
      s.lastValueChangedAt, s.originLabel || s.edgeName, s.sourceConnectionName,
      resource?.code, s.id, s.originInstallationId, s.originId,
    ].map(cell).join(',');
  });
  return [header.join(','), ...rows].join('\r\n');
}
