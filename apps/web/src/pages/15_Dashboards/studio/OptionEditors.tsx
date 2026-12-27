/**
 * Inspector editors generated from the registry `OptionSpec` (contract §4), one per OptionType.
 * Values are written as given; the server validates every key again.
 */
import React, { useEffect, useId, useRef, useState } from 'react';
import { ArrowDown, ArrowUp, ImagePlus, Plus, RotateCcw, Trash2, X } from 'lucide-react';
import { parseEdgeList } from '../../../features/dashboard/numericEdges';
import { RegionEditor } from './RegionEditor';
import type { Region, RegionKind } from '../../../features/dashboard/regionGeometry';
import { listDashboards } from '../../../features/dashboard/api';
import { ResourceSelect } from '../../../features/dashboard/components/controls';
import { PAGE_ROUTES } from '../../../features/dashboard/nav';
import { isHexColor } from '../../../features/dashboard/theme';
import type { DashboardSummary, DashboardVariable, Mapping, OptionSpec, SourceResource, ThemeTokens, Threshold } from '../../../features/dashboard/types';

export interface OptionContext {
  theme: ThemeTokens;
  variables: DashboardVariable[];
  resources: SourceResource[];
  dashboardId: string;
  regionKind?: RegionKind;
}

const inputCls =
  'w-full h-8 px-2.5 border border-[#D4DFEC] rounded-lg text-[12px] bg-white text-[#111B37] focus:outline-none focus:border-blue-500 focus:ring-2 focus:ring-blue-100 disabled:bg-slate-50 disabled:text-slate-400';
const smallBtn = 'inline-flex items-center justify-center w-7 h-7 rounded-md text-[#657794] hover:bg-[#F1F5FA] hover:text-[#111B37] disabled:opacity-30 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-300';

function same(a: unknown, b: unknown): boolean {
  try {
    return JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
  } catch {
    return a === b;
  }
}

export const OptionField: React.FC<{
  spec: OptionSpec;
  value: unknown;
  onChange: (v: unknown) => void;
  ctx: OptionContext;
}> = ({ spec, value, onChange, ctx }) => {
  const id = useId();
  const isDefault = same(value, spec.default);
  const inline = spec.type === 'boolean';
  const editor = renderEditor(spec, value, onChange, ctx, id);
  return (
    <div className={inline ? 'flex items-start justify-between gap-3' : ''}>
      <div className={`flex items-center justify-between gap-2 ${inline ? 'min-w-0 flex-1' : 'mb-1'}`}>
        <label htmlFor={id} className="text-[12px] font-semibold text-[#334568] min-w-0">
          {spec.label}
          {spec.help && <span className="block text-[10px] font-normal text-[#94A3B8] leading-snug">{spec.help}</span>}
        </label>
        {!isDefault && !inline && (
          <button type="button" onClick={() => onChange(cloneDefault(spec.default))} className="text-[10px] font-semibold text-[#657794] hover:text-[#111B37] inline-flex items-center gap-0.5 shrink-0" title="Reset to default">
            <RotateCcw className="w-3 h-3" aria-hidden="true" /> Default
          </button>
        )}
      </div>
      {editor}
    </div>
  );
};

function cloneDefault(v: unknown): unknown {
  return v && typeof v === 'object' ? JSON.parse(JSON.stringify(v)) : v;
}

function renderEditor(spec: OptionSpec, value: unknown, onChange: (v: unknown) => void, ctx: OptionContext, id: string): React.ReactNode {
  switch (spec.type) {
    case 'boolean':
      return <Switch id={id} checked={value === true} onChange={(v) => onChange(v)} label={spec.label} />;
    case 'integer':
    case 'number':
      return <NumberEditor id={id} spec={spec} value={value} onChange={onChange} />;
    case 'string':
      return <input id={id} className={inputCls} value={typeof value === 'string' ? value : ''} maxLength={spec.max_length} onChange={(e) => onChange(e.target.value)} />;
    case 'text':
      return (
        <div>
          <textarea
            id={id}
            className={`${inputCls} h-auto min-h-[120px] py-2 font-mono text-[12px] leading-relaxed`}
            value={typeof value === 'string' ? value : ''}
            maxLength={spec.max_length}
            onChange={(e) => onChange(e.target.value)}
          />
          {spec.max_length ? (
            <div className="text-right text-[10px] text-[#94A3B8]">
              {(typeof value === 'string' ? value.length : 0).toLocaleString()} / {spec.max_length.toLocaleString()}
            </div>
          ) : null}
        </div>
      );
    case 'color':
      return <ColorEditor id={id} value={value} onChange={onChange} nullable={spec.default === null || spec.nullable === true} ctx={ctx} />;
    case 'enum':
      return <EnumEditor id={id} spec={spec} value={value} onChange={onChange} />;
    case 'thresholds':
      return <ThresholdsEditor value={Array.isArray(value) ? (value as Threshold[]) : []} onChange={onChange} ctx={ctx} />;
    case 'mappings':
      return <MappingsEditor value={Array.isArray(value) ? (value as Mapping[]) : []} onChange={onChange} ctx={ctx} />;
    case 'image':
      return <ImageEditor id={id} value={typeof value === 'string' ? value : null} onChange={onChange} />;
    case 'dashboard_ref':
      return <DashboardRefEditor id={id} value={typeof value === 'string' ? value : null} onChange={onChange} currentId={ctx.dashboardId} />;
    case 'page_ref':
      return (
        <select id={id} className={inputCls} value={typeof value === 'string' ? value : ''} onChange={(e) => onChange(e.target.value)}>
          {Object.entries(PAGE_ROUTES).map(([k, p]) => (
            <option key={k} value={k}>
              {p.label}
            </option>
          ))}
        </select>
      );
    case 'resource_ref':
      return (
        <ResourceSelect
          ariaLabel={spec.label}
          value={typeof value === 'string' ? value : null}
          onChange={(v) => onChange(v)}
          resources={ctx.resources}
          allowNone
          noneLabel="None"
        />
      );
    case 'variable_ref':
      return (
        <select id={id} className={inputCls} value={typeof value === 'string' ? value : ''} onChange={(e) => onChange(e.target.value || null)}>
          <option value="">None</option>
          {ctx.variables.map((v) => (
            <option key={v.id} value={v.id}>
              {v.label || v.id} ({v.id})
            </option>
          ))}
        </select>
      );
    case 'enum_list':
      return <EnumListEditor spec={spec} value={Array.isArray(value) ? (value as string[]) : []} onChange={onChange} />;
    case 'ranges':
      return <RangesEditor value={Array.isArray(value) ? (value as Array<{ from?: number | null; to?: number | null; label?: string; color: string }>) : []} onChange={onChange} />;
    case 'string_list':
      return <ScalarListEditor id={id} value={Array.isArray(value) ? value : []} onChange={onChange} />;
    case 'number_list':
      return <EdgeListEditor id={id} magnitude={spec.key === 'magnitude_edges'} value={Array.isArray(value) ? value : []} onChange={onChange} />;
    case 'regions':
      return <RegionEditor id={id} kind={ctx.regionKind || 'rectangle'} value={Array.isArray(value) ? value as Region[] : []} onChange={onChange} />;
    case 'columns':
      return <JsonArrayEditor value={Array.isArray(value) ? value : []} onChange={onChange} />;
    default:
      return <p className="text-[11px] text-[#94A3B8]">This option type is not editable here.</p>;
  }
}

// ------------------------------------------------------------------ primitives

export const Switch: React.FC<{ id?: string; checked: boolean; onChange: (v: boolean) => void; label: string; disabled?: boolean }> = ({ id, checked, onChange, label, disabled }) => (
  <button
    id={id}
    type="button"
    role="switch"
    aria-checked={checked}
    aria-label={label}
    disabled={disabled}
    onClick={() => onChange(!checked)}
    className={`relative inline-flex h-5 w-9 shrink-0 rounded-full transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-300 disabled:opacity-40 ${checked ? 'bg-[#2A82E7]' : 'bg-[#CBD5E1]'}`}
  >
    <span className={`absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-transform ${checked ? 'translate-x-[18px]' : 'translate-x-0.5'}`} />
  </button>
);

const NumberEditor: React.FC<{ id: string; spec: OptionSpec; value: unknown; onChange: (v: unknown) => void }> = ({ id, spec, value, onChange }) => {
  const nullable = spec.default === null || spec.nullable === true;
  const isNull = value === null || value === undefined;
  const [text, setText] = useState(isNull ? '' : String(value));
  useEffect(() => {
    setText(isNull ? '' : String(value));
  }, [value, isNull]);
  const parse = (t: string): number | null => {
    if (t.trim() === '') return null;
    const n = Number(t);
    if (!Number.isFinite(n)) return null;
    return spec.type === 'integer' ? Math.round(n) : n;
  };
  const n = parse(text);
  const outOfRange = n !== null && ((spec.min !== undefined && n < spec.min) || (spec.max !== undefined && n > spec.max));
  const commit = (t: string) => {
    const v = parse(t);
    if (v === null) {
      if (nullable) onChange(null);
      return;
    }
    if ((spec.min !== undefined && v < spec.min) || (spec.max !== undefined && v > spec.max)) return;
    onChange(v);
  };
  return (
    <div>
      <div className="flex items-center gap-2">
        <input
          id={id}
          type="number"
          inputMode={spec.type === 'integer' ? 'numeric' : 'decimal'}
          step={spec.type === 'integer' ? 1 : 'any'}
          min={spec.min}
          max={spec.max}
          className={`${inputCls} ${outOfRange ? 'border-red-400' : ''}`}
          value={text}
          placeholder={nullable ? 'Auto' : undefined}
          onChange={(e) => {
            setText(e.target.value);
            commit(e.target.value);
          }}
          onBlur={() => setText(isNull ? '' : String(value))}
          aria-invalid={outOfRange || undefined}
        />
        {nullable && (
          <label className="inline-flex items-center gap-1 text-[11px] text-[#334568] whitespace-nowrap">
            <input type="checkbox" checked={isNull} onChange={(e) => onChange(e.target.checked ? null : spec.min ?? 0)} /> Auto
          </label>
        )}
      </div>
      {(spec.min !== undefined || spec.max !== undefined) && (
        <p className={`text-[10px] mt-0.5 ${outOfRange ? 'text-red-700' : 'text-[#94A3B8]'}`}>
          {spec.min !== undefined && spec.max !== undefined ? `From ${spec.min} to ${spec.max}` : spec.min !== undefined ? `At least ${spec.min}` : `At most ${spec.max}`}
          {spec.type === 'integer' ? ', whole numbers' : ''}
        </p>
      )}
    </div>
  );
};

const EnumEditor: React.FC<{ id: string; spec: OptionSpec; value: unknown; onChange: (v: unknown) => void }> = ({ id, spec, value, onChange }) => {
  const choices = spec.choices || [];
  const segmented = choices.length > 0 && choices.length <= 4 && choices.every((c) => c.label.length <= 12);
  if (segmented) {
    return (
      <div id={id} role="radiogroup" aria-label={spec.label} className="flex w-full bg-slate-100 p-0.5 rounded-lg border border-slate-200">
        {choices.map((c) => {
          const on = c.value === value;
          return (
            <button
              key={c.value}
              type="button"
              role="radio"
              aria-checked={on}
              onClick={() => onChange(c.value)}
              className={`flex-1 px-1.5 py-1 text-[11px] font-semibold rounded-md truncate transition ${on ? 'bg-white text-[#111B37] shadow-xs' : 'text-[#657794] hover:text-[#111B37]'}`}
            >
              {c.label}
            </button>
          );
        })}
      </div>
    );
  }
  return (
    <select id={id} className={inputCls} value={typeof value === 'string' ? value : ''} onChange={(e) => onChange(e.target.value)}>
      {choices.map((c) => (
        <option key={c.value} value={c.value}>
          {c.label}
        </option>
      ))}
    </select>
  );
};

export const ColorEditor: React.FC<{ id?: string; value: unknown; onChange: (v: string | null) => void; nullable: boolean; ctx: { theme: ThemeTokens }; nullLabel?: string }> = ({
  id,
  value,
  onChange,
  nullable,
  ctx,
  nullLabel = 'Inherit',
}) => {
  const hex = isHexColor(value) ? value : null;
  const [text, setText] = useState(hex || '');
  useEffect(() => setText(hex || ''), [hex]);
  const swatches = Array.from(new Set([...ctx.theme.palette.slice(0, 8), ctx.theme.good, ctx.theme.warning, ctx.theme.bad, ctx.theme.stale].filter(isHexColor)));
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap gap-1" role="listbox" aria-label="Theme colors">
        {nullable && (
          <button
            type="button"
            role="option"
            aria-selected={hex === null}
            onClick={() => onChange(null)}
            className={`h-6 px-1.5 rounded-md border text-[10px] font-semibold ${hex === null ? 'border-[#2A82E7] text-[#0B2545] bg-[#EEF5FF]' : 'border-[#D4DFEC] text-[#657794]'}`}
          >
            {nullLabel}
          </button>
        )}
        {swatches.map((c) => (
          <button
            key={c}
            type="button"
            role="option"
            aria-selected={hex?.toUpperCase() === c.toUpperCase()}
            aria-label={c}
            title={c}
            onClick={() => onChange(c.toUpperCase())}
            className={`w-6 h-6 rounded-md border ${hex?.toUpperCase() === c.toUpperCase() ? 'ring-2 ring-offset-1 ring-[#2A82E7] border-transparent' : 'border-black/10'}`}
            style={{ background: c }}
          />
        ))}
      </div>
      <div className="flex items-center gap-1.5">
        <input
          type="color"
          aria-label="Pick a color"
          value={hex || '#2A82E7'}
          onChange={(e) => onChange(e.target.value.toUpperCase())}
          className="w-8 h-8 p-0.5 rounded-md border border-[#D4DFEC] bg-white cursor-pointer"
        />
        <input
          id={id}
          className={`${inputCls} font-mono uppercase ${text && !isHexColor(text) ? 'border-red-400' : ''}`}
          value={text}
          placeholder={nullable ? nullLabel : '#RRGGBB'}
          maxLength={7}
          onChange={(e) => {
            const t = e.target.value.trim();
            setText(t);
            if (isHexColor(t)) onChange(t.toUpperCase());
            else if (!t && nullable) onChange(null);
          }}
          aria-invalid={(text && !isHexColor(text)) || undefined}
        />
      </div>
    </div>
  );
};

const NumberCell: React.FC<{ value: number | null; onChange: (v: number | null) => void; label: string; nullable?: boolean; placeholder?: string }> = ({ value, onChange, label, nullable, placeholder }) => {
  const [text, setText] = useState(value === null || value === undefined ? '' : String(value));
  useEffect(() => setText(value === null || value === undefined ? '' : String(value)), [value]);
  return (
    <input
      type="number"
      step="any"
      aria-label={label}
      placeholder={placeholder}
      className={`${inputCls} px-1.5`}
      value={text}
      onChange={(e) => {
        setText(e.target.value);
        if (e.target.value.trim() === '') {
          if (nullable) onChange(null);
          return;
        }
        const n = Number(e.target.value);
        if (Number.isFinite(n)) onChange(n);
      }}
    />
  );
};

const SwatchButton: React.FC<{ value: string; onChange: (c: string) => void; ctx: OptionContext; label: string }> = ({ value, onChange, ctx, label }) => {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    const key = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', close);
    document.addEventListener('keydown', key, true);
    return () => {
      document.removeEventListener('mousedown', close);
      document.removeEventListener('keydown', key, true);
    };
  }, [open]);
  return (
    <div className="relative" ref={ref}>
      <button type="button" aria-label={`${label}: ${value}`} aria-expanded={open} onClick={() => setOpen(!open)} className="w-8 h-8 rounded-md border border-black/10 shrink-0" style={{ background: isHexColor(value) ? value : '#FFFFFF' }} />
      {open && (
        <div className="absolute right-0 z-30 mt-1 w-[220px] p-2 rounded-lg bg-white border border-[#D4DFEC] shadow-xl">
          <ColorEditor value={value} onChange={(c) => c && onChange(c)} nullable={false} ctx={ctx} />
        </div>
      )}
    </div>
  );
};

function move<T>(arr: T[], i: number, d: number): T[] {
  const j = i + d;
  if (j < 0 || j >= arr.length) return arr;
  const out = arr.slice();
  [out[i], out[j]] = [out[j], out[i]];
  return out;
}

const ThresholdsEditor: React.FC<{ value: Threshold[]; onChange: (v: Threshold[]) => void; ctx: OptionContext }> = ({ value, onChange, ctx }) => {
  const MAX = 10;
  const set = (i: number, patch: Partial<Threshold>) => onChange(value.map((t, k) => (k === i ? { ...t, ...patch } : t)));
  const counts = new Map<number, number>();
  value.forEach((t) => counts.set(t.value, (counts.get(t.value) ?? 0) + 1));
  return (
    <div className="space-y-1.5">
      {value.length === 0 && <p className="text-[11px] text-[#94A3B8]">No thresholds: the base color is used. A value at or above a threshold takes its color (highest wins).</p>}
      {value.map((t, i) => {
        const dup = (counts.get(t.value) ?? 0) > 1;
        return (
          <div key={i} className="space-y-0.5">
            <div className={`flex items-center gap-1 ${dup ? 'rounded-md ring-1 ring-red-400 p-0.5 bg-red-50/40' : ''}`} aria-invalid={dup || undefined}>
              <div className="w-[84px] shrink-0">
                <NumberCell value={t.value} onChange={(v) => v !== null && set(i, { value: v })} label={`Threshold ${i + 1} value`} />
              </div>
              <SwatchButton value={t.color} onChange={(c) => set(i, { color: c })} ctx={ctx} label={`Threshold ${i + 1} color`} />
              <input className={`${inputCls} px-1.5`} value={t.label || ''} maxLength={40} placeholder="Label" aria-label={`Threshold ${i + 1} label`} onChange={(e) => set(i, { label: e.target.value })} />
              <button type="button" className={smallBtn} onClick={() => onChange(move(value, i, -1))} disabled={i === 0} aria-label="Move up">
                <ArrowUp className="w-3.5 h-3.5" />
              </button>
              <button type="button" className={smallBtn} onClick={() => onChange(move(value, i, 1))} disabled={i === value.length - 1} aria-label="Move down">
                <ArrowDown className="w-3.5 h-3.5" />
              </button>
              <button type="button" className={smallBtn} onClick={() => onChange(value.filter((_, k) => k !== i))} aria-label={`Remove threshold ${i + 1}`}>
                <Trash2 className="w-3.5 h-3.5" />
              </button>
            </div>
            {dup && (
              <p role="alert" className="text-[10px] font-medium text-red-700">
                Duplicate threshold value ({t.value}). Each threshold must be unique.
              </p>
            )}
          </div>
        );
      })}
      <button
        type="button"
        disabled={value.length >= MAX}
        onClick={() => {
          const last = value[value.length - 1];
          const colors = [ctx.theme.warning, ctx.theme.bad, ctx.theme.good];
          onChange([...value, { value: last ? last.value + 10 : 80, color: colors[value.length % colors.length], label: '' }]);
        }}
        className="inline-flex items-center gap-1 text-[11px] font-semibold text-[#2A82E7] hover:underline disabled:opacity-40 disabled:no-underline"
      >
        <Plus className="w-3 h-3" aria-hidden="true" /> Add threshold {value.length >= MAX ? `(max ${MAX})` : ''}
      </button>
    </div>
  );
};

const MappingsEditor: React.FC<{ value: Mapping[]; onChange: (v: Mapping[]) => void; ctx: OptionContext }> = ({ value, onChange, ctx }) => {
  const MAX = 30;
  const set = (i: number, next: Mapping) => onChange(value.map((m, k) => (k === i ? next : m)));
  return (
    <div className="space-y-2">
      {value.length === 0 && <p className="text-[11px] text-[#94A3B8]">No mappings: values are shown as they are. Map a value (e.g. “true”, “3”) or a range to a label and a color.</p>}
      {value.map((m, i) => {
        const rangeInvalid = m.kind === 'range' && m.from !== null && m.to !== null && m.from >= m.to;
        return (
          <div key={i} className={`rounded-lg border p-1.5 space-y-1 ${rangeInvalid ? 'border-red-400 bg-red-50/40' : 'border-[#E3EAF3]'}`} aria-invalid={rangeInvalid || undefined}>
            <div className="flex items-center gap-1">
              <select
                aria-label={`Mapping ${i + 1} kind`}
                className={`${inputCls} w-[84px] px-1`}
                value={m.kind}
                onChange={(e) =>
                  set(i, e.target.value === 'range' ? { kind: 'range', from: null, to: null, label: m.label, color: m.color } : { kind: 'value', value: '', label: m.label, color: m.color })
                }
              >
                <option value="value">Value</option>
                <option value="range">Range</option>
              </select>
              {m.kind === 'value' ? (
                <input className={`${inputCls} px-1.5`} value={m.value} maxLength={80} placeholder="Value, e.g. true or 3" aria-label={`Mapping ${i + 1} value`} onChange={(e) => set(i, { ...m, value: e.target.value })} />
              ) : (
                <>
                  <NumberCell value={m.from} nullable placeholder="From" onChange={(v) => set(i, { ...m, from: v })} label={`Mapping ${i + 1} from`} />
                  <NumberCell value={m.to} nullable placeholder="To" onChange={(v) => set(i, { ...m, to: v })} label={`Mapping ${i + 1} to`} />
                </>
              )}
            </div>
            <div className="flex items-center gap-1">
              <input className={`${inputCls} px-1.5`} value={m.label} maxLength={40} placeholder="Label shown" aria-label={`Mapping ${i + 1} label`} onChange={(e) => set(i, { ...m, label: e.target.value })} />
              <SwatchButton value={m.color} onChange={(c) => set(i, { ...m, color: c })} ctx={ctx} label={`Mapping ${i + 1} color`} />
              <button type="button" className={smallBtn} onClick={() => onChange(move(value, i, -1))} disabled={i === 0} aria-label="Move up">
                <ArrowUp className="w-3.5 h-3.5" />
              </button>
              <button type="button" className={smallBtn} onClick={() => onChange(move(value, i, 1))} disabled={i === value.length - 1} aria-label="Move down">
                <ArrowDown className="w-3.5 h-3.5" />
              </button>
              <button type="button" className={smallBtn} onClick={() => onChange(value.filter((_, k) => k !== i))} aria-label={`Remove mapping ${i + 1}`}>
                <Trash2 className="w-3.5 h-3.5" />
              </button>
            </div>
            {rangeInvalid ? (
              <p role="alert" className="text-[10px] font-medium text-red-700">
                Range &apos;from&apos; must be strictly smaller than &apos;to&apos;.
              </p>
            ) : (
              m.kind === 'range' && <p className="text-[10px] text-[#94A3B8]">Matches from ≤ value &lt; to; an empty bound is open.</p>
            )}
          </div>
        );
      })}
      <button
        type="button"
        disabled={value.length >= MAX}
        onClick={() => onChange([...value, { kind: 'value', value: '', label: '', color: ctx.theme.palette[value.length % ctx.theme.palette.length] || '#2563EB' }])}
        className="inline-flex items-center gap-1 text-[11px] font-semibold text-[#2A82E7] hover:underline disabled:opacity-40"
      >
        <Plus className="w-3 h-3" aria-hidden="true" /> Add mapping {value.length >= MAX ? `(max ${MAX})` : ''}
      </button>
    </div>
  );
};

const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/webp', 'image/gif'];
const MAX_IMAGE_CHARS = 400_000;
const DATA_URL_RE = /^data:image\/(png|jpeg|webp|gif);base64,[A-Za-z0-9+/=]+$/;

const ImageEditor: React.FC<{ id: string; value: string | null; onChange: (v: string | null) => void }> = ({ id, value, onChange }) => {
  const ref = useRef<HTMLInputElement>(null);
  const [error, setError] = useState<string | null>(null);
  const onFile = (file: File | undefined) => {
    setError(null);
    if (!file) return;
    if (!IMAGE_TYPES.includes(file.type)) {
      setError('Use a PNG, JPEG, WebP or GIF image (SVG is not allowed).');
      return;
    }
    // The browser derives `type` from the extension: check the file really starts like that image format
    // (a renamed text file would otherwise be embedded as a broken image).
    const head = new FileReader();
    head.onload = () => {
      const b = new Uint8Array(head.result as ArrayBuffer);
      const is = (sig: number[], at = 0) => sig.every((x, i) => b[at + i] === x);
      const real =
        (file.type === 'image/png' && is([0x89, 0x50, 0x4e, 0x47])) ||
        (file.type === 'image/jpeg' && is([0xff, 0xd8, 0xff])) ||
        (file.type === 'image/gif' && is([0x47, 0x49, 0x46, 0x38])) ||
        (file.type === 'image/webp' && is([0x52, 0x49, 0x46, 0x46]) && is([0x57, 0x45, 0x42, 0x50], 8));
      if (!real) {
        setError('This file is not a valid PNG, JPEG, WebP or GIF image.');
        return;
      }
      readData();
    };
    head.onerror = () => setError('The file could not be read.');
    head.readAsArrayBuffer(file.slice(0, 16));
    const reader = new FileReader();
    const readData = () => reader.readAsDataURL(file);
    reader.onload = () => {
      const url = String(reader.result || '');
      if (!DATA_URL_RE.test(url)) {
        setError('The image could not be embedded.');
        return;
      }
      if (url.length > MAX_IMAGE_CHARS) {
        setError(`The embedded image is ${url.length.toLocaleString()} characters; the limit is ${MAX_IMAGE_CHARS.toLocaleString()} (~290 KB binary).`);
        return;
      }
      onChange(url);
    };
    reader.onerror = () => setError('The file could not be read.');
  };
  const safe = value && DATA_URL_RE.test(value) ? value : null;
  return (
    <div className="space-y-1.5">
      <input ref={ref} id={id} type="file" accept={IMAGE_TYPES.join(',')} className="sr-only" onChange={(e) => onFile(e.target.files?.[0])} />
      {safe ? (
        <div className="relative rounded-lg border border-[#E3EAF3] bg-[repeating-conic-gradient(#F1F5FA_0%_25%,#FFFFFF_0%_50%)] bg-[length:16px_16px] p-2">
          <img src={safe} alt="" className="max-h-32 mx-auto object-contain" />
          <button type="button" onClick={() => onChange(null)} className="absolute top-1 right-1 p-1 rounded-md bg-white/90 border border-[#D4DFEC] text-[#657794] hover:text-red-600" aria-label="Remove image">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      ) : null}
      <button type="button" onClick={() => ref.current?.click()} className="inline-flex items-center gap-1.5 h-8 px-2.5 rounded-lg border border-[#D4DFEC] bg-white text-[12px] font-semibold text-[#334568] hover:bg-[#F9FAFD]">
        <ImagePlus className="w-3.5 h-3.5" aria-hidden="true" /> {safe ? 'Replace image' : 'Upload image'}
      </button>
      <p className="text-[10px] text-[#94A3B8]">PNG, JPEG, WebP or GIF, up to ~290 KB (400,000 data URL chars). Stored inside the dashboard.</p>
      {error && (
        <p role="alert" className="text-[11px] text-red-700">
          {error}
        </p>
      )}
    </div>
  );
};

const DashboardRefEditor: React.FC<{ id: string; value: string | null; onChange: (v: string | null) => void; currentId: string }> = ({ id, value, onChange, currentId }) => {
  const [items, setItems] = useState<DashboardSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Refetched each time the editor is shown: a dashboard created meanwhile is in the list at once.
  useEffect(() => {
    let alive = true;
    setItems(null);
    setError(null);
    listDashboards()
      .then((r) => alive && setItems(r.items || []))
      .catch(() => alive && setError('Could not load the dashboards.'));
    return () => {
      alive = false;
    };
  }, []);
  const known = items?.some((d) => d.id === value);
  return (
    <div>
      <select id={id} className={inputCls} value={value || ''} onChange={(e) => onChange(e.target.value || null)} disabled={!items && !error}>
        <option value="">{items ? 'None' : 'Loading…'}</option>
        {value && items && !known && <option value={value}>Unknown dashboard</option>}
        {(items || [])
          .filter((d) => d.id !== currentId)
          .map((d) => (
            <option key={d.id} value={d.id}>
              {d.name}
              {d.published_revision ? '' : ' (not published)'}
            </option>
          ))}
      </select>
      {error && <p className="text-[11px] text-red-700 mt-0.5">{error}</p>}
    </div>
  );
};

// ------------------------------------------------------------------ Universal EX Option Editors

const EnumListEditor: React.FC<{ spec: OptionSpec; value: string[]; onChange: (v: string[]) => void }> = ({ spec, value, onChange }) => {
  const choices = spec.choices || [];
  return (
    <div className="flex flex-wrap gap-1.5">
      {choices.map((c) => {
        const active = value.includes(c.value);
        return (
          <button
            key={c.value}
            type="button"
            onClick={() => onChange(active ? value.filter((x) => x !== c.value) : [...value, c.value])}
            className={`px-2 py-0.5 rounded-full text-[11px] font-semibold border transition ${
              active ? 'bg-[#111B37] text-white border-[#111B37]' : 'bg-white text-[#475569] border-[#D4DFEC] hover:border-[#94A3B8]'
            }`}
          >
            {c.label}
          </button>
        );
      })}
    </div>
  );
};

const RangesEditor: React.FC<{
  value: Array<{ from?: number | null; to?: number | null; label?: string; color: string }>;
  onChange: (v: Array<{ from?: number | null; to?: number | null; label?: string; color: string }>) => void;
}> = ({ value, onChange }) => (
  <div className="space-y-1.5">
    {value.map((r, idx) => (
      <div key={idx} className="flex items-center gap-1">
        <input
          type="number"
          className={`${inputCls} w-16`}
          value={r.from ?? ''}
          placeholder="From"
          onChange={(e) => {
            const next = value.slice();
            next[idx] = { ...r, from: e.target.value === '' ? null : Number(e.target.value) };
            onChange(next);
          }}
        />
        <input
          type="number"
          className={`${inputCls} w-16`}
          value={r.to ?? ''}
          placeholder="To"
          onChange={(e) => {
            const next = value.slice();
            next[idx] = { ...r, to: e.target.value === '' ? null : Number(e.target.value) };
            onChange(next);
          }}
        />
        <input
          type="color"
          className="h-8 w-8 rounded border border-[#D4DFEC] cursor-pointer"
          value={r.color}
          onChange={(e) => {
            const next = value.slice();
            next[idx] = { ...r, color: e.target.value };
            onChange(next);
          }}
        />
        <button type="button" onClick={() => onChange(value.filter((_, j) => j !== idx))} className={smallBtn}>
          <Trash2 className="w-3.5 h-3.5" />
        </button>
      </div>
    ))}
    <button
      type="button"
      onClick={() => onChange([...value, { from: 0, to: 100, color: '#2A82E7', label: 'Band' }])}
      className="text-[11px] font-semibold text-[#2A82E7] hover:underline inline-flex items-center gap-1"
    >
      <Plus className="w-3 h-3" /> Add range
    </button>
  </div>
);

const EdgeListEditor: React.FC<{ id: string; magnitude: boolean; value: unknown[]; onChange: (v: number[]) => void }> = ({ id, magnitude, value, onChange }) => {
  const committed = value.join(', ');
  const [text, setText] = useState(committed);
  useEffect(() => setText(committed), [committed]);
  const { error, values } = parseEdgeList(text, magnitude);
  const hint = magnitude
    ? 'For bands 0 to <5, 5 to <10 and ≥10, enter 0, 5, 10. Leave blank for all magnitudes.'
    : 'Enter three or more increasing edges, such as 0, 2.5, 5.';
  return (
    <>
      <input
        id={id}
        className={inputCls}
        value={text}
        aria-invalid={!!error}
        aria-describedby={id + '-hint'}
        placeholder={magnitude ? '0, 5, 10' : '0, 2.5, 5'}
        onChange={e => setText(e.target.value)}
        onKeyDown={e => {
          if (e.key === 'Escape') { e.stopPropagation(); setText(committed); }
          if (e.key === 'Enter') { e.preventDefault(); e.currentTarget.blur(); }
        }}
        onBlur={() => {
          if (values && text !== committed) {
            setText(values.join(', '));
            onChange(values);
          }
        }}
      />
      <p id={id + '-hint'} className={error ? 'mt-1 text-[11px] text-red-700' : 'mt-1 text-[11px] text-slate-600'}>
        {error ? error + ' Previous values kept. Press Esc to restore.' : hint}
      </p>
    </>
  );
};

const ScalarListEditor: React.FC<{ id: string; value: unknown[]; onChange: (v: unknown[]) => void }> = ({ id, value, onChange }) => {
  const [text, setText] = useState(() => value.join(', '));
  useEffect(() => {
    setText(value.join(', '));
  }, [value]);
  return (
    <input
      className={inputCls}
      value={text}
      id={id}
      placeholder="Comma-separated items…"
      onChange={(e) => setText(e.target.value)}
      onBlur={() => {
        const parts = text
          .split(',')
          .map((s) => s.trim())
          .filter(Boolean);
        onChange(parts);
      }}
    />
  );
};

const JsonArrayEditor: React.FC<{ value: unknown[]; onChange: (v: unknown[]) => void }> = ({ value, onChange }) => {
  const [raw, setRaw] = useState(() => JSON.stringify(value, null, 2));
  const [err, setErr] = useState<string | null>(null);
  return (
    <div className="space-y-1">
      <textarea
        className={`${inputCls} h-auto min-h-[72px] py-1.5 font-mono text-[11px]`}
        value={raw}
        onChange={(e) => setRaw(e.target.value)}
        onBlur={() => {
          try {
            const parsed = JSON.parse(raw);
            if (!Array.isArray(parsed)) setErr('Must be a JSON array.');
            else {
              setErr(null);
              onChange(parsed);
            }
          } catch {
            setErr('Invalid JSON.');
          }
        }}
      />
      {err && <p className="text-[10.5px] text-red-600">{err}</p>}
    </div>
  );
};
