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
