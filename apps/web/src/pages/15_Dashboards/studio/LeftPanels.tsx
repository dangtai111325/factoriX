/**
 * Left panel of the Studio: Widgets (registry by category, click or drag), Data (source picker with
 * "Add to selected widget"), Variables (resource variables) and Settings (theme, defaults, grid).
 */
import React, { useMemo, useState } from 'react';
import { countLabel } from '../../../lib/countLabel';
import { EmptySymbols } from './StudioPrompts';
import { bindingHint, nextRole, roleRemaining, sourceRequirement, widgetMatches } from '../../../features/dashboard/studioGuidance';
import { filterSymbols, industryKeywords, type ShelfFilter, type SymbolShelf } from '../../../features/dashboard/symbolLibrary';
import { Star, Eye, EyeOff, Lock, Pencil, Plus, Shapes, Trash2, Unlock, Upload } from 'lucide-react';
import { Button } from '../../../components/common/Button';
import { ConfirmDialog } from '../../../components/common/ConfirmDialog';
import { Dialog } from '../../13_DataModels/ui';
import { SearchInput } from '../../historian/hsUi';
import { SymbolDrawing } from '../../../features/dashboard/canvas/SymbolRenderer';
import { RegistryIcon } from '../../../features/dashboard/icons';
import { setDraggingWidgetType } from '../../../features/dashboard/components/DashboardCanvas';
import { RefreshSelect, ResourceSelect, TimeRangePicker } from '../../../features/dashboard/components/controls';
import { dashboardUsage, normalizeSearch } from '../../../features/dashboard/sourceSearch';
import { SourcePicker, type SourceNavigation } from '../../../features/dashboard/components/SourcePicker';
import { VARIABLE_ID_RE } from '../../../features/dashboard/document';
import { CATEGORY_LABEL, CATEGORY_ORDER, useSymbolTypes } from '../../../features/dashboard/registry';
import type { CatalogState } from '../../../features/dashboard/sources';
import { BUILTIN_TOKENS, THEME_PRESET_LABEL, isHexColor, presetTokens } from '../../../features/dashboard/theme';
import type {
  CanvasObject,
  CanvasShapeKind,
  CustomSymbolDef,
  DashboardDocument,
  DashboardSettings,
  DashboardVariable,
  DashboardWidget,
  SourceItem,
  SourceResource,
  SymbolManifest,
  ThemePreset,
  ThemePresetId,
  ThemeSettings,
  WidgetTypeDef,
} from '../../../features/dashboard/types';
import { ColorEditor } from './OptionEditors';

const inputCls = 'w-full h-8 px-2.5 border border-[#D4DFEC] rounded-lg text-[12px] bg-white text-[#111B37] focus:outline-none focus:border-blue-500 focus:ring-2 focus:ring-blue-100';

// ------------------------------------------------------------------ widgets

export const WidgetsPanel: React.FC<{
  defs: WidgetTypeDef[];
  disabled: boolean;
  limit: number;
  onAdd: (def: WidgetTypeDef) => void;
}> = ({ defs, disabled, limit, onAdd }) => {
  const [q, setQ] = useState('');
  const needle = q.trim();
  const [category, setCategory] = useState('');
  const groups = useMemo(() => {
    const out = new Map<string, WidgetTypeDef[]>();
    for (const d of defs) {
      if (category && category !== d.category) continue;
      if (needle && !widgetMatches(d, needle, CATEGORY_LABEL[d.category] || d.category)) continue;
      const arr = out.get(d.category) || [];
      arr.push(d);
      out.set(d.category, arr);
    }
    const order = [...CATEGORY_ORDER, ...Array.from(out.keys()).filter((k) => !CATEGORY_ORDER.includes(k as WidgetTypeDef['category']))];
    return order.filter((k) => out.has(k)).map((k) => [k, out.get(k)!] as const);
  }, [defs, needle, category]);
  return (
    <div className="flex flex-col min-h-0 h-full">
      <div className="p-2.5 border-b border-[#E3EAF3] space-y-1.5">
        <SearchInput value={q} onChange={setQ} placeholder="Try trend, FFT or áp suất" ariaLabel="Search widgets" />
        <div className="flex items-center gap-2 text-[11px] text-slate-700">
          <select aria-label="Widget category" value={category} onChange={e => setCategory(e.target.value)}
            className="min-w-0 flex-1 rounded border border-slate-300 bg-white h-8 px-1">
            <option value="">All categories</option>
            {CATEGORY_ORDER.filter(key => defs.some(d => d.category === key)).map(key =>
              <option key={key} value={key}>{CATEGORY_LABEL[key]}</option>)}
          </select>
          <span role="status">{groups.reduce((n, [, list]) => n + list.length, 0)} of {defs.length}</span>
          {(needle || category) && <button type="button" className="underline" onClick={() => { setQ(''); setCategory(''); }}>Reset</button>}
        </div>
        <p className="text-[10px] text-[#94A3B8]">{disabled ? `The limit of ${limit} widgets is reached. Delete one to add another.` : 'Click to add at the bottom, or drag onto the canvas.'}</p>
      </div>
      <div className="flex-1 min-h-0 overflow-y-auto p-2 space-y-3">
        {groups.map(([cat, list]) => (
          <section key={cat}>
            <h3 className="px-1 text-[10px] font-bold uppercase tracking-wider text-[#94A3B8] mb-1">{CATEGORY_LABEL[cat as WidgetTypeDef['category']] || cat}</h3>
            <div className="grid grid-cols-1 gap-1">
              {list.map((d) => (
                <button
                  key={d.type}
                  type="button"
                  draggable={!disabled}
                  disabled={disabled}
                  onDragStart={(e) => {
                    e.dataTransfer.setData('text/plain', d.type);
                    e.dataTransfer.effectAllowed = 'copy';
                    setDraggingWidgetType({ type: d.type, w: d.default_size.w, h: d.default_size.h });
                  }}
                  onDragEnd={() => window.setTimeout(() => setDraggingWidgetType(null), 0)}
                  onClick={() => onAdd(d)}
                  title={d.description}
                  className="w-full flex items-start gap-2 p-2 rounded-lg border border-[#E3EAF3] bg-white text-left hover:border-[#9FB4D1] hover:bg-[#F9FAFD] disabled:opacity-50 disabled:cursor-not-allowed cursor-grab active:cursor-grabbing focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-300"
                >
                  <span className="w-7 h-7 rounded-md bg-[#EEF5FF] text-[#134074] flex items-center justify-center shrink-0" aria-hidden="true">
                    <RegistryIcon name={d.icon} className="w-4 h-4" />
                  </span>
                  <span className="min-w-0">
                    <span className="block text-[12px] font-semibold text-[#111B37] truncate">{d.label}</span>
                    <span className="block text-[11px] text-[#526580] line-clamp-2 leading-snug">{d.description}</span>
                    {!!d.data.max_bindings && <span className="block mt-1 text-[10px] font-medium text-blue-800">{sourceRequirement(d)}</span>}
                  </span>
                </button>
              ))}
            </div>
          </section>
        ))}
        {groups.length === 0 && <p className="px-2 py-6 text-center text-[12px] text-[#657794]">No matching widgets. Reset the filters or try a task such as “trend”.</p>}
      </div>
    </div>
  );
};

// ------------------------------------------------------------------ data

export const DataPanel: React.FC<{
  navigation: SourceNavigation;
  document: DashboardDocument;
  batch?: { remaining: number; add: (items: SourceItem[]) => void };
  selected: DashboardWidget | null;
  selectedDef: WidgetTypeDef | undefined;
  onAdd: (item: SourceItem, role?: string) => void;
}> = ({ navigation, document, batch, selected, selectedDef, onAdd }) => {
  const usage = useMemo(() => dashboardUsage(document), [document]);
  const max = selectedDef?.data.max_bindings ?? 0;
  const full = selected ? selected.bindings.length >= max : true;
  const used = useMemo(
    () =>
      new Set(
        (selected?.bindings || []).map((b) =>
          b.source.kind === 'signal' ? b.source.signal_id : b.source.kind === 'model_field' ? `mod:${b.source.model_id}:${b.source.field_path}` : '',
        ),
      ),
    [selected],
  );
  const roles = selectedDef?.data.roles;
  const preferredRole = selected ? nextRole(roles ?? null, selected.bindings) : undefined;
  const canBind = !!selected && max > 0 && !full && (!roles?.length || !!preferredRole);
  return (
    <div className="flex flex-col min-h-0 h-full">
      <div className="px-2.5 py-2 border-b border-[#E3EAF3] text-[11px] text-[#657794]">
        {!selected ? (
          'Select a widget on the canvas, then pick its data here.'
        ) : max === 0 ? (
          `“${selected.title || selectedDef?.label}” shows no data.`
        ) : full ? (
          `“${selected.title || selectedDef?.label}” already has ${max} source${max === 1 ? '' : 's'} (its maximum).`
        ) : (
          <>
            Adding to <strong className="text-[#111B37]">{selected.title || selectedDef?.label}</strong> ({selected.bindings.length}/{max})
            {!selected.bindings.length && selectedDef && <p className="mt-1">{bindingHint(selectedDef)}</p>}
            <p className="mt-1 text-slate-700">Select to preview. Double-click or press Enter to add{preferredRole ? ' as ' + roles?.find(r => r.id === preferredRole)?.label : ''}.</p>
          </>
        )}
      </div>
      <SourcePicker
        navigation={navigation}
        className="flex-1"
        acceptKinds={selectedDef?.data.value_kinds || []}
        usage={usage}
        batch={canBind && !roles?.length ? batch : undefined}
        selectedToken={navigation.selection[navigation.tab]}
        onSelect={(item) => navigation.setSelection((prev) => ({ ...prev, [item ? (item.kind === 'model_field' ? 'model' : 'signal') : navigation.tab]: item?.token ?? null }))}
        onPick={(item) => canBind && onAdd(item, preferredRole)}
        usedTokens={used}
        actions={(item) =>
          !selected || max === 0 ? (
            <span className="text-[11px] text-[#657794]">Select a widget that shows data.</span>
          ) : roles?.length ? (
            roles.map((r) => (
              <Button key={r.id} size="sm" variant={r.id === preferredRole ? 'primary' : 'outline'} disabled={full || !roleRemaining(r, selected.bindings)} onClick={() => onAdd(item, r.id)}>
                {roleRemaining(r, selected.bindings) ? 'Add as ' + r.label : r.label + ' assigned'}
              </Button>
            ))
          ) : (
            <Button size="sm" variant="primary" disabled={full} onClick={() => onAdd(item)} title={full ? 'This widget has its maximum number of sources.' : undefined}>
              Add to selected widget
            </Button>
          )
        }
      />
    </div>
  );
};

export const VariablesPanel: React.FC<{
  doc: DashboardDocument;
  catalog: CatalogState;
  max: number;
  onChange: (variables: DashboardVariable[], coalesce?: string) => void;
}> = ({ doc, catalog, max, onChange }) => {
  const [editing, setEditing] = useState<{ index: number | null; v: DashboardVariable } | null>(null);
  const [toDelete, setToDelete] = useState<number | null>(null);
  const resources = catalog.catalog?.resources || [];
  const typeKeys = useMemo(() => Array.from(new Set(resources.map((r) => r.type_key).filter(Boolean))).sort(), [resources]);
  const usage = (id: string) =>
    doc.widgets.filter((w) => w.bindings.some((b) => b.source.kind === 'signal_key' && b.source.variable === id) || w.options.variable === id).length;

  return (
    <div className="flex flex-col min-h-0 h-full">
      <div className="p-2.5 border-b border-[#E3EAF3] space-y-1">
        <Button
          size="sm"
          variant="outline"
          icon={<Plus className="w-3.5 h-3.5" />}
          disabled={doc.variables.length >= max}
          title={doc.variables.length >= max ? `At most ${max} variables per dashboard.` : undefined}
          onClick={() => setEditing({ index: null, v: { id: '', label: '', type: 'resource', resource_type: null, default: null } })}
        >
          Add variable
        </Button>
        <p className="text-[10px] text-[#94A3B8] leading-snug">
          A variable lets viewers switch between machines in the header, for example Pump 1 and Pump 2. Bind a widget source to it with “Bind to variable” in the Data tab.
        </p>
      </div>
      <ul className="flex-1 min-h-0 overflow-y-auto p-2 space-y-1.5">
        {doc.variables.length === 0 && <li className="px-2 py-6 text-center text-[12px] text-[#657794]">No variables yet.</li>}
        {doc.variables.map((v, i) => {
          const def = v.default ? catalog.resourcesById.get(v.default) : undefined;
          const n = usage(v.id);
          return (
            <li key={v.id} className="rounded-lg border border-[#E3EAF3] bg-white p-2">
              <div className="flex items-center gap-1">
                <div className="min-w-0 flex-1">
                  <div className="text-[12px] font-semibold text-[#111B37] truncate">{v.label || v.id}</div>
                  <div className="text-[10px] text-[#657794] font-mono truncate">
                    {v.id} · {v.resource_type || 'any resource'}
                  </div>
                </div>
                <button type="button" onClick={() => setEditing({ index: i, v: { ...v } })} className="p-1.5 rounded-md text-[#657794] hover:bg-[#F1F5FA]" aria-label={`Edit variable ${v.label || v.id}`}>
                  <Pencil className="w-3.5 h-3.5" />
                </button>
                <button type="button" onClick={() => setToDelete(i)} className="p-1.5 rounded-md text-[#657794] hover:bg-red-50 hover:text-red-600" aria-label={`Delete variable ${v.label || v.id}`}>
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
              <div className="mt-1 text-[10px] text-[#94A3B8]">
                Default: {def ? def.name : v.default ? 'unknown resource' : 'none'} · used by {n} widget{n === 1 ? '' : 's'}
              </div>
            </li>
          );
        })}
      </ul>
      <VariableDialog
        state={editing}
        existing={doc.variables}
        typeKeys={typeKeys}
        resources={resources}
        onClose={() => setEditing(null)}
        onSave={(v, index) => {
          if (index === null) onChange([...doc.variables, v]);
          else onChange(doc.variables.map((x, k) => (k === index ? v : x)));
          setEditing(null);
        }}
      />
      <ConfirmDialog
        isOpen={toDelete !== null}
        title={`Delete variable “${toDelete !== null ? doc.variables[toDelete]?.label || doc.variables[toDelete]?.id : ''}”?`}
        message={
          toDelete !== null && usage(doc.variables[toDelete].id) > 0
            ? `Deleting this variable will affect ${countLabel(usage(doc.variables[toDelete].id), 'widget')}. Sources linked to it will show an error until you rebind them. You can undo the deletion.`
            : 'No widget uses it. You can undo this.'
        }
        confirmLabel="Delete"
        onCancel={() => setToDelete(null)}
        onConfirm={() => {
          if (toDelete === null) return;
          onChange(doc.variables.filter((_, k) => k !== toDelete));
          setToDelete(null);
        }}
      />
    </div>
  );
};

const VariableDialog: React.FC<{
  state: { index: number | null; v: DashboardVariable } | null;
  existing: DashboardVariable[];
  typeKeys: string[];
  resources: SourceResource[];
  onClose: () => void;
  onSave: (v: DashboardVariable, index: number | null) => void;
}> = ({ state, existing, typeKeys, resources, onClose, onSave }) => {
  const [v, setV] = useState<DashboardVariable | null>(null);
  React.useEffect(() => setV(state ? { ...state.v } : null), [state]);
  if (!state || !v) return null;
  const isNew = state.index === null;
  const idTaken = existing.some((x, k) => x.id === v.id && k !== state.index);
  const idError = !v.id ? 'Enter an id.' : !VARIABLE_ID_RE.test(v.id) ? 'Lowercase letters, digits and _, starting with a letter (max 40).' : idTaken ? 'Another variable has this id.' : null;
  const labelError = !v.label.trim() ? 'Enter a label.' : null;
  const defaultRes = v.default ? resources.find((r) => r.id === v.default) : undefined;
  const defaultWrongType = defaultRes && v.resource_type && defaultRes.type_key !== v.resource_type;
  const valid = !idError && !labelError && !defaultWrongType;
  return (
    <Dialog
      open
      onClose={onClose}
      title={isNew ? 'Add variable' : 'Edit variable'}
      width="sm"
      footer={
        <>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" disabled={!valid} onClick={() => onSave({ ...v, label: v.label.trim() }, state.index)}>
            {isNew ? 'Add' : 'Save'}
          </Button>
        </>
      }
    >
      <form
        className="space-y-3"
        onSubmit={(e) => {
          e.preventDefault();
          if (valid) onSave({ ...v, label: v.label.trim() }, state.index);
        }}
      >
        <div>
          <label htmlFor="var-label" className="block text-[12px] font-semibold text-[#334568] mb-1">
            Label
          </label>
          <input
            id="var-label"
            className={inputCls}
            value={v.label}
            maxLength={60}
            onChange={(e) => {
              const label = e.target.value;
              setV((cur) =>
                cur
                  ? {
                      ...cur,
                      label,
                      id: isNew && (!cur.id || cur.id === slug(cur.label)) ? slug(label) : cur.id,
                    }
                  : cur,
              );
            }}
            placeholder="e.g. a resource"
          />
          {labelError && v.label !== '' && <p className="text-[11px] text-red-700 mt-0.5">{labelError}</p>}
        </div>
        <div>
          <label htmlFor="var-id" className="block text-[12px] font-semibold text-[#334568] mb-1">
            Id <span className="font-normal text-[#94A3B8]">(used in links: ?var-{v.id || 'id'}=…)</span>
          </label>
          <input id="var-id" className={`${inputCls} font-mono`} value={v.id} maxLength={40} onChange={(e) => setV({ ...v, id: e.target.value.toLowerCase() })} disabled={!isNew} />
          {idError && v.id !== '' && <p className="text-[11px] text-red-700 mt-0.5">{idError}</p>}
          {!isNew && <p className="text-[10px] text-[#94A3B8] mt-0.5">The id cannot change: bindings and links refer to it.</p>}
        </div>
        <div>
          <label htmlFor="var-type" className="block text-[12px] font-semibold text-[#334568] mb-1">
            Resource type
          </label>
          <select
            id="var-type"
            className={inputCls}
            value={v.resource_type || ''}
            title="Select a resource type"
            aria-label="Select a resource type"
            onChange={(e) => setV({ ...v, resource_type: e.target.value || null })}
          >
            <option value="">Any resource</option>
            {typeKeys.map((t) => (
              <option key={t} value={t}>
                {t}
              </option>
            ))}
            {v.resource_type && !typeKeys.includes(v.resource_type) && <option value={v.resource_type}>{v.resource_type}</option>}
          </select>
          <p className="text-[10px] text-[#94A3B8] mt-0.5">Select a resource type to narrow the choices; “Any resource” offers every resource.</p>
        </div>
        <div>
          <span className="block text-[12px] font-semibold text-[#334568] mb-1">Default</span>
          <ResourceSelect ariaLabel="Default resource" value={v.default} onChange={(id) => setV({ ...v, default: id })} resources={resources} typeKey={v.resource_type} allowNone noneLabel="None" />
          {defaultWrongType && <p className="text-[11px] text-red-700 mt-0.5">The default is not a {v.resource_type}.</p>}
        </div>
      </form>
    </Dialog>
  );
};

function slug(s: string): string {
  const out = s
    .toLowerCase()
    .normalize('NFD')
    .replace(/[̀-ͯ]/g, '')
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, 40);
  return /^[a-z]/.test(out) ? out : out ? `v_${out}`.slice(0, 40) : '';
}

// ------------------------------------------------------------------ settings

export const SettingsPanel: React.FC<{
  settings: DashboardSettings;
  presets: ThemePreset[];
  description: string;
  onDescription: (d: string) => void;
  onChange: (s: DashboardSettings, coalesce?: string) => void;
  onConvertToCanvas?: () => void;
}> = ({ settings, presets, description, onDescription, onChange, onConvertToCanvas }) => {
  const t = settings.theme;
  const setTheme = (patch: Partial<ThemeSettings>, coalesce?: string) => onChange({ ...settings, theme: { ...t, ...patch } }, coalesce);
  const presetIds = (presets.length ? presets.map((p) => p.id) : (Object.keys(BUILTIN_TOKENS) as ThemePresetId[])) as ThemePresetId[];
  const tokens = presetTokens(t.preset, presets);
  return (
    <div className="flex-1 min-h-0 overflow-y-auto p-3 space-y-4">
      <section>
        <label htmlFor="set-desc" className="block text-[12px] font-semibold text-[#334568] mb-1">
          Description
        </label>
        <textarea id="set-desc" className={`${inputCls} h-auto min-h-[60px] py-1.5`} value={description} maxLength={500} onChange={(e) => onDescription(e.target.value)} />
      </section>
      <section>
        <h3 className="text-[12px] font-bold text-[#111B37] mb-1.5">Theme</h3>
        <div className="grid grid-cols-1 gap-1.5" role="radiogroup" aria-label="Theme preset">
          {presetIds.map((id) => {
            const tk = presetTokens(id, presets);
            const p = presets.find((x) => x.id === id);
            const on = t.preset === id;
            return (
              <button
                key={id}
                type="button"
                role="radio"
                aria-checked={on}
                onClick={() => setTheme({ preset: id })}
                className={`flex items-center gap-2 p-2 rounded-lg border text-left ${on ? 'border-[#2A82E7] ring-2 ring-[#2A82E7]/20' : 'border-[#E3EAF3] hover:border-[#CBD5E1]'}`}
              >
                <span className="w-10 h-7 rounded-md border border-black/10 shrink-0 flex items-end p-1 gap-0.5" style={{ background: tk.canvas }} aria-hidden="true">
                  <span className="flex-1 h-3.5 rounded-sm" style={{ background: tk.surface }} />
                  <span className="w-1.5 h-3.5 rounded-sm" style={{ background: tk.accent }} />
                </span>
                <span className="min-w-0">
                  <span className="block text-[12px] font-semibold text-[#111B37]">{p?.label || THEME_PRESET_LABEL[id] || id}</span>
                  {p?.description && <span className="block text-[10px] text-[#657794] truncate">{p.description}</span>}
                </span>
              </button>
            );
          })}
        </div>
      </section>
      <section className="space-y-2.5">
        <h3 className="text-[12px] font-bold text-[#111B37]">Theme overrides</h3>
        {(
          [
            ['accent', 'Accent'],
            ['canvas', 'Canvas background'],
            ['surface', 'Widget background'],
            ['text', 'Text'],
          ] as const
        ).map(([k, label]) => (
          <div key={k}>
            <span className="block text-[11px] font-semibold text-[#334568] mb-0.5">{label}</span>
            <ColorEditor value={t[k]} onChange={(c) => setTheme({ [k]: c && isHexColor(c) ? c : null }, `theme:${k}`)} nullable nullLabel="Preset" ctx={{ theme: tokens }} />
          </div>
        ))}
        <RangeField label="Corner radius" value={t.radius} min={0} max={24} step={1} unit="px" onChange={(v) => setTheme({ radius: v }, 'theme:radius')} />
        <RangeField label="Gap between widgets" value={t.gap} min={4} max={32} step={1} unit="px" onChange={(v) => setTheme({ gap: v }, 'theme:gap')} />
        <RangeField label="Font scale" value={t.font_scale} min={0.8} max={1.4} step={0.05} unit="×" onChange={(v) => setTheme({ font_scale: Math.round(v * 100) / 100 }, 'theme:font')} />
      </section>
      <section className="space-y-2.5">
        <h3 className="text-[12px] font-bold text-[#111B37]">Defaults for viewers</h3>
        <div>
          <span className="block text-[11px] font-semibold text-[#334568] mb-0.5">Default time range</span>
          <TimeRangePicker value={settings.time_range} onChange={(time_range) => onChange({ ...settings, time_range })} align="left" ariaLabel="Default time range" />
        </div>
        <div>
          <span className="block text-[11px] font-semibold text-[#334568] mb-0.5">History refresh</span>
          <RefreshSelect value={settings.refresh} onChange={(refresh) => onChange({ ...settings, refresh })} />
          <p className="text-[10px] text-[#94A3B8] mt-0.5">Live values always update as they arrive. “Live” also re-reads history every minute.</p>
        </div>
        <RangeField label="Row height" value={settings.row_height} min={24} max={96} step={2} unit="px" onChange={(v) => onChange({ ...settings, row_height: v }, 'row_height')} />
      </section>
      {settings.layout_mode !== 'canvas' && onConvertToCanvas && (
        <section className="pt-2 border-t border-[#E3EAF3]">
          <h3 className="text-[12px] font-bold text-[#111B37] mb-1">Process Canvas Mode (v2)</h3>
          <p className="text-[11px] text-[#657794] mb-2">Upgrade this layout to a Schema v2 free-form Process Canvas to layer industrial symbols, flow pipes, and widgets.</p>
          <Button size="sm" variant="outline" onClick={onConvertToCanvas}>
            Upgrade to Process Canvas
          </Button>
        </section>
      )}
    </div>
  );
};

// ------------------------------------------------------------------ Canvas Symbols, Shapes & Layers Panels

export const SymbolsPanel: React.FC<{
  shelf: SymbolShelf;
  onFavorite: (id: string) => void;
  onAddSymbol: (sym: SymbolManifest) => void;
  customSymbols?: CustomSymbolDef[];
  onAddCustomSymbol?: (def: CustomSymbolDef) => void;
  onImportClick?: () => void;
  customLimitReached?: boolean;
}> = ({ shelf, onFavorite, onAddSymbol, customSymbols, onAddCustomSymbol, onImportClick, customLimitReached }) => {
  const { catalog, loading, error, retry } = useSymbolTypes();
  const [q, setQ] = useState('');
  const [industry, setIndustry] = useState('');
  const [filter, setFilter] = useState<ShelfFilter>('all');
  const customMatches = (customSymbols || []).filter((c) => normalizeSearch(c.name).includes(normalizeSearch(q.trim())));
  const needle = q.trim().toLowerCase();
  const groups = useMemo(() => {
    if (!catalog) return [];
    const catLabels = new Map(catalog.categories.map((c) => [c.id, c.label]));
    const out = new Map<string, SymbolManifest[]>();
    const matches = filterSymbols(catalog.symbol_types, needle, industry, filter, shelf);
    if (filter !== 'all') return matches.length ? [[filter === 'recent' ? 'Recently used' : 'Favorites', matches] as const] : [];
    for (const s of matches) {
      const arr = out.get(s.category) || [];
      arr.push(s);
      out.set(s.category, arr);
    }
    return catalog.categories
      .filter((c) => out.has(c.id))
      .map((c) => [catLabels.get(c.id) || c.id, out.get(c.id)!] as const);
  }, [catalog, needle, industry, filter, shelf]);

  return (
    <div className="flex flex-col min-h-0 h-full">
      <div className="p-2.5 border-b border-[#E3EAF3] space-y-1">
        <SearchInput value={q} onChange={setQ} placeholder={catalog ? `Search ${catalog.symbol_types.length} symbols` : 'Search symbols'} ariaLabel="Search industrial symbols" />
        <div className="grid grid-cols-2 gap-1 text-[11px] text-[#314665]">
          <select aria-label="Filter symbols by industry" value={industry} onChange={(e) => setIndustry(e.target.value)}
            className="min-w-0 rounded border border-[#CFD9E6] bg-white h-8 px-1">
            <option value="">All industries</option>
            {Object.keys(industryKeywords).map((key) => <option key={key}>{key}</option>)}
          </select>
          <select aria-label="Symbol collection" value={filter} onChange={(e) => setFilter(e.target.value as ShelfFilter)}
            className="min-w-0 rounded border border-[#CFD9E6] bg-white h-8 px-1">
            <option value="all">All symbols</option>
            <option value="favorites">Favorites</option>
            <option value="recent">Recently used</option>
          </select>
        </div>
      </div>
      <div className="flex-1 min-h-0 overflow-y-auto p-2 space-y-3">
        {loading && <p className="text-[12px] text-[#657794] p-2">Loading symbols…</p>}
        {onImportClick && filter === 'all' && !industry && (!needle || customMatches.length > 0) && (
          <section>
            <div className="flex items-center justify-between px-1 mb-1">
              <h3 className="text-[10px] font-bold uppercase tracking-wider text-[#94A3B8]">Custom</h3>
              <button
                type="button"
                onClick={onImportClick}
                disabled={customLimitReached}
                className="flex items-center gap-1 text-[10.5px] font-semibold text-[#134074] disabled:text-[#94A3B8]"
              >
                <Upload className="w-3 h-3" /> Import symbol
              </button>
            </div>
            {customMatches.length > 0 ? (
              <div className="grid grid-cols-2 gap-1.5">
                {customMatches.map((c) => (
                  <button
                    key={c.id}
                    type="button"
                    draggable
                    aria-label={`Custom symbol ${c.name}`}
                    title={`Custom symbol · ${c.name}`}
                    onDragStart={(e) => {
                      e.dataTransfer.setData('application/fx-custom-symbol', c.id);
                      e.dataTransfer.effectAllowed = 'copy';
                    }}
                    onClick={() => onAddCustomSymbol?.(c)}
                    className="flex flex-col items-center gap-1 p-2 rounded-lg border border-[#E3EAF3] bg-white hover:border-[#9FB4D1] hover:bg-[#F9FAFD] cursor-grab active:cursor-grabbing text-center"
                  >
                    <img src={c.image_data} alt="" style={{ width: 32, height: 32, objectFit: 'contain' }} />
                    <span className="text-[10.5px] font-semibold text-[#111B37] line-clamp-1">{c.name}</span>
                  </button>
                ))}
              </div>
            ) : (
              <p className="px-1 text-[10.5px] text-[#94A3B8]">
                Import a PNG or a static SVG to reuse your own P&ID symbol on this dashboard.
              </p>
            )}
            {customLimitReached && (
              <p className="px-1 mt-1 text-[10.5px] text-amber-700">This dashboard already holds the maximum number of custom symbols.</p>
            )}
          </section>
        )}
        {!loading && !!error && <div role="alert" className="rounded border border-amber-200 bg-amber-50 p-2 text-xs text-amber-900">
          The symbol library could not load. Your draft is unchanged.
          <button type="button" className="ml-1 font-semibold underline" onClick={retry}>Retry</button>
        </div>}
        {!loading && !error && !groups.length && !(onImportClick && !industry && filter === 'all' && customMatches.length > 0) && (
          <EmptySymbols
            hint={filter === 'favorites' && !shelf.favorites.length ? 'Star a symbol to save it here.' :
              filter === 'recent' && !shelf.recent.length ? 'Add a symbol to see it here.' : 'No matching library symbols.'}
            choose={term => { setQ(term); setIndustry(''); setFilter('all'); }}
          />
        )}
        {groups.map(([cat, list]) => (
          <section key={cat}>
            <h3 className="px-1 text-[10px] font-bold uppercase tracking-wider text-[#94A3B8] mb-1">{cat}</h3>
            <div className="grid grid-cols-2 gap-1.5">
              {list.map((s) => (
                <div key={s.id} className="relative min-w-0">
                  <button
                    title={s.display_name}
                    type="button"
                    draggable
                    onDragStart={(e) => {
                      e.dataTransfer.setData('application/fx-symbol', s.id);
                      e.dataTransfer.effectAllowed = 'copy';
                    }}
                    onClick={() => onAddSymbol(s)}
                    className="flex flex-col items-center w-full gap-1 px-1 pb-2 pt-4 rounded-lg border border-[#E3EAF3] bg-white hover:border-[#9FB4D1] hover:bg-[#F9FAFD] cursor-grab active:cursor-grabbing text-center"
                  >
                    <svg width={32} height={32} viewBox={s.view_box.join(' ')} className="text-[#111B37]">
                      <SymbolDrawing manifest={s} style={{}} variant="schematic" fill="#F9FAFD" stroke="#111B37" accentColor="#2A82E7" />
                    </svg>
                    <span className="text-[10.5px] font-semibold text-[#111B37] line-clamp-2">{s.display_name}</span>
                  </button>
                  <button type="button" className="absolute right-0 top-0 p-1.5 text-[#476083] hover:text-amber-700"
                    aria-label={`Favorite ${s.display_name}`} aria-pressed={shelf.favorites.includes(s.id)}
                    onClick={() => onFavorite(s.id)}>
                    <Star size={14} className={shelf.favorites.includes(s.id) ? 'text-amber-700 fill-amber-300' : ''} />
                  </button>
                </div>
              ))}
            </div>
          </section>
        ))}
      </div>
    </div>
  );
};

const SHAPES: Array<{ id: CanvasShapeKind | 'label'; label: string }> = [
  { id: 'rect', label: 'Rectangle' },
  { id: 'rounded_rect', label: 'Rounded Box' },
  { id: 'ellipse', label: 'Ellipse' },
  { id: 'diamond', label: 'Decision Diamond' },
  { id: 'line', label: 'Line' },
  { id: 'arrow', label: 'Arrow' },
  { id: 'label', label: 'Text Label' },
];

export const ShapesPanel: React.FC<{ onAddShape: (kind: CanvasShapeKind | 'label') => void }> = ({ onAddShape }) => (
  <div className="p-2.5 space-y-2">
    <p className="text-[10px] text-[#94A3B8]">Click or drag shapes and annotation labels onto the Process Canvas.</p>
    <div className="grid grid-cols-1 gap-1.5">
      {SHAPES.map((sh) => (
        <button
          key={sh.id}
          type="button"
          draggable
          onDragStart={(e) => {
            e.dataTransfer.setData('application/fx-shape', sh.id);
            e.dataTransfer.effectAllowed = 'copy';
          }}
          onClick={() => onAddShape(sh.id)}
          className="flex items-center gap-2 p-2 rounded-lg border border-[#E3EAF3] bg-white hover:border-[#9FB4D1] hover:bg-[#F9FAFD] text-left text-[12px] font-semibold text-[#111B37]"
        >
          <Shapes className="w-4 h-4 text-[#134074]" />
          <span>{sh.label}</span>
        </button>
      ))}
    </div>
  </div>
);

export const LayersPanel: React.FC<{
  objects: CanvasObject[];
  selectedId: string | null;
  onSelect: (id: string) => void;
  onToggleHidden: (id: string) => void;
  onToggleLock: (id: string) => void;
}> = ({ objects, selectedId, onSelect, onToggleHidden, onToggleLock }) => {
  const ordered = useMemo(() => objects.slice().sort((a, b) => b.geometry.z_index - a.geometry.z_index), [objects]);
  return (
    <div className="flex-1 min-h-0 overflow-y-auto p-2 space-y-1">
      {!ordered.length && <p className="text-[11px] text-[#94A3B8] p-2">No canvas objects yet.</p>}
      {ordered.map((o) => (
        <div
          key={o.id}
          onClick={() => onSelect(o.id)}
          className={`flex items-center gap-1.5 px-2 py-1.5 rounded-md border text-[11.5px] cursor-pointer ${
            selectedId === o.id ? 'border-[#2A82E7] bg-[#EEF5FF]' : 'border-[#E3EAF3] bg-white hover:bg-[#F9FAFD]'
          }`}
        >
          <span className="text-[10px] uppercase font-mono text-[#657794] w-11 shrink-0">{o.kind.slice(0, 5)}</span>
          <span className="truncate flex-1 font-medium text-[#111B37]">{o.label || o.id}</span>
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onToggleHidden(o.id);
            }}
            className="p-0.5 text-[#657794] hover:text-[#111B37]"
            title={o.hidden ? 'Show' : 'Hide'}
          >
            {o.hidden ? <EyeOff className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}
          </button>
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onToggleLock(o.id);
            }}
            className="p-0.5 text-[#657794] hover:text-[#111B37]"
            title={o.locked ? 'Unlock' : 'Lock'}
          >
            {o.locked ? <Lock className="w-3.5 h-3.5" /> : <Unlock className="w-3.5 h-3.5" />}
          </button>
        </div>
      ))}
    </div>
  );
};

const RangeField: React.FC<{ label: string; value: number; min: number; max: number; step: number; unit: string; onChange: (v: number) => void }> = ({ label, value, min, max, step, unit, onChange }) => {
  const id = React.useId();
  return (
    <div>
      <div className="flex items-center justify-between">
        <label htmlFor={id} className="text-[11px] font-semibold text-[#334568]">
          {label}
        </label>
        <span className="text-[11px] font-mono text-[#657794]">
          {value}
          {unit}
        </span>
      </div>
      <input id={id} type="range" min={min} max={max} step={step} value={value} onChange={(e) => onChange(Number(e.target.value))} className="w-full accent-[#2A82E7]" />
    </div>
  );
};
