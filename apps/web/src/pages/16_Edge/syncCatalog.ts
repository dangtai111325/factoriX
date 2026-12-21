import type { EdgeMirrorTabsResponse, SyncPolicyRule } from '../../features/edge/types';

export type SourceOption = { id: string; label: string; fieldPath?: string; canHistory?: boolean };
export type RuleKind = 'signal' | 'resource' | 'model';
export type SourceKind = RuleKind | 'field';
export type ResourceRow = { id: string; parent_id?: string | null; code: string; name: string; status?: string };
export type SignalRow = {
  id: string; resource_id: string; key: string; display_name?: string; unit?: string | null;
  data_type?: string; status?: string;
};

export function resourcePaths(resources: ResourceRow[]) {
  const parents = new Map(resources.map((r) => [r.id, r]));
  const path = (id: string) => {
    const names: string[] = [];
    const seen = new Set<string>();
    let row = parents.get(id);
    while (row && !seen.has(row.id)) {
      seen.add(row.id);
      names.push(row.code && row.code !== row.name ? `${row.name} (${row.code})` : row.name);
      row = row.parent_id ? parents.get(row.parent_id) : undefined;
    }
    return names.reverse().join(' / ');
  };
  return new Map(resources.map((r) => [r.id, path(r.id)]));
}

export function signalLabel(paths: Map<string, string>, s: Omit<SignalRow, 'id'>) {
  const name = s.display_name && s.display_name !== s.key ? `${s.display_name} (${s.key})` : s.key;
  const detail = [s.data_type, s.unit].filter(Boolean).join(' · ');
  return [paths.get(s.resource_id) || s.resource_id, [name, detail].filter(Boolean).join(' · ')].filter(Boolean).join(' / ');
}

export function mirrorOptions(catalog: EdgeMirrorTabsResponse, origin: string): Record<SourceKind, SourceOption[]> {
  if (!origin || catalog.origin_installation_id !== origin) throw new Error('Catalog and selected Edge do not match.');
  const active = (r: { status: string }) => r.status !== 'ARCHIVED';
  const resources = catalog.resources.filter(active);
  const paths = resourcePaths(resources.map((r) => ({ ...r, id: r.center_id, parent_id: r.mapped_parent_id })));
  const models = catalog.models.filter(active);
  const modelLabel = (m: typeof models[number]) =>
    [m.mapped_resource_id && paths.get(m.mapped_resource_id), m.name].filter(Boolean).join(' / ');
  // Resolve paths with Center IDs. Only the Edge's original IDs may go on the wire.
  return {
    resource: resources.map((r) => ({ id: r.origin_id, label: paths.get(r.center_id) || r.name })),
    signal: catalog.signals.filter(active).map((s) => ({
      id: s.origin_id, canHistory: s.history_capable, label: signalLabel(paths, { ...s, resource_id: s.mapped_resource_id }),
    })),
    model: models.map((m) => ({ id: m.origin_id, label: modelLabel(m) })),
    field: models.flatMap((m) => m.fields_json.filter((f) => f.path).map((f) => ({
      id: m.origin_id, label: `${modelLabel(m)} / ${f.path}`, fieldPath: f.path,
    }))),
  };
}

export function sourceMatches(option: SourceOption, query: string) {
  const text = `${option.label} ${option.id}`.toLowerCase();
  return query.trim().toLowerCase().split(/\s+/).every((word) => text.includes(word));
}

export function upsertRule(rules: SyncPolicyRule[], rule: SyncPolicyRule): SyncPolicyRule[] {
  const index = rules.findIndex((r) => r.selector_id === rule.selector_id && r.selector_kind === rule.selector_kind
    && (r.field_path || '') === (rule.field_path || ''));
  return index < 0 ? [...rules, rule] : rules.map((r, i) => i === index ? { ...r, ...rule } : r);
}
