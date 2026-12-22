import type { DashboardExport, DashboardImportResult, SourceCatalog, SourceItem, SourceRef } from './types';

interface RelativeRole {
  id: string;
  kind: 'signal' | 'model_field';
  asset: string;
  key: string;
  field: string;
  type: string;
  unit: string | null;
}

export interface PortableDashboard {
  format: 'factorix.dashboard.roles';
  version: 1;
  dashboard: DashboardExport;
  roles: RelativeRole[];
  fixed: number;
}

function token(ref: SourceRef) {
  if (ref.kind === 'signal') return ref.signal_id;
  if (ref.kind === 'model_field') return `mod:${ref.model_id}:${ref.field_path}`;
  return null;
}

function signature(item: SourceItem, code?: string): Omit<RelativeRole, 'id'> {
  return {
    kind: item.kind, asset: code || '', key: item.kind === 'signal' ? item.key : item.model_name || '',
    field: item.field_path || '', type: item.value_type || '', unit: item.unit || null,
  };
}

function owners(data: DashboardExport) {
  return [...data.document.widgets, ...(data.document.objects || [])];
}

export function portableDashboard(data: DashboardExport, catalog: SourceCatalog): PortableDashboard {
  const dashboard = structuredClone(data);
  const resources = new Map(catalog.resources.map((r) => [r.id, r.code]));
  const items = new Map(catalog.items.map((item) => [item.token, item]));
  const roles = new Map<string, RelativeRole>();
  const reserved = new Set<string>();
  let fixed = 0;
  for (const owner of owners(dashboard)) {
    for (const { source } of owner.bindings) {
      if (source.kind === 'role') reserved.add(source.role);
      if (!token(source)) fixed++;
    }
  }
  for (const variable of dashboard.document.variables || []) variable.default = null;
  let next = 1;
  for (const owner of owners(dashboard)) {
    for (const binding of owner.bindings) {
      const key = token(binding.source);
      if (!key) continue;
      let role = roles.get(key);
      if (!role) {
        const item = items.get(key);
        if (!item) throw new Error('A source is unavailable. Refresh the dashboard and check source access before exporting.');
        while (reserved.has('input_' + next)) next++;
        role = { id: 'input_' + next++, ...signature(item, resources.get(item.resource_id || '')) };
        roles.set(key, role);
      }
      binding.source = { kind: 'role', role: role.id };
    }
  }
  return { format: 'factorix.dashboard.roles', version: 1, dashboard, roles: [...roles.values()], fixed };
}

export function parsePortable(data: unknown): PortableDashboard {
  const p = data as PortableDashboard;
  if (p?.format !== 'factorix.dashboard.roles' || p.version !== 1 || p.dashboard?.format !== 'factorix.dashboard'
      || !Array.isArray(p.roles) || !Number.isSafeInteger(p.fixed) || p.fixed < 0) throw new Error('Invalid package');
  const ids = new Set<string>();
  for (const r of p.roles) {
    if (!r || !['signal', 'model_field'].includes(r.kind) || !/^input_[1-9]\d*$/.test(r.id)
        || ids.has(r.id) || ![r.id, r.asset, r.key, r.field, r.type].every((v) => typeof v === 'string')
        || !(r.unit === null || typeof r.unit === 'string')) throw new Error('Invalid role');
    ids.add(r.id);
  }
  const used = new Set<string>();
  let fixed = 0;
  for (const owner of owners(p.dashboard)) {
    for (const { source } of owner.bindings) {
      if (source.kind === 'role' && ids.has(source.role)) used.add(source.role);
      else if (source.kind === 'signal_key' || source.kind === 'role') fixed++;
      else throw new Error('Unexpected fixed source');
    }
  }
  if (fixed !== p.fixed || used.size !== ids.size || p.dashboard.document.variables?.some((v) => v.default))
    throw new Error('Invalid relative bindings');
  return p;
}

function matchKey({ kind, asset, key, field, type, unit }: Omit<RelativeRole, 'id'>) {
  return JSON.stringify([kind, asset, key, field, type, unit]);
}

export interface SignalPrefix {
  from: string;
  to: string;
}

export function proposals(
  p: PortableDashboard, catalog: SourceCatalog, origin: string, prefix?: SignalPrefix,
) {
  const resources = new Map(catalog.resources.map((r) => [r.id, r]));
  const index = new Map<string, SourceItem[]>();
  const byName = new Map<string, SourceItem[]>();
  const nameKey = ({ kind, asset, key, field }: Omit<RelativeRole, 'id'>) => JSON.stringify([kind, asset, key, field]);
  // A leading string is replaced at most once. More specific prefixes take precedence.
  const prefixes = prefix?.from.split(',').map((v) => v.trim()).filter(Boolean).sort((a, b) => b.length - a.length) || [];
  for (const item of catalog.items) {
    const resource = resources.get(item.resource_id || '');
    if (!resource?.code || !item.source || token(item.source) !== item.token) continue;
    const peer = item.origin_installation_id || resource.origin_installation_id;
    if ((item.read_only || item.provenance || resource.read_only) && !peer) continue;
    if (peer && resource.origin_installation_id && peer !== resource.origin_installation_id) continue;
    if ((peer || 'local') !== origin) continue;
    const target = signature(item, resource.code);
    const ref = nameKey(target);
    const similar = byName.get(ref) || [];
    similar.push(item);
    byName.set(ref, similar);
    const key = matchKey(target);
    const matches = index.get(key) || [];
    matches.push(item);
    index.set(key, matches);
  }
  const rows = p.roles.map((role) => {
    const complete = role.asset && role.key && role.type && (role.kind === 'signal' || role.field);
    const before = prefix?.from ? prefixes.find((value) => role.key.startsWith(value)) : '';
    const targetKey = prefix && role.kind === 'signal' && before !== undefined
      ? prefix.to + role.key.slice(before.length) : role.key;
    const expected = { ...role, key: targetKey };
    const candidates = complete && targetKey ? index.get(matchKey(expected)) || [] : [];
    let reason = '';
    if (!candidates.length) {
      const similar = byName.get(nameKey(expected)) || [];
      const compatible = similar.filter((item) => item.value_type === role.type);
      if (!complete || !targetKey) reason = 'Incomplete source metadata';
      else if (!similar.length) reason = 'No accessible match at this site';
      else if (!compatible.length) reason = 'Different data type';
      else reason = 'Unit mismatch (source ' + (role.unit || 'unset') + ', target ' + [...new Set(compatible.map((item) => item.unit || 'unset'))].join(', ') + ')';
    }
    return { role, candidates, targetKey, reason };
  });
  // Two roles from different factories can have identical asset codes and keys.
  // A single destination must never silently merge them.
  const counts = new Map<string, number>();
  for (const { candidates } of rows) {
    if (candidates.length !== 1) continue;
    const id = candidates[0].token;
    counts.set(id, (counts.get(id) || 0) + 1);
  }
  return rows.map(({ role, candidates, targetKey, reason }) => {
    const item = candidates.length === 1 && counts.get(candidates[0].token) === 1 ? candidates[0] : null;
    return { role, targetKey, item, reason, status: item ? 'Matched' : candidates.length ? 'Ambiguous' : 'Unresolved' };
  });
}

export function mappedDraft(p: PortableDashboard, rows: ReturnType<typeof proposals>) {
  const data = structuredClone(p.dashboard);
  const matches = new Map(rows.map(({ role, item }) => [role.id, item?.source]));
  for (const owner of owners(data)) {
    for (const binding of owner.bindings) {
      if (binding.source.kind !== 'role') continue;
      const target = matches.get(binding.source.role);
      if (target) binding.source = { ...target };
    }
  }
  return data;
}


/** Count visual objects separately from the widget definitions referenced by canvas nodes. */
export function importContents(doc: { widgets: unknown[]; objects?: unknown[] }) {
  const objects = Array.isArray(doc.objects) ? doc.objects.length : 0;
  const widgets = doc.widgets.length;
  return [
    objects > 0 && `${objects} canvas object${objects === 1 ? '' : 's'}`,
    (widgets > 0 || !objects) && `${widgets} widget${widgets === 1 ? '' : 's'}`,
  ].filter(Boolean).join(' · ');
}

export function importWarnings(result: DashboardImportResult, rows: ReturnType<typeof proposals>) {
  const roles = new Map(rows.map((row) => [row.role.id, row]));
  const owners = [...result.document.widgets, ...(result.document.objects || [])];
  const groups = new Map<string, { message: string; count: number }>();
  for (const warning of result.warnings || []) {
    let message = typeof warning === 'string' ? warning : warning.message;
    if (typeof warning !== 'string' && warning.code === 'UNBOUND') {
      const owner = owners.find((candidate) => candidate.id === warning.widget_id);
      const source = owner?.bindings.find((b) => b.id === warning.binding_id)?.source;
      const row = source?.kind === 'role' && roles.get(source.role);
      if (row) {
        const { role, targetKey, reason, status } = row;
        const path = [role.asset, targetKey || role.key, role.field].filter(Boolean).join(' / ');
        message = [path, role.id, reason || status].join(' · ');
      }
    }
    if (!message) continue;
    const group = groups.get(message);
    if (group) group.count++;
    else groups.set(message, { message, count: 1 });
  }
  return Array.from(groups.values());
}
