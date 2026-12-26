/**
 * Pure document helpers for schema v1 (contract §1–§3): defaults, ids, widget creation, per-breakpoint
 * layouts (md/sm derived from lg until edited), source keys and client-side binding checks.
 * No I/O, no React.
 */
import { BREAKPOINT_COLUMNS } from './types';
import type {
  Binding,
  Breakpoint,
  CanvasEndpoint,
  CanvasGeometry,
  CanvasObject,
  CanvasObjectStyle,
  CanvasSettings,
  CanvasShapeKind,
  CustomSymbolDef,
  DashboardDocument,
  DashboardSettings,
  DashboardWidget,
  GridRect,
  SourceRef,
  SymbolManifest,
  WidgetTypeDef,
} from './types';

export const BREAKPOINTS: Breakpoint[] = ['lg', 'md', 'sm'];
export const BREAKPOINT_LABEL: Record<Breakpoint, string> = { lg: 'Desktop', md: 'Tablet', sm: 'Mobile' };
/** Canvas width thresholds (px): wider than lg → lg, wider than md → md, else sm (react-grid-layout semantics). */
export const BREAKPOINT_WIDTHS: Record<Breakpoint, number> = { lg: 900, md: 520, sm: 0 };
/** Logical canvas width of each breakpoint in the Studio preview. */
export const STUDIO_WIDTHS: Record<Breakpoint, number> = { lg: 1280, md: 768, sm: 390 };
export const MAX_ROWS_PER_WIDGET = 40;
/** Largest grid row a widget may start on (contract §2). */
export const MAX_Y = 2000;

export function breakpointForWidth(width: number): Breakpoint {
  if (width > BREAKPOINT_WIDTHS.lg) return 'lg';
  if (width > BREAKPOINT_WIDTHS.md) return 'md';
  return 'sm';
}

export const DEFAULT_SETTINGS: DashboardSettings = {
  theme: { preset: 'factorix_light', accent: null, canvas: null, surface: null, text: null, radius: 12, gap: 12, font_scale: 1 },
  time_range: { kind: 'relative', last: '1h' },
  refresh: 'live',
  row_height: 40,
};

export function emptyDocument(): DashboardDocument {
  return { schema_version: 1, settings: structuredCloneSafe(DEFAULT_SETTINGS), variables: [], widgets: [] };
}

export function structuredCloneSafe<T>(v: T): T {
  return JSON.parse(JSON.stringify(v)) as T;
}

export const DEFAULT_CANVAS_SETTINGS: CanvasSettings = {
  width: 1920,
  height: 1080,
  scale_mode: 'fit',
  background: null,
  grid_size: 10,
  snap: true,
};

export function emptyCanvasDocument(): DashboardDocument {
  return {
    schema_version: 2,
    settings: {
      ...structuredCloneSafe(DEFAULT_SETTINGS),
      layout_mode: 'canvas',
      canvas: { ...DEFAULT_CANVAS_SETTINGS },
    },
    variables: [],
    widgets: [],
    objects: [],
  };
}

export const DEFAULT_OBJECT_STYLE: CanvasObjectStyle = {
  fill: null,
  stroke: null,
  stroke_width: 2,
  dash: '',
  opacity: 1,
  text_color: null,
  font_size: 14,
  variant: 'schematic',
  fill_direction: 'bottom_up',
  min: 0,
  max: 100,
  show_label: true,
  show_value: true,
  image_data: null,
};

export const MAX_CUSTOM_SYMBOLS = 24;
export const MAX_DISPLAY_BINDINGS = 3;
/** Mirrors the server default (`registry.MAX_CANVAS_OBJECTS`); the server stays the authority. */
export const MAX_CANVAS_OBJECTS = 200;

export function normalizeCanvasObject(raw: Partial<CanvasObject>): CanvasObject {
  const g = (raw.geometry || {}) as Partial<CanvasGeometry>;
  const s = (raw.style || {}) as Partial<CanvasObjectStyle>;
  const out: CanvasObject = {
    id: String(raw.id || `obj_${randomSuffix()}`),
    kind: (raw.kind || 'shape') as CanvasObject['kind'],
    label: typeof raw.label === 'string' ? raw.label : '',
    geometry: {
      x: typeof g.x === 'number' && Number.isFinite(g.x) ? g.x : 0,
      y: typeof g.y === 'number' && Number.isFinite(g.y) ? g.y : 0,
      w: typeof g.w === 'number' && Number.isFinite(g.w) ? Math.max(4, g.w) : 100,
      h: typeof g.h === 'number' && Number.isFinite(g.h) ? Math.max(4, g.h) : 100,
      rotation: typeof g.rotation === 'number' && Number.isFinite(g.rotation) ? g.rotation : 0,
      z_index: typeof g.z_index === 'number' && Number.isFinite(g.z_index) ? Math.round(g.z_index) : 0,
    },
    locked: !!raw.locked,
    hidden: !!raw.hidden,
    parent_id: raw.parent_id ?? null,
    symbol_ref: raw.symbol_ref ?? null,
    shape_kind: raw.shape_kind ?? null,
    widget_id: raw.widget_id ?? null,
    text: typeof raw.text === 'string' ? raw.text : '',
    style: { ...DEFAULT_OBJECT_STYLE, ...s },
    bindings: Array.isArray(raw.bindings) ? raw.bindings : [],
    property_bindings: Array.isArray(raw.property_bindings) ? raw.property_bindings : [],
    from: raw.from ?? null,
    to: raw.to ?? null,
    route: raw.route === 'straight' ? 'straight' : 'orthogonal',
    points: Array.isArray(raw.points) ? raw.points : [],
    action: raw.action ? { kind: raw.action.kind || 'none', dashboard_id: raw.action.dashboard_id ?? null, page: raw.action.page ?? null, carry_variables: raw.action.carry_variables ?? true } : { kind: 'none', dashboard_id: null, page: null, carry_variables: true },
  };
  // Optional fields stay absent on documents that never used them, so a legacy document round-trips unchanged.
  if (typeof raw.custom_symbol_id === 'string' && raw.custom_symbol_id) out.custom_symbol_id = raw.custom_symbol_id;
  if (Array.isArray(raw.display_binding_ids)) {
    out.display_binding_ids = raw.display_binding_ids
      .filter((id): id is string => typeof id === 'string')
      .slice(0, MAX_DISPLAY_BINDINGS);
  }
  if (raw.anchor_geometry === 'rotated') out.anchor_geometry = 'rotated';
  return out;
}

function normalizeCustomSymbol(raw: unknown): CustomSymbolDef | null {
  if (!raw || typeof raw !== 'object') return null;
  const d = raw as Partial<CustomSymbolDef>;
  if (typeof d.id !== 'string' || typeof d.name !== 'string' || typeof d.image_data !== 'string') return null;
  if (!d.image_data.startsWith('data:image/png;base64,')) return null;
  const width = Number(d.width);
  const height = Number(d.height);
  if (!Number.isFinite(width) || !Number.isFinite(height) || width < 1 || height < 1) return null;
  if (width > 512 || height > 512 || d.image_data.length > 400_000) return null;
  return { id: d.id, name: d.name.slice(0, 120), width: Math.round(width), height: Math.round(height), image_data: d.image_data };
}

/** Fill anything a (legacy or partial) document lacks so the UI can rely on the full shape. */
export function normalizeDocument(raw: unknown): DashboardDocument {
  const d = (raw && typeof raw === 'object' ? raw : {}) as Partial<DashboardDocument>;
  const s = (d.settings || {}) as Partial<DashboardSettings>;
  const theme = { ...DEFAULT_SETTINGS.theme, ...(s.theme || {}) };
  const isV2 = d.schema_version === 2 || s.layout_mode === 'canvas' || Array.isArray(d.objects);
  const settings: DashboardSettings = {
    theme,
    time_range: s.time_range && (s.time_range.kind === 'relative' || s.time_range.kind === 'absolute') ? s.time_range : DEFAULT_SETTINGS.time_range,
    refresh: s.refresh || DEFAULT_SETTINGS.refresh,
    row_height: Number.isFinite(s.row_height) ? (s.row_height as number) : DEFAULT_SETTINGS.row_height,
  };
  if (isV2) {
    settings.layout_mode = s.layout_mode === 'canvas' ? 'canvas' : 'grid';
    settings.canvas = s.canvas ? { ...DEFAULT_CANVAS_SETTINGS, ...s.canvas } : s.layout_mode === 'canvas' ? { ...DEFAULT_CANVAS_SETTINGS } : null;
  }
  const out: DashboardDocument = {
    schema_version: isV2 ? 2 : 1,
    settings,
    variables: Array.isArray(d.variables) ? d.variables : [],
    widgets: Array.isArray(d.widgets)
      ? d.widgets.map((w) => ({
          ...w,
          layout: { lg: w.layout?.lg || { x: 0, y: 0, w: 3, h: 3 }, md: w.layout?.md ?? null, sm: w.layout?.sm ?? null },
          hidden: { lg: !!w.hidden?.lg, md: !!w.hidden?.md, sm: !!w.hidden?.sm },
          time: w.time && w.time.mode === 'custom' ? w.time : { mode: 'dashboard' as const },
          bindings: Array.isArray(w.bindings) ? w.bindings : [],
          ...(Array.isArray(w.property_bindings) ? { property_bindings: w.property_bindings } : {}),
          options: w.options && typeof w.options === 'object' ? w.options : {},
        }))
      : [],
  };
  if (isV2) {
    out.objects = Array.isArray(d.objects) ? d.objects.map(normalizeCanvasObject) : [];
    const custom = Array.isArray(d.custom_symbols)
      ? d.custom_symbols.map(normalizeCustomSymbol).filter((c): c is CustomSymbolDef => c !== null).slice(0, MAX_CUSTOM_SYMBOLS)
      : [];
    if (custom.length) out.custom_symbols = custom;
  }
  return out;
}

// ------------------------------------------------------------------ ids

const ID_CHARS = 'abcdefghijklmnopqrstuvwxyz0123456789';
function randomSuffix(n = 6): string {
  let out = '';
  const buf = new Uint8Array(n);
  if (typeof crypto !== 'undefined' && crypto.getRandomValues) crypto.getRandomValues(buf);
  else for (let i = 0; i < n; i++) buf[i] = Math.floor(Math.random() * 256);
  for (let i = 0; i < n; i++) out += ID_CHARS[buf[i] % ID_CHARS.length];
  return out;
}

export function newWidgetId(doc: DashboardDocument): string {
  const used = new Set(doc.widgets.map((w) => w.id));
  for (;;) {
    const id = `w_${randomSuffix()}`;
    if (!used.has(id)) return id;
  }
}

export function newBindingId(widget: DashboardWidget): string {
  const used = new Set(widget.bindings.map((b) => b.id));
  for (let i = 1; ; i++) if (!used.has(`b_${i}`)) return `b_${i}`;
}

export const VARIABLE_ID_RE = /^[a-z][a-z0-9_]{0,39}$/;

// ------------------------------------------------------------------ layout

export function minSize(def: WidgetTypeDef | undefined, bp: Breakpoint): { w: number; h: number } {
  const cols = BREAKPOINT_COLUMNS[bp];
  const w = Math.max(1, Math.min(def?.min_size.w ?? 1, cols));
  const h = Math.max(1, def?.min_size.h ?? 1);
  return { w, h };
}

export function clampRect(r: GridRect, bp: Breakpoint, def: WidgetTypeDef | undefined): GridRect {
  const cols = BREAKPOINT_COLUMNS[bp];
  const min = minSize(def, bp);
  const w = Math.max(min.w, Math.min(cols, Math.round(r.w) || min.w));
  const h = Math.max(min.h, Math.min(MAX_ROWS_PER_WIDGET, Math.round(r.h) || min.h));
  const x = Math.max(0, Math.min(cols - w, Math.round(r.x) || 0));
  const y = Math.min(MAX_Y, Math.max(0, Math.round(r.y) || 0));
  return { x, y, w, h };
}

function byPosition(a: GridRect, b: GridRect): number {
  return a.y - b.y || a.x - b.x;
}

/**
 * Rectangles of every widget at a breakpoint. Explicit layouts are used as stored; a null md layout is
 * derived from lg (x/w halved), a null sm layout stacks the widgets in lg reading order.
 */
export function rectsFor(widgets: DashboardWidget[], defs: Map<string, WidgetTypeDef>, bp: Breakpoint): Map<string, GridRect> {
  const out = new Map<string, GridRect>();
  if (bp === 'lg') {
    for (const w of widgets) out.set(w.id, clampRect(w.layout.lg, 'lg', defs.get(w.type)));
    return out;
  }
  if (bp === 'md') {
    // Explicit tablet rects as stored; the others flow in Desktop reading order, half width, row by row
    // (widgets of one Desktop row stay side by side while they fit in 6 columns).
    let bottom = 0;
    for (const w of widgets) {
      if (!w.layout.md) continue;
      const r = clampRect(w.layout.md, 'md', defs.get(w.type));
      out.set(w.id, r);
      bottom = Math.max(bottom, r.y + r.h);
    }
    const rest = widgets.filter((w) => !w.layout.md).sort((a, b) => byPosition(a.layout.lg, b.layout.lg));
    let cx = 0;
    let cy = bottom;
    let rowH = 0;
    for (const w of rest) {
      const def = defs.get(w.type);
      const min = minSize(def, 'md');
      const width = Math.max(min.w, Math.min(6, Math.ceil(w.layout.lg.w / 2)));
      const h = Math.max(min.h, w.layout.lg.h);
      if (cx + width > 6) {
        cy += rowH;
        cx = 0;
        rowH = 0;
      }
      out.set(w.id, { x: cx, y: cy, w: width, h });
      cx += width;
      rowH = Math.max(rowH, h);
    }
    return out;
  }
  let bottom = 0;
  for (const w of widgets) {
    if (!w.layout.sm) continue;
    const r = clampRect(w.layout.sm, 'sm', defs.get(w.type));
    out.set(w.id, r);
    bottom = Math.max(bottom, r.y + r.h);
  }
  const rest = widgets.filter((w) => !w.layout.sm).sort((a, b) => byPosition(a.layout.lg, b.layout.lg));
  for (const w of rest) {
    const def = defs.get(w.type);
    const h = Math.max(minSize(def, 'sm').h, w.layout.lg.h);
    out.set(w.id, { x: 0, y: bottom, w: 1, h });
    bottom += h;
  }
  return out;
}

export function isBreakpointCustomized(doc: DashboardDocument, bp: Breakpoint): boolean {
  if (bp === 'lg') return true;
  return doc.widgets.some((w) => w.layout[bp] !== null);
}

/** First free row below every widget of the lg layout. */
export function bottomOf(doc: DashboardDocument, bp: Breakpoint, defs: Map<string, WidgetTypeDef>): number {
  let bottom = 0;
  rectsFor(doc.widgets, defs, bp).forEach((r) => {
    bottom = Math.max(bottom, r.y + r.h);
  });
  return bottom;
}

function findDesktopPlacement(doc: DashboardDocument, defs: Map<string, WidgetTypeDef>, w: number, h: number): { x: number; y: number } {
  const rects = Array.from(rectsFor(doc.widgets, defs, 'lg').values());
  if (!rects.length) return { x: 0, y: 0 };
  const cols = BREAKPOINT_COLUMNS.lg;
  let lastRowY = 0;
  for (const r of rects) lastRowY = Math.max(lastRowY, r.y);
  const overlaps = (x: number, y: number) =>
    rects.some((r) => x < r.x + r.w && x + w > r.x && y < r.y + r.h && y + h > r.y);
  for (let x = 0; x + w <= cols; x++) {
    if (!overlaps(x, lastRowY)) return { x, y: lastRowY };
  }
  return { x: 0, y: bottomOf(doc, 'lg', defs) };
}

export function createWidget(def: WidgetTypeDef, doc: DashboardDocument, defs: Map<string, WidgetTypeDef>, at?: { bp: Breakpoint; x: number; y: number }): DashboardWidget {
  const size = def.default_size;
  const placed = at?.bp === 'lg' ? { x: at.x, y: at.y } : findDesktopPlacement(doc, defs, size.w, size.h);
  const lg = clampRect({ x: placed.x, y: placed.y, w: size.w, h: size.h }, 'lg', def);
  return {
    id: newWidgetId(doc),
    type: def.type,
    version: def.version,
    title: def.data.max_bindings > 0 ? def.label : def.type === 'text' || def.type === 'divider' || def.type === 'image' ? '' : def.label,
    layout: { lg, md: null, sm: null },
    hidden: { lg: false, md: false, sm: false },
    time: { mode: 'dashboard' },
    bindings: [],
    options: {},
  };
}

export function duplicateWidgetIn(doc: DashboardDocument, widget: DashboardWidget, defs: Map<string, WidgetTypeDef>): DashboardWidget {
  const copy = structuredCloneSafe(widget);
  copy.id = newWidgetId(doc);
  copy.title = widget.title ? `${widget.title} (copy)`.slice(0, 120) : widget.title;
  for (const bp of BREAKPOINTS) {
    const rect = widget.layout[bp];
    if (!rect) continue;
    copy.layout[bp] = { ...rect, y: bottomOf(doc, bp, defs) };
  }
  return copy;
}

/** Store the grid result of a drag/resize at one breakpoint (every visible widget gets an explicit rect). */
export function applyGridLayout(
  doc: DashboardDocument,
  bp: Breakpoint,
  items: Array<{ i: string; x: number; y: number; w: number; h: number }>,
  defs: Map<string, WidgetTypeDef>,
): DashboardDocument {
  const byId = new Map(items.map((it) => [it.i, it]));
  let changed = false;
  const widgets = doc.widgets.map((w) => {
    const it = byId.get(w.id);
    if (!it) return w;
    const rect = clampRect({ x: it.x, y: it.y, w: it.w, h: it.h }, bp, defs.get(w.type));
    const cur = w.layout[bp];
    if (cur && cur.x === rect.x && cur.y === rect.y && cur.w === rect.w && cur.h === rect.h) return w;
    changed = true;
    return { ...w, layout: { ...w.layout, [bp]: rect } };
  });
  return changed ? { ...doc, widgets } : doc;
}

export function resetBreakpoint(doc: DashboardDocument, bp: 'md' | 'sm'): DashboardDocument {
  return { ...doc, widgets: doc.widgets.map((w) => ({ ...w, layout: { ...w.layout, [bp]: null } })) };
}

// ------------------------------------------------------------------ sources

export function sourceKey(s: SourceRef): string {
  switch (s.kind) {
    case 'signal':
      return `signal:${s.signal_id}`;
    case 'model_field':
      return s.point_id || s.field_id
        ? JSON.stringify([s.kind, s.model_id, s.field_path, s.point_id, s.field_id])
        : `model_field:${s.model_id}:${s.field_path}`;
    case 'signal_key':
      return `signal_key:${s.variable}:${s.key}`;
    case 'role':
      return `role:${s.role}`;
    default:
      return 'invalid';
  }
}

export function sourceFromToken(token: string, kind: 'signal' | 'model_field'): SourceRef | null {
  if (kind === 'signal') return token ? { kind: 'signal', signal_id: token } : null;
  const m = /^mod:([^:]+):(.+)$/.exec(token);
  return m ? { kind: 'model_field', model_id: m[1], field_path: m[2] } : null;
}

export function newBinding(widget: DashboardWidget, source: SourceRef, role?: string): Binding {
  const b: Binding = { id: newBindingId(widget), source, label: null, color: null, unit: null, scale: 1, offset: 0 };
  if (role) b.role = role;
  return b;
}

// ------------------------------------------------------------------ client-side checks (the server validates too)

export interface LocalIssue {
  severity: 'error' | 'warning';
  message: string;
}

export function bindingIssues(widget: DashboardWidget, def: WidgetTypeDef | undefined): LocalIssue[] {
  if (!def) return [{ severity: 'error', message: `Widget type “${widget.type}” is not available on this server.` }];
  const out: LocalIssue[] = [];
  const { min_bindings: min, max_bindings: max, roles } = def.data;
  const n = widget.bindings.length;
  if (max === 0) return out;
  if (n < min) out.push({ severity: 'error', message: min === 1 ? 'Choose a data source.' : `Choose at least ${min} data sources.` });
  if (n > max) out.push({ severity: 'error', message: `This widget takes at most ${max} data source${max === 1 ? '' : 's'}; remove ${n - max}.` });
  if (roles?.length) {
    for (const r of roles) {
      const count = widget.bindings.filter((b) => b.role === r.id).length;
      if (r.required && count === 0) out.push({ severity: 'error', message: `“${r.label}” needs a data source.` });
      if (r.max !== undefined && count > r.max) out.push({ severity: 'error', message: `“${r.label}” takes at most ${r.max} source${r.max === 1 ? '' : 's'}.` });
    }
    const unknown = widget.bindings.filter((b) => !b.role || !roles.some((r) => r.id === b.role));
    if (unknown.length) out.push({ severity: 'error', message: `${unknown.length} source${unknown.length === 1 ? ' has' : 's have'} no role; pick one.` });
  }
  if (widget.bindings.some((b) => b.source.kind === 'role')) out.push({ severity: 'error', message: 'A template role is not mapped to a source yet.' });
  return out;
}

export function optionIssues(widget: DashboardWidget): LocalIssue[] {
  const out: LocalIssue[] = [];
  const opts = widget.options || {};
  const mappings = Array.isArray(opts.mappings) ? opts.mappings : [];
  mappings.forEach((raw, idx) => {
    if (!raw || typeof raw !== 'object') return;
    const m = raw as { kind?: string; from?: number | null; to?: number | null };
    if (m.kind === 'range' && typeof m.from === 'number' && typeof m.to === 'number' && m.from >= m.to) {
      out.push({ severity: 'error', message: `Mapping #${idx + 1}: range 'from' must be strictly smaller than 'to'.` });
    }
  });
  const thresholds = Array.isArray(opts.thresholds) ? opts.thresholds : [];
  const seen = new Set<number>();
  thresholds.forEach((raw, idx) => {
    if (!raw || typeof raw !== 'object') return;
    const v = (raw as { value?: unknown }).value;
    if (typeof v === 'number' && Number.isFinite(v)) {
      if (seen.has(v)) {
        out.push({ severity: 'error', message: `Threshold #${idx + 1}: duplicate threshold value (${v}).` });
      }
      seen.add(v);
    }
  });
  return out;
}

export function documentOptionErrors(doc: DashboardDocument): string[] {
  const errors: string[] = [];
  for (const w of doc.widgets) {
    for (const iss of optionIssues(w)) {
      if (iss.severity === 'error') {
        errors.push(`${w.title || w.type}: ${iss.message}`);
      }
    }
  }
  return errors;
}

export function documentBytes(doc: DashboardDocument): number {
  try {
    return new Blob([JSON.stringify(doc)]).size;
  } catch {
    return JSON.stringify(doc).length;
  }
}

// ------------------------------------------------------------------ Schema v2 Coordinate Canvas helpers

export const MAX_GROUP_DEPTH = 3;

export function newCanvasObjectId(doc: DashboardDocument, prefix = 'obj'): string {
  const used = new Set((doc.objects || []).map((o) => o.id));
  for (;;) {
    const id = `${prefix}_${randomSuffix()}`;
    if (!used.has(id)) return id;
  }
}

function nextZIndex(doc: DashboardDocument): number {
  const zs = (doc.objects || []).map((o) => o.geometry.z_index);
  return zs.length ? Math.max(...zs) + 1 : 1;
}

export function createCanvasSymbolObject(
  doc: DashboardDocument,
  sym: SymbolManifest,
  at?: { x: number; y: number },
  pidFeatures = false,
): CanvasObject {
  const snap = doc.settings.canvas?.snap ? (doc.settings.canvas?.grid_size ?? 10) : 1;
  const x = Math.round(((at?.x ?? 120) - sym.default_size.w / 2) / snap) * snap;
  const y = Math.round(((at?.y ?? 120) - sym.default_size.h / 2) / snap) * snap;
  // The new schema fields are only written when the registry advertises the capability, so an
  // older backend can still save a dashboard whose symbols were created by this bundle.
  const modern = pidFeatures
    ? {
        action: { kind: 'live_data' as const, dashboard_id: null, page: null, carry_variables: true },
        display_binding_ids: [] as string[],
      }
    : {};
  return normalizeCanvasObject({
    id: newCanvasObjectId(doc, 'sym'),
    kind: 'symbol',
    label: sym.display_name,
    symbol_ref: { id: sym.id, version: sym.version || 1 },
    geometry: { x: Math.max(0, x), y: Math.max(0, y), w: sym.default_size.w, h: sym.default_size.h, rotation: 0, z_index: nextZIndex(doc) },
    style: { ...DEFAULT_OBJECT_STYLE, variant: sym.variants[0] || 'schematic' },
    ...modern,
  });
}

/** A dashboard-scoped imported PNG placed on the canvas; the image bytes stay in `custom_symbols`. */
export function createCanvasCustomSymbolObject(
  doc: DashboardDocument,
  def: CustomSymbolDef,
  at?: { x: number; y: number },
): CanvasObject {
  const snap = doc.settings.canvas?.snap ? (doc.settings.canvas?.grid_size ?? 10) : 1;
  const x = Math.round(((at?.x ?? 160) - def.width / 2) / snap) * snap;
  const y = Math.round(((at?.y ?? 160) - def.height / 2) / snap) * snap;
  return normalizeCanvasObject({
    id: newCanvasObjectId(doc, 'img'),
    kind: 'image',
    label: def.name,
    custom_symbol_id: def.id,
    geometry: { x: Math.max(0, x), y: Math.max(0, y), w: def.width, h: def.height, rotation: 0, z_index: nextZIndex(doc) },
    action: { kind: 'live_data', dashboard_id: null, page: null, carry_variables: true },
    display_binding_ids: [],
  });
}

export function createCanvasShapeObject(
  doc: DashboardDocument,
  shape: CanvasShapeKind | 'label',
  at?: { x: number; y: number },
): CanvasObject {
  const isLabel = shape === 'label';
  const w = isLabel ? 180 : shape === 'line' || shape === 'arrow' ? 160 : 120;
  const h = isLabel ? 40 : shape === 'line' || shape === 'arrow' ? 24 : 80;
  return normalizeCanvasObject({
    id: newCanvasObjectId(doc, isLabel ? 'lbl' : 'shp'),
    kind: isLabel ? 'label' : 'shape',
    label: isLabel ? 'Text label' : shape.replace(/_/g, ' '),
    shape_kind: isLabel ? null : shape,
    text: isLabel ? 'Process Label' : '',
    geometry: { x: at?.x ?? 140, y: at?.y ?? 140, w, h, rotation: 0, z_index: nextZIndex(doc) },
  });
}

export function createCanvasWidgetObject(
  doc: DashboardDocument,
  widget: DashboardWidget,
  at?: { x: number; y: number },
): CanvasObject {
  return normalizeCanvasObject({
    id: newCanvasObjectId(doc, 'wobj'),
    kind: 'widget',
    label: widget.title || widget.type,
    widget_id: widget.id,
    geometry: {
      x: at?.x ?? 80,
      y: at?.y ?? 80,
      w: Math.max(180, widget.layout.lg.w * 80),
      h: Math.max(120, widget.layout.lg.h * (doc.settings.row_height || 40)),
      rotation: 0,
      z_index: nextZIndex(doc),
    },
  });
}

export function createCanvasConnectorObject(
  doc: DashboardDocument,
  from: CanvasEndpoint,
  to: CanvasEndpoint,
  route: 'straight' | 'orthogonal' = 'orthogonal',
): CanvasObject {
  return normalizeCanvasObject({
    id: newCanvasObjectId(doc, 'conn'),
    kind: 'connector',
    label: 'Pipe / Flow',
    from,
    to,
    route,
    geometry: { x: 0, y: 0, w: 10, h: 10, rotation: 0, z_index: Math.min(0, nextZIndex(doc)) },
    style: { ...DEFAULT_OBJECT_STYLE, stroke: '#64748B', stroke_width: 3 },
  });
}

/** Remove canvas objects and every connector that referenced them (shared by canvas, Inspector and Layers). */
export function removeCanvasObjects(doc: DashboardDocument, ids: Iterable<string>): DashboardDocument {
  const del = new Set(ids);
  if (!del.size) return doc;
  const objects = doc.objects || [];
  const widgetIds = new Set(
    objects.filter((o) => del.has(o.id) && o.kind === 'widget' && o.widget_id).map((o) => o.widget_id!),
  );
  const kept = objects
    .filter((o) => {
      if (del.has(o.id)) return false;
      if (o.kind === 'connector' && ((o.from?.object_id && del.has(o.from.object_id)) || (o.to?.object_id && del.has(o.to.object_id)))) return false;
      return true;
    })
    .map((o) => (o.parent_id && del.has(o.parent_id) ? { ...o, parent_id: null } : o));
  return {
    ...doc,
    objects: kept,
    ...(widgetIds.size ? { widgets: doc.widgets.filter((w) => !widgetIds.has(w.id)) } : {}),
  };
}

/** Drop a binding and every reference to it, so the object stays valid in one undo step. */
export function removeObjectBinding(obj: CanvasObject, bindingId: string): CanvasObject {
  const next: CanvasObject = {
    ...obj,
    bindings: obj.bindings.filter((b) => b.id !== bindingId),
    property_bindings: obj.property_bindings.filter((pb) => pb.binding_id !== bindingId),
  };
  if (obj.display_binding_ids) {
    next.display_binding_ids = obj.display_binding_ids.filter((id) => id !== bindingId);
  }
  return next;
}

/** Convert a v1/v2 Grid document into a Schema v2 Coordinate Canvas copy without losing widgets. */
export function gridToCanvasDocument(doc: DashboardDocument, defs: Map<string, WidgetTypeDef>): DashboardDocument {
  const copy = structuredCloneSafe(doc);
  const canvasW = copy.settings.canvas?.width || 1920;
  const colW = (canvasW - 48) / BREAKPOINT_COLUMNS.lg;
  const rowH = copy.settings.row_height || 40;
  const existing = new Set((copy.objects || []).filter((o) => o.kind === 'widget' && o.widget_id).map((o) => o.widget_id!));
  const objects: CanvasObject[] = [...(copy.objects || [])];
  const rects = rectsFor(copy.widgets, defs, 'lg');
  copy.widgets.forEach((w, idx) => {
    if (existing.has(w.id)) return;
    const r = rects.get(w.id) || w.layout.lg;
    objects.push(
      normalizeCanvasObject({
        id: newCanvasObjectId({ ...copy, objects }, 'wobj'),
        kind: 'widget',
        label: w.title || defs.get(w.type)?.label || w.type,
        widget_id: w.id,
        geometry: {
          x: Math.round(24 + r.x * colW),
          y: Math.round(24 + r.y * (rowH + 10)),
          w: Math.max(120, Math.round(r.w * colW - 12)),
          h: Math.max(80, Math.round(r.h * rowH + (r.h - 1) * 10)),
          rotation: 0,
          z_index: idx + 1,
        },
      }),
    );
  });
  return {
    schema_version: 2,
    settings: {
      ...copy.settings,
      layout_mode: 'canvas',
      canvas: copy.settings.canvas ? { ...copy.settings.canvas } : { ...DEFAULT_CANVAS_SETTINGS },
    },
    variables: copy.variables,
    widgets: copy.widgets,
    objects,
  };
}

export function objectDepth(objects: CanvasObject[], id: string): number {
  const byId = new Map(objects.map((o) => [o.id, o]));
  let depth = 0;
  const seen = new Set<string>();
  let cur = byId.get(id)?.parent_id ?? null;
  while (cur && !seen.has(cur) && depth <= MAX_GROUP_DEPTH + 2) {
    seen.add(cur);
    depth++;
    cur = byId.get(cur)?.parent_id ?? null;
  }
  return depth;
}

export function groupCanvasObjects(doc: DashboardDocument, ids: string[]): DashboardDocument {
  const objects = doc.objects || [];
  const selected = objects.filter((o) => ids.includes(o.id) && !o.locked);
  if (selected.length < 2) return doc;
  // Grouping increases subtree depth by 1; enforce MAX_GROUP_DEPTH
  const maxSubDepth = (id: string, curDepth = 0): number => {
    const children = objects.filter((o) => o.parent_id === id);
    if (!children.length) return curDepth;
    return Math.max(...children.map((c) => maxSubDepth(c.id, curDepth + 1)));
  };
  const baseDepth = selected[0].parent_id ? objectDepth(objects, selected[0].parent_id) + 1 : 0;
  if (Math.max(...selected.map((s) => baseDepth + 1 + maxSubDepth(s.id))) > MAX_GROUP_DEPTH) return doc;

  const minX = Math.min(...selected.map((o) => o.geometry.x));
  const minY = Math.min(...selected.map((o) => o.geometry.y));
  const maxX = Math.max(...selected.map((o) => o.geometry.x + o.geometry.w));
  const maxY = Math.max(...selected.map((o) => o.geometry.y + o.geometry.h));
  const groupId = newCanvasObjectId(doc, 'grp');
  const commonParent = selected.every((o) => o.parent_id === selected[0].parent_id) ? selected[0].parent_id : null;
  const groupObj = normalizeCanvasObject({
    id: groupId,
    kind: 'group',
    label: `Group (${selected.length})`,
    parent_id: commonParent,
    geometry: { x: minX, y: minY, w: Math.max(20, maxX - minX), h: Math.max(20, maxY - minY), rotation: 0, z_index: Math.min(...selected.map((o) => o.geometry.z_index)) },
  });
  const selSet = new Set(ids);
  return {
    ...doc,
    objects: [
      ...objects.map((o) => (selSet.has(o.id) ? { ...o, parent_id: groupId } : o)),
      groupObj,
    ],
  };
}

export function ungroupCanvasObject(doc: DashboardDocument, groupId: string): DashboardDocument {
  const objects = doc.objects || [];
  const grp = objects.find((o) => o.id === groupId && o.kind === 'group');
  if (!grp) return doc;
  return {
    ...doc,
    objects: objects
      .filter((o) => o.id !== groupId)
      .map((o) => (o.parent_id === groupId ? { ...o, parent_id: grp.parent_id } : o)),
  };
}
