import { api } from '../../api/client';
import { getFleetEdgeMirrors } from '../../features/edge';
import { listModels } from '../13_DataModels/api';

export type BackfillMode = 'signal_operational' | 'signal_recorded' | 'model_snapshot' | 'model_recorded';
export type SourceKind = 'resource' | 'signal' | 'model' | 'field';
export type SourceScope = 'all' | SourceKind;
export type SourceOption = { id: string; label: string; fieldPath?: string };

export const sourceKinds: Record<BackfillMode, SourceKind[]> = {
  signal_operational: ['resource', 'signal'],
  signal_recorded: ['resource', 'signal'],
  model_snapshot: ['model'],
  model_recorded: ['field'],
};

export const sourceLabels: Record<SourceScope, string> = {
  all: 'All sources', resource: 'Resources', signal: 'Signals', model: 'Data Models', field: 'Model fields',
};

export function sourceKey({ id, fieldPath }: SourceOption) {
  return JSON.stringify([id, fieldPath]);
}

export function backfillSelector(scope: SourceScope, selected: SourceOption[]): Record<string, unknown> | null {
  if (scope === 'all') return {};
  if (!selected.length) return null;
  if (scope === 'field') {
    if (selected.some(({ fieldPath }) => !fieldPath)) return null;
    return { model_fields: selected.map(({ id, fieldPath }) => ({ model_id: id, field_path: fieldPath })) };
  }
  return { [`${scope}_ids`]: selected.map(({ id }) => id) };
}

export async function listBackfillSources(kind: SourceKind, fleetId: string | undefined, originId: string): Promise<SourceOption[]> {
  let options: SourceOption[];
  if (fleetId) {
    const catalog = await getFleetEdgeMirrors(fleetId);
    if (catalog.origin_installation_id !== originId) throw new Error('The catalog does not match the selected Origin Edge.');
    const active = (row: { status: string }) => row.status !== 'ARCHIVED';
    const resources = new Map(catalog.resources.map((r) => [r.center_id, r.name]));
    if (kind === 'resource') {
      options = catalog.resources.filter(active).map((r) => ({ id: r.origin_id, label: `${r.name} (${r.code})` }));
    } else if (kind === 'signal') {
      options = catalog.signals.filter(active).map((s) => ({
        id: s.origin_id, label: [resources.get(s.mapped_resource_id), s.display_name && s.display_name !== s.key ? `${s.display_name} (${s.key})` : s.key].filter(Boolean).join(' / '),
      }));
    } else {
      options = catalog.models.filter(active).flatMap((m) => kind === 'model'
        ? [{ id: m.origin_id, label: m.name }]
        : m.fields_json.filter((f) => f.path).map((f) => ({ id: m.origin_id, label: `${m.name} / ${f.path}`, fieldPath: f.path })));
    }
  } else if (kind === 'resource') {
    options = [];
    let cursor: string | null | undefined;
    do {
      const page: { items: { id: string; name: string; code: string }[]; next_cursor?: string | null } = await api(`/api/v1/resources?view=all&limit=200${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''}`);
      options.push(...page.items.map((r) => ({ id: r.id, label: `${r.name} (${r.code})` })));
      cursor = page.next_cursor;
    } while (cursor);
  } else if (kind === 'signal') {
    const page = await api<{ items: { id: string; key: string; display_name?: string; status?: string }[] }>('/api/v1/signals?limit=1000');
    options = page.items.filter((s) => s.status !== 'ARCHIVED').map((s) => ({ id: s.id, label: s.display_name && s.display_name !== s.key ? `${s.display_name} (${s.key})` : s.key }));
  } else if (kind === 'model') {
    options = (await listModels()).map((m) => ({ id: m.id, label: m.name }));
  } else {
    const page = await api<{ items: { model_id: string | null; model_field_path: string | null; model_name?: string; status: string }[] }>('/api/v1/storage/td/bindings');
    options = page.items.flatMap((b) => b.status === 'ACTIVE' && b.model_id && b.model_field_path
      ? [{ id: b.model_id, label: `${b.model_name || b.model_id} / ${b.model_field_path}`, fieldPath: b.model_field_path }]
      : []);
  }
  return [...new Map(options.map((option) => [sourceKey(option), option])).values()].sort((a, b) => a.label.localeCompare(b.label));
}
