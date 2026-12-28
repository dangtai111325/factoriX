/**
 * Data bindings of the selected widget: ordered list (up/down), per binding label / color / unit /
 * scale / offset / role, the resolved source with its capability and resolve error, "Bind to variable"
 * (signal → signal_key with a key that exists on the variable's selectable resources), and the registry
 * rules (min/max bindings, required roles, value kinds) as clear messages.
 */
import React, { useEffect, useMemo, useState } from 'react';
import { ArrowDown, ArrowRight, ArrowUp, ChevronDown, ChevronRight, Database, Link2, Lock, Plus, Trash2, Unlink, Variable } from 'lucide-react';
import { CapabilityChip } from '../../../features/dashboard/components/SourcePicker';
import { diagnosticFromResolved, sourceErrorDetail } from '../../../features/dashboard/diagnostics';
import { markerSpace, parsePosition } from '../../../features/dashboard/markers';
import { bindingIssues } from '../../../features/dashboard/document';
import { useRuntime, useRuntimeVersion } from '../../../features/dashboard/runtime/RuntimeProvider';
import { kindAccepted, valueKindOf, type CatalogState } from '../../../features/dashboard/sources';
import { paletteColor } from '../../../features/dashboard/theme';
import type { Binding, DashboardVariable, DashboardWidget, SourceItem, SourceRef, WidgetTypeDef } from '../../../features/dashboard/types';
import { ColorEditor } from './OptionEditors';

const inputCls = 'w-full h-8 px-2 border border-[#D4DFEC] rounded-lg text-[12px] bg-white text-[#111B37] focus:outline-none focus:border-blue-500 focus:ring-2 focus:ring-blue-100';
const smallBtn = 'inline-flex items-center justify-center w-7 h-7 rounded-md text-[#657794] hover:bg-[#F1F5FA] hover:text-[#111B37] disabled:opacity-30 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-300';

export const BindingsEditor: React.FC<{
  widget: DashboardWidget;
  focusBindingId?: string;
  def: WidgetTypeDef;
  variables: DashboardVariable[];
  catalog: CatalogState;
  onChange: (bindings: Binding[], coalesce?: string) => void;
  onAddSource: () => void;
}> = ({ widget, focusBindingId, def, variables, catalog, onChange, onAddSource }) => {
  const { store, theme } = useRuntime();
  useRuntimeVersion();
  const [open, setOpen] = useState<string | null>(widget.bindings[0]?.id ?? null);
  useEffect(() => {
    if (focusBindingId) setOpen(focusBindingId);
  }, [focusBindingId]);
  const issues = bindingIssues(widget, def);
  const space = markerSpace(widget.type, widget.options);
  const max = def.data.max_bindings;
  const roles = def.data.roles;
  const set = (i: number, patch: Partial<Binding>, coalesce?: string) => onChange(widget.bindings.map((b, k) => (k === i ? { ...b, ...patch } : b)), coalesce);
  const move = (i: number, d: number) => {
    const j = i + d;
    if (j < 0 || j >= widget.bindings.length) return;
    const next = widget.bindings.slice();
    [next[i], next[j]] = [next[j], next[i]];
    onChange(next);
  };

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <span className="text-[12px] font-semibold text-[#334568]">
          Data sources{' '}
          <span className="font-normal text-[#94A3B8]">
            {widget.bindings.length}/{max}
            {def.data.min_bindings > 0 ? ` · at least ${def.data.min_bindings}` : ''}
          </span>
        </span>
        <button type="button" onClick={onAddSource} disabled={widget.bindings.length >= max} className="inline-flex items-center gap-1 text-[11px] font-semibold text-[#2A82E7] hover:underline disabled:opacity-40 disabled:no-underline">
          <Plus className="w-3 h-3" aria-hidden="true" /> Add source
        </button>
      </div>
      <p className="text-[10px] text-[#94A3B8]">
        Accepts {def.data.value_kinds.includes('any') ? 'any value' : def.data.value_kinds.join(', ')} · history {def.data.history}
        {roles?.length ? ` · roles: ${roles.map((r) => `${r.label}${r.required ? ' (required)' : ''}`).join(', ')}` : ''}
      </p>
      {issues.length > 0 && (
        <ul className="space-y-0.5" aria-live="polite">
          {issues.map((i) => (
            <li key={i.message} className={`text-[11px] rounded-md px-2 py-1 ${i.severity === 'error' ? 'bg-red-50 text-red-800' : 'bg-amber-50 text-amber-900'}`}>
              {i.message}
            </li>
          ))}
        </ul>
      )}
      {widget.bindings.length === 0 && (
        <button type="button" onClick={onAddSource} className="w-full rounded-lg border-2 border-dashed border-[#CBD5E1] hover:border-[#2A82E7] p-4 text-center text-[12px] text-[#657794]">
          <Database className="w-5 h-5 mx-auto mb-1 text-[#94A3B8]" aria-hidden="true" />
          Open the Data panel and pick a signal or a Data Model field.
        </button>
      )}
      <ol className="space-y-1.5">
        {widget.bindings.map((b, i) => {
          const resolved = store.getResolved(b.source);
          const item = resolved?.token ? catalog.byToken.get(resolved.token) : b.source.kind === 'signal' ? catalog.byToken.get(b.source.signal_id) : undefined;
          const isOpen = open === b.id;
          const name = b.label || resolved?.label || sourceText(b.source, item);
          const resolvedKind = resolved?.ok ? valueKindOf(resolved.value_type, resolved.value_kind) : 'unknown';
          const kindBad = resolved?.ok && !kindAccepted(resolvedKind, def.data.value_kinds);
          const kindUnknown = resolved?.ok && resolvedKind === 'unknown' && !def.data.value_kinds.includes('any');
          const diag = resolved ? diagnosticFromResolved(b.source, resolved, catalog.catalog?.items || []) : null;
          const errorDetail = sourceErrorDetail(resolved?.error);
          const mirror = Boolean(resolved?.read_only || resolved?.provenance);
          return (
            <li key={b.id} className="rounded-lg border border-[#E3EAF3] bg-white">
              <div className="flex items-center gap-1 px-1.5 py-1">
                <button type="button" data-studio-binding={b.id} onClick={() => setOpen(isOpen ? null : b.id)} aria-expanded={isOpen} className="min-w-0 flex-1 flex items-center gap-1.5 text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500">
                  {isOpen ? <ChevronDown className="w-3.5 h-3.5 text-[#657794] shrink-0" /> : <ChevronRight className="w-3.5 h-3.5 text-[#657794] shrink-0" />}
                  <span className="w-2.5 h-2.5 rounded-sm shrink-0" style={{ background: b.color || paletteColor(theme, i) }} aria-hidden="true" />
                  <span className="min-w-0">
                    <span className="block text-[12px] font-semibold text-[#111B37] truncate">{name}</span>
                    <span className="block text-[10px] text-[#657794] truncate">
                      {b.role && roles ? `${roles.find((r) => r.id === b.role)?.label ?? b.role} · ` : ''}
                      {b.source.kind === 'signal_key' ? `Variable “${b.source.variable}” · key ${b.source.key}` : resolved?.resource?.name || (b.source.kind === 'model_field' ? 'Data Model field' : 'Signal')}
                    </span>
                  </span>
                </button>
                {resolved && !resolved.ok && <span className="text-[9px] font-bold uppercase text-red-700 shrink-0">Error</span>}
                {mirror && (
                  <span
                    className="inline-flex items-center gap-0.5 text-[9px] font-bold uppercase text-indigo-700 shrink-0"
                    title={`Read-only Edge mirror${resolved?.provenance?.origin_label ? ` from ${resolved.provenance.origin_label}` : ''}`}
                  >
                    <Lock className="w-2.5 h-2.5" aria-hidden="true" /> Edge
                  </span>
                )}
                <button type="button" className={smallBtn} onClick={() => move(i, -1)} disabled={i === 0} aria-label={`Move ${name} up`}>
                  <ArrowUp className="w-3.5 h-3.5" />
                </button>
                <button type="button" className={smallBtn} onClick={() => move(i, 1)} disabled={i === widget.bindings.length - 1} aria-label={`Move ${name} down`}>
                  <ArrowDown className="w-3.5 h-3.5" />
                </button>
                <button type="button" className={smallBtn} onClick={() => onChange(widget.bindings.filter((_, k) => k !== i))} aria-label={`Remove ${name}`}>
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
              {isOpen && (
                <div className="px-2.5 pb-2.5 pt-1 space-y-2 border-t border-[#F1F5F9]">
                  <div className="rounded-md bg-[#F9FAFD] border border-[#EEF2F7] p-2 text-[11px] space-y-1">
                    <div className="flex items-start gap-2">
                      <span className="min-w-0 flex-1 text-[#334568]">
                        <span className="font-semibold">{resolved?.label || sourceText(b.source, item)}</span>
                        {resolved?.resource?.name && <span className="text-[#657794]"> · {resolved.resource.name}</span>}
                        <span className="block text-[10px] text-[#94A3B8]">
                          {resolved?.kind === 'model_field' || b.source.kind === 'model_field' ? 'Data Model field' : 'Signal'}
                          {resolved?.value_type ? ` · ${resolved.value_type}` : ''}
                        </span>
                      </span>
                      {resolved?.capabilities && <CapabilityChip item={{ capabilities: resolved.capabilities }} />}
                    </div>
                    {mirror && (
                      <div className="rounded border border-indigo-200 bg-indigo-50/70 px-2 py-1 text-[10px] text-indigo-950 leading-snug">
                        <span className="font-semibold inline-flex items-center gap-1">
                          <Lock className="w-3 h-3" aria-hidden="true" /> Read-only Edge mirror
                        </span>
                        {resolved?.provenance?.origin_label || resolved?.resource?.origin_label
                          ? ` from “${resolved?.provenance?.origin_label || resolved?.resource?.origin_label}”`
                          : ''}
                        {resolved?.provenance?.link_status || resolved?.resource?.link_status
                          ? ` · link ${resolved?.provenance?.link_status || resolved?.resource?.link_status}`
                          : ''}
                        {resolved?.provenance?.effective_mode ? ` · replication ${resolved.provenance.effective_mode}` : ''}
                        . Mirrored values are not editable at Center.
                      </div>
                    )}
                    {!resolved && <p className="text-[#94A3B8]">Resolving…</p>}
                    {resolved && !resolved.ok && (
                      <div className="text-red-700 space-y-1">
                        <p>
                          {resolved.error?.message || 'This source cannot be used.'} {resolved.error?.code ? <span className="text-red-700/70">({resolved.error.code})</span> : null}
                        </p>
                        {errorDetail.length > 0 && (
                          <ul className="text-[10px] text-red-900/80 space-y-0.5">
                            {errorDetail.map((line) => (
                              <li key={line}>{line}</li>
                            ))}
                          </ul>
                        )}
                      </div>
                    )}
                    {diag && (diag.candidates.length > 0 || diag.hint) && (
                      <div className="rounded-md border border-amber-200 bg-amber-50/80 p-2 space-y-1 text-[11px] text-amber-950">
                        {diag.hint && <p className="text-[10px] text-amber-900/90">{diag.hint}</p>}
                        {diag.candidates.length > 0 && (
                          <>
                            <div className="text-[10px] font-semibold uppercase tracking-wide text-amber-900/70">
                              Candidate replacement{diag.candidates.length === 1 ? '' : 's'}
                            </div>
                            <ul className="space-y-1">
                              {diag.candidates.map((c) => (
                                <li key={c.token} className="flex flex-wrap items-center gap-1.5 rounded border border-amber-200 bg-white/80 px-1.5 py-1">
                                  <div className="min-w-0 flex-1">
                                    <div className="font-semibold truncate" title={c.label}>{c.label}</div>
                                    <div className="text-[10px] text-amber-900/80 truncate">
                                      {c.kind === 'signal' ? `Signal key ${c.key}` : `Field ${c.fieldPath || c.key}`}
                                      {c.unit ? ` · ${c.unit}` : ''}
                                      {c.readOnly ? ` · read-only Edge mirror${c.originLabel ? ` (${c.originLabel})` : ''}` : ''}
                                      {c.resourceId ? ` · resource ${c.resourceId}` : ''}
                                    </div>
                                  </div>
                                  <button
                                    type="button"
                                    onClick={() => set(i, { source: c.source }, `${b.id}-source`)}
                                    className="inline-flex items-center gap-1 h-6 px-2 rounded-md border border-amber-300 bg-white text-[11px] font-semibold text-amber-950 hover:bg-amber-100 shrink-0"
                                    title="Use this candidate in the draft (does not change the published revision until you publish)"
                                  >
                                    <ArrowRight className="w-3 h-3" aria-hidden="true" /> Use in draft
                                  </button>
                                </li>
                              ))}
                            </ul>
                            <p className="text-[10px] text-amber-900/80">
                              Approving a candidate replaces this binding in the <strong>draft only</strong>; the published revision is unchanged until you Publish.
                            </p>
                          </>
                        )}
                      </div>
                    )}
                    {kindBad && <p className="text-red-700">This widget accepts {def.data.value_kinds.join(', ')} values; this source gives {resolvedKind} values. Publishing is blocked until you replace it.</p>}
                    {kindUnknown && <p className="text-amber-800">The value kind of this source is not known yet; check that it shows what you expect.</p>}
                    {resolved?.capabilities?.notes?.length ? <p className="text-[#657794]">{resolved.capabilities.notes.join(' ')}</p> : null}
                  </div>
                  {roles?.length ? (
                    <div>
                      <label className="block text-[11px] font-semibold text-[#334568] mb-0.5" htmlFor={`${b.id}-role`}>
                        Role
                      </label>
                      <select id={`${b.id}-role`} className={inputCls} value={b.role || ''} onChange={(e) => set(i, { role: e.target.value || undefined })}>
                        <option value="">Choose a role</option>
                        {roles.map((r) => (
                          <option key={r.id} value={r.id}>
                            {r.label}
                            {r.required ? ' (required)' : ''}
                          </option>
                        ))}
                      </select>
                    </div>
                  ) : null}
                  <div className="grid grid-cols-2 gap-2">
                    <div className="col-span-2">
                      <label className="block text-[11px] font-semibold text-[#334568] mb-0.5" htmlFor={`${b.id}-label`}>
                        Label
                      </label>
                      <input id={`${b.id}-label`} className={inputCls} value={b.label ?? ''} maxLength={120} placeholder={resolved?.label || 'Source label'} onChange={(e) => set(i, { label: e.target.value || null }, `${b.id}-label`)} />
                    </div>
                    <NumberInput id={`${b.id}-scale`} label="Scale" value={b.scale} onChange={(v) => set(i, { scale: v }, `${b.id}-scale`)} />
                    <NumberInput id={`${b.id}-offset`} label="Offset" value={b.offset} onChange={(v) => set(i, { offset: v }, `${b.id}-offset`)} />
                    <p className="col-span-2 text-[10px] text-[#94A3B8]">Displayed value = value × scale + offset (numbers only).</p>
                  </div>
                  <div>
                    <span className="block text-[11px] font-semibold text-[#334568] mb-0.5">Color</span>
                    <ColorEditor value={b.color} onChange={(c) => set(i, { color: c })} nullable nullLabel="Auto" ctx={{ theme }} />
                  </div>
                  {space && <PositionFields key={b.id + space} binding={b} space={space}
                    manual={widget.type === 'node_graph' && widget.options.layout !== 'manual'}
                    onChange={position => set(i, { position }, b.id + '-position')} />}
                  <VariableBinding binding={b} item={item} variables={variables} catalog={catalog} resolvedSignalId={resolved?.ok ? resolved.signal_id || (resolved.kind === 'signal' ? resolved.token : undefined) : undefined} onSource={(source) => set(i, { source })} />
                </div>
              )}
            </li>
          );
        })}
      </ol>
    </div>
  );
};

function PositionFields({ binding, space, manual, onChange }: {
  binding: Binding;
  space: 'normalized' | 'pixels';
  manual: boolean;
  onChange: (value: Binding['position']) => void;
}) {
  const saved = binding.position;
  const [x, setX] = useState('');
  const [y, setY] = useState('');
  useEffect(() => {
    setX(saved?.space === space ? String(saved.x) : '');
    setY(saved?.space === space ? String(saved.y) : '');
  }, [saved?.x, saved?.y, saved?.space, space]);
  const next = parsePosition(x, y, space);
  const dirty = next?.x !== saved?.x || next?.y !== saved?.y || next?.space !== saved?.space;
  const unit = space === 'pixels' ? 'px' : '%';
  const limit = space === 'pixels' ? 8192 : 100;
  const clear = () => { setX(''); setY(''); onChange(undefined); };
  return (
    <fieldset className="space-y-1 rounded-md border border-slate-200 p-2 text-[11px] text-slate-700">
      <legend className="px-1 font-semibold">Local position</legend>
      <p>X goes right and Y goes down from the top left. Use 0–{limit} {unit}.</p>
      {manual && <p className="text-amber-800">Choose Manual layout to use these coordinates.</p>}
      {saved && saved.space !== space && <p role="status" className="text-amber-800">
        Saved in {saved.space === 'pixels' ? 'pixels' : 'percent'}. Re-enter both coordinates or switch back to the previous units.
      </p>}
      <div className="grid grid-cols-2 gap-2">
        {(['X', 'Y'] as const).map(axis => (
          <label key={axis}>{axis} ({unit})
            <input className={inputCls} type="number" step="any" min={0} max={limit} placeholder="Unset"
              value={axis === 'X' ? x : y} onChange={e => (axis === 'X' ? setX : setY)(e.target.value)} />
          </label>
        ))}
      </div>
      <div className="flex items-center gap-2">
        <button type="button" disabled={!next || !dirty} onClick={() => next && onChange(next)}
          className="rounded bg-blue-600 px-2 py-1 text-white disabled:opacity-50">Apply position</button>
        <button type="button" disabled={!saved && !x && !y} className="rounded px-2 py-1 hover:bg-slate-100 disabled:opacity-50"
          onClick={clear}>Clear</button>
      </div>
      <p aria-live="polite" className={dirty ? 'text-amber-800' : 'text-slate-600'}>
        {next && dirty ? 'Apply position before saving the panel.'
          : !next && (x || y) ? 'Enter both coordinates within range.'
          : saved ? `Saved in panel · ${saved.x}, ${saved.y} ${saved.space === 'pixels' ? 'px' : '%'}`
          : 'Unplaced · listed separately'}
      </p>
    </fieldset>
  );
}

function sourceText(s: SourceRef, item: SourceItem | undefined): string {
  if (item) return item.kind === 'model_field' ? `${item.model_name} · ${item.field_path}` : item.key || item.label;
  switch (s.kind) {
    case 'signal':
      return 'Signal';
    case 'model_field':
      return s.field_path;
    case 'signal_key':
      return s.key;
    case 'role':
      return `Role ${s.role}`;
  }
}

const NumberInput: React.FC<{ id: string; label: string; value: number; onChange: (v: number) => void }> = ({ id, label, value, onChange }) => {
  const [text, setText] = useState(String(value));
  React.useEffect(() => setText(String(value)), [value]);
  return (
    <div>
      <label className="block text-[11px] font-semibold text-[#334568] mb-0.5" htmlFor={id}>
        {label}
      </label>
      <input
        id={id}
        type="number"
        step="any"
        className={inputCls}
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          const n = Number(e.target.value);
          if (e.target.value.trim() !== '' && Number.isFinite(n)) onChange(n);
        }}
        onBlur={() => setText(String(value))}
      />
    </div>
  );
};

/**
 * Signal → `signal_key` (the ACTIVE signal with that key on the resource the variable selects) and back.
 * Only variables whose selectable resources really have a signal with this key are offered.
 */
const VariableBinding: React.FC<{
  binding: Binding;
  item: SourceItem | undefined;
  variables: DashboardVariable[];
  catalog: CatalogState;
  resolvedSignalId?: string;
  onSource: (s: SourceRef) => void;
}> = ({ binding, item, variables, catalog, resolvedSignalId, onSource }) => {
  const resources = catalog.catalog?.resources || [];
  // key → resource ids that own an active signal with that key
  const keysByResource = useMemo(() => {
    const m = new Map<string, Set<string>>();
    for (const it of catalog.catalog?.items || []) {
      if (it.kind !== 'signal' || !it.key || !it.resource_id) continue;
      const set = m.get(it.key) || new Set<string>();
      set.add(it.resource_id);
      m.set(it.key, set);
    }
    return m;
  }, [catalog.catalog]);
  const selectable = (v: DashboardVariable) => resources.filter((r) => !v.resource_type || r.type_key === v.resource_type);
  const coverage = (v: DashboardVariable, key: string) => {
    const owners = keysByResource.get(key) || new Set<string>();
    const sel = selectable(v);
    return { have: sel.filter((r) => owners.has(r.id)).length, total: sel.length };
  };

  if (binding.source.kind === 'model_field' || binding.source.kind === 'role') return null;

  if (binding.source.kind === 'signal_key') {
    const src = binding.source;
    const v = variables.find((x) => x.id === src.variable);
    const keys = v
      ? Array.from(keysByResource.entries())
          .filter(([, owners]) => selectable(v).some((r) => owners.has(r.id)))
          .map(([k]) => k)
          .sort((a, b) => a.localeCompare(b, undefined, { numeric: true }))
      : [];
    const cov = v ? coverage(v, src.key) : null;
    return (
      <div className="rounded-md border border-[#D2E3FA] bg-[#F7FAFF] p-2 space-y-1.5">
        <div className="flex items-center gap-1.5 text-[11px] font-semibold text-[#0B2545]">
          <Variable className="w-3.5 h-3.5" aria-hidden="true" /> Bound to a variable
        </div>
        <div className="grid grid-cols-2 gap-1.5">
          <select aria-label="Variable" className={inputCls} value={src.variable} onChange={(e) => onSource({ ...src, variable: e.target.value })}>
            {!v && <option value={src.variable}>Unknown variable “{src.variable}”</option>}
            {variables.map((x) => (
              <option key={x.id} value={x.id}>
                {x.label || x.id}
              </option>
            ))}
          </select>
          <select aria-label="Signal key" className={inputCls} value={src.key} onChange={(e) => onSource({ ...src, key: e.target.value })}>
            {!keys.includes(src.key) && <option value={src.key}>{src.key} (not found)</option>}
            {keys.map((k) => (
              <option key={k} value={k}>
                {k}
              </option>
            ))}
          </select>
        </div>
        {cov && (
          <p className={`text-[10px] ${cov.have < cov.total ? 'text-amber-800' : 'text-[#657794]'}`}>
            Key “{src.key}” exists on {cov.have} of {cov.total} selectable resource{cov.total === 1 ? '' : 's'}
            {cov.have < cov.total ? '; other selections show an error for this source.' : '.'}
          </p>
        )}
        {resolvedSignalId && (
          <button type="button" onClick={() => onSource({ kind: 'signal', signal_id: resolvedSignalId })} className="inline-flex items-center gap-1 text-[11px] font-semibold text-[#334568] hover:text-[#111B37]">
            <Unlink className="w-3 h-3" aria-hidden="true" /> Use the current signal directly
          </button>
        )}
      </div>
    );
  }

  // Plain signal: offer variables whose selectable resources have this key.
  const key = item?.key;
  if (!key) return null;
  const candidates = variables.map((v) => ({ v, cov: coverage(v, key) })).filter((c) => c.cov.have > 0);
  if (!variables.length) {
    return <p className="text-[10px] text-[#94A3B8]">Add a variable in the Variables panel to let viewers switch this source between resources.</p>;
  }
  if (!candidates.length) {
    return <p className="text-[10px] text-[#94A3B8]">No variable selects a resource with a signal “{key}”.</p>;
  }
  return (
    <div className="rounded-md border border-[#E3EAF3] p-2 space-y-1">
      <div className="flex items-center gap-1.5 text-[11px] font-semibold text-[#334568]">
        <Link2 className="w-3.5 h-3.5" aria-hidden="true" /> Bind to variable
      </div>
      <p className="text-[10px] text-[#657794]">Follow the resource chosen in a variable, using the signal with key “{key}” on it.</p>
      <div className="flex flex-wrap gap-1">
        {candidates.map(({ v, cov }) => (
          <button
            key={v.id}
            type="button"
            onClick={() => onSource({ kind: 'signal_key', variable: v.id, key })}
            className="inline-flex items-center gap-1 h-7 px-2 rounded-md border border-[#D4DFEC] bg-white text-[11px] font-semibold text-[#334568] hover:bg-[#F1F5FA]"
            title={`Key “${key}” exists on ${cov.have} of ${cov.total} selectable resources`}
          >
            <Variable className="w-3 h-3" aria-hidden="true" /> {v.label || v.id}
            <span className="font-normal text-[#94A3B8]">
              {cov.have}/{cov.total}
            </span>
          </button>
        ))}
      </div>
    </div>
  );
};
