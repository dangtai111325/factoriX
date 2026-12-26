import { SharedSourcePicker } from '../../../features/dataSources/SharedSourcePicker';
/**
 * Subtable wizard steps (WS-H v6).
 *
 * - Bind Sources picks a Data Model FIELD (leaf), never a whole model; the binding carries
 *   source_kind=model_field + model_id + field_path (review P0-1, guide G-02/G-04).
 * - Tag values are picked from the FactoriX resource context of the bound model (the resource itself and
 *   its ancestors), never typed from invented examples (P1-6).
 * - Recording is off until the user starts it; "On new event" writes one atomic row per event (G-06).
 * - The Review step shows the DDL and binding resolution computed by the backend (P1-4).
 * - No simulated rows are shown anywhere (G-09).
 */
import React, { useEffect, useMemo, useState } from 'react';
import { AlertTriangle, Check, ChevronDown, ChevronRight, Info, Link2, Loader2, Lock, Radio, Search, Unlink } from 'lucide-react';
import { api } from '../../../api/client';
import {
  FieldBindingIntent,
  FactoryRef,
  ModelSourceGroup,
  RecordingMode,
  RowAssemblyPolicy,
  SourceRef,
  StoragePlan,
  TDColumn,
  TDStable,
  TagValueAssignment,
  getSources,
  isSystemStorageName,
  listStables,
  planStorageObject,
} from '../../../lib/storagePhysicalApi';
import { useApp } from '../../../store/AppContext';
import { Button } from '../../../components/common/Button';
import { ResourceRefValue } from '../objectViews';
import { DESCRIPTION_MAX_LENGTH } from './useServerNameCheck';

// ============================================================================
// Types & helpers
// ============================================================================

export interface SubtableWizardData {
  stable_id: string;
  stable_name?: string;
  database_name?: string;
  physical_name: string;
  display_name: string;
  description: string;
  tag_values: TagValueAssignment[];
  bindings: FieldBindingIntent[];
  row_assembly_policy: RowAssemblyPolicy;
  recording_mode: RecordingMode;
  interval_ms?: number | null;
  max_age_seconds?: number | null;
  time_bucket_seconds?: number | null;
  start_recording?: boolean;
  no_binding?: boolean;
  identity_paths?: string[];
  confirmed?: boolean;
}

export interface SubtableStepProps {
  data: SubtableWizardData;
  onChange: (patch: Partial<SubtableWizardData>) => void;
  errors?: Record<string, string>;
  parentStable?: TDStable | null;
  onSelectStable?: (stable: TDStable) => void;
}

/** Columns the recorder fills itself (guide E1); never a binding target. */
export const WRITER_COLUMNS = new Set([
  'event_key', 'source_timestamp', 'publish_timestamp', 'field_source_timestamp', 'quality', 'quality_reason',
  'is_null', 'model_ref', 'model_field_path', 'model_revision', 'data_epoch', 'source_event_uid', 'time_basis',
]);

export function valueColumns(stable: TDStable | null | undefined): TDColumn[] {
  if (!stable) return [];
  return stable.columns.filter((c, i) => i > 0 && !c.primary_key && !WRITER_COLUMNS.has(c.name));
}

const TYPE_COMPAT: Record<string, string[]> = {
  float64: ['DOUBLE', 'FLOAT', 'INT', 'BIGINT', 'SMALLINT', 'TINYINT', 'VARCHAR', 'NCHAR'],
  int64: ['BIGINT', 'INT', 'SMALLINT', 'TINYINT', 'DOUBLE', 'FLOAT', 'VARCHAR', 'NCHAR'],
  bool: ['BOOL', 'TINYINT', 'INT', 'VARCHAR', 'NCHAR'],
  string: ['VARCHAR', 'NCHAR', 'BINARY'],
  enum: ['VARCHAR', 'NCHAR', 'BINARY', 'INT', 'TINYINT'],
  json: ['JSON', 'VARCHAR', 'NCHAR', 'VARBINARY'],
  timestamp: ['TIMESTAMP', 'BIGINT', 'VARCHAR', 'NCHAR'],
  auto: ['DOUBLE', 'FLOAT', 'BIGINT', 'INT', 'SMALLINT', 'TINYINT', 'BOOL', 'VARCHAR', 'NCHAR', 'BINARY', 'TIMESTAMP', 'JSON'],
};

const SOURCE_TYPE_ALIASES: Record<string, string> = {
  float32: 'float64', double: 'float64', real: 'float64', float: 'float64', number: 'float64',
  int32: 'int64', int: 'int64', integer: 'int64', bigint: 'int64', smallint: 'int64', short: 'int64', long: 'int64', byte: 'int64',
  boolean: 'bool', text: 'string', str: 'string', varchar: 'string', char: 'string',
  datetime: 'timestamp', date: 'timestamp', object: 'json', array: 'json',
};

export function normalizeSourceType(valueType: string | null | undefined): string {
  const raw = String(valueType || '').trim().toLowerCase();
  if (!raw || raw === 'auto') return 'auto';
  return SOURCE_TYPE_ALIASES[raw] || raw;
}

export function baseType(tdType: string): string {
  return String(tdType || '').toUpperCase().split('(')[0].trim();
}

export function typeCompatible(valueType: string | null | undefined, column: TDColumn): boolean {
  const norm = normalizeSourceType(valueType);
  return (TYPE_COMPAT[norm] || TYPE_COMPAT.auto).includes(baseType(column.td_type));
}

/** Guide F3: float -> value_f64, int -> value_i64, string -> value_text. */
export function suggestColumn(valueType: string | null | undefined, cols: TDColumn[]): string | null {
  const prefs: Record<string, string[]> = {
    float64: ['value_f64', 'value_double', 'value'],
    int64: ['value_i64', 'value_int', 'value_f64', 'value'],
    bool: ['value_bool', 'value_i64', 'value'],
    string: ['value_text', 'value_str', 'value'],
    timestamp: ['value_text'],
    json: ['value_text'],
    auto: ['value_f64', 'value_i64', 'value_text', 'value'],
  };
  const names = cols.map((c) => c.name);
  for (const cand of prefs[normalizeSourceType(valueType)] || []) {
    if (names.includes(cand)) return cand;
  }
  const compatible = cols.find((c) => typeCompatible(valueType, c));
  return compatible ? compatible.name : null;
}

/** Column of a binding intent regardless of which field name an older/newer payload used. */
export function bindingColumnOf(b: Record<string, unknown> | null | undefined): string {
  if (!b) return '';
  return String(b.column_name || b.target_column || b.destination_column || '');
}

/** Normalize a binding loaded from a draft/object (column_name / target_column / destination_column). */
export function normalizeBindingIntent(raw: Record<string, unknown>): FieldBindingIntent {
  const sourceKind = (String(raw.source_kind || '') as FieldBindingIntent['source_kind']) || 'model_field';
  const sourceId = String(raw.source_id || raw.canonical_source_id || '');
  let modelId = raw.model_id ? String(raw.model_id) : null;
  let fieldPath = raw.field_path ? String(raw.field_path) : raw.model_field_path ? String(raw.model_field_path) : raw.source_path ? String(raw.source_path) : null;
  let signalId = raw.signal_id ? String(raw.signal_id) : null;
  if (sourceKind === 'model_field') {
    const m = /^mod:([^:]+):(.+)$/.exec(sourceId);
    if (!modelId && m) modelId = m[1];
    if (!fieldPath && m) fieldPath = m[2];
  } else if (sourceKind === 'signal') {
    const sid = sourceId.replace(/^sig:/, '');
    if (!signalId && /^[0-9a-f-]{36}$/i.test(sid)) signalId = sid;
    if (!fieldPath) fieldPath = raw.signal_key ? String(raw.signal_key) : null;
  }
  return {
    column_name: bindingColumnOf(raw),
    source_kind: sourceKind,
    source_id: sourceId || (sourceKind === 'signal' && signalId ? `sig:${signalId}` : sourceKind === 'model_field' && modelId && fieldPath ? `mod:${modelId}:${fieldPath}` : ''),
    source_path: String(raw.source_path || fieldPath || raw.signal_key || sourceId || ''),
    model_id: modelId,
    field_path: fieldPath,
    signal_id: signalId,
  };
}

/**
 * Tag values derived from the resource context of a bound model field, matched structurally: the tag name
 * says WHICH level it wants (`<type_key>_ref`, e.g. any level the tenant defines — site, area, line, zone,
 * plant, workshop, cell, utility system, custom…) and the resource tree supplies that level. `resource` /
 * `parent` are the fallbacks: the model's own resource, and its nearest ancestor. `field_key` is the leaf.
 * Only empty tags are filled.
 */
export function autoTagValues(
  tags: { name: string }[],
  current: TagValueAssignment[],
  group: Pick<ModelSourceGroup, 'resource' | 'ancestors'> | null | undefined,
  leaf: SourceRef | null | undefined,
): TagValueAssignment[] {
  const byName = new Map(current.map((t) => [t.tag_name, t.value]));
  const norm = (text: string) => text.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '');
  const squashed = (text: string) => norm(text).replace(/_/g, '');
  // Candidates, nearest first: the model's own resource, then its ancestors from the closest one up.
  const ancestors = [...(group?.ancestors || [])].reverse();
  const candidates = [group?.resource, ...ancestors].filter((r): r is FactoryRef => Boolean(r));
  const ancestorOfType = (hint: string): FactoryRef | undefined => {
    if (!hint) return undefined;
    const exact = candidates.find((c) => norm(c.type_key) === hint);
    if (exact) return exact;
    return candidates.find((c) => squashed(c.type_key).includes(squashed(hint)));
  };
  return tags.map((t) => {
    const existing = byName.get(t.name) || '';
    if (existing.trim()) return { tag_name: t.name, value: existing };
    // The type the tag points at: the name without its reference suffix (site_ref → site, work_center_id → work_center).
    const hint = norm(t.name).replace(/_(ref|id|key|code|name)$/, '');
    let value = '';
    if (hint === 'field' && leaf) value = String(leaf.key || leaf.field_path || '').split('/').pop() || '';
    else if (hint === 'parent') value = ancestors[0]?.id || '';
    else value = ancestorOfType(hint)?.id || candidates[0]?.id || '';
    return { tag_name: t.name, value };
  });
}

/** INTERVAL recording bounds shared with the backend validator (100 ms .. 24 h). */
export const MIN_INTERVAL_MS = 100;
export const MAX_INTERVAL_MS = 86_400_000;

/** Validation message for a periodic interval in milliseconds, or null when valid. */
export function intervalMsError(value: unknown): string | null {
  if (value === null || value === undefined || value === '') {
    return 'Enter a periodic interval between 100 ms (0.1 s) and 86,400,000 ms (24 h).';
  }
  if (typeof value === 'boolean') {
    return 'Interval must be a whole number of milliseconds between 100 and 86,400,000.';
  }
  const n = typeof value === 'number' ? value : typeof value === 'string' && value.trim() ? Number(value) : Number.NaN;
  if (!Number.isFinite(n) || !Number.isInteger(n) || n < MIN_INTERVAL_MS || n > MAX_INTERVAL_MS) {
    return 'Interval must be a whole number of milliseconds between 100 and 86,400,000.';
  }
  return null;
}

/** True when periodic model-field recording is coherent: all bindings are fields of one Data Model. */
export function coherentModelInterval(bindings: FieldBindingIntent[]): boolean {
  if (bindings.length === 0) return false;
  if (!bindings.every((b) => b.source_kind === 'model_field')) return false;
  const modelIds = new Set(bindings.map((b) => b.model_id).filter((id): id is string => !!id));
  return modelIds.size === 1 && bindings.every((b) => !!b.model_id);
}

/** Request body for plan / create (same shape for both). */
export function buildSubtableSpec(data: SubtableWizardData): Record<string, unknown> {
  const [db, st] = data.stable_id.includes('.') ? data.stable_id.split('.', 2) : [data.database_name || '', data.stable_id];
  const atomic = data.recording_mode === 'ON_NEW_EVENT'
    || (data.recording_mode === 'INTERVAL' && coherentModelInterval(data.bindings));
  return {
    database: db,
    stable: st,
    name: data.physical_name,
    physical_name: data.physical_name,
    display_name: data.display_name || undefined,
    description: data.description || undefined,
    tag_values: data.tag_values.map((t) => ({ name: t.tag_name, value: t.value })),
    bindings: data.bindings.map((b) => ({
      source_kind: b.source_kind,
      source_id: b.source_id,
      model_id: b.model_id ?? undefined,
      field_path: b.field_path ?? undefined,
      signal_id: b.signal_id ?? undefined,
      column_name: b.column_name,
    })),
    no_binding: data.bindings.length === 0 && !!data.no_binding,
    recording: {
      mode: data.recording_mode,
      row_assembly: atomic ? 'ATOMIC_EVENT' : 'INDEPENDENT_EVENTS',
      start_recording: !!data.start_recording,
      identity_paths: data.identity_paths || [],
      ...(data.recording_mode === 'INTERVAL' ? { interval_ms: data.interval_ms ?? null } : {}),
    },
  };
}

const inputCls =
  'w-full h-9 px-3 rounded-lg border border-[#D4DFEC] text-[13px] focus:outline-none focus:border-blue-500 focus:ring-2 focus:ring-blue-100 bg-white';

const Field: React.FC<{ label: string; required?: boolean; error?: string; hint?: string; children: React.ReactNode }> = ({
  label, required, error, hint, children,
}) => {
  const id = React.useId();
  const control = React.isValidElement<React.HTMLAttributes<HTMLElement>>(children)
    && typeof children.type === 'string' && ['input', 'select', 'textarea'].includes(children.type);
  return (
    <div>
      <label htmlFor={control ? id : undefined} className="block text-[12px] font-semibold text-[#334568] mb-1">
        {label} {required && <span aria-hidden="true" className="text-[#EF1B24]">*</span>}
      </label>
      {control ? React.cloneElement(children, {
        id, 'aria-required': required, 'aria-invalid': Boolean(error),
        'aria-describedby': error || hint ? `${id}-help` : undefined,
      }) : children}
      {error ? (
        <p role="alert" id={`${id}-help`} className="text-[12px] text-[#F2343B] mt-1 flex items-center gap-1">
          <AlertTriangle className="w-3.5 h-3.5" />{error}
        </p>
      ) : hint ? (
        <p id={`${id}-help`} className="text-[11px] text-[#657794] mt-1">{hint}</p>
      ) : null}
    </div>
  );
};

const StepHeader: React.FC<{ title: string; subtitle: string }> = ({ title, subtitle }) => (
  <div>
    <h2 className="text-[15px] font-bold text-[#111B37]">{title}</h2>
    <p className="text-[13px] text-[#657794] mt-1">{subtitle}</p>
  </div>
);

// ============================================================================
// Step 1: Identity
// ============================================================================

export const SubtableIdentityStep: React.FC<SubtableStepProps> = ({ data, onChange, errors = {}, onSelectStable }) => {
  const [stables, setStables] = useState<TDStable[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    listStables()
      .then((res) => {
        if (!active) return;
        // FactoriX system supertables (operational history) are never a parent (P1-5 / R1-16).
        setStables((res.items || []).filter((s) => !isSystemStorageName(s.physical_name) && !(s as { is_system?: boolean }).is_system));
      })
      .catch((err: Error) => active && setLoadError(err.message || 'Supertables could not be loaded.'))
      .finally(() => active && setLoading(false));
    return () => { active = false; };
  }, []);

  const select = (id: string) => {
    const st = stables.find((s) => s.id === id);
    if (!st) return;
    onChange({ stable_id: st.id, stable_name: st.physical_name, database_name: st.database_name });
    onSelectStable?.(st);
  };

  return (
    <div className="space-y-6">
      <StepHeader title="Identity" subtitle="Choose the parent supertable and name the subtable." />
      <div className="space-y-4 max-w-xl">
        <Field label="Parent supertable" required error={errors.stable_id || loadError || undefined}
          hint="Only your own supertables are listed; FactoriX system supertables are read-only.">
          <select value={data.stable_id} onChange={(e) => select(e.target.value)} className={inputCls}>
            <option value="" disabled>{loading ? 'Loading supertables…' : stables.length ? 'Select a supertable…' : 'No user supertable yet — create one first'}</option>
            {stables.map((s) => (
              <option key={s.id} value={s.id}>
                {s.physical_name} · {s.database_name} ({s.subtable_count} subtables)
              </option>
            ))}
          </select>
        </Field>
        <Field label="Subtable name" required error={errors.physical_name}
          hint="Physical name in TDengine: lowercase letters, digits and underscores, at most 63 characters.">
          <input type="text" maxLength={63} value={data.physical_name}
            onChange={(e) => onChange({ physical_name: e.target.value.toLowerCase().trim() })}
            className={`${inputCls} font-mono`} />
        </Field>
        <Field label="Display name">
          <input type="text" maxLength={200} value={data.display_name} onChange={(e) => onChange({ display_name: e.target.value })} className={inputCls} />
        </Field>
        <Field label="Description" error={errors.description} hint={`${(data.description || '').length}/${DESCRIPTION_MAX_LENGTH}`}>
          <textarea maxLength={DESCRIPTION_MAX_LENGTH} rows={3} value={data.description} onChange={(e) => onChange({ description: e.target.value })}
            className="w-full px-3 py-2 rounded-lg border border-[#D4DFEC] text-[13px] focus:outline-none focus:border-blue-500" />
        </Field>
      </div>
    </div>
  );
};

// ============================================================================
// Asset Model resource choices (resource / line / zone) from the models view
// ============================================================================

function useModelGroups(): { groups: ModelSourceGroup[]; loading: boolean; error: string | null } {
  const [groups, setGroups] = useState<ModelSourceGroup[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let active = true;
    getSources({ view: 'models' })
      .then((res) => active && setGroups(((res.groups || res.items || []) as unknown) as ModelSourceGroup[]))
      .catch((err: Error) => active && setError(err.message || 'Data Models could not be loaded.'))
      .finally(() => active && setLoading(false));
    return () => { active = false; };
  }, []);
  return { groups, loading, error };
}

function factoryChoices(groups: ModelSourceGroup[]): FactoryRef[] {
  const seen = new Map<string, FactoryRef>();
  for (const g of groups) {
    if (g.resource) seen.set(g.resource.id, g.resource);
    for (const a of g.ancestors || []) seen.set(a.id, a);
  }
  return [...seen.values()].sort((a, b) => a.type_key.localeCompare(b.type_key) || a.name.localeCompare(b.name));
}

// ============================================================================
// Step 2: Tag values
// ============================================================================

/** Resource types a reference tag points at, from its name (any `<type_key>_ref`, e.g. site, area, line, cell, custom…). */
function refTypesFor(tagName: string): string[] {
  const hint = tagName.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/_(ref|id|key|code|name)$/, '');
  return hint ? [hint] : [];
}

export const SubtableTagValuesStep: React.FC<SubtableStepProps> = ({ data, onChange, errors = {}, parentStable }) => {
  const { groups } = useModelGroups();
  const { resources, refresh, loadState } = useApp();
  const [refreshing, setRefreshing] = useState(false);
  // The whole Asset Hierarchy (live store, so resources created a minute ago are there — R2-19), plus any
  // resource the Data Models know that the store has not loaded.
  const choices = useMemo(() => {
    const m = new Map<string, FactoryRef>();
    for (const r of resources) m.set(r.id, { id: r.id, name: r.name, code: r.code, type_key: String(r.type || '') });
    for (const c of factoryChoices(groups)) if (!m.has(c.id)) m.set(c.id, c);
    return [...m.values()].sort((a, b) => a.type_key.localeCompare(b.type_key) || a.name.localeCompare(b.name, undefined, { numeric: true }));
  }, [resources, groups]);
  const lastRefresh = React.useRef(0);
  const reloadResources = () => {
    // At most every 30 s: the store reload is not free on a busy appliance.
    if (refreshing || Date.now() - lastRefresh.current < 30_000) return;
    lastRefresh.current = Date.now();
    setRefreshing(true);
    void refresh().finally(() => setRefreshing(false));
  };
  const tags = parentStable?.tags || [];

  const setValue = (name: string, value: string) => {
    const next = tags.map((t) => ({
      tag_name: t.name,
      value: t.name === name ? value : data.tag_values.find((tv) => tv.tag_name === t.name)?.value || '',
    }));
    onChange({ tag_values: next });
  };

  if (!parentStable) {
    return <p className="text-[13px] text-[#657794]">Select a parent supertable first.</p>;
  }
  return (
    <div className="space-y-6">
      <StepHeader title="Tag values"
        subtitle="Static identity of this subtable. Reference tags name a resource type (site, area, line, cell, any) and store that resource id; pick it instead of typing it." />
      {errors.tag_values && <p className="text-[12px] text-[#F2343B]">{errors.tag_values}</p>}
      <div className="space-y-4 max-w-2xl">
        {tags.map((t) => {
          const value = data.tag_values.find((tv) => tv.tag_name === t.name)?.value || '';
          const isRef = /(_ref|_id)$/.test(t.name);
          const picked = choices.find((c) => c.id === value);
          const wanted = refTypesFor(t.name);
          const suggested = wanted.length ? choices.filter((c) => wanted.includes(c.type_key.toLowerCase())) : [];
          const others = choices.filter((c) => !suggested.includes(c));
          const label = (c: FactoryRef) => `${c.name}${c.code && c.code !== c.name ? ` (${c.code})` : ''} · ${c.type_key}`;
          return (
            <Field key={t.name} label={`${t.name} (${t.td_type}${t.length ? `(${t.length})` : ''})`}
              hint={picked ? `${picked.name}${picked.code ? ` · ${picked.code}` : ''} · ${picked.type_key} · id ${picked.id}` : isRef && value ? 'This id is not in the Asset Hierarchy.' : isRef ? 'Pick a resource, or paste its id.' : undefined}>
              <div className="flex flex-wrap gap-2">
                {isRef ? (
                  <>
                    <select
                      aria-label={`Pick a resource for ${t.name}`}
                      value={picked ? picked.id : ''}
                      onFocus={reloadResources}
                      onChange={(e) => setValue(t.name, e.target.value)}
                      className={`${inputCls} flex-1 min-w-[220px]`}
                    >
                      <option value="">{loadState !== 'ready' || refreshing ? 'Loading resources…' : 'Pick a resource…'}</option>
                      {suggested.length > 0 && (
                        <optgroup label={`Suggested (${wanted.join(' / ')})`}>
                          {suggested.map((c) => <option key={c.id} value={c.id}>{label(c)}</option>)}
                        </optgroup>
                      )}
                      <optgroup label={suggested.length ? 'Other resources' : 'Resources'}>
                        {others.map((c) => <option key={c.id} value={c.id}>{label(c)}</option>)}
                      </optgroup>
                    </select>
                    <input type="text" value={value} onChange={(e) => setValue(t.name, e.target.value.trim())} placeholder="or paste an id"
                      aria-label={`${t.name} id`} className={`${inputCls} font-mono w-[300px] max-w-full text-[12px]`} />
                  </>
                ) : (
                  <input type="text" value={value} onChange={(e) => setValue(t.name, e.target.value)} className={`${inputCls} font-mono`} />
                )}
              </div>
            </Field>
          );
        })}
      </div>
      <p className="text-[12px] text-[#657794] flex items-center gap-1.5"><Info className="w-3.5 h-3.5" />
        Binding a Data Model field in the next step fills empty resource / ancestor / field_key tags from that model.
      </p>
    </div>
  );
};

// ============================================================================
// Step 3: Bind sources (Data Model field leaves)
// ============================================================================

export interface HierarchySignal {
  id: string;
  signal_id: string;
  key: string;
  name: string;
  display_name: string;
  data_type: string;
  unit: string | null;
  status: string;
  quality: string | null;
  freshness: string | null;
  resource_id: string | null;
  resource_name?: string | null;
  bound_to?: { database: string; subtable: string; column: string } | null;
  read_only?: boolean;
  provenance?: Record<string, unknown> | null;
  origin_label?: string | null;
  link_status?: string | null;
}

export interface HierarchyResource {
  id: string;
  name: string;
  code: string;
  parent_id: string | null;
  type_key: string;
  signals: HierarchySignal[];
  read_only?: boolean;
  origin_label?: string | null;
  link_status?: string | null;
}

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function isUuid(value: unknown): value is string {
  return typeof value === 'string' && UUID_RE.test(value);
}

/** Signal UUID from a signal leaf only; a bare resource UUID (`id` without signal kind/field) is rejected. */
function hierarchySignalUuid(raw: Record<string, unknown>, kind: string | null): string | null {
  const field = raw.signal_id == null ? null : String(raw.signal_id).replace(/^sig:/i, '');
  const rawId = typeof raw.id === 'string' ? raw.id : '';
  const idToken = /^sig:/i.test(rawId) ? rawId.replace(/^sig:/i, '') : kind === 'signal' ? rawId : null;
  if (field != null && !isUuid(field)) return null;
  if (idToken != null && !isUuid(idToken)) return null;
  if (field && idToken && field.toLowerCase() !== idToken.toLowerCase()) return null;
  return field || idToken || null;
}

function asHierarchySignal(raw: Record<string, unknown>): HierarchySignal | null {
  const kind = raw.kind == null ? null : String(raw.kind).toLowerCase();
  if (kind && kind !== 'signal') return null;
  if (Array.isArray(raw.signals) || raw.signals_count != null) return null; // resource group, not a signal leaf
  const sigId = hierarchySignalUuid(raw, kind);
  if (!sigId) return null;
  const prov = raw.provenance && typeof raw.provenance === 'object' ? (raw.provenance as Record<string, unknown>) : null;
  return {
    id: typeof raw.id === 'string' && /^sig:/i.test(raw.id) ? raw.id : `sig:${sigId}`,
    signal_id: sigId,
    key: String(raw.key || raw.name || sigId),
    name: String(raw.name || raw.key || sigId),
    display_name: String(raw.display_name || raw.name || raw.key || sigId),
    data_type: String(raw.data_type || 'float64'),
    unit: raw.unit == null ? null : String(raw.unit),
    status: String(raw.status || 'ACTIVE'),
    quality: raw.quality == null ? null : String(raw.quality),
    freshness: raw.freshness == null ? null : String(raw.freshness),
    resource_id: isUuid(raw.resource_id) ? raw.resource_id : null,
    resource_name: raw.resource_name == null ? null : String(raw.resource_name),
    bound_to: (raw.bound_to as HierarchySignal['bound_to']) || null,
    read_only: raw.read_only === true || Boolean(prov),
    provenance: prov,
    origin_label: raw.origin_label == null ? (prov?.origin_label as string | undefined) ?? null : String(raw.origin_label),
    link_status: raw.link_status == null ? (prov?.link_status as string | undefined) ?? null : String(raw.link_status),
  };
}

function asHierarchyResource(raw: Record<string, unknown>): HierarchyResource | null {
  const kind = raw.kind == null ? null : String(raw.kind).toLowerCase();
  if (kind && kind !== 'resource') return null;
  if (raw.signal_id != null) return null;
  const rid = typeof raw.id === 'string' ? raw.id : '';
  if (!isUuid(rid)) return null;
  if (!Array.isArray(raw.signals) && raw.type_key == null && raw.signals_count == null) return null; // ambiguous row
  const name = String(raw.name || rid);
  const seen = new Set<string>();
  const signals = (Array.isArray(raw.signals) ? raw.signals : [])
    .filter((s): s is Record<string, unknown> => Boolean(s) && typeof s === 'object' && !Array.isArray(s))
    .map((s) => asHierarchySignal({ ...s, resource_id: rid, resource_name: name }))
    .filter((s): s is HierarchySignal => Boolean(s))
    .filter((s) => (seen.has(s.signal_id) ? false : (seen.add(s.signal_id), true)));
  return {
    id: rid,
    name,
    code: String(raw.code || ''),
    parent_id: isUuid(raw.parent_id) ? raw.parent_id : null,
    type_key: String(raw.type_key || 'resource'),
    signals,
    read_only: raw.read_only === true || Boolean(raw.origin_installation_id),
    origin_label: raw.origin_label == null ? null : String(raw.origin_label),
    link_status: raw.link_status == null ? null : String(raw.link_status),
  };
}

/**
 * Typed adapter for `GET /api/v1/storage/sources?view=hierarchy`.
 * Current server shape: `items`/`groups` are resource groups, `sources`/`leaves` are signal leaves.
 * Legacy nested shape (`resources` groups + `items` flat leaves) is supported when identifiable.
 */
export function adaptHierarchySources(res: Record<string, unknown> | null | undefined): { resources: HierarchyResource[]; signals: HierarchySignal[] } {
  if (!res || typeof res !== 'object' || Array.isArray(res)) return { resources: [], signals: [] };
  if (res.view != null && String(res.view) !== 'hierarchy') return { resources: [], signals: [] };
  const resources: HierarchyResource[] = [];
  const byId = new Map<string, HierarchyResource>();
  const signals: HierarchySignal[] = [];
  const seenSignals = new Set<string>();

  const addSignal = (signal: HierarchySignal, group?: HierarchyResource) => {
    const target = group || byId.get(signal.resource_id || '__unassigned__');
    if (seenSignals.has(signal.signal_id)) {
      if (target && !target.signals.some((x) => x.signal_id === signal.signal_id)) target.signals.push(signal);
      return;
    }
    seenSignals.add(signal.signal_id);
    signals.push(signal);
    if (target) {
      if (!target.signals.some((x) => x.signal_id === signal.signal_id)) target.signals.push(signal);
      return;
    }
    const rid = signal.resource_id || '__unassigned__';
    const bucket: HierarchyResource = {
      id: rid,
      name: signal.resource_name || (rid === '__unassigned__' ? 'Unassigned' : rid),
      code: '',
      parent_id: null,
      type_key: 'resource',
      signals: [signal],
      read_only: signal.read_only,
      origin_label: signal.origin_label,
      link_status: signal.link_status,
    };
    byId.set(rid, bucket);
    resources.push(bucket);
  };

  const addResource = (row: HierarchyResource) => {
    const existing = byId.get(row.id);
    if (existing) {
      if (existing.name === existing.id || existing.name === 'Unassigned') existing.name = row.name;
      if (!existing.code && row.code) existing.code = row.code;
      if (!existing.parent_id && row.parent_id) existing.parent_id = row.parent_id;
      if (existing.type_key === 'resource' && row.type_key !== 'resource') existing.type_key = row.type_key;
      if (!existing.origin_label && row.origin_label) existing.origin_label = row.origin_label;
      if (!existing.link_status && row.link_status) existing.link_status = row.link_status;
      if (row.read_only) existing.read_only = true;
      for (const signal of row.signals) addSignal(signal, existing);
      return;
    }
    byId.set(row.id, row);
    resources.push(row);
    for (const signal of row.signals) addSignal(signal, row);
  };

  const rowsAt = (key: string): Record<string, unknown>[] => {
    const value = res[key];
    return Array.isArray(value)
      ? value.filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object' && !Array.isArray(item))
      : [];
  };

  for (const row of [...rowsAt('resources'), ...rowsAt('groups'), ...rowsAt('items'), ...rowsAt('ancestors')]) {
    const resource = asHierarchyResource(row);
    if (resource) {
      addResource(resource);
      continue;
    }
    const signal = asHierarchySignal(row);
    if (signal) addSignal(signal);
  }
  for (const row of [...rowsAt('sources'), ...rowsAt('leaves')]) {
    const signal = asHierarchySignal(row);
    if (signal) addSignal(signal);
  }
  return { resources, signals };
}

function useHierarchySources(search: string): { resources: HierarchyResource[]; signals: HierarchySignal[]; loading: boolean; error: string | null; truncated: boolean } {
  const [resources, setResources] = useState<HierarchyResource[]>([]);
  const [signals, setSignals] = useState<HierarchySignal[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [initialTruncated, setInitialTruncated] = useState(false);
  const [truncated, setTruncated] = useState(false);
  const query = initialTruncated ? search.trim() : '';
  useEffect(() => {
    let active = true;
    setLoading(true);
    setResources([]);
    setSignals([]);
    const timer = setTimeout(() => {
      const params = new URLSearchParams({ view: 'hierarchy', limit: '500' });
      if (query) params.set('search', query);
      api<Record<string, unknown>>(`/api/v1/storage/sources?${params}`)
        .then((res) => {
          if (!active) return;
          const parsed = adaptHierarchySources(res);
          parsed.resources.sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
          parsed.signals.sort((a, b) => a.key.localeCompare(b.key, undefined, { numeric: true }));
          setResources(parsed.resources);
          setSignals(parsed.signals);
          setTruncated(res.truncated === true);
          if (!query) setInitialTruncated(res.truncated === true);
          setError(null);
        })
        .catch((err: Error) => { if (active) setError(err.message || 'Signals and resources could not be loaded.'); })
        .finally(() => active && setLoading(false));
    }, query ? 250 : 0);
    return () => { active = false; clearTimeout(timer); };
  }, [query]);
  return { resources, signals, loading, error, truncated };
}

/** Factory path (root → parent) and ancestor FactoryRefs of a hierarchy resource. */
function hierarchyContext(resources: HierarchyResource[], resourceId: string | null | undefined): { resource: FactoryRef | null; ancestors: FactoryRef[]; pathNames: string[] } {
  if (!resourceId) return { resource: null, ancestors: [], pathNames: [] };
  const byId = new Map(resources.map((r) => [r.id, r]));
  const cur = byId.get(resourceId);
  if (!cur) return { resource: null, ancestors: [], pathNames: [] };
  const ancestors: FactoryRef[] = [];
  const seen = new Set<string>([cur.id]);
  let parentId = cur.parent_id;
  while (parentId && !seen.has(parentId) && ancestors.length < 16) {
    const p = byId.get(parentId);
    if (!p) break;
    seen.add(p.id);
    ancestors.push({ id: p.id, name: p.name, code: p.code, type_key: p.type_key });
    parentId = p.parent_id;
  }
  return {
    resource: { id: cur.id, name: cur.name, code: cur.code, type_key: cur.type_key },
    ancestors, // nearest parent first, same order as ModelSourceGroup.ancestors
    pathNames: [...ancestors].reverse().map((a) => a.name),
  };
}

export const SubtableBindSourcesStep: React.FC<SubtableStepProps> = ({ data, onChange, errors = {}, parentStable }) => {
  const { groups, loading, error } = useModelGroups();
  const [mode, setMode] = useState<'signal' | 'model_field' | 'none'>(() => {
    if (data.bindings.some((b) => b.source_kind === 'signal')) return 'signal';
    if (data.bindings.length > 0) return 'model_field';
    return data.no_binding ? 'none' : 'signal';
  });
  const [search, setSearch] = useState('');
  const [sourceBrowser,setSourceBrowser]=useState(false);
  const hierarchy = useHierarchySources(mode === 'signal' ? search : '');
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [pending, setPending] = useState<{ group: ModelSourceGroup; leaf: SourceRef } | null>(null);
  const [pendingSignal, setPendingSignal] = useState<{ resource: HierarchyResource; signal: HierarchySignal } | null>(null);
  const [column, setColumn] = useState('');
  const cols = valueColumns(parentStable);
  const atomic = data.recording_mode === 'ON_NEW_EVENT';
  const hasSignalBinding = data.bindings.some((b) => b.source_kind === 'signal');
  const signalsByResource = useMemo(() => {
    const m = new Map<string, HierarchySignal[]>();
    for (const r of hierarchy.resources) m.set(r.id, r.signals);
    return m;
  }, [hierarchy.resources]);
  const resById = useMemo(() => new Map(hierarchy.resources.map((r) => [r.id, r])), [hierarchy.resources]);
  const q = search.trim().toLowerCase();

  const filtered = useMemo(() => {
    if (!q) return groups;
    return groups
      .map((g) => ({ ...g, fields: g.fields.filter((f) => `${g.display_name} ${f.field_path} ${g.resource?.code || ''}`.toLowerCase().includes(q)) }))
      .filter((g) => g.fields.length > 0 || g.display_name.toLowerCase().includes(q));
  }, [groups, q]);

  const filteredHierarchy = useMemo(() => {
    if (!q) return hierarchy.resources.filter((r) => r.signals.length > 0 || r.name.toLowerCase().includes(q));
    return hierarchy.resources
      .map((r) => ({
        ...r,
        signals: r.signals.filter((s) => `${r.name} ${r.code} ${s.key} ${s.display_name} ${s.data_type} ${s.unit || ''} ${s.origin_label || ''}`.toLowerCase().includes(q)),
      }))
      .filter((r) => r.signals.length > 0 || `${r.name} ${r.code} ${r.origin_label || ''}`.toLowerCase().includes(q));
  }, [hierarchy.resources, q]);

  const chooseMode = (next: 'signal' | 'model_field' | 'none') => {
    setMode(next);
    setPending(null);
    setPendingSignal(null);
    if (next === 'none') onChange({ no_binding: true });
    else if (data.no_binding) onChange({ no_binding: false });
  };

  const choose = (group: ModelSourceGroup, leaf: SourceRef) => {
    setPending({ group, leaf });
    setPendingSignal(null);
    setColumn(suggestColumn(leaf.value_type, cols.filter((c) => !data.bindings.some((b) => bindingColumnOf(b as unknown as Record<string, unknown>) === c.name))) || '');
  };

  const bindModel = () => {
    if (!pending || !column) return;
    const { group, leaf } = pending;
    const binding: FieldBindingIntent = {
      column_name: column,
      source_kind: 'model_field',
      source_id: `mod:${group.id}:${leaf.field_path}`,
      source_path: String(leaf.field_path || ''),
      model_id: group.id,
      field_path: leaf.field_path || null,
    };
    const next = atomic
      ? [...data.bindings.filter((b) => bindingColumnOf(b as unknown as Record<string, unknown>) !== column && b.source_kind === 'model_field' && b.model_id === group.id), binding]
      : [...data.bindings.filter((b) => bindingColumnOf(b as unknown as Record<string, unknown>) !== column), binding];
    const intervalAllSignal = next.length > 0 && next.every((b) => b.source_kind === 'signal');
    const intervalCoherentModel = coherentModelInterval(next);
    const intervalFallback = data.recording_mode === 'INTERVAL' && !intervalAllSignal && !intervalCoherentModel;
    onChange({
      bindings: next,
      no_binding: false,
      ...(intervalFallback
        ? { recording_mode: 'ON_CHANGE' as RecordingMode, row_assembly_policy: 'INDEPENDENT_EVENTS' as RowAssemblyPolicy }
        : data.recording_mode === 'INTERVAL'
          ? { row_assembly_policy: (intervalCoherentModel ? 'ATOMIC_EVENT' : 'INDEPENDENT_EVENTS') as RowAssemblyPolicy }
          : {}),
      tag_values: autoTagValues(parentStable?.tags || [], data.tag_values, group, leaf),
    });
    setPending(null);
  };

  const chooseSignal = (resource: HierarchyResource, signal: HierarchySignal) => {
    setPendingSignal({ resource, signal });
    setPending(null);
    const available = cols.filter((c) => !data.bindings.some((b) => bindingColumnOf(b as unknown as Record<string, unknown>) === c.name));
    setColumn(suggestColumn(signal.data_type, available.length ? available : cols) || '');
  };

  const bindSignal = () => {
    if (!pendingSignal || !column) return;
    const { resource, signal } = pendingSignal;
    const binding: FieldBindingIntent = {
      column_name: column,
      source_kind: 'signal',
      source_id: `sig:${signal.signal_id}`,
      source_path: signal.key,
      signal_id: signal.signal_id,
      model_id: null,
      field_path: null,
    };
    const ctx = hierarchyContext(hierarchy.resources, resource.id);
    const pseudoGroup: Pick<ModelSourceGroup, 'resource' | 'ancestors'> = { resource: ctx.resource, ancestors: ctx.ancestors };
    const leafRef = {
      id: `sig:${signal.signal_id}`,
      kind: 'signal' as const,
      key: signal.key,
      name: signal.key,
      field_path: signal.key,
      value_type: signal.data_type,
      status: 'ACTIVE' as const,
      display_name: signal.display_name,
      path: [...ctx.pathNames, resource.name, signal.key].join(' / '),
    } as SourceRef;
    const next = [...data.bindings.filter((b) => bindingColumnOf(b as unknown as Record<string, unknown>) !== column), binding];
    const switched = data.recording_mode === 'ON_NEW_EVENT';
    const intervalAllSignal = next.length > 0 && next.every((b) => b.source_kind === 'signal');
    const intervalCoherentModel = coherentModelInterval(next);
    const intervalFallback = data.recording_mode === 'INTERVAL' && !intervalAllSignal && !intervalCoherentModel;
    onChange({
      bindings: next,
      no_binding: false,
      ...(switched || intervalFallback
        ? { recording_mode: 'ON_CHANGE' as RecordingMode, row_assembly_policy: 'INDEPENDENT_EVENTS' as RowAssemblyPolicy }
        : data.recording_mode === 'INTERVAL'
          ? { row_assembly_policy: (intervalCoherentModel ? 'ATOMIC_EVENT' : 'INDEPENDENT_EVENTS') as RowAssemblyPolicy }
          : {}),
      tag_values: autoTagValues(parentStable?.tags || [], data.tag_values, pseudoGroup, leafRef),
    });
    setPendingSignal(null);
  };

  const remove = (col: string) => {
    const next = data.bindings.filter((b) => bindingColumnOf(b as unknown as Record<string, unknown>) !== col);
    const intervalAllSignal = next.length > 0 && next.every((b) => b.source_kind === 'signal');
    const intervalCoherentModel = coherentModelInterval(next);
    const intervalFallback = data.recording_mode === 'INTERVAL' && !intervalAllSignal && !intervalCoherentModel;
    onChange({
      bindings: next,
      ...(data.recording_mode === 'INTERVAL'
        ? (intervalFallback
          ? { recording_mode: 'ON_CHANGE' as RecordingMode, row_assembly_policy: 'INDEPENDENT_EVENTS' as RowAssemblyPolicy }
          : { row_assembly_policy: (intervalCoherentModel ? 'ATOMIC_EVENT' : 'INDEPENDENT_EVENTS') as RowAssemblyPolicy })
        : {}),
    });
  };

  const modeBtn = (id: 'signal' | 'model_field' | 'none', label: string, hint: string) => (
    <button
      key={id}
      type="button"
      role="radio"
      aria-checked={mode === id}
      onClick={() => chooseMode(id)}
      title={hint}
      className={`flex-1 min-w-[150px] text-left px-3 py-2 rounded-lg border text-[12px] transition ${
        mode === id ? 'border-[#EF1B24] bg-[#FFF7F8] text-[#111B37] font-semibold' : 'border-[#E3EAF3] bg-white text-[#334568] hover:bg-[#F8FAFC]'
      }`}
    >
      {label}
    </button>
  );

  return (
    <div className="space-y-5">
      <StepHeader title="Bind sources"
        subtitle={
          mode === 'signal'
            ? 'Bind a Factory / Machine signal directly to a typed value column (no Data Model required), or switch to a Data Model field.'
            : mode === 'model_field'
              ? atomic
                ? 'On new event: bind each business field of ONE Data Model to its column; one row is written per new event.'
                : 'Pick one Data Model field and the typed value column it is written to.'
              : 'Create the subtable without a binding; nothing is recorded until you add one later.'
        } />
      <div role="radiogroup" aria-label="Binding source mode" className="flex flex-wrap gap-2">
        {modeBtn('signal', 'Signal (direct)', 'Bind a Factory / Resource / Signal directly')}
        {modeBtn('model_field', 'Data Model field', 'Bind a Data Model field leaf')}
        {modeBtn('none', 'Create without binding', 'Explicitly create without a binding')}
      </div>
      {errors.bindings && <p className="text-[12px] text-[#F2343B]">{errors.bindings}</p>}
      {hasSignalBinding && atomic && (
        <p className="text-[12px] text-amber-800 flex items-center gap-1.5"><AlertTriangle className="w-3.5 h-3.5" />On new event needs Data Model fields; choose On change for direct signal bindings.</p>
      )}

      {mode !== 'none' && <><button type="button" className="text-xs underline" onClick={()=>setSourceBrowser(!sourceBrowser)}>Browse source catalog</button>
      {sourceBrowser && <SharedSourcePicker key={mode} kind={mode} onChoose={items=>{
        const source=items[0];
        if(mode==='signal'){const r=resById.get(source.resource_id || ''), sig=r?.signals.find(s=>s.signal_id===source.point_id);
          if(!r || !sig)throw new Error('Reload the storage hierarchy to check this binding.');chooseSignal(r,sig);}
        else{const group=groups.find(g=>g.id===source.model_id),leaf=group?.fields.find(f=>f.field_path===source.field_path);
          if(!group || !leaf)throw new Error('Reload the storage catalog to check this field.');choose(group,leaf);}
        setSourceBrowser(false);
      }}/>}</>}
      {mode === 'none' ? (
        <div className="border border-[#E3EAF3] rounded-xl bg-white p-4 max-w-xl space-y-2">
          {data.bindings.length > 0 ? (
            <p className="text-[12px] text-amber-800">Remove the existing {data.bindings.length} binding{data.bindings.length === 1 ? '' : 's'} below before creating without a binding.</p>
          ) : (
            <label className="flex items-start gap-2 text-[12px] text-[#334568]">
              <input type="checkbox" checked={!!data.no_binding} onChange={(e) => onChange({ no_binding: e.target.checked })} className="mt-0.5" />
              <span>Create this subtable without a binding (nothing will be recorded until a binding exists).</span>
            </label>
          )}
          <p className="text-[11px] text-[#657794]">Recording starts after a source is bound.</p>
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          <div className="border border-[#E3EAF3] rounded-xl bg-white flex flex-col max-h-[500px]">
            <div className="p-3 border-b border-[#E3EAF3]">
              <div className="relative">
                <Search className="w-3.5 h-3.5 text-[#94A3B8] absolute left-2.5 top-1/2 -translate-y-1/2" />
                <input value={search} onChange={(e) => setSearch(e.target.value)}
                  placeholder={mode === 'signal' ? 'Search factory, resource or signal' : 'Search model, resource or field'}
                  className="w-full pl-8 pr-2 h-8 rounded-lg border border-[#D4DFEC] text-[12px] focus:outline-none focus:border-blue-500" />
              </div>
            </div>
            <div className="flex-1 overflow-y-auto p-2 space-y-1">
              {mode === 'signal' ? (
                <>
                  {(hierarchy.loading || loading) && <p className="p-4 text-[12px] text-[#657794] flex items-center gap-2"><Loader2 className="w-3.5 h-3.5 animate-spin" />Loading resources and signals…</p>}
                  {hierarchy.truncated && <p className="p-4 text-[12px] text-[#657794]">More sources available. Refine your search.</p>}
                  {hierarchy.error && <p className="p-4 text-[12px] text-[#F2343B]">{hierarchy.error}</p>}
                  {!hierarchy.loading && !hierarchy.error && filteredHierarchy.length === 0 && (
                    <p className="p-4 text-[12px] text-[#657794]">No signal matches. Create signals in Data Collector / Factory first, or bind a Data Model field.</p>
                  )}
                  {filteredHierarchy.map((r) => {
                    const ctx = hierarchyContext(hierarchy.resources, r.id);
                    const open = expanded.has(r.id) || !!q;
                    const sigs = q ? r.signals : (signalsByResource.get(r.id) || []);
                    return (
                      <div key={r.id} className="rounded-lg">
                        <button type="button" onClick={() => setExpanded((prev) => { const n = new Set(prev); if (n.has(r.id)) n.delete(r.id); else n.add(r.id); return n; })}
                          className="w-full flex items-center justify-between gap-2 px-2 py-1.5 rounded-md hover:bg-[#F6F8FC] text-left">
                          <span className="flex items-center gap-1.5 min-w-0">
                            {open ? <ChevronDown className="w-3.5 h-3.5 text-[#657794]" /> : <ChevronRight className="w-3.5 h-3.5 text-[#657794]" />}
                            <span className="min-w-0">
                              <span className="block text-[12px] font-semibold text-[#111B37] truncate">
                                {r.name} {r.code && <span className="font-mono font-normal text-[11px] text-[#657794]">({r.code})</span>}
                              </span>
                              <span className="block text-[10px] text-[#94A3B8] truncate">
                                {[...ctx.pathNames, r.name].join(' / ')} · {r.type_key}
                              </span>
                            </span>
                          </span>
                          <span className="flex items-center gap-1.5 shrink-0 text-[11px] text-[#657794]">
                            {(r.read_only || r.origin_label) && (
                              <span className="inline-flex items-center gap-0.5 rounded-full border border-indigo-200 bg-indigo-50 px-1.5 py-[0.5px] text-[9px] font-bold uppercase text-indigo-800" title={`Read-only Edge mirror${r.origin_label ? ` from ${r.origin_label}` : ''}`}>
                                <Lock className="w-2.5 h-2.5" /> Edge{r.origin_label ? `: ${r.origin_label}` : ''}
                              </span>
                            )}
                            <span>{sigs.length} signals</span>
                          </span>
                        </button>
                        {open && (
                          <div className="pl-6 pb-1 space-y-0.5">
                            {sigs.length === 0 && <p className="px-2 py-1 text-[11px] text-[#94A3B8] italic">No active signals on this resource/descendants.</p>}
                            {sigs.map((s) => {
                              const taken = s.bound_to && s.bound_to.subtable !== data.physical_name;
                              const isPending = pendingSignal?.signal.signal_id === s.signal_id && pendingSignal?.resource.id === r.id;
                              const isBound = data.bindings.some((b) => b.source_kind === 'signal' && (b.signal_id === s.signal_id || b.source_id === `sig:${s.signal_id}`));
                              return (
                                <button key={`${r.id}:${s.signal_id}`} type="button" disabled={!!taken} onClick={() => chooseSignal(r, s)}
                                  title={taken ? `Already recorded in ${s.bound_to?.database}.${s.bound_to?.subtable}` : `${s.display_name}${s.unit ? ` (${s.unit})` : ''}`}
                                  className={`w-full flex items-center justify-between gap-2 px-2 py-1 rounded-md text-left text-[12px] ${isPending ? 'bg-[#FFF0F1] text-[#111B37]' : 'hover:bg-[#F6F8FC]'} disabled:opacity-50 disabled:cursor-not-allowed`}>
                                  <span className="min-w-0 flex items-center gap-1.5">
                                    <Radio className="w-3 h-3 text-[#2A82E7] shrink-0" />
                                    <span className="font-mono truncate">{s.key}</span>
                                    {(s.read_only || s.origin_label) && (
                                      <span className="inline-flex items-center rounded-full border border-indigo-200 bg-indigo-50 px-1.5 py-[0.5px] text-[9px] font-bold uppercase text-indigo-800 shrink-0" title="Read-only Edge mirror signal">
                                        Edge{s.origin_label ? `: ${s.origin_label}` : ''}
                                      </span>
                                    )}
                                  </span>
                                  <span className="flex items-center gap-2 shrink-0 text-[11px] text-[#657794]">
                                    <span>{s.data_type}{s.unit ? ` · ${s.unit}` : ''}</span>
                                    {s.quality && <span className="uppercase">{s.quality}</span>}
                                    {isBound && <Check className="w-3.5 h-3.5 text-[#0DBA67]" />}
                                    {taken && <span>recorded</span>}
                                  </span>
                                </button>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </>
              ) : (
                <>
                  {loading && <p className="p-4 text-[12px] text-[#657794] flex items-center gap-2"><Loader2 className="w-3.5 h-3.5 animate-spin" />Loading Data Models…</p>}
                  {error && <p className="p-4 text-[12px] text-[#F2343B]">{error}</p>}
                  {!loading && !error && filtered.length === 0 && <p className="p-4 text-[12px] text-[#657794]">No Data Model matches.</p>}
                  {filtered.map((g) => {
                    const open = expanded.has(g.id) || !!q;
                    return (
                      <div key={g.id} className="rounded-lg">
                        <button type="button" onClick={() => setExpanded((prev) => { const n = new Set(prev); if (n.has(g.id)) n.delete(g.id); else n.add(g.id); return n; })}
                          className="w-full flex items-center justify-between gap-2 px-2 py-1.5 rounded-md hover:bg-[#F6F8FC] text-left">
                          <span className="flex items-center gap-1.5 min-w-0">
                            {open ? <ChevronDown className="w-3.5 h-3.5 text-[#657794]" /> : <ChevronRight className="w-3.5 h-3.5 text-[#657794]" />}
                            <span className="text-[12px] font-semibold text-[#111B37] truncate">{g.display_name}</span>
                            {g.resource && <span className="text-[11px] text-[#657794] truncate">· {g.resource.name}</span>}
                          </span>
                          <span className="text-[11px] text-[#657794] shrink-0">{g.fields_count} fields</span>
                        </button>
                        {open && (
                          <div className="pl-6 pb-1 space-y-0.5">
                            {g.fields.map((f) => {
                              const taken = f.bound_to && !(f.bound_to.subtable === data.physical_name);
                              const isPending = pending?.leaf.id === f.id;
                              const isBound = data.bindings.some((b) => b.source_kind === 'model_field' && b.model_id === g.id && b.field_path === f.field_path);
                              return (
                                <button key={f.id} type="button" disabled={!!taken} onClick={() => choose(g, f)}
                                  title={taken ? `Already recorded in ${f.bound_to?.database}.${f.bound_to?.subtable}` : f.display_name}
                                  className={`w-full flex items-center justify-between gap-2 px-2 py-1 rounded-md text-left text-[12px] ${isPending ? 'bg-[#FFF0F1] text-[#111B37]' : 'hover:bg-[#F6F8FC]'} disabled:opacity-50 disabled:cursor-not-allowed`}>
                                  <span className="font-mono truncate">{f.field_path}</span>
                                  <span className="flex items-center gap-2 shrink-0 text-[11px] text-[#657794]">
                                    <span>{f.value_type}</span>
                                    <span className="max-w-[90px] truncate" title="Last value">{f.has_last_value ? String(f.last_value ?? 'null') : '—'}</span>
                                    {isBound && <Check className="w-3.5 h-3.5 text-[#0DBA67]" />}
                                    {taken && <span>recorded</span>}
                                  </span>
                                </button>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </>
              )}
            </div>
          </div>

          <div className="space-y-4">
            <div className="border border-[#E3EAF3] rounded-xl bg-white p-4 space-y-3">
              <div className="text-[12px] font-semibold text-[#657794] uppercase tracking-wide">
                {mode === 'signal' ? 'Selected signal' : 'Selected field'}
              </div>
              {mode === 'signal' ? (
                pendingSignal ? (
                  <>
                    {(() => {
                      const ctx = hierarchyContext(hierarchy.resources, pendingSignal.resource.id);
                      const s = pendingSignal.signal;
                      const selectedCol = cols.find((c) => c.name === column);
                      const compatible = Boolean(selectedCol && typeCompatible(s.data_type, selectedCol));
                      return (
                        <>
                          <div className="text-[13px] text-[#111B37]">
                            <div className="text-[11px] text-[#657794]">{[...ctx.pathNames, pendingSignal.resource.name].join(' / ')}</div>
                            <span className="font-mono font-semibold">{s.key}</span>
                            <span className="text-[#657794]"> ({s.data_type}{s.unit ? `, ${s.unit}` : ''})</span>
                            {(s.read_only || s.origin_label) && (
                              <span className="ml-1.5 inline-flex items-center gap-0.5 rounded-full border border-indigo-200 bg-indigo-50 px-1.5 py-[0.5px] text-[9px] font-bold uppercase text-indigo-800">
                                <Lock className="w-2.5 h-2.5" /> Read-only Edge mirror{s.origin_label ? `: ${s.origin_label}` : ''}
                              </span>
                            )}
                          </div>
                          {pendingSignal.signal.resource_id && <div className="text-[11px] text-[#657794] font-mono break-all">signal id {s.signal_id} · resource {s.resource_id}</div>}
                          <Field label="Target column" required hint="Typed value column of the supertable; incompatible columns are disabled by source type.">
                            <select value={column} onChange={(e) => setColumn(e.target.value)} className={inputCls}>
                              <option value="">Choose a column…</option>
                              {cols.map((c) => (
                                <option key={c.name} value={c.name} disabled={!typeCompatible(s.data_type, c)}>
                                  {c.name} ({c.td_type}){!typeCompatible(s.data_type, c) ? ' — incompatible' : ''}
                                </option>
                              ))}
                            </select>
                          </Field>
                          {column && !compatible && <p className="text-[11px] text-red-700">Source type {s.data_type} is incompatible with the selected column.</p>}
                          {atomic && (
                            <p className="text-[11px] text-amber-800">Binding a Signal switches recording from “On new event” to “On change” (INDEPENDENT_EVENTS); atomic event rows need one Data Model.</p>
                          )}
                          <button type="button" onClick={bindSignal} disabled={!column || !compatible}
                            className="inline-flex items-center gap-1.5 h-9 px-4 rounded-lg bg-[#EF1B24] text-white text-[13px] font-semibold disabled:bg-[#E3EAF3] disabled:text-[#94A3B8]">
                            <Link2 className="w-4 h-4" />Bind signal
                          </button>
                        </>
                      );
                    })()}
                  </>
                ) : (
                  <p className="text-[12px] text-[#657794]">Expand a Factory / Resource and click one of its signals to bind it directly.</p>
                )
              ) : pending ? (
                <>
                  <div className="text-[13px] text-[#111B37]">
                    <span className="font-semibold">{pending.group.display_name}</span> · <span className="font-mono">{pending.leaf.field_path}</span>
                    <span className="text-[#657794]"> ({pending.leaf.value_type})</span>
                  </div>
                  <Field label="Target column" required hint="Typed value column of the supertable; audit columns are filled by the recorder.">
                    <select value={column} onChange={(e) => setColumn(e.target.value)} className={inputCls}>
                      <option value="">Choose a column…</option>
                      {cols.map((c) => (
                        <option key={c.name} value={c.name} disabled={!typeCompatible(pending.leaf.value_type, c)}>
                          {c.name} ({c.td_type}){!typeCompatible(pending.leaf.value_type, c) ? ' — incompatible' : ''}
                        </option>
                      ))}
                    </select>
                  </Field>
                  <button type="button" onClick={bindModel} disabled={!column}
                    className="inline-flex items-center gap-1.5 h-9 px-4 rounded-lg bg-[#EF1B24] text-white text-[13px] font-semibold disabled:bg-[#E3EAF3] disabled:text-[#94A3B8]">
                    <Link2 className="w-4 h-4" />Bind
                  </button>
                </>
              ) : (
                <p className="text-[12px] text-[#657794]">Expand a Data Model and click one of its fields.</p>
              )}
            </div>

            <div className="border border-[#E3EAF3] rounded-xl bg-white p-4">
              <div className="text-[12px] font-semibold text-[#657794] uppercase tracking-wide mb-2">Bindings ({data.bindings.length})</div>
              {data.bindings.length === 0 ? (
                <label className="flex items-start gap-2 text-[12px] text-[#334568]">
                  <input type="checkbox" checked={!!data.no_binding} onChange={(e) => onChange({ no_binding: e.target.checked })} className="mt-0.5" />
                  <span>Create this subtable without a binding (nothing will be recorded until a binding exists).</span>
                </label>
              ) : (
                <table className="w-full text-[12px]">
                  <thead><tr className="text-[#657794] text-left"><th className="py-1">Source</th><th>Column</th><th /></tr></thead>
                  <tbody>
                    {data.bindings.map((raw, idx) => {
                      const b = normalizeBindingIntent(raw as unknown as Record<string, unknown>);
                      const col = b.column_name || `binding-${idx}`;
                      const g = groups.find((x) => x.id === b.model_id);
                      const sig = hierarchy.signals.find((s) => s.signal_id === b.signal_id || `sig:${s.signal_id}` === b.source_id || s.id === b.source_id);
                      const sigRes = sig?.resource_id ? resById.get(sig.resource_id) : undefined;
                      return (
                        <tr key={col} className="border-t border-[#E3EAF3]">
                          <td className="py-1.5">
                            {b.source_kind === 'signal' ? (
                              <>
                                <span className="font-semibold inline-flex items-center gap-1"><Radio className="w-3 h-3 text-[#2A82E7]" />{sig?.key || b.source_path || b.signal_id || 'Signal'}</span>
                                {sigRes && <span className="text-[#657794]"> · {sigRes.name}</span>}
                                {(sig?.read_only || sig?.origin_label) && (
                                  <span className="ml-1 inline-flex items-center gap-0.5 rounded-full border border-indigo-200 bg-indigo-50 px-1.5 py-[0.5px] text-[9px] font-bold uppercase text-indigo-800">
                                    <Lock className="w-2.5 h-2.5" /> Edge{sig?.origin_label ? `: ${sig.origin_label}` : ''}
                                  </span>
                                )}
                                <div className="text-[11px] text-[#657794]">signal · {sig?.data_type || (raw as FieldBindingIntent & { source_data_type?: string }).source_data_type || '—'}{sig?.unit ? ` · ${sig.unit}` : ''}{sig ? ` · ${sig.key}` : ''}</div>
                              </>
                            ) : (
                              <>
                                <span className="font-semibold">{g?.display_name || b.model_id || 'Data Model'}</span> · <span className="font-mono">{b.field_path}</span>
                                <div className="text-[11px] text-[#657794]">model_field</div>
                              </>
                            )}
                          </td>
                          <td className="font-mono">{col}</td>
                          <td className="text-right"><button type="button" onClick={() => remove(col)} className="text-[#657794] hover:text-[#F2343B]" aria-label="Remove binding"><Unlink className="w-3.5 h-3.5" /></button></td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

// ============================================================================
// Step 4: Recording
// ============================================================================

const MODES: { id: RecordingMode; label: string; detail: string }[] = [
  { id: 'ON_CHANGE', label: 'On change', detail: 'First value is the baseline; afterwards a row only when the value, null-state or quality changes. Re-publishing the same value writes nothing.' },
  { id: 'ON_NEW_EVENT', label: 'On new event', detail: 'One row holding all bound fields per new event (for example a completion). A repeated identical event is not written again.' },
  { id: 'EVERY_ACQUISITION', label: 'Every sample', detail: 'A row for every sample, even when nothing changed. Use only when every sample is needed.' },
  { id: 'INTERVAL', label: 'Periodic interval', detail: 'One row per fixed time interval (for example every 5 seconds). Direct Signal bindings or Data Model fields from one model (one atomic row per bucket).' },
];

export const SubtableRowAssemblyStep: React.FC<SubtableStepProps> = ({ data, onChange, errors = {}, parentStable }) => {
  const cols = parentStable?.columns || [];
  const hasSignalBinding = data.bindings.some((b) => b.source_kind === 'signal');
  const coherentModel = coherentModelInterval(data.bindings);
  const allSignal = data.bindings.length > 0 && data.bindings.every((b) => b.source_kind === 'signal');
  const intervalAllowed = allSignal || coherentModel;
  const intervalError = data.recording_mode === 'INTERVAL'
    ? (errors.interval_ms || (data.interval_ms === undefined ? undefined : intervalMsError(data.interval_ms) || undefined))
    : undefined;
  return (
    <div className="space-y-6">
      <StepHeader title="Recording" subtitle="How changes of the bound field(s) are written to this subtable." />
      <div className="space-y-2 max-w-2xl">
        {MODES.map((m) => {
          const disabled = (m.id === 'ON_NEW_EVENT' && hasSignalBinding) || (m.id === 'INTERVAL' && !intervalAllowed);
          const disabledDetail = m.id === 'ON_NEW_EVENT'
            ? 'Atomic event rows require fields from one Data Model.'
            : 'Disabled: periodic interval recording needs direct Signal bindings or Data Model fields from one model (atomic row).';
          return (
            <label key={m.id} className={`flex items-start gap-3 p-3 rounded-xl border ${disabled ? 'opacity-60 cursor-not-allowed border-[#E3EAF3] bg-slate-50' : data.recording_mode === m.id ? 'border-[#EF1B24] bg-[#FFF7F8] cursor-pointer' : 'border-[#E3EAF3] bg-white cursor-pointer'}`}>
              <input type="radio" name="recording_mode" checked={data.recording_mode === m.id} disabled={disabled}
                onChange={() => onChange({
                  recording_mode: m.id,
                  row_assembly_policy: m.id === 'ON_NEW_EVENT' || (m.id === 'INTERVAL' && coherentModel)
                    ? 'ATOMIC_EVENT'
                    : 'INDEPENDENT_EVENTS',
                  ...(m.id === 'INTERVAL' && data.interval_ms == null ? { interval_ms: 5000 } : {}),
                })} className="mt-1" />
              <span>
                <span className="text-[13px] font-semibold text-[#111B37]">{m.label}</span>
                <span className="block text-[12px] text-[#657794]">{disabled ? disabledDetail : m.detail}</span>
              </span>
            </label>
          );
        })}
      </div>
      {data.recording_mode === 'INTERVAL' && (
        <div className="max-w-2xl">
          <Field
            label="Interval (ms)"
            required
            error={intervalError}
            hint="Whole milliseconds from 100 ms (0.1 s) to 86,400,000 ms (24 h). Enter 5000 to record once every 5 seconds."
          >
            <input
              type="number"
              min={MIN_INTERVAL_MS}
              max={MAX_INTERVAL_MS}
              step={1}
              value={data.interval_ms ?? ''}
              onChange={(e) => onChange({ interval_ms: e.target.value === '' ? null : Number(e.target.value) })}
              className={inputCls}
              placeholder="5000"
            />
          </Field>
        </div>
      )}
      {data.recording_mode === 'INTERVAL' && coherentModel && (
        <div className="max-w-2xl p-3 rounded-xl border border-[#D4DFEC] bg-[#F6F8FC] text-[12px] text-[#334568]">
          Data Model fields from one model are written as one atomic row per interval bucket, so every bound column comes from the same model body sample.
        </div>
      )}
      {data.recording_mode === 'ON_NEW_EVENT' && (
        <div className="max-w-2xl p-3 rounded-xl border border-[#FFE2B3] bg-[#FFF6E5] text-[12px] text-[#334568]">
          The event identity is the bound fields plus the model body <span className="font-mono">source_timestamp</span>.
          The source is the sampled Data Model body: two events between two model samples cannot be told apart.
        </div>
      )}
      <label className="flex items-start gap-2 max-w-2xl text-[13px] text-[#334568]">
        <input type="checkbox" checked={!!data.start_recording} onChange={(e) => onChange({ start_recording: e.target.checked })} className="mt-1" />
        <span><span className="font-semibold">Start recording after creation</span>
          <span className="block text-[12px] text-[#657794]">Off by default. You can start or pause recording later from the object page.</span></span>
      </label>
      {cols.length > 0 && (
        <div className="max-w-2xl">
          <div className="text-[12px] font-semibold text-[#657794] uppercase tracking-wide mb-1">Columns written per row</div>
          <div className="flex flex-wrap gap-1.5">
            {cols.map((c, i) => {
              const bound = data.bindings.some((b) => bindingColumnOf(b as unknown as Record<string, unknown>) === c.name);
              const writer = i === 0 || c.primary_key || WRITER_COLUMNS.has(c.name);
              return (
                <span key={c.name} className={`px-2 py-0.5 rounded-md text-[11px] font-mono border ${bound ? 'border-[#EF1B24] text-[#111B37]' : writer ? 'border-[#D4DFEC] text-[#334568]' : 'border-[#E3EAF3] text-[#94A3B8]'}`}
                  title={bound ? 'Bound value' : writer ? 'Filled by the recorder' : 'Left empty'}>{c.name}</span>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
};

// ============================================================================
// Step 5: Review (backend plan)
// ============================================================================

/** Kept for compatibility; the Review step shows the backend plan instead. */
export function generateSubtableDDL(data: SubtableWizardData): string {
  return `-- Generated by the backend on Review (${data.physical_name})`;
}

/** TAG_MACHINE_MISMATCH errors of a plan by tag name (`field = tag_values.<tag>`, R2-09). */
export function machineMismatchByTag(plan: Pick<StoragePlan, 'errors'> | null): Map<string, { message: string; expected?: string }> {
  const out = new Map<string, { message: string; expected?: string }>();
  for (const e of plan?.errors || []) {
    if (e.code !== 'TAG_MACHINE_MISMATCH' || !e.field?.startsWith('tag_values.')) continue;
    const tag = e.field.slice('tag_values.'.length);
    if (!out.has(tag)) out.set(tag, { message: e.message, expected: e.expected });
  }
  return out;
}

export const SubtableReviewStep: React.FC<SubtableStepProps> = ({ data, onChange, errors = {} }) => {
  const { resources } = useApp();
  const [plan, setPlan] = useState<StoragePlan | null>(null);
  const [loading, setLoading] = useState(true);
  const [planError, setPlanError] = useState<string | null>(null);
  const specKey = JSON.stringify(buildSubtableSpec(data));

  useEffect(() => {
    let active = true;
    setLoading(true);
    planStorageObject('subtable', JSON.parse(specKey))
      .then((p) => active && setPlan(p))
      .catch((err: Error) => active && setPlanError(err.message || 'The plan could not be computed.'))
      .finally(() => active && setLoading(false));
    return () => { active = false; };
  }, [specKey]);

  const mismatches = machineMismatchByTag(plan);
  const otherErrors = (plan?.errors || []).filter((e) => !(e.code === 'TAG_MACHINE_MISMATCH' && e.field?.startsWith('tag_values.')));
  const recMode = plan?.recording?.mode || data.recording_mode;
  const recIntervalMs = plan?.recording?.interval_ms ?? data.interval_ms;
  const machineName = (id?: string) => {
    const r = id ? resources.find((x) => x.id === id) : undefined;
    return r ? `${r.name}${r.code && r.code !== r.name ? ` (${r.code})` : ''}` : id || '';
  };
  const applyMachine = (tag: string, id: string) =>
    onChange({ tag_values: data.tag_values.map((tv) => (tv.tag_name === tag ? { ...tv, value: id } : tv)), confirmed: false });

  return (
    <div className="space-y-5">
      <StepHeader title="Review" subtitle="Check before saving." />
      {loading && <p className="text-[12px] text-[#657794] flex items-center gap-2"><Loader2 className="w-3.5 h-3.5 animate-spin" />Computing the plan…</p>}
      {planError && <p className="text-[12px] text-[#F2343B]">{planError}</p>}
      {plan && (
        <>
          {otherErrors.length > 0 && (
            <div className="p-3 rounded-xl border border-[#FAC6C9] bg-[#FFF0F1] text-[12px] text-[#334568] space-y-1">
              {otherErrors.map((e, i) => <div key={i}><span className="font-semibold">{e.field || 'spec'}:</span> {e.message}</div>)}
            </div>
          )}
          {mismatches.size > 0 && (
            <p className="text-[12px] text-[#F2343B] flex items-center gap-1.5">
              <AlertTriangle className="w-3.5 h-3.5" />
              A reference tag does not match the resource of the bound field. Fix it below before creating.
            </p>
          )}
          {plan.warnings.length > 0 && (
            <div className="p-3 rounded-xl border border-[#FFE2B3] bg-[#FFF6E5] text-[12px] text-[#334568] space-y-1">
              {plan.warnings.map((e, i) => <div key={i}>{e.message}</div>)}
            </div>
          )}
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-[12px]">
            <div className="p-3 rounded-xl border border-[#E3EAF3] bg-white"><div className="text-[#657794]">Target</div><div className="font-mono text-[#111B37]">{data.stable_id} → {data.physical_name}</div></div>
            <div className="p-3 rounded-xl border border-[#E3EAF3] bg-white"><div className="text-[#657794]">Recording</div><div className="text-[#111B37]">{recMode}{recMode === 'INTERVAL' && recIntervalMs != null ? ` · every ${recIntervalMs} ms` : ''} · {plan.recording?.start_recording ? 'starts after creation' : 'off until started'}</div></div>
            <div className="p-3 rounded-xl border border-[#E3EAF3] bg-white"><div className="text-[#657794]">Bindings</div><div className="text-[#111B37]">{(plan.bindings || []).length || (data.no_binding ? 'none (explicit)' : '0')}</div></div>
          </div>
          {data.tag_values.length > 0 && (
            <div className="p-3 rounded-xl border border-[#E3EAF3] bg-white text-[12px] space-y-1.5">
              <div className="text-[#657794]">Tag values</div>
              {data.tag_values.map((tv) => {
                const mm = mismatches.get(tv.tag_name);
                return (
                  <div key={tv.tag_name} data-tag-error={mm ? 'TAG_MACHINE_MISMATCH' : undefined}
                    className={mm ? 'rounded-lg border border-[#FAC6C9] bg-[#FFF0F1] p-2 -mx-1' : undefined}>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono font-semibold text-[#111B37] w-28 shrink-0">{tv.tag_name}</span>
                      {/(_ref|_id)$/.test(tv.tag_name) ? <ResourceRefValue value={tv.value} /> : <span className="font-mono break-all">{tv.value || '—'}</span>}
                    </div>
                    {mm && (
                      <div className="mt-1.5 flex flex-wrap items-center gap-2 pl-0 sm:pl-[7.5rem]">
                        <span className="text-[12px] text-[#B3261E] flex items-start gap-1">
                          <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5" />
                          {mm.expected
                            ? `This tag points to ${machineName(tv.value)} but the bound field belongs to ${machineName(mm.expected)}.`
                            : mm.message}
                        </span>
                        {mm.expected && (
                          <Button type="button" size="sm" variant="outline" onClick={() => applyMachine(tv.tag_name, mm.expected as string)}>
                            Use {machineName(mm.expected)}
                          </Button>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
          {(plan.bindings || []).length > 0 && (
            <table className="w-full text-[12px] border border-[#E3EAF3] rounded-xl bg-white">
              <thead><tr className="text-left text-[#657794] bg-[#F6F8FC]"><th className="p-2">Kind</th><th>Model / Signal</th><th>Field / Signal key</th><th>Type / Unit</th><th>Origin</th><th>Column</th></tr></thead>
              <tbody>{(plan.bindings || []).map((raw) => {
                const b = raw as typeof raw & {
                  signal_key?: string | null; signal_id?: string | null; unit?: string | null;
                  source_origin?: string | null; origin_label?: string | null; read_only?: boolean;
                };
                const isSignal = b.source_kind === 'signal';
                const origin = b.source_origin === 'REPLICA' || b.origin_label || b.read_only
                  ? `Read-only Edge mirror${b.origin_label ? `: ${b.origin_label}` : ''}`
                  : 'Local';
                return (
                  <tr key={b.target_column} className="border-t border-[#E3EAF3]">
                    <td className="p-2">{b.source_kind}</td>
                    <td>{isSignal ? (b.signal_id || b.signal_key || 'Signal') : (b.model_name || b.model_id)}</td>
                    <td className="font-mono">{isSignal ? (b.signal_key || b.signal_id || '—') : b.model_field_path}</td>
                    <td className="font-mono">{b.source_data_type || '—'}{b.unit ? ` · ${b.unit}` : ''}</td>
                    <td>{origin}</td>
                    <td className="font-mono">{b.target_column}</td>
                  </tr>
                );
              })}</tbody>
            </table>
          )}
          <div>
            <div className="text-[12px] font-semibold text-[#657794] uppercase tracking-wide mb-1">Table definition</div>
            <pre className="p-3 rounded-xl bg-[#111B37] text-[#E3EAF3] text-[12px] font-mono whitespace-pre-wrap break-all">{plan.ddl.join(';\n') || '—'}</pre>
          </div>
        </>
      )}
      <label className="flex items-start gap-2 text-[13px] text-[#334568]">
        <input type="checkbox" checked={!!data.confirmed} disabled={!plan || !plan.valid} onChange={(e) => onChange({ confirmed: e.target.checked })} className="mt-1" />
        <span>I reviewed the DDL and bindings and want to create this subtable.</span>
      </label>
      {errors.confirmed && <p className="text-[12px] text-[#F2343B]">{errors.confirmed}</p>}
    </div>
  );
};
