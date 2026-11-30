/**
 * Inspector for Schema v2 Canvas objects (symbols, shapes, connectors, labels, groups, images).
 */
import React from 'react';
import { Copy, Trash2 } from 'lucide-react';
import type { Binding, CanvasObject, DashboardDocument, PropertySpec, SymbolManifest } from '../../../features/dashboard/types';
import { PAGE_ROUTES } from '../../../features/dashboard/nav';
import { PropertyBindingsEditor } from './PropertyBindingsEditor';

const inputCls =
  'w-full h-8 px-2.5 border border-[#D4DFEC] rounded-lg text-[12px] bg-white text-[#111B37] focus:outline-none focus:border-blue-500';

export const CanvasObjectInspector: React.FC<{
  object: CanvasObject;
  doc: DashboardDocument;
  symbolManifest?: SymbolManifest;
  propertySpecs?: PropertySpec[];
  onChangeObject: (patch: (o: CanvasObject) => CanvasObject, coalesce?: string) => void;
  onAddSource: () => void;
  onDuplicate: () => void;
  onDelete: () => void;
}> = ({ object, doc, symbolManifest, propertySpecs, onChangeObject, onAddSource, onDuplicate, onDelete }) => {
  const g = object.geometry;
  const s = object.style;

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
              <span className="block text-[10px] text-[#657794]">Stroke (#RRGGBB)</span>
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
              <span className="block text-[10px] text-[#657794]">Route</span>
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

        {(object.kind === 'symbol' || object.kind === 'connector') && (
          <div className="space-y-2 border-t border-[#E3EAF3] pt-2.5">
            <div className="flex items-center justify-between">
              <span className="text-[11px] font-semibold text-[#334568]">Live Bindings ({object.bindings.length})</span>
              <button
                type="button"
                onClick={onAddSource}
                className="px-2 py-0.5 rounded bg-[#EEF5FF] text-[#134074] text-[11px] font-semibold hover:bg-[#DCE9FF]"
              >
                + Source
              </button>
            </div>
            {object.bindings.map((b: Binding, idx: number) => (
              <div key={b.id} className="flex items-center justify-between gap-1 text-[11px] bg-slate-50 px-2 py-1 rounded border border-[#E3EAF3]">
                <span className="truncate font-mono">{b.label || b.id}</span>
                <button
                  type="button"
                  onClick={() => onChangeObject((o) => ({ ...o, bindings: o.bindings.filter((_, j) => j !== idx) }))}
                  className="text-red-500 hover:text-red-700"
                >
                  ×
                </button>
              </div>
            ))}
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
          <div className="text-[10px] text-[#94A3B8]">Schema v{doc.schema_version} Canvas object</div>
        </div>
      </div>
    </div>
  );
};
