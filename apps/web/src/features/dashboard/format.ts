/**
 * Pure presentation helpers shared by the runtime and every widget renderer.
 * No I/O, no React. Semantics follow the Dashboard Studio contract (docs/README.md, Part III §4).
 */
import { displayNumber, displayTimestamp } from '../../lib/displayFormat';
import type { DataState, HistoryPoint, LatestValue, Mapping, Threshold } from './types';

export function isNumber(v: unknown): v is number {
  return typeof v === 'number' && Number.isFinite(v);
}

/** Numeric view of a value; booleans and strings are NOT numbers (plan §16.1). */
export function toNumber(v: unknown): number | null {
  return isNumber(v) ? v : null;
}

export function applyTransform(v: unknown, scale: number, offset: number): unknown {
  if (!isNumber(v)) return v;
  const out = v * (isNumber(scale) ? scale : 1) + (isNumber(offset) ? offset : 0);
  return Number.isFinite(out) ? out : null;
}

export interface FormatOptions {
  decimals?: number | null;
  unit?: string | null;
  prefix?: string;
  suffix?: string;
  compact?: boolean;
  nullText?: string;
  showUnit?: boolean;
}

function autoDecimals(v: number): number {
  const a = Math.abs(v);
  if (a === 0 || Number.isInteger(v)) return 0;
  if (a >= 1000) return 0;
  if (a >= 100) return 1;
  if (a >= 1) return 2;
  return 3;
}

const COMPACT = [
  { v: 1e12, s: 'T' },
  { v: 1e9, s: 'B' },
  { v: 1e6, s: 'M' },
  { v: 1e3, s: 'k' },
];

export function formatNumber(v: number, decimals?: number | null, compact = false): string {
  if (compact) {
    const hit = COMPACT.find((c) => Math.abs(v) >= c.v);
    if (hit) {
      const scaled = v / hit.v;
      const d = decimals ?? (Math.abs(scaled) >= 100 ? 0 : 1);
      return `${displayNumber(scaled, { minimumFractionDigits: d, maximumFractionDigits: d })}${hit.s}`;
    }
  }
  const d = decimals ?? autoDecimals(v);
  return displayNumber(v, { minimumFractionDigits: d, maximumFractionDigits: d });
}

/** Display text of any value. `null`/`undefined` → nullText (never "0"). */
export function formatValue(v: unknown, opts: FormatOptions = {}): string {
  const nullText = opts.nullText ?? '—';
  if (v === null || v === undefined) return nullText;
  let body: string;
  if (isNumber(v)) body = formatNumber(v, opts.decimals, opts.compact);
  else if (typeof v === 'boolean') body = v ? 'true' : 'false';
  else if (typeof v === 'string') body = v;
  else if (typeof v === 'number') return nullText; // NaN / Infinity are not displayable values
  else {
    try {
      body = JSON.stringify(v);
    } catch {
      body = String(v);
    }
  }
  const unit = opts.showUnit === false ? '' : opts.unit ? ` ${opts.unit}` : '';
  return `${opts.prefix ?? ''}${body}${isNumber(v) ? unit : ''}${opts.suffix ?? ''}`;
}

export function edgeDisplayName(label: string): string {
  return /^edge\b/i.test(label.trim()) ? label.trim() : `Edge ${label.trim()}`.trim();
}

/** Older KPI documents used a manual suffix for units. Show it only once. */
export function kpiSuffix(unit: string | null, suffix: string, showUnit: boolean, mode: ValueMode): string {
  const symbol = unit?.trim();
  if (!showUnit || !symbol || mode === 'count') return suffix;
  return ` ${symbol}${suffix.trim() === symbol ? '' : suffix}`;
}

/** Highest threshold whose value ≤ v wins; below all → base. Non-numbers → base. */
export function thresholdColor(v: unknown, thresholds: Threshold[] | undefined, base: string): string {
  if (!isNumber(v) || !thresholds?.length) return base;
  let color = base;
  let best = -Infinity;
  for (const t of thresholds) {
    if (isNumber(t.value) && v >= t.value && t.value >= best) {
      best = t.value;
      color = t.color;
    }
  }
  return color;
}

export function thresholdLabel(v: unknown, thresholds: Threshold[] | undefined): string | null {
  if (!isNumber(v) || !thresholds?.length) return null;
  let label: string | null = null;
  let best = -Infinity;
  for (const t of thresholds) {
    if (isNumber(t.value) && v >= t.value && t.value >= best) {
      best = t.value;
      label = t.label || null;
    }
  }
  return label;
}

export function valueKey(v: unknown): string {
  if (typeof v === 'boolean') return v ? 'true' : 'false';
  if (v === null || v === undefined) return '';
  return String(v);
}

/** First matching mapping (value mappings by string form, ranges from ≤ v < to). */
export function mapValue(v: unknown, mappings: Mapping[] | undefined): { label: string; color: string } | null {
  if (!mappings?.length || v === null || v === undefined) return null;
  const key = valueKey(v);
  for (const m of mappings) {
    if (m.kind === 'value' && m.value === key) return { label: m.label || key, color: m.color };
  }
  if (isNumber(v)) {
    for (const m of mappings) {
      if (m.kind !== 'range') continue;
      const lo = m.from ?? -Infinity;
      const hi = m.to ?? Infinity;
      if (v >= lo && v < hi) return { label: m.label || key, color: m.color };
    }
  }
  return null;
}

/** Server verdict → display state. Missing information is `unknown`, never good. */
export function dataState(input: {
  quality?: string | null;
  freshness?: string | null;
  effective_status?: string | null;
  hasValue: boolean;
}): DataState {
  const fresh = (input.freshness || '').toUpperCase();
  const eff = (input.effective_status || '').toUpperCase();
  const q = (input.quality || '').toUpperCase();
  if (!input.hasValue && (fresh === 'NO_DATA' || !fresh)) return 'no_data';
  if (fresh === 'STALE' || eff === 'STALE') return 'stale';
  if (q === 'BAD' || eff === 'BAD') return 'bad';
  if (fresh === 'NO_DATA') return 'no_data';
  if (q === 'UNCERTAIN' || eff === 'UNCERTAIN') return 'uncertain';
  if (fresh === 'DELAYED' || eff === 'DELAYED') return 'delayed';
  if (q === 'GOOD' && (fresh === 'FRESH' || fresh === '' || eff === 'GOOD')) return 'good';
  return 'unknown';
}

export const STATE_LABEL: Record<DataState, string> = {
  good: 'Good',
  uncertain: 'Uncertain',
  bad: 'Bad',
  stale: 'Stale',
  delayed: 'Delayed',
  no_data: 'No data',
  unknown: 'Unknown',
};

export function stateColor(state: DataState, t: { good: string; warning: string; bad: string; stale: string; text_muted: string }): string {
  switch (state) {
    case 'good':
      return t.good;
    case 'uncertain':
    case 'delayed':
      return t.warning;
    case 'bad':
      return t.bad;
    case 'stale':
      return t.stale;
    default:
      return t.text_muted;
  }
}

export type ValueMode = 'latest' | 'min' | 'max' | 'avg' | 'sum' | 'count' | 'delta' | 'first';

/** Transform the envelope and endpoints with the same binding as the plotted mean. */
export function scaleHistoryPoint(p: HistoryPoint, scale: number, offset: number): HistoryPoint {
  const convert = (n: number | null) => toNumber(applyTransform(n, scale, offset));
  const bucket = p.bucket;
  return {
    t: p.t, v: applyTransform(p.v, scale, offset), q: p.q, endpointPolicy: p.endpointPolicy,
    bucket: bucket && {
      ...bucket, first: convert(bucket.first), last: convert(bucket.last),
      min: convert(scale < 0 ? bucket.max : bucket.min), max: convert(scale < 0 ? bucket.min : bucket.max),
    },
  };
}

/** Bucket endpoints are already selected by the Historian. Raw diagnostic readings remain plotted. */
export function numericEndpoint(p: HistoryPoint): boolean {
  if (!isNumber(p.v)) return false;
  if (p.bucket || p.endpointPolicy !== 'numeric_contributors') return true;
  const quality = p.q?.toUpperCase();
  return quality === 'GOOD' || quality === 'UNCERTAIN';
}

/** An aggregate with missing metadata must not silently substitute its average for an endpoint. */
export function numericSummary(points: HistoryPoint[]) {
  let count = 0;
  let sum = 0;
  let min: number | null = Infinity;
  let max: number | null = -Infinity;
  let first: number | null = null;
  let last: number | null = null;
  let started = false;
  for (const point of points) {
    const { v, bucket } = point;
    if (!isNumber(v)) continue;
    if (numericEndpoint(point)) {
      if (!started) first = bucket ? bucket.first : v;
      started = true;
      last = bucket ? bucket.last : v;
    }
    const lo = bucket ? bucket.min : v;
    const hi = bucket ? bucket.max : v;
    min = lo === null || min === null ? null : Math.min(min, lo);
    max = hi === null || max === null ? null : Math.max(max, hi);
    const n = bucket?.count ?? 1;
    count += n;
    sum += v * n;
  }
  return { count, sum: count ? sum : null, min: count ? min : null, max: count ? max : null,
    avg: count ? sum / count : null, first, last, delta: last !== null && first !== null ? last - first : null };
}

export function reduce(points: HistoryPoint[], mode: ValueMode): number | null {
  if (mode === 'count') return points.reduce((n, p) => n + (p.v == null ? 0 : p.bucket?.count ?? 1), 0);
  const summary = numericSummary(points);
  return mode === 'latest' ? summary.last : summary[mode];
}

export const VALUE_MODE_LABEL: Record<ValueMode, string> = {
  latest: 'Latest',
  min: 'Minimum',
  max: 'Maximum',
  avg: 'Average',
  sum: 'Sum',
  count: 'Count',
  delta: 'Change',
  first: 'First',
};

export function formatTime(ms: number | null | undefined, withSeconds = true): string {
  if (!isNumber(ms)) return '—';
  const time = displayTimestamp(ms, false);
  return withSeconds ? time : time.slice(0, 16);
}

export function formatAge(ms: number | null | undefined, now = Date.now()): string {
  if (!ms) return '—';
  const s = Math.max(0, Math.round((now - ms) / 1000));
  if (s < 60) return `${s}s ago`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.round(m / 60);
  if (h < 48) return `${h}h ago`;
  return `${Math.round(h / 24)}d ago`;
}

export function latestOf(points: HistoryPoint[] | undefined): HistoryPoint | null {
  return points && points.length ? points[points.length - 1] : null;
}

export function isLatestDisplayable(l: LatestValue | null): boolean {
  return Boolean(l && l.value !== null && l.value !== undefined);
}
