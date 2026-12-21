import { readPages } from './syncPages';
import { api } from '../../api/client';
import { getFleetEdgeMirrors } from '../../features/edge';
import { listModels } from '../13_DataModels/api';

import { mirrorOptions, resourcePaths, signalLabel, type ResourceRow, type SignalRow, type SourceOption, type SourceKind } from './syncCatalog';

export type BackfillMode = 'signal_operational' | 'signal_recorded' | 'model_snapshot' | 'model_recorded';
export type { SourceKind, SourceOption } from './syncCatalog';
export type SourceScope = 'all' | SourceKind;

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
    options = mirrorOptions(await getFleetEdgeMirrors(fleetId), originId)[kind];
  } else if (kind === 'resource' || kind === 'signal') {
    const [resources, signals] = await Promise.all([
      readPages<ResourceRow>('/api/v1/resources?view=all&limit=200'),
      kind === 'signal' ? readPages<SignalRow>('/api/v1/signals?limit=1000') : [],
    ]);
    const paths = resourcePaths(resources.filter((r) => r.status !== 'ARCHIVED'));
    options = kind === 'resource' ? Array.from(paths, ([id, label]) => ({ id, label }))
      : signals.filter((s) => s.status !== 'ARCHIVED').map((s) => ({ id: s.id, label: signalLabel(paths, s) }));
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
