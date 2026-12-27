import type { Binding, DashboardDocument, SourceItem, SourceResource } from './types';

export type Usage = Map<string, string[]>;

/** Only exact source references have a stable owner. Variable and role bindings need runtime resolution. */
export function dashboardUsage(doc: DashboardDocument): Usage {
  const index: Usage = new Map();
  const collect = (name: string, bindings: Binding[]) => {
    for (const { source, label } of bindings) {
      const token = source.kind === 'signal' ? source.signal_id
        : source.kind === 'model_field' ? `mod:${source.model_id}:${source.field_path}` : null;
      if (!token) continue;
      const previous = index.get(token) || [];
      const reference = label ? `${name} · ${label}` : name;
      if (!previous.includes(reference)) index.set(token, [...previous, reference]);
    }
  };
  for (const widget of doc.widgets) collect(widget.title || widget.id, widget.bindings);
  for (const object of doc.objects || []) collect(object.label || object.id, object.bindings);
  return index;
}

export function sourcePath(resource?: SourceResource) {
  return Array.isArray(resource?.path) ? resource.path.join(' / ') : resource?.path || resource?.name || '';
}

export function normalizeSearch(text: string) {
  return text.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/đ/g, 'd');
}

export function matchesSource(
  item: SourceItem, resource: SourceResource | undefined, words: string[], usage?: Usage, model = '',
) {
  const fields = [
    item.label, item.key, item.model_name, item.field_path, item.unit, item.quality, item.freshness,
    item.origin_label, item.provenance?.origin_label, resource?.origin_label, resource?.code, resource?.name,
    sourcePath(resource), model, ...(usage?.get(item.token) || []),
  ];
  const text = normalizeSearch(fields.filter(Boolean).join(' '));
  return words.every((word) => text.includes(word));
}

/** A batch is scoped to one visible asset. Never combine orphaned or cross-origin search hits. */
export function batchCandidates(items: SourceItem[], used: Set<string> | undefined) {
  const first = items[0];
  if (!first?.resource_id || items.some((item) =>
    item.resource_id !== first.resource_id || item.origin_installation_id !== first.origin_installation_id
  )) return [];
  const distinct = new Map<string, SourceItem>();
  for (const item of items) {
    if (item.kind === 'signal' && item.source?.kind === 'signal' && item.source.signal_id === item.token
        && !used?.has(item.token)) distinct.set(item.token, item);
  }
  return [...distinct.values()];
}

/** Resolve a checked shared selection against the complete Dashboard catalog, independently of the visible tab. */
export function dashboardSelection(
  selection: { kind: 'signal' | 'model_field'; point_id: string; model_id: string | null; field_path: string | null }[],
  catalog: ReadonlyMap<string, SourceItem>, accepts: (item: SourceItem) => boolean, used?: Set<string>,
): SourceItem[] {
  if (!selection.length) throw new Error('Select at least one source.');
  const seen = new Set(used);
  return selection.map(source => {
    const token = source.kind === 'signal' ? source.point_id : 'mod:' + source.model_id + ':' + source.field_path;
    const item = catalog.get(token);
    if (!item || !item.source || item.kind !== source.kind || item.source.kind !== source.kind) {
      throw new Error('This source is unavailable in Dashboards. Reload the catalog and try again.');
    }
    if (!accepts(item)) throw new Error('Choose a data type accepted by this widget.');
    if (seen.has(token)) throw new Error('This source is already selected. Choose a different source.');
    seen.add(token);
    return item;
  });
}
