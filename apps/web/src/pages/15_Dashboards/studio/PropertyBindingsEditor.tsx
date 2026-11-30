/**
 * Dynamic Property Binding editor (§17): shared between Widget Inspector ("Dynamic" tab)
 * and CanvasObjectInspector (Symbol / Shape / Connector dynamic styling).
 */
import React from 'react';
import { Plus, Trash2 } from 'lucide-react';
import type { Binding, PropertyBinding, PropertyRule, PropertySpec } from '../../../features/dashboard/types';

const inputCls =
  'w-full h-7 px-2 border border-[#D4DFEC] rounded-md text-[11.5px] bg-white text-[#111B37] focus:outline-none focus:border-blue-500';

const DEFAULT_TARGETS: string[] = [
  'frame.title_text',
  'frame.text_color',
  'frame.background_color',
  'frame.border_color',
  'content.text',
  'chart.series_visible',
  'symbol.fill',
  'symbol.stroke',
  'symbol.opacity',
  'symbol.visible',
  'symbol.rotation',
  'symbol.fill_fraction',
  'symbol.animation',
  'symbol.animation_speed',
];

export const PropertyBindingsEditor: React.FC<{
  value: PropertyBinding[];
  bindings: Binding[];
  allowedTargets?: string[];
  propertySpecs?: PropertySpec[];
  onChange: (next: PropertyBinding[]) => void;
}> = ({ value, bindings, allowedTargets, propertySpecs, onChange }) => {
  const targets = allowedTargets?.length ? allowedTargets : DEFAULT_TARGETS;
  const specMap = new Map((propertySpecs || []).map((s) => [s.target, s]));

  const addBinding = () => {
    const used = new Set(value.map((v) => v.target));
    const avail = targets.find((t) => !used.has(t));
    if (!avail) return;
    const spec = specMap.get(avail);
    const id = `pb_${Date.now().toString(36).slice(-4)}_${value.length + 1}`;
    const next: PropertyBinding = {
      id,
      target: avail,
      binding_id: bindings[0]?.id ?? null,
      mode: (spec?.allowed_modes[0] as PropertyBinding['mode']) || 'rules',
      enabled: true,
      bad_quality: 'unknown',
      default: spec?.default ?? (avail.includes('color') || avail.endsWith('.fill') || avail.endsWith('.stroke') ? '#94A3B8' : ''),
      rules: [],
    };
    onChange([...value, next]);
  };

  const patchItem = (idx: number, patch: Partial<PropertyBinding>) => {
    onChange(value.map((item, i) => (i === idx ? { ...item, ...patch } : item)));
  };

  return (
    <div className="space-y-2.5">
      <div className="flex items-center justify-between">
        <span className="text-[12px] font-semibold text-[#334568]">Dynamic properties ({value.length})</span>
        <button
          type="button"
          onClick={addBinding}
          disabled={value.length >= targets.length || !bindings.length}
          className="inline-flex items-center gap-1 px-2 py-1 rounded-md text-[11px] font-semibold bg-[#EEF5FF] text-[#134074] hover:bg-[#DCE9FF] disabled:opacity-40"
        >
          <Plus className="w-3 h-3" /> Add property
        </button>
      </div>
      {!bindings.length && (
        <p className="text-[11px] text-[#94A3B8]">Add at least one data binding first to drive dynamic visual rules.</p>
      )}
      {value.map((pb, idx) => {
        const spec = specMap.get(pb.target);
        const modes = spec?.allowed_modes || ['rules', 'direct'];
        return (
          <div key={pb.id} className="rounded-lg border border-[#E3EAF3] p-2 space-y-2 bg-[#F9FAFD]">
            <div className="flex items-center justify-between gap-1.5">
              <select
                className={inputCls}
                value={pb.target}
                onChange={(e) => patchItem(idx, { target: e.target.value })}
              >
                {targets.map((t) => (
                  <option key={t} value={t}>
                    {specMap.get(t)?.label || t}
                  </option>
                ))}
              </select>
              <button
                type="button"
                onClick={() => onChange(value.filter((_, i) => i !== idx))}
                className="p-1 text-[#657794] hover:text-red-600"
                title="Remove property binding"
              >
                <Trash2 className="w-3.5 h-3.5" />
              </button>
            </div>

            <div className="grid grid-cols-2 gap-1.5">
              <div>
                <span className="block text-[10px] font-semibold text-[#657794]">Source binding</span>
                <select
                  className={inputCls}
                  value={pb.binding_id || ''}
                  onChange={(e) => patchItem(idx, { binding_id: e.target.value || null })}
                >
                  <option value="">First binding</option>
                  {bindings.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.label || b.id}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <span className="block text-[10px] font-semibold text-[#657794]">Mode</span>
                <select
                  className={inputCls}
                  value={pb.mode}
                  onChange={(e) => patchItem(idx, { mode: e.target.value as PropertyBinding['mode'] })}
                >
                  {modes.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            {pb.mode === 'rules' && (
              <div className="space-y-1">
                <div className="flex items-center justify-between text-[10px] font-semibold text-[#657794]">
                  <span>Rules ({(pb.rules || []).length})</span>
                  <button
                    type="button"
                    onClick={() => {
                      const nextRule: PropertyRule = {
                        when: { op: 'gte', value: 0 },
                        then: spec?.value_type === 'color' || pb.target.includes('color') || pb.target.endsWith('.fill') ? '#2A82E7' : spec?.default ?? '',
                      };
                      patchItem(idx, { rules: [...(pb.rules || []), nextRule] });
                    }}
                    className="text-blue-600 hover:underline"
                  >
                    + Rule
                  </button>
                </div>
                {(pb.rules || []).map((r, rIdx) => (
                  <div key={rIdx} className="flex items-center gap-1">
                    <select
                      className="h-7 px-1 border border-[#D4DFEC] rounded text-[11px] bg-white"
                      value={r.when.op}
                      onChange={(e) => {
                        const rules = (pb.rules || []).slice();
                        rules[rIdx] = { ...r, when: { ...r.when, op: e.target.value as PropertyRule['when']['op'] } };
                        patchItem(idx, { rules });
                      }}
                    >
                      {['eq', 'ne', 'lt', 'lte', 'gt', 'gte'].map((op) => (
                        <option key={op} value={op}>{op}</option>
                      ))}
                    </select>
                    <input
                      className={inputCls}
                      value={String(r.when.value ?? '')}
                      onChange={(e) => {
                        const raw = e.target.value;
                        const num = Number(raw);
                        const val = raw === 'true' ? true : raw === 'false' ? false : raw !== '' && Number.isFinite(num) ? num : raw;
                        const rules = (pb.rules || []).slice();
                        rules[rIdx] = { ...r, when: { ...r.when, value: val } };
                        patchItem(idx, { rules });
                      }}
                      placeholder="Value"
                    />
                    <input
                      className={inputCls}
                      value={String(r.then ?? '')}
                      onChange={(e) => {
                        const raw = e.target.value;
                        const val = spec?.value_type === 'number' ? Number(raw) : spec?.value_type === 'boolean' ? raw === 'true' : raw;
                        const rules = (pb.rules || []).slice();
                        rules[rIdx] = { ...r, then: val };
                        patchItem(idx, { rules });
                      }}
                      placeholder="Then"
                    />
                    <button
                      type="button"
                      onClick={() => patchItem(idx, { rules: (pb.rules || []).filter((_, j) => j !== rIdx) })}
                      className="p-0.5 text-[#94A3B8] hover:text-red-600"
                    >
                      ×
                    </button>
                  </div>
                ))}
              </div>
            )}

            {pb.mode === 'linear_scale' && (
              <div className="grid grid-cols-2 gap-1.5">
                <input
                  type="number"
                  className={inputCls}
                  value={pb.linear_scale?.input_min ?? 0}
                  onChange={(e) =>
                    patchItem(idx, {
                      linear_scale: {
                        input_min: Number(e.target.value),
                        input_max: pb.linear_scale?.input_max ?? 100,
                        output_min: pb.linear_scale?.output_min ?? 0,
                        output_max: pb.linear_scale?.output_max ?? 1,
                        clamp: pb.linear_scale?.clamp ?? true,
                      },
                    })
                  }
                  placeholder="In min"
                />
                <input
                  type="number"
                  className={inputCls}
                  value={pb.linear_scale?.input_max ?? 100}
                  onChange={(e) =>
                    patchItem(idx, {
                      linear_scale: {
                        input_min: pb.linear_scale?.input_min ?? 0,
                        input_max: Number(e.target.value),
                        output_min: pb.linear_scale?.output_min ?? 0,
                        output_max: pb.linear_scale?.output_max ?? 1,
                        clamp: pb.linear_scale?.clamp ?? true,
                      },
                    })
                  }
                  placeholder="In max"
                />
              </div>
            )}

            {pb.mode === 'format' && (
              <input
                className={inputCls}
                value={pb.format ?? '{value} {unit}'}
                onChange={(e) => patchItem(idx, { format: e.target.value })}
                placeholder="{value} {unit}"
              />
            )}
          </div>
        );
      })}
    </div>
  );
};
