import { displayNumber, displayTimestamp, displayTimeZone, fromDisplayInput, offsetLabel } from '../../lib/displayFormat';
/**
 * Historian page model: series tokens, URL/view state, time ranges, point normalisation, statistics,
 * quality segments and value formatting. Pure functions only (no React), so the page and the chart
 * share one definition of "what the user is looking at".
 */
import type { HistorianQueryResponse, HistorianSeriesResult, HistorianViewSpec } from '../../lib/storagePhysicalApi';

export type HistorianMode = 'operational' | 'recorded' | 'reconstructed';
export type ChartLayout = 'overlay' | 'lanes';
export type HistorianTab = 'trend' | 'records' | 'events' | 'exports';
export type CompareOffset = '' | 'prev' | '1d' | '7d';

export const MAX_SERIES = 8;

/** Distinct, colour-blind-friendly order (blue, orange, green, purple, cyan, magenta, olive, brown). */
export const SERIES_COLORS = ['#2563EB', '#EA7A12', '#0E9F6E', '#8B5CF6', '#0891B2', '#DB2777', '#65A30D', '#92400E'] as const;

/**
 * The three history modes of the toolbar. The labels are deliberately distinct from the picker tabs
 * (Signals / Data Models / Database): Raw = every reading, Stored = the rows your recording rules kept,
 * Reconstructed = those rows drawn as a continuous timeline.
 */
export const MODES: { id: HistorianMode; label: string; short: string; explain: string }[] = [
  {
    id: 'operational',
    label: 'Raw',
    short: 'Raw',
    explain: 'Every value the collector read, exactly as stored in the raw time-series store (kept for the raw retention period). For an Edge-mirrored source, this is whatever the Edge replication policy actually sent (LATEST = latest snapshot only, FULL_HISTORY = raw history).',
  },
  {
    id: 'recorded',
    label: 'Stored',
    short: 'Stored',
    explain:
      'Only the rows your recording rules stored (on change, every reading or at an interval) in the tables of Storage Management. Dots are stored rows; the line holds each value until the next row.',
  },
  {
    id: 'reconstructed',
    label: 'Reconstructed',
    short: 'Reconstructed',
    explain:
      'The stored rows drawn as a continuous timeline: each value holds until the next stored change. Periods where the source was stale or bad stay empty instead of being filled in.',
  },
];

/** Edge replication policy explanation: LATEST mirrors the current snapshot only; history is not replicated. */
export const LATEST_POLICY_NOTE =
  'Edge replication policy is LATEST: only the latest snapshot is mirrored to Center, so stored/reconstructed history and raw points over time are not replicated. Latest is the current snapshot, never counted as stored history.';

export interface HistorianProvenance {
  owner_kind?: string | null;
  origin_installation_id?: string | null;
  origin_label?: string | null;
  link_status?: string | null;
  effective_mode?: string | null;
  fidelity?: string | null;
  read_only?: boolean;
  note?: string | null;
  [key: string]: unknown;
}

export const RANGE_PRESETS: { id: string; label: string; ms: number }[] = [
  { id: '5m', label: '5m', ms: 5 * 60e3 },
  { id: '15m', label: '15m', ms: 15 * 60e3 },
  { id: '1h', label: '1h', ms: 3600e3 },
  { id: '6h', label: '6h', ms: 6 * 3600e3 },
  { id: '24h', label: '24h', ms: 24 * 3600e3 },
  { id: '7d', label: '7d', ms: 7 * 86400e3 },
  { id: '30d', label: '30d', ms: 30 * 86400e3 },
];
const PRESET_MS = new Map(RANGE_PRESETS.map((p) => [p.id, p.ms]));
export const MAX_RANGE_MS = 366 * 86400e3;

export const COMPARE_OPTIONS: { id: CompareOffset; label: string }[] = [
  { id: '', label: 'No comparison' },
  { id: 'prev', label: 'Previous period' },
  { id: '1d', label: 'Same time yesterday' },
  { id: '7d', label: 'Same time last week' },
];

// ------------------------------------------------------------------ series tokens

export type SeriesKind = 'signal' | 'model_field' | 'subtable';

/** Backend series token: `<signal uuid>` | `mod:<model uuid>:<field path>` | `subtable:<db>.<table>[:<col>]`. */
export function kindOfToken(token: string): SeriesKind {
  if (token.startsWith('mod:')) return 'model_field';
  if (token.startsWith('subtable:')) return 'subtable';
  return 'signal';
}

export function onlySubtableSources(sources: readonly string[]): boolean {
  return sources.length > 0 && sources.every((token) => kindOfToken(token) === 'subtable');
}

/** Physical tables expose stored rows only; a mixed selection keeps its chosen mode. */
export function modeForSources(sources: readonly string[], mode: HistorianMode): HistorianMode {
  return onlySubtableSources(sources) ? 'recorded' : mode;
}

/** Storage detail/drawer/table links preserve the physical token, including any explicit column. */
export function historianLinkForSubtable(objectId: string, range = '24h'): string {
  const token = objectId.startsWith('subtable:') ? objectId : `subtable:${objectId}`;
  const params = new URLSearchParams({ sources: token, mode: 'recorded', range });
  return `/historian/historian?${params.toString()}`;
}

export function normalizeToken(raw: string, kindHint?: string | null): string | null {
  const t = (raw || '').trim();
  if (!t) return null;
  if (t.startsWith('sig:')) return t.slice(4);
  if (t.startsWith('mod:') || t.startsWith('subtable:')) return t;
  if (kindHint === 'subtable' || kindHint === 'table') return `subtable:${t}`;
  if (kindHint === 'model_field' && t.includes(':')) return `mod:${t}`;
  // The Historian API has also accepted bare physical identifiers since its original contract.
  if (/^[A-Za-z_][A-Za-z0-9_]{0,63}\.[A-Za-z_][A-Za-z0-9_]{0,63}(?::[A-Za-z_][A-Za-z0-9_]{0,63})?$/.test(t)) return `subtable:${t}`;
  return t;
}

/**
 * Server coverage notes are engineer-facing in places. This turns the internal ones into plain language
 * before anything reaches the screen (unknown notes pass through untouched).
 */
export function plainNote(note: string): string {
  const n = note.trim();
  if (!n) return n;
  if (/no\s+managed\s+dataset\s+binding/i.test(n))
    return 'No recording rule stores this series, so this view is rebuilt from every raw reading the collector kept.';
  if (/reconstructed\s+from\s+full\s+operational\s+history/i.test(n) && /reconstruct/i.test(n))
    return 'Rebuilt from every raw reading the collector kept (no recording rule for this series).';
  return n;
}

/** `<database>.<subtable>:<column>` of a `subtable:` series token (null for any other kind). */
export function subtableKeyOfToken(token: string): { key: string; column: string } | null {
  if (!token.startsWith('subtable:')) return null;
  const body = token.slice('subtable:'.length);
  const cut = body.lastIndexOf(':');
  if (cut <= 0) return { key: body, column: '' };
  return { key: body.slice(0, cut), column: body.slice(cut + 1) };
}

/** `mod:<model id>:<field path>` of a Data Model series token. */
export function modelTokenOf(token: string): { modelId: string; path: string } | null {
  const m = /^mod:([^:]+):(.+)$/.exec(token || '');
  return m ? { modelId: m[1], path: m[2] } : null;
}

// ------------------------------------------------------------------ view state (URL <-> state)

export type RangeState = { kind: 'preset'; preset: string } | { kind: 'abs'; startMs: number; endMs: number };

export interface ViewState {
  sources: string[];
  mode: HistorianMode;
  range: RangeState;
  live: boolean;
  compare: CompareOffset;
  layout: ChartLayout;
  hidden: string[];
  tab: HistorianTab;
}

export const DEFAULT_STATE: ViewState = {
  sources: [],
  mode: 'operational',
  range: { kind: 'preset', preset: '1h' },
  live: true,
  compare: '',
  layout: 'overlay',
  hidden: [],
  tab: 'trend',
};

function parseTime(v: string | null): number | null {
  if (!v) return null;
  const n = Number(v);
  if (Number.isFinite(n) && /^\d{10,}$/.test(v)) return n;
  const t = Date.parse(v);
  return Number.isFinite(t) ? t : null;
}

/**
 * Read the page state from the URL. Accepted (v6_contracts Q4/H6): `sources=` (comma tokens), `source_id`+`kind`,
 * legacy `signalId` / `signal_id`; `range` preset or `from`/`to` (ISO); `mode`; `live=1`; `cmp`; `layout`; `hide`; `tab`.
 */
export function stateFromParams(p: URLSearchParams): ViewState {
  const kind = p.get('kind');
  const many = p.get('sources');
  const one = p.get('source_id') || p.get('signalId') || p.get('signal_id');
  const tokens = (many ? many.split(',') : one ? [one] : [])
    .map((t) => normalizeToken(t, many ? null : kind))
    .filter((t): t is string => Boolean(t));
  const sources = Array.from(new Set(tokens)).slice(0, MAX_SERIES);
  const requestedMode = (['operational', 'recorded', 'reconstructed'] as const).find((m) => m === p.get('mode')) || 'operational';
  const mode = modeForSources(sources, requestedMode);
  const from = parseTime(p.get('from'));
  const to = parseTime(p.get('to'));
  let range: RangeState;
  if (from != null && to != null && to > from) range = { kind: 'abs', startMs: from, endMs: Math.min(to, from + MAX_RANGE_MS) };
  else {
    const r = p.get('range');
    // A deep link without a range starts at 15 minutes (plan §8.3); a plain visit at 1 hour.
    range = { kind: 'preset', preset: r && PRESET_MS.has(r) ? r : sources.length ? '15m' : '1h' };
  }
  const cmp = (['prev', '1d', '7d'] as const).find((c) => c === p.get('cmp')) || '';
  const tab = (['trend', 'records', 'events', 'exports'] as const).find((t) => t === p.get('tab')) || 'trend';
  return {
    sources,
    mode,
    range,
    live: p.get('live') !== '0' && range.kind === 'preset',
    compare: cmp,
    layout: p.get('layout') === 'lanes' ? 'lanes' : 'overlay',
    hidden: (p.get('hide') || '').split(',').filter((h) => sources.includes(h)),
    tab,
  };
}

/**
 * What was wrong with the time window of a link (R2-15): the page tells the user instead of silently
 * replacing it. `clamped` = longer than the 366-day limit (shortened from its start); `reversed` = end before
 * start (the page falls back to a preset); `invalid` = unreadable timestamp.
 */
export function rangeIssueFromParams(p: URLSearchParams): { kind: 'clamped' | 'reversed' | 'invalid'; message: string; fromMs?: number; toMs?: number } | null {
  const rawFrom = p.get('from');
  const rawTo = p.get('to');
  if (!rawFrom && !rawTo) return null;
  const from = parseTime(rawFrom);
  const to = parseTime(rawTo);
  if (from == null || to == null)
    return { kind: 'invalid', message: `The link's time window (${rawFrom || '?'} → ${rawTo || '?'}) is not a valid pair of timestamps, so a preset range is shown instead.` };
  if (to <= from)
    return { kind: 'reversed', fromMs: from, toMs: to, message: `The link's end (${formatDateTime(to)}) is not after its start (${formatDateTime(from)}), so a preset range is shown instead. Fix the window under Custom.` };
  if (to - from > MAX_RANGE_MS)
    return { kind: 'clamped', fromMs: from, toMs: to, message: `The requested window (${formatDateTime(from)} → ${formatDateTime(to)}) is longer than the 366-day maximum. Showing the first 366 days, until ${formatDateTime(from + MAX_RANGE_MS)}.` };
  return null;
}

export function paramsFromState(s: ViewState): URLSearchParams {
  const p = new URLSearchParams();
  if (s.sources.length) p.set('sources', s.sources.join(','));
  if (s.range.kind === 'preset') p.set('range', s.range.preset);
  else {
    p.set('from', new Date(s.range.startMs).toISOString());
    p.set('to', new Date(s.range.endMs).toISOString());
  }
  p.set('mode', modeForSources(s.sources, s.mode));
  if (s.live && s.range.kind === 'preset') p.set('live', '1');
  else if (s.range.kind === 'preset' && !s.live) p.set('live', '0');
  if (s.compare) p.set('cmp', s.compare);
  if (s.layout !== 'overlay') p.set('layout', s.layout);
  const hidden = s.hidden.filter((h) => s.sources.includes(h));
  if (hidden.length) p.set('hide', hidden.join(','));
  if (s.tab !== 'trend') p.set('tab', s.tab);
  return p;
}

export function specFromState(s: ViewState, labels: Record<string, string>): HistorianViewSpec {
  const lab: Record<string, string> = {};
  s.sources.forEach((t) => {
    if (labels[t]) lab[t] = labels[t];
  });
  return {
    v: 1,
    sources: s.sources,
    labels: lab,
    mode: modeForSources(s.sources, s.mode),
    // Relative ranges stay relative, absolute ranges stay exact (plan §8.3 Saved Views).
    range: s.range.kind === 'preset' ? s.range.preset : null,
    start: s.range.kind === 'abs' ? new Date(s.range.startMs).toISOString() : null,
    end: s.range.kind === 'abs' ? new Date(s.range.endMs).toISOString() : null,
    compare_offset: s.compare || null,
    live: s.live && s.range.kind === 'preset',
    layout: s.layout,
    hidden: s.hidden,
    tab: s.tab,
  };
}

export function stateFromSpec(spec: HistorianViewSpec): ViewState {
  const p = new URLSearchParams();
  const sources = Array.isArray(spec.sources) ? spec.sources : [];
  if (sources.length) p.set('sources', sources.join(','));
  if (spec.start && spec.end) {
    p.set('from', String(spec.start));
    p.set('to', String(spec.end));
  } else if (spec.range) p.set('range', String(spec.range));
  if (spec.mode) p.set('mode', spec.mode);
  if (spec.compare_offset) p.set('cmp', String(spec.compare_offset));
  if (spec.live) p.set('live', '1');
  if (spec.layout) p.set('layout', String(spec.layout));
  if (Array.isArray(spec.hidden) && spec.hidden.length) p.set('hide', spec.hidden.join(','));
  const st = stateFromParams(p);
  return { ...st, tab: (['trend', 'records', 'events', 'exports'] as const).find((t) => t === spec.tab) || 'trend' };
}

export function resolveRange(r: RangeState, now = Date.now()): { startMs: number; endMs: number } {
  if (r.kind === 'abs') return { startMs: r.startMs, endMs: r.endMs };
  const ms = PRESET_MS.get(r.preset) ?? 3600e3;
  return { startMs: now - ms, endMs: now };
}

export function compareOffsetMs(c: CompareOffset, spanMs: number): number {
  if (c === 'prev') return spanMs;
  if (c === '1d') return 86400e3;
  if (c === '7d') return 7 * 86400e3;
  return 0;
}

/** Stable cache key for query results, events and live pushes: representation + sources + range + comparison. */
export function historianQueryKey(s: Pick<ViewState, 'sources' | 'mode' | 'range' | 'compare'>): string {
  const range = s.range.kind === 'preset' ? `preset:${s.range.preset}` : `abs:${s.range.startMs}-${s.range.endMs}`;
  return [s.mode, s.sources.join(','), range, s.compare].join('|');
}

/** Follow is allowed only for selected series on a relative "last …" range. */
export function historianFollowOn(s: Pick<ViewState, 'sources' | 'range' | 'live'>): boolean {
  return s.live && s.range.kind === 'preset' && s.sources.length > 0;
}

/**
 * Only Raw mode consumes the live WebSocket stream. Stored/Reconstructed follow mode uses bounded query
 * refresh so LATEST / model samples are never mixed into stored history.
 */
export function historianStreamOn(s: Pick<ViewState, 'sources' | 'mode' | 'range' | 'live'>): boolean {
  return historianFollowOn(s) && s.mode === 'operational' && !onlySubtableSources(s.sources);
}

/** Event query for one representation: raw quality transitions are Raw-only; timestamps are fixed UTC. */
export function historianEventQuery(
  mode: HistorianMode,
  sources: string[],
  startMs: number,
  endMs: number,
): { start: string; end: string; types: string[]; signal_ids: string[]; limit: number } {
  const signalIds = mode === 'operational' ? sources.filter((t) => kindOfToken(t) === 'signal') : [];
  return {
    start: new Date(startMs).toISOString(),
    end: new Date(endMs).toISOString(),
    types: ['EPOCH_RESET', 'STORAGE_OPERATION', ...(signalIds.length ? ['QUALITY_TRANSITION'] : [])],
    signal_ids: signalIds,
    limit: 500,
  };
}

export function rangeLabel(r: RangeState): string {
  if (r.kind === 'preset') return `Last ${r.preset}`;
  return `${formatDateTime(r.startMs)} → ${formatDateTime(r.endMs)}`;
}

// ------------------------------------------------------------------ time formatting (one time zone everywhere)

export const utcOffsetLabel = offsetLabel;
export function timeZoneLabel(at = Date.now()) {
  return displayTimeZone() + ' (' + offsetLabel(at) + ')';
}

export function formatDateTime(ms: number, withMs = false): string {
  return displayTimestamp(ms, withMs);
}

export function formatClock(ms: number, withMs = false): string {
  return displayTimestamp(ms, withMs).split(' ')[1] || '—';
}

export function toLocalInput(ms: number): string {
  return displayTimestamp(ms, false).replace(' ', 'T');
}

export const fromLocalInput = fromDisplayInput;

export function formatDuration(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms)) return '—';
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min${s % 60 ? ` ${s % 60} s` : ''}`;
  if (s < 86400) return `${Math.floor(s / 3600)} h${Math.floor((s % 3600) / 60) ? ` ${Math.floor((s % 3600) / 60)} min` : ''}`;
  return `${Math.floor(s / 86400)} d${Math.floor((s % 86400) / 3600) ? ` ${Math.floor((s % 86400) / 3600)} h` : ''}`;
}

export { formatBytes } from '../../lib/format';

// ------------------------------------------------------------------ values

export function isDiscreteType(valueType: string | null | undefined): boolean {
  const t = (valueType || '').toLowerCase();
  return t === 'bool' || t === 'boolean' || t === 'string' || t === 'text' || t === 'json' || t === 'enum' || t.includes('char') || t === 'binary';
}

export function isIntegerType(valueType: string | null | undefined): boolean {
  const t = (valueType || '').toLowerCase();
  return /int/.test(t) && !/point/.test(t);
}

export function formatNumber(v: number, digits = 4): string {
  if (!Number.isFinite(v)) return String(v);
  const a = Math.abs(v);
  const maxFrac = a >= 1000 ? 1 : a >= 100 ? 2 : a >= 1 ? 3 : digits;
  if (v !== 0 && a < 10 ** -maxFrac) return displayNumber(v, { maximumSignificantDigits: digits });
  return displayNumber(v, { maximumFractionDigits: maxFrac });
}

export function formatValue(v: unknown, unit?: string | null): string {
  if (v === null || v === undefined) return '—';
  if (typeof v === 'number') return `${formatNumber(v)}${unit ? ` ${unit}` : ''}`;
  if (typeof v === 'boolean') return v ? 'true' : 'false';
  if (typeof v === 'object') {
    const s = JSON.stringify(v);
    return s.length > 80 ? `${s.slice(0, 77)}…` : s;
  }
  const s = String(v);
  return `${s.length > 80 ? `${s.slice(0, 77)}…` : s}${unit && s !== '' && !Number.isNaN(Number(s)) ? ` ${unit}` : ''}`;
}

// ------------------------------------------------------------------ normalised series

export interface Pt {
  t: number;
  /** End of a compacted state run. Never hold it across a gap. */
  stateEndMs?: number;
  /** Numeric value used for drawing (null = gap / non-numeric). */
  v: number | null;
  raw: unknown;
  first?: unknown;
  last?: unknown;
  lastTs?: number | null;
  firstQuality?: string | null;
  lastQuality?: string | null;
  q: string; // upper-case quality, '' when the storage has none
  min?: number | null;
  max?: number | null;
  count?: number;
  kind: string; // RAW_OPERATIONAL | MANAGED_RECORDED | AGGREGATE | MODEL_SAMPLE | ...
  streamKind?: string | null; // replicated series: which Edge stream the point came from
  virtual?: boolean;
  sourceTime?: string | null;
  reason?: string | null;
  epoch?: number | null;
  uid?: string | null;
  originalTs?: string | null;
}

export interface QualitySeg {
  startMs: number;
  endMs: number;
  q: 'GOOD' | 'UNCERTAIN' | 'STALE' | 'BAD' | 'GAP';
}

export interface Series {
  token: string;
  label: string;
  resourceName?: string | null;
  unit: string;
  valueType: string;
  color: string;
  discrete: boolean;
  integer: boolean;
  status: HistorianSeriesResult['status'] | 'LOADING';
  integerPrecisionLimited?: boolean;
  requestedMode?: string;
  effectiveMode?: string | null;
  fidelity: string;
  total: number;
  downsampled: boolean;
  bucketMs: number | null;
  truncated: boolean;
  notes: string[];
  points: Pt[];
  serverStats: HistorianSeriesResult['stats'] | null;
  /** Server quality timeline (H10: merged runs; silences past the stale threshold = GAP). null = not sent. */
  segments: QualitySeg[] | null;
  /** Change-only data (recorded rows, model fields, subtables): silence is not a gap. */
  changeOnly: boolean;
  compare?: boolean;
  provenance?: HistorianProvenance | null;
  readOnly?: boolean;
  coverage?: string | Record<string, unknown> | null;
  sourceKind?: string | null;
}

/** Keep the origin readable even before the history query has completed. */
export function historianSeriesLabel(
  series: Pick<Series, 'label' | 'resourceName' | 'provenance'>,
  fallbackOrigin?: string | null,
): string {
  const { label, resourceName, provenance } = series;
  const origin = provenance?.origin_label || fallbackOrigin || provenance?.origin_installation_id;
  const prefix = origin && !label.startsWith(`${origin} · `) && !label.startsWith(`Edge: ${origin} · `)
    ? `${origin} · ` : '';
  const resource = resourceName && !label.includes(resourceName) ? `${resourceName} / ` : '';
  return `${prefix}${resource}${label}`;
}

/** Count the points available in Records before table filters, not the underlying raw readings. */
export function historianRecordCount(series: readonly Pick<Series, 'points'>[]): number {
  return series.reduce((count, s) => count + s.points.length, 0);
}

export function isReplicatedSeries(s: Pick<Series, 'provenance' | 'readOnly'> | null | undefined): boolean {
  const p = s?.provenance;
  return Boolean(p && (p.owner_kind === 'EDGE_MIRROR' || p.origin_installation_id || p.origin_label));
}

/** True when the Edge replication policy for this series is LATEST (snapshot only, no replicated history). */
export function isLatestOnlySeries(s: Pick<Series, 'provenance' | 'fidelity'> | null | undefined): boolean {
  if (!s) return false;
  const mode = String(s.provenance?.effective_mode || '').toUpperCase();
  if (mode === 'LATEST') return true;
  const fid = String(s.fidelity || s.provenance?.fidelity || '').toLowerCase();
  return fid === 'latest_only';
}

export function provenanceSummary(s: Pick<Series, 'provenance' | 'readOnly' | 'fidelity'> | null | undefined): string | null {
  if (!s) return null;
  const p = s.provenance;
  if (!isReplicatedSeries(s) && !isLatestOnlySeries(s)) return null;
  const parts: string[] = [];
  const origin = p?.origin_label || p?.origin_installation_id;
  if (origin) parts.push(/^edge\b/i.test(origin) ? origin : `Edge ${origin}`);
  if (p?.link_status) parts.push(`link ${p.link_status}`);
  if (isLatestOnlySeries(s)) parts.push('replication LATEST (snapshot only; history not replicated)');
  else if (p?.effective_mode) parts.push(`replication ${p.effective_mode}`);
  if (s.readOnly || p?.read_only) parts.push('read-only mirror');
  return parts.join(' · ');
}

function toNumber(v: unknown): number | null {
  if (typeof v === 'number') return Number.isFinite(v) ? v : null;
  if (typeof v === 'boolean') return v ? 1 : 0;
  if (typeof v === 'string' && v.trim() !== '') {
    const parsed = Number(v);
    if (!Number.isFinite(parsed) || (Number.isInteger(parsed) && !Number.isSafeInteger(parsed))) return null;
    return parsed;
  }
  return null;
}

export function normalizeSeries(sr: HistorianSeriesResult, color: string, fallbackLabel: string, compare = false): Series {
  const valueType = String(sr.value_type || '');
  const discrete = isDiscreteType(valueType);
  const integerPrecisionLimited = !!sr.integer_precision_limited || (isIntegerType(valueType) &&
    sr.points.some((p) => typeof p.value === 'string' && /^-?[0-9]+$/.test(p.value) && !Number.isSafeInteger(Number(p.value))));
  const points: Pt[] = (sr.points || [])
    .map((p) => {
      const t = Date.parse(p.ts);
      return {
        t,
        v: discrete || integerPrecisionLimited ? null : toNumber(p.value),
        raw: p.value,
        first: p.first,
        last: p.last,
        firstQuality: p.first_quality?.toUpperCase() || null,
        lastQuality: p.last_quality?.toUpperCase() || null,
        lastTs: p.last_ts && Number.isFinite(Date.parse(p.last_ts)) ? Date.parse(p.last_ts) : null,
        q: String(p.quality || '').toUpperCase(),
        min: integerPrecisionLimited ? null : toNumber(p.min),
        max: integerPrecisionLimited ? null : toNumber(p.max),
        count: p.count,
        kind: String(p.record_kind || ''),
        streamKind: p.stream_kind ?? null,
        virtual: !!p.virtual,
        sourceTime: p.source_time || null,
        reason: p.reason_code || null,
        epoch: p.data_epoch ?? null,
        uid: p.event_uid || null,
        originalTs: p.original_ts || null,
      };
    })
    .filter((p) => Number.isFinite(p.t))
    .sort((a, b) => a.t - b.t);
  const changeOnly = !(sr.source_kind === 'signal' && (sr.fidelity === 'operational_full' || sr.fidelity === 'postgres_fallback'));
  const extra = sr as HistorianSeriesResult & {
    provenance?: HistorianProvenance | null;
    read_only?: boolean;
    coverage?: string | Record<string, unknown> | null;
    source_kind?: string | null;
  };
  return {
    token: sr.series_key,
    label: sr.display_name || fallbackLabel,
    resourceName: sr.resource_name,
    unit: String(sr.unit || ''),
    valueType,
    color,
    discrete,
    integer: isIntegerType(valueType),
    status: sr.status,
    integerPrecisionLimited,
    requestedMode: sr.requested_mode,
    effectiveMode: sr.effective_mode,
    fidelity: sr.fidelity,
    total: sr.total ?? points.length,
    downsampled: !!sr.downsampled,
    bucketMs: sr.bucket_ms ?? null,
    truncated: !!sr.truncated,
    notes: [
      ...(sr.coverage_notes || []).map(plainNote),
      ...(integerPrecisionLimited ? ['Numeric charts and statistics are hidden for large integers. See Records for exact values.'] : []),
      ...(sr.fidelity === 'model_snapshots' && points.some((p) => !p.q)
        ? ['Dashed model readings have no recorded quality. They are excluded from the GOOD average.'] : []),
      ...(sr.effective_mode === 'recorded' && sr.requested_mode !== 'recorded'
        ? ['This source uses Stored rows. Exports contain recorded values only.'] : []),
    ],
    points,
    serverStats: sr.stats || null,
    // Compare-period segments keep their original timestamps (only points are shifted): not drawn.
    segments: compare ? null : serverSegments(sr, changeOnly),
    changeOnly,
    compare,
    provenance: extra.provenance ?? null,
    readOnly: Boolean(extra.read_only || extra.provenance),
    coverage: extra.coverage ?? null,
    sourceKind: extra.source_kind ?? null,
  };
}

/**
 * Server quality segments → lane segments. For change-only series the server's STALE_GAP after the hold time is
 * not a silence (the value is valid until the next stored change), so it continues the previous quality.
 */
function serverSegments(sr: HistorianSeriesResult, changeOnly: boolean): QualitySeg[] | null {
  const raw = sr.quality_segments;
  if (!Array.isArray(raw) || raw.length === 0) return null;
  const out: QualitySeg[] = [];
  for (const g of raw) {
    const a = Date.parse(g.start);
    const b = Date.parse(g.end);
    if (!Number.isFinite(a) || !Number.isFinite(b) || b <= a) continue;
    const isGap = String(g.reason_code || '').toUpperCase().startsWith('STALE_GAP');
    let q: QualitySeg['q'] = isGap ? 'GAP' : normQ(String(g.quality || '').toUpperCase());
    if (isGap && changeOnly) q = out.length ? out[out.length - 1].q : 'GOOD';
    const last = out[out.length - 1];
    if (last && last.q === q && Math.abs(last.endMs - a) < 2) last.endMs = b;
    else out.push({ startMs: a, endMs: b, q });
  }
  return out;
}

/** Index series of a response by token (the backend echoes the token as `series_key`). */
export function indexResponse(res: HistorianQueryResponse | null | undefined): Map<string, HistorianSeriesResult> {
  return new Map((res?.series_list || []).map((s) => [s.series_key, s]));
}

// ------------------------------------------------------------------ gaps, quality, statistics
// Gap and coverage statistics, quality runs and the gap threshold come from the server (H8/H10). The client only
// derives gap POSITIONS for drawing: from the server's GAP segments, or missing buckets of a downsampled series.

export interface Gap {
  startMs: number;
  endMs: number;
}

export function findGaps(s: Series, startMs: number, endMs: number): Gap[] {
  if (!s.points.length || s.compare) return [];
  if (s.downsampled) {
    // A missing bucket is a gap (same rule as the server's gap statistics for buckets).
    if (!s.bucketMs) return [];
    const th = s.bucketMs * 1.5;
    const out: Gap[] = [];
    const pts = s.points;
    for (let i = 1; i < pts.length; i++) if (pts[i].t - pts[i - 1].t > th) out.push({ startMs: pts[i - 1].t, endMs: pts[i].t });
    return out;
  }
  if (!s.segments) return [];
  return s.segments.filter((g) => g.q === 'GAP' && g.endMs > startMs && g.startMs < endMs).map((g) => ({ startMs: g.startMs, endMs: g.endMs }));
}

export function normQ(q: string): QualitySeg['q'] {
  if (q === 'GOOD') return 'GOOD';
  if (q === 'UNCERTAIN' || q === 'WARN' || q === 'WARNING' || q === 'DELAYED') return 'UNCERTAIN';
  if (q === 'STALE' || q === 'PAUSED' || q === 'NO_DATA') return 'STALE';
  return 'BAD';
}

/** Quality lane: the server's runs; without them (older server) each row's quality holds until the next row. */
export function qualitySegments(s: Series, startMs: number, endMs: number): QualitySeg[] {
  if (s.segments) {
    return s.segments
      .filter((g) => g.endMs > startMs && g.startMs < endMs)
      .map((g) => ({ ...g, startMs: Math.max(startMs, g.startMs), endMs: Math.min(endMs, g.endMs) }));
  }
  const pts = s.points.filter((p) => p.q);
  if (!pts.length || s.downsampled) return [];
  const segs: QualitySeg[] = [];
  for (let i = 0; i < pts.length; i++) {
    const a = Math.max(startMs, pts[i].t);
    const b = Math.min(endMs, i + 1 < pts.length ? pts[i + 1].t : s.compare ? pts[i].t : endMs);
    if (b <= a) continue;
    const q = normQ(pts[i].q);
    const last = segs[segs.length - 1];
    if (last && last.q === q && Math.abs(last.endMs - a) < 1) last.endMs = b;
    else segs.push({ startMs: a, endMs: b, q });
  }
  return segs;
}

export interface SeriesStats {
  count: number; // rows (or underlying rows when aggregated)
  shown: number; // points drawn
  verifiedAvg: number | null;
  verifiedCount: number | null;
  min: number | null;
  max: number | null;
  avg: number | null;
  first: unknown;
  last: unknown;
  lastTs: number | null;
  firstQuality: string | null;
  lastQuality: string | null;
  /** Final visible raw row when the endpoint policy skipped it. */
  excludedTail: Pt | null;
  goodPct: number | null;
  qualityRows: number | null;
  gaps: number | null;
  longestGapMs: number | null;
  coveragePct: number | null;
  gapThresholdMs: number | null;
  maxSilenceMs: number | null;
  changes: number | null; // value changes (discrete series)
  distinct: number | null;
}

export function missingHistoryMetric(s: Series, st: SeriesStats, metric: 'quality' | 'time'): string {
  if (isLatestOnlySeries(s)) return 'Latest only';
  if (s.truncated) return 'Partial results';
  if (!st.shown) return 'No readings';
  if (s.downsampled) return 'Aggregated';
  if (metric === 'quality') return 'No quality data';
  return st.gapThresholdMs == null ? 'No gap estimate' : 'Not measured';
}

export function computeStats(s: Series, _mode: HistorianMode, startMs: number, endMs: number): SeriesStats {
  const pts = s.points.filter((p) => p.t >= startMs && p.t < endMs);
  const inWindow = pts.length === s.points.length;
  const nums = pts.filter((p) => p.v != null) as (Pt & { v: number })[];
  let min: number | null = null;
  let max: number | null = null;
  let avg: number | null = null;
  if (nums.length) {
    if (s.downsampled) {
      min = Math.min(...nums.map((p) => (p.min != null ? p.min : p.v)));
      max = Math.max(...nums.map((p) => (p.max != null ? p.max : p.v)));
      const w = nums.reduce((a, p) => a + (p.count || 1), 0);
      avg = nums.reduce((a, p) => a + p.v * (p.count || 1), 0) / (w || 1);
    } else {
      min = Infinity;
      max = -Infinity;
      let sum = 0;
      for (const p of nums) {
        if (p.v < min) min = p.v;
        if (p.v > max) max = p.v;
        sum += p.v;
      }
      avg = sum / nums.length;
    }
  }
  const verified = nums.filter((p) => p.q === 'GOOD' && typeof p.raw === 'number');
  const withQ = pts.filter((p) => p.q);
  const goodPct = !s.downsampled
    ? (withQ.length ? (withQ.filter((p) => p.q === 'GOOD').length / withQ.length) * 100 : null)
    : (inWindow && !s.truncated && !s.compare ? s.serverStats?.good_pct ?? null : null);
  // Gaps and coverage are the server's (computed over the queried window); while a zoom waits for its answer
  // they do not describe the visible window, so they are not shown.
  // A snapshot-only mirror has no history obligation. A partial page cannot establish coverage.
  const serverWindow = !s.compare && inWindow && !s.truncated && s.serverStats != null &&
    (s.status === 'OK' || s.status === 'NO_DATA') && !(isLatestOnlySeries(s) && !pts.length);
  const gaps = serverWindow ? s.serverStats?.gap_count ?? null : null;
  const longest = serverWindow ? s.serverStats?.longest_gap_ms ?? null : null;
  const coverage = serverWindow ? s.serverStats?.coverage_pct ?? null : null;
  let changes: number | null = null;
  let distinct: number | null = null;
  if (s.discrete || s.integer) {
    const vals = pts.map((p) => JSON.stringify(p.raw));
    distinct = new Set(vals).size;
    changes = vals.reduce((a, v, i) => a + (i > 0 && v !== vals[i - 1] ? 1 : 0), 0);
  }
  const count = s.downsampled ? pts.reduce((a, p) => a + (p.count ?? 0), 0) : inWindow ? s.total || pts.length : pts.length;
  // Re-evaluate the endpoints inside the zoom window. Keep raw samples,
  // quality counts and averages intact, including exact integer strings.
  const rawTail = pts[pts.length - 1];
  const policy = s.serverStats?.endpoint_policy;
  let head: Pt | undefined = pts[0];
  let tail: Pt | undefined = rawTail;
  if (!s.downsampled && (policy === 'numeric_contributors' || policy === 'non_null')) {
    const eligible = (p: Pt) => p.raw != null && (policy === 'non_null' || p.q === 'GOOD' || p.q === 'UNCERTAIN');
    head = pts.find(eligible);
    tail = undefined;
    if (head) {
      for (let i = pts.length - 1; i >= 0; i--) {
        if (eligible(pts[i])) {
          tail = pts[i];
          break;
        }
      }
    }
  }
  const lastInRange = s.compare || tail?.lastTs == null || (tail.lastTs >= startMs && tail.lastTs < endMs);
  return {
    count,
    shown: pts.length,
    verifiedAvg: !s.downsampled && verified.length ? verified.reduce((sum, p) => sum + p.v, 0) / verified.length : null,
    verifiedCount: s.downsampled || s.integerPrecisionLimited ? null : verified.length,
    min: min === Infinity ? null : min,
    max: max === -Infinity ? null : max,
    avg,
    first: s.downsampled ? head?.first ?? null : head?.raw ?? null,
    firstQuality: s.downsampled ? head?.firstQuality ?? null : head?.q || null,
    lastQuality: !lastInRange ? null : s.downsampled ? tail?.lastQuality ?? null : tail?.q || null,
    excludedTail: !s.downsampled && rawTail && rawTail !== tail ? rawTail : null,
    last: !lastInRange ? null : s.downsampled ? tail?.last ?? null : tail?.raw ?? null,
    lastTs: !lastInRange ? null : s.downsampled ? tail?.lastTs ?? null : tail?.t ?? null,
    goodPct,
    qualityRows: s.downsampled ? null : withQ.length,
    gaps,
    longestGapMs: longest,
    coveragePct: coverage,
    gapThresholdMs: serverWindow && gaps != null ? s.serverStats?.gap_threshold_ms ?? null : null,
    maxSilenceMs: serverWindow && !s.downsampled ? s.serverStats?.max_silence_ms ?? null : null,
    changes,
    distinct,
  };
}

/** Value of a series at time t (step: last point at or before t; nearest for raw lines within half a step). */
export function valueAt(s: Series, t: number, step: boolean): Pt | null {
  const pts = s.points;
  if (!pts.length) return null;
  let lo = 0;
  let hi = pts.length - 1;
  if (t < pts[0].t) return step ? null : Math.abs(pts[0].t - t) < 0.02 * Math.max(1, pts[pts.length - 1].t - pts[0].t) ? pts[0] : null;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (pts[mid].t <= t) lo = mid;
    else hi = mid - 1;
  }
  if (step) return pts[lo].stateEndMs != null && t >= pts[lo].stateEndMs! ? null : pts[lo];
  const next = pts[lo + 1];
  return next && next.t - t < t - pts[lo].t ? next : pts[lo];
}

// ------------------------------------------------------------------ misc

export function shortLabel(label: string): { machine: string; name: string } {
  const parts = label.split(' · ');
  if (parts.length >= 2) return { machine: parts[0], name: parts.slice(1).join(' · ') };
  return { machine: '', name: label };
}

export function statusText(status: Series['status']): string | null {
  switch (status) {
    case 'NO_DATA':
      return 'No data in this window';
    case 'NOT_FOUND':
      return 'Source not found (deleted or renamed?)';
    case 'UNAVAILABLE':
      return 'History storage unavailable';
    case 'ERROR':
      return 'Query failed';
    case 'NO_TABLE':
      return 'Not recorded yet';
    case 'NO_VALUE_COLUMN':
      return 'Table has no value column';
    default:
      return null;
  }
}

export function safeFilePart(s: string): string {
  return s.replace(/[^A-Za-z0-9._-]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 40) || 'series';
}
