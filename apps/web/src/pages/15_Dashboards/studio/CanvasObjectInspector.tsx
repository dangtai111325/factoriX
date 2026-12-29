/**
 * Inspector for Schema v2 Canvas objects (symbols, shapes, connectors, labels, groups, images).
 */
import React from 'react';
import { Copy, Trash2 } from 'lucide-react';
import type { Binding, CanvasObject, DashboardDocument, PropertySpec, SourceItem, SourceRef, SymbolManifest } from '../../../features/dashboard/types';
import { removeObjectBinding } from '../../../features/dashboard/document';
import { diagnosticFromResolved, sourceErrorDetail } from '../../../features/dashboard/diagnostics';
import { PAGE_ROUTES } from '../../../features/dashboard/nav';
import { useRuntime, useRuntimeVersion } from '../../../features/dashboard/runtime/RuntimeProvider';
import { PropertyBindingsEditor } from './PropertyBindingsEditor';

const inputCls =
  'w-full h-8 px-2.5 border border-[#D4DFEC] rounded-lg text-[12px] bg-white text-[#111B37] focus:outline-none focus:border-blue-500';

function bindingTitle(b: Binding): string {
  if (b.label) return b.label;
  const s = b.source;
  if (s.kind === 'model_field') return s.field_path || s.model_id;
  if (s.kind === 'signal_key') return `${s.variable}.${s.key}`;
  if (s.kind === 'role') return s.role;
  return s.signal_id || b.id;
}

function bindingSource(b: Binding): string {
  const s = b.source;
  if (s.kind === 'model_field') return `Data model · ${s.model_id}`;
  if (s.kind === 'signal_key') return 'Signal key';
  if (s.kind === 'role') return 'Dashboard role';
  return 'Signal';
}

export const CanvasObjectInspector: React.FC<{
  object: CanvasObject;
  doc: DashboardDocument;
  symbolManifest?: SymbolManifest;
  propertySpecs?: PropertySpec[];
  /** Server advertises PID readouts (custom symbol library present). */
  pidFeatures: boolean;
  catalogItems?: SourceItem[];
  onChangeSource?: (bindingId: string, source: SourceRef) => void;
  onChangeObject: (patch: (o: CanvasObject) => CanvasObject, coalesce?: string) => void;
  onAddSource: () => void;
  onDuplicate: () => void;
  onDelete: () => void;
}> = ({ object, doc, symbolManifest, propertySpecs, pidFeatures, catalogItems, onChangeSource, onChangeObject, onAddSource, onDuplicate, onDelete }) => {
  const { store } = useRuntime();
  useRuntimeVersion();
  const g = object.geometry;
  const s = object.style;
  const canDisplayRefs = object.kind === 'symbol' || (object.kind === 'image' && !!object.custom_symbol_id);
  const canConfigureReadouts = canDisplayRefs && pidFeatures;

  return (
    <div className="flex flex-col min-h-0 h-full">
      <div className="px-3 py-2.5 border-b border-[#E3EAF3] flex items-center justify-between gap-2">
        <div className="min-w-0">
          <div className="text-[13px] font-bold text-[#111B37] truncate">{object.label || object.kind}</div>
          <div className="text-[10px] text-[#94A3B8] font-mono truncate">
            {object.kind} · {object.id}
          </div>
        </div>
        <div className="flex items-center gap-1">
          {object.kind !== 'widget' && object.kind !== 'group' && (
            <button type="button" onClick={onDuplicate} className="p-1.5 rounded hover:bg-slate-100 text-[#657794]" title="Duplicate">
              <Copy className="w-3.5 h-3.5" />
            </button>
          )}
          <button type="button" onClick={onDelete} className="p-1.5 rounded hover:bg-red-50 text-[#657794] hover:text-red-600" title="Delete">
            <Trash2 className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      <div className="flex-1 min-h-0 overflow-y-auto p-3 space-y-3.5 text-[12px]">
        <div>
          <label className="block text-[11px] font-semibold text-[#334568] mb-1">Label</label>
          <input
            className={inputCls}
            value={object.label}
            maxLength={120}
            onChange={(e) => onChangeObject((o) => ({ ...o, label: e.target.value }), `obj-lbl:${object.id}`)}
          />
        </div>

        {(object.kind === 'label' || object.kind === 'shape') && (
          <div>
            <label className="block text-[11px] font-semibold text-[#334568] mb-1">Text</label>
            <input
              className={inputCls}
              value={object.text}
              maxLength={500}
              onChange={(e) => onChangeObject((o) => ({ ...o, text: e.target.value }), `obj-txt:${object.id}`)}
            />
          </div>
        )}

        <div>
          <div className="text-[11px] font-semibold text-[#334568] mb-1">Geometry (px / deg)</div>
          <div className="grid grid-cols-3 gap-1.5">
            {(['x', 'y', 'w', 'h', 'rotation', 'z_index'] as const).map((k) => (
              <div key={k}>
                <span className="block text-[10px] uppercase text-[#657794]">{k}</span>
                <input
                  type="number"
                  className={inputCls}
                  value={g[k]}
                  onChange={(e) => {
                    const n = Number(e.target.value);
                    if (Number.isFinite(n)) onChangeObject((o) => ({ ...o, geometry: { ...o.geometry, [k]: n } }), `obj-g:${object.id}:${k}`);
                  }}
                />
              </div>
            ))}
          </div>
        </div>

        <div className="space-y-2 border-t border-[#E3EAF3] pt-2.5">
          <div className="text-[11px] font-semibold text-[#334568]">Style</div>
          <div className="grid grid-cols-2 gap-2">
            <div>
              <span className="block text-[10px] text-[#657794]">Fill (#RRGGBB)</span>
              <input
                className={inputCls}
                value={s.fill || ''}
                placeholder="Auto"
                onChange={(e) => onChangeObject((o) => ({ ...o, style: { ...o.style, fill: e.target.value || null } }))}
              />
            </div>
            <div>
              <span className="block text-[10px] text-[#657794]">Stroke color (#RRGGBB)</span>
              <input
                className={inputCls}
                value={s.stroke || ''}
                placeholder="Auto"
                onChange={(e) => onChangeObject((o) => ({ ...o, style: { ...o.style, stroke: e.target.value || null } }))}
              />
            </div>
          </div>
          {object.kind === 'symbol' && (
            <div className="grid grid-cols-2 gap-2">
              <label className="flex items-center gap-1.5 text-[11px]">
                <input
                  type="checkbox"
                  checked={s.show_label}
                  onChange={(e) => onChangeObject((o) => ({ ...o, style: { ...o.style, show_label: e.target.checked } }))}
                />
                Show label
              </label>
              <label className="flex items-center gap-1.5 text-[11px]">
                <input
                  type="checkbox"
                  checked={s.show_value}
                  onChange={(e) => onChangeObject((o) => ({ ...o, style: { ...o.style, show_value: e.target.checked } }))}
                />
                Show value
              </label>
            </div>
          )}
          {object.kind === 'connector' && (
            <div>
              <span className="block text-[10px] text-[#657794]">Routing</span>
              <select
                className={inputCls}
                value={object.route}
                onChange={(e) => onChangeObject((o) => ({ ...o, route: e.target.value as 'straight' | 'orthogonal' }))}
              >
                <option value="orthogonal">Orthogonal</option>
                <option value="straight">Straight</option>
              </select>
            </div>
          )}
        </div>

        {(object.kind === 'connector' || canDisplayRefs) && (
          <div className="space-y-2 border-t border-[#E3EAF3] pt-2.5">
            <div className="flex items-center justify-between">
              <span className="text-[11px] font-semibold text-[#334568]">Live data ({object.bindings.length})</span>
              <button
                type="button"
                onClick={onAddSource}
                className="px-2 py-0.5 rounded bg-[#EEF5FF] text-[#134074] text-[11px] font-semibold hover:bg-[#DCE9FF]"
              >
                + Source
              </button>
            </div>
            {canConfigureReadouts && (
              <p className="text-[10px] text-[#657794]">
                Tick up to 3 sources to show under the object. Leave all unticked to show nothing; a symbol saved before this option keeps its single value badge.
              </p>
            )}
            {object.bindings.map((b: Binding) => {
              const refs = object.display_binding_ids;
              const checked = !!refs && refs.includes(b.id);
              const full = !!refs && refs.length >= 3 && !checked;
              const usedByProps = object.property_bindings.some((pb) => pb.binding_id === b.id);
              const resolved = store.getResolved(b.source);
              const diag = resolved ? diagnosticFromResolved(b.source, resolved, catalogItems || []) : null;
              const errorDetail = sourceErrorDetail(resolved?.error);
              const mirror = Boolean(resolved?.read_only || resolved?.provenance);
              return (
                <div key={b.id} data-studio-binding={b.id} role="group" aria-label={bindingTitle(b)} tabIndex={-1} className="text-[11px] bg-slate-50 px-2 py-1 rounded border border-[#E3EAF3] space-y-1 focus:ring-2 focus:ring-blue-500">
                  <div className="flex items-start justify-between gap-1">
                    <div className="min-w-0 flex items-start gap-1.5">
                      {canConfigureReadouts && (
                        <input
                          type="checkbox"
                          className="mt-0.5"
                          checked={checked}
                          disabled={full}
                          aria-label={`Show ${bindingTitle(b)} under the object`}
                          onChange={(e) => {
                            const next = refs || [];
                            onChangeObject((o) => ({
                              ...o,
                              display_binding_ids: e.target.checked ? [...next, b.id].slice(0, 3) : next.filter((id) => id !== b.id),
                            }));
                          }}
                        />
                      )}
                      <span className="min-w-0">
                        <span className="block truncate font-semibold">{bindingTitle(b)}</span>
                        <span className="block text-[10px] text-[#94A3B8] truncate">
                          {bindingSource(b)}
                          {mirror ? ` · read-only Edge mirror${resolved?.provenance?.origin_label ? ` (${resolved.provenance.origin_label})` : ''}` : ''}
                        </span>
                        {usedByProps && <span className="block text-[10px] text-amber-700">Used by a dynamic property</span>}
                      </span>
                    </div>
                    <button
                      type="button"
                      onClick={() => onChangeObject((o) => removeObjectBinding(o, b.id))}
                      className="text-red-500 hover:text-red-700"
                      aria-label={`Remove ${bindingTitle(b)}`}
                    >
                      ×
                    </button>
                  </div>
                  {resolved && !resolved.ok && (
                    <div className="text-[10px] text-red-700 space-y-0.5">
                      <div>{resolved.error?.message || 'This source cannot be used.'} {resolved.error?.code ? <span className="opacity-70">({resolved.error.code})</span> : null}</div>
                      {errorDetail.length > 0 && <div className="text-red-900/80">{errorDetail.join(' · ')}</div>}
                    </div>
                  )}
                  {diag && diag.candidates.length > 0 && onChangeSource && (
                    <div className="rounded border border-amber-200 bg-amber-50/80 px-1.5 py-1 space-y-1 text-[10px] text-amber-950">
                      <div className="font-semibold uppercase tracking-wide text-amber-900/70">Candidate replacements (draft only)</div>
                      {diag.candidates.map((c) => (
                        <button
                          key={c.token}
                          type="button"
                          onClick={() => onChangeSource(b.id, c.source)}
                          className="block w-full text-left rounded border border-amber-200 bg-white px-1.5 py-0.5 hover:bg-amber-100"
                          title="Use this candidate in the draft; published revision stays unchanged until Publish"
                        >
                          <span className="font-semibold">{c.label}</span>
                          {c.unit ? <span className="opacity-70"> ({c.unit})</span> : null}
                          {c.readOnly ? <span className="text-indigo-700"> · Edge mirror</span> : null}
                        </button>
                      ))}
                      <div className="text-amber-900/80">Changes stay in the draft until you Publish.</div>
                    </div>
                  )}
                </div>
              );
            })}
            <PropertyBindingsEditor
              value={object.property_bindings}
              bindings={object.bindings}
              allowedTargets={symbolManifest?.properties}
              propertySpecs={propertySpecs}
              onChange={(property_bindings) => onChangeObject((o) => ({ ...o, property_bindings }))}
            />
          </div>
        )}

        <div className="space-y-1.5 border-t border-[#E3EAF3] pt-2.5">
          <span className="block text-[11px] font-semibold text-[#334568]">Click Action (View Mode)</span>
          <select
            className={inputCls}
            value={object.action.kind}
            onChange={(e) => onChangeObject((o) => ({ ...o, action: { ...o.action, kind: e.target.value as CanvasObject['action']['kind'] } }))}
          >
            <option value="none">None</option>
            <option value="trend">Open Ad Hoc Trend</option>
            <option value="inspect">Inspect live data</option>
            {(canConfigureReadouts || object.action.kind === 'live_data') && <option value="live_data">Show live data</option>}
            <option value="dashboard">Navigate to dashboard</option>
            <option value="page">Navigate to page</option>
          </select>
          {object.action.kind === 'page' && (
            <select
              className={inputCls}
              value={object.action.page || 'overview'}
              onChange={(e) => onChangeObject((o) => ({ ...o, action: { ...o.action, page: e.target.value as CanvasObject['action']['page'] } }))}
            >
              {Object.entries(PAGE_ROUTES).map(([k, p]) => (
                <option key={k} value={k}>
                  {p.label}
                </option>
              ))}
            </select>
          )}
        </div>
      </div>
    </div>
  );
};
