/**
 * Pure data helpers for widget renderers (no React, no ECharts).
 *
 * - Numbers only where numbers are meant: booleans and strings are never coerced (`format.toNumber`).
 * - Gaps: consecutive points further apart than the gap threshold are never joined. Threshold =
 *   2 × bucket_ms for bucketed (downsampled) history, otherwise 3 × the median sampling interval.
 * - Reductions (`value_mode` ≠ latest) run over the bounded Historian points via `format.reduce` and carry
 *   a mode label ("Avg · 1h") plus fidelity notes (downsampled → bucket averages, truncated, server notes).
 */
import { displayNumber, displayTimestamp, offsetLabel } from '../../../lib/displayFormat';
import type { DataState, HistoryData, HistoryPoint, SeriesData } from '../types';
import { edgeDisplayName, isNumber, numericEndpoint, numericSummary, reduce, type ValueMode } from '../format';

export interface NumPoint extends HistoryPoint {
  v: number | null;
}

/** History points with non-numeric values turned into null (a hole, not a zero). */
export function numericPoints(points: HistoryPoint[] | undefined | null): NumPoint[] {
  if (!points?.length) return [];
  const out: NumPoint[] = [];
  for (const p of points) {
    if (!isNumber(p.t)) continue;
    out.push({ t: p.t, v: isNumber(p.v) ? p.v : null, q: p.q ?? null, bucket: p.bucket, endpointPolicy: p.endpointPolicy });
  }
  return out;
}

export function medianInterval(ts: number[]): number | null {
  if (ts.length < 2) return null;
  const d: number[] = [];
  for (let i = 1; i < ts.length; i++) {
    const dt = ts[i] - ts[i - 1];
    if (dt > 0) d.push(dt);
  }
  if (!d.length) return null;
  d.sort((a, b) => a - b);
  const m = d.length >> 1;
  return d.length % 2 ? d[m] : (d[m - 1] + d[m]) / 2;
}

/** Distance above which two consecutive points are not connected. */
export function gapThreshold(ts: number[], bucketMs: number | null | undefined): number | null {
  const candidates: number[] = [];
  if (isNumber(bucketMs) && bucketMs > 0) candidates.push(bucketMs * 2);
  const med = medianInterval(ts);
  if (med) candidates.push(med * 3);
  return candidates.length ? Math.min(...candidates) : null;
}

/**
 * Inserts a null point inside every gap so a line renderer never connects across it.
 * Returns parallel arrays (data for the chart, quality per data index; inserted holes have q = null).
 */
export function withGaps(points: NumPoint[], bucketMs: number | null | undefined): { data: Array<[number, number | null]>; qs: Array<string | null>; gaps: number } {
  const data: Array<[number, number | null]> = [];
  const qs: Array<string | null> = [];
  const thr = gapThreshold(
    points.map((p) => p.t),
    bucketMs,
  );
  let gaps = 0;
  for (let i = 0; i < points.length; i++) {
    const p = points[i];
    if (i > 0 && thr !== null) {
      const prev = points[i - 1];
      if (p.t - prev.t > thr && prev.v !== null && p.v !== null) {
        data.push([prev.t + (p.t - prev.t) / 2, null]);
        qs.push(null);
        gaps++;
      }
    }
    data.push([p.t, p.v]);
    qs.push(p.q);
  }
  return { data, qs, gaps };
}

export type Stats = ReturnType<typeof numericSummary>;

export function stats(points: NumPoint[]): Stats {
  return numericSummary(points);
}

export function quantile(sorted: number[], q: number): number {
  if (!sorted.length) return NaN;
  const pos = (sorted.length - 1) * q;
  const lo = Math.floor(pos);
  const hi = Math.ceil(pos);
  return lo === hi ? sorted[lo] : sorted[lo] + (sorted[hi] - sorted[lo]) * (pos - lo);
}

// ------------------------------------------------------------------------------------------ time

export function formatDuration(ms: number): string {
  if (!isNumber(ms) || ms < 0) return '—';
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) {
    const rs = s % 60;
    return rs && m < 10 ? `${m}m ${rs}s` : `${m}m`;
  }
  const h = Math.floor(m / 60);
  if (h < 48) {
    const rm = m % 60;
    return rm ? `${h}h ${rm}m` : `${h}h`;
  }
  const d = Math.floor(h / 24);
  const rh = h % 24;
  return rh ? `${d}d ${rh}h` : `${d}d`;
}

/** Compact label of the widget time window ("1h", "7d"). */
export function rangeLabel(r: { start: number; end: number }): string {
  return formatDuration(r.end - r.start);
}

/** Axis tick label adapted to the span of the window. */
export function timeTick(ms: number, spanMs: number): string {
  const stamp = displayTimestamp(ms, false);
  if (stamp === '—') return stamp;
  const hm = stamp.slice(11, 16);
  if (spanMs <= 15 * 60_000) return stamp.slice(11);
  if (spanMs <= 36 * 3600_000) return hm;
  const date = stamp.slice(5, 10);
  return spanMs <= 8 * 86400_000 ? date + ' ' + hm : date;
}

export function timeFull(ms: number): string {
  const stamp = displayTimestamp(ms);
  return stamp === '—' ? stamp : stamp + ' ' + offsetLabel(ms);
}

// ------------------------------------------------------------------------------------------ fidelity

/** Discreet notes describing the history fidelity (shown in chart footers). */
export function historyNotes(h: HistoryData | null | undefined, label?: string): string[] {
  if (!h) return [];
  const pre = label ? `${label}: ` : '';
  const out: string[] = [];
  const st = (h.status || '').toUpperCase();
  if (st === 'ERROR') out.push(`${pre}history query failed`);
  else if (st === 'PARTIAL') out.push(`${pre}partial history`);
  if (h.fidelity === 'model_snapshots') out.push(`${pre}recent model snapshots only`);
  if (h.downsampled) out.push(`${pre}downsampled${isNumber(h.bucket_ms) && h.bucket_ms > 0 ? ` (${formatDuration(h.bucket_ms)} buckets)` : ''}`);
  if (h.truncated) out.push(`${pre}truncated at ${displayNumber(h.points.length)} points`);
  for (const n of h.notes || []) if (n) out.push(`${pre}${operatorNote(n)}`);
  return out;
}

/** Server coverage notes may name internal storage ("Recorded in db.table (col); …"); operators get the meaning only. */
export function operatorNote(n: string): string {
  if (/^Recorded in \S+ \([^)]*\) according to its recording policy\.?$/.test(n)) return 'recorded according to policy';
  return /^Recorded in \S+ \([^)]*\); rows are changes only\.?$/.test(n) ? 'recorded changes only' : n;
}

/** Merge equal notes from several series (keeps first-seen order). */
export function uniqueNotes(notes: string[]): string[] {
  return Array.from(new Set(notes.filter(Boolean)));
}

// ------------------------------------------------------------------------------------------ value modes

export const VALUE_MODES: readonly ValueMode[] = ['latest', 'min', 'max', 'avg', 'sum', 'count', 'delta', 'first'];

const SHORT_MODE: Record<ValueMode, string> = {
  latest: 'Latest',
  min: 'Min',
  max: 'Max',
  avg: 'Avg',
  sum: 'Sum',
  count: 'Count',
  delta: 'Change',
  first: 'First',
};

export interface ModeValue {
  /** number for reductions; any latest value (boolean/string/number) for `latest`. */
  value: unknown;
  state: DataState;
  ts: number | null;
  /** e.g. "Avg · 1h" (null for latest). */
  modeLabel: string | null;
  notes: string[];
}

/** Quality summary of reduced points: any BAD/UNCERTAIN → uncertain, all GOOD → good, else unknown. */
function pointsState(points: HistoryPoint[]): DataState {
  const withValue = points.filter((p) => p.v !== null && p.v !== undefined);
  if (!withValue.length) return 'no_data';
  let allGood = true;
  for (const p of withValue) {
    const q = (p.q || '').toUpperCase();
    if (q === 'BAD' || q === 'UNCERTAIN') return 'uncertain';
    if (q !== 'GOOD') allGood = false;
  }
  return allGood ? 'good' : 'unknown';
}

/** Value of a series for a `value_mode` (latest value or a reduction over the history points). */
export function modeValue(s: SeriesData | undefined, mode: ValueMode, range: { start: number; end: number }): ModeValue {
  if (!s) return { value: null, state: 'no_data', ts: null, modeLabel: null, notes: [] };
  if (mode === 'latest') {
    const l = s.latest;
    const v = l?.value;
    return {
      value: v === undefined || (typeof v === 'number' && !Number.isFinite(v)) ? null : v,
      state: s.error ? 'bad' : l?.state ?? 'no_data',
      ts: l?.ts ?? null,
      modeLabel: null,
      notes: [],
    };
  }
  const label = `${SHORT_MODE[mode]} · ${rangeLabel(range)}`;
  const h = s.history;
  if (!h) return { value: null, state: 'no_data', ts: null, modeLabel: label, notes: ['History not available'] };
  const notes: string[] = [];
  const pts = h.points || [];
  const hasNonNumeric = pts.some((p) => p.v !== null && p.v !== undefined && !isNumber(p.v));
  let value: number | null = reduce(pts, mode);
  if (mode !== 'count' && hasNonNumeric && !pts.some((p) => isNumber(p.v))) {
    value = null;
    notes.push(`${SHORT_MODE[mode]} needs numeric values`);
  }
  if (h.downsampled) notes.push('Downsampled: computed from contributing sample counts, endpoints and bucket summaries');
  if (h.truncated) notes.push(`Truncated at ${displayNumber(pts.length)} points`);
  for (const n of h.notes || []) if (n) notes.push(n);
  const point = mode === 'first' ? pts.find(numericEndpoint) : pts[pts.length - 1];
  const last = point?.bucket ? (mode === 'first' ? point.bucket.firstTs : point.bucket.lastTs) : point?.t ?? null;
  const st = (h.status || '').toUpperCase();
  const state: DataState = st === 'ERROR' ? 'bad' : pointsState(pts);
  return { value, state, ts: last, modeLabel: label, notes };
}

export function modeLabelShort(mode: ValueMode): string {
  return SHORT_MODE[mode];
}

/** Unit of a series (display override first). */
export function unitOf(s: SeriesData): string | null {
  return s.binding?.unit || s.unit || null;
}

/** Distinct non-empty units of the given series, in order. */
export function unitsOf(list: SeriesData[]): string[] {
  return Array.from(new Set(list.map(unitOf).map((u) => u || '')));
}

/** Provenance note of a series: mirrored Edge sources are read-only and name their origin. */
export function seriesProvenance(s: SeriesData): {
  mirror: boolean;
  originLabel: string | null;
  linkStatus: string | null;
  effectiveMode: string | null;
  note: string | null;
} {
  const prov = s.provenance ?? s.resolved?.provenance ?? s.latest?.provenance ?? s.history?.provenance ?? null;
  const res = s.resolved?.resource as { origin_label?: string | null; origin_installation_id?: string | null; link_status?: string | null } | null | undefined;
  const origin = prov?.origin_label || res?.origin_label || null;
  const link = prov?.link_status || res?.link_status || null;
  const mode = prov?.effective_mode || null;
  const mirror = Boolean(s.readOnly || s.resolved?.read_only || prov || res?.origin_installation_id);
  return {
    mirror,
    originLabel: origin ?? prov?.origin_installation_id ?? res?.origin_installation_id ?? null,
    linkStatus: link,
    effectiveMode: mode,
    note: prov?.note ?? null,
  };
}

/**
 * Legend/tooltip label of a series: Factory / Machine / Signal path (from the resolved resource and
 * source key) plus unit, and the Edge origin when the source is a read-only mirror.
 */
export function seriesLegendParts(s: SeriesData): string[] {
  const parts: string[] = [];
  const prov = seriesProvenance(s);
  if (prov.mirror) parts.push(prov.originLabel ? `Edge: ${prov.originLabel}` : 'Edge mirror');
  const custom = (s.binding?.label || '').trim();
  if (custom) parts.push(custom);
  const res = s.resolved;
  const src = s.binding?.source;
  const path = Array.isArray(res?.resource?.path) ? res!.resource!.path! : [];
  const resourceParts = [...path, res?.resource?.name || ''].map((p) => String(p || '').trim()).filter(Boolean);
  if (resourceParts.length) parts.push(...resourceParts);
  if (res?.kind === 'signal' || src?.kind === 'signal' || src?.kind === 'signal_key') {
    const key = res?.key || (src?.kind === 'signal_key' ? src.key : '') || res?.label || s.label;
    if (key && key !== custom && !resourceParts.includes(key)) parts.push(key);
  } else if (res?.kind === 'model_field' || src?.kind === 'model_field') {
    const fieldPath = res?.field_path || (src?.kind === 'model_field' ? src.field_path : '');
    const fallback = res?.label || s.label;
    const modelField = fieldPath || fallback;
    if (modelField && modelField !== custom) parts.push(modelField);
  } else if (!custom && !resourceParts.length) {
    if (s.label) parts.push(s.label);
  }
  if (!parts.length && s.label) parts.push(s.label);
  const unit = unitOf(s);
  if (unit) parts.push(unit);
  return parts.filter(Boolean);
}

/** Unique legend label of one series: "Edge: Operations / Assembly / Main unit / speed (rpm)". */
export function seriesLegendLabel(s: SeriesData): string {
  return seriesLegendParts(s).join(' / ');
}

// Reserve user-authored labels before assigning suffixes (e.g. "A", "A", "A (2)").
export function uniqueLabels(labels: string[]): string[] {
  const reserved = new Set(labels);
  const counts = new Map<string, number>();
  return labels.map((base) => {
    let n = (counts.get(base) ?? 0) + 1;
    while (n > 1 && reserved.has(`${base} (${n})`)) n++;
    counts.set(base, n);
    return n === 1 ? base : `${base} (${n})`;
  });
}

export function seriesLegendLabels(list: SeriesData[]): string[] {
  return uniqueLabels(list.map(seriesLegendLabel));
}

/** Compact explicit aliases only. Keep origin and unit visible and full paths for ambiguous aliases. */
export function seriesLegendCaptions(list: SeriesData[]): string[] {
  const captions = list.map((s) => {
    const alias = s.binding?.label?.trim();
    if (!alias) return seriesLegendLabel(s);
    const prov = seriesProvenance(s);
    const origin = prov.mirror ? edgeDisplayName(prov.originLabel || 'mirror') : '';
    return [origin, alias, unitOf(s)].filter(Boolean).join(' · ');
  });
  const seen = new Set<string>();
  const ambiguous = new Set<string>();
  for (const caption of captions) {
    if (seen.has(caption)) ambiguous.add(caption);
    seen.add(caption);
  }
  return uniqueLabels(captions.map((caption, i) => ambiguous.has(caption) ? seriesLegendLabel(list[i]) : caption));
}

export function isNumericSeries(s: SeriesData): boolean {
  if (s.value_kind === 'number') return true;
  if (s.value_kind === 'boolean' || s.value_kind === 'string' || s.value_kind === 'json') return false;
  // unknown kind: decide from the data present (never coerce)
  const pts = s.history?.points ?? [];
  const sample = pts.find((p) => p.v !== null && p.v !== undefined);
  if (sample) return isNumber(sample.v);
  const lv = s.latest?.value;
  return lv === null || lv === undefined || isNumber(lv);
}

// ------------------------------------------------------------------------------------------ pairing

export interface Pair {
  x: number;
  y: number;
  tx: number;
  ty: number;
  qx: string | null;
  qy: string | null;
}

/**
 * Pairs X and Y samples by timestamp: each X point is matched with the nearest Y point within
 * `toleranceMs` (0 = exact timestamps only); every point is used at most once (closest pairs first).
 * Points outside the tolerance are never paired; they are reported as unmatched.
 */
export function pairByTime(xs: NumPoint[], ys: NumPoint[], toleranceMs: number): { pairs: Pair[]; unmatchedX: number; unmatchedY: number } {
  const X = xs.filter((p) => Number.isFinite(p.t) && Number.isFinite(p.v));
  const Y = ys.filter((p) => Number.isFinite(p.t) && Number.isFinite(p.v));
  const tol = Math.max(0, toleranceMs);
  const pairs: Pair[] = [];

  // The closest remaining cross-series pair must be adjacent on the time axis. Group duplicates
  // so equal-distance ties always follow X time/index, then Y time/index, including exact matches.
  const samples = [...X.map((p) => ({ p, x: true })), ...Y.map((p) => ({ p, x: false }))];
  samples.sort((a, b) => a.p.t - b.p.t); // stable: all X at this time precede all Y at this time
  const groups: Array<{ t: number; x: boolean; pos: number; end: number; prev: number; next: number }> = [];
  for (let i = 0; i < samples.length; i++) {
    const { p, x } = samples[i];
    const prev = groups.length - 1;
    const last = groups[prev];
    if (last && last.t === p.t && last.x === x) last.end++;
    else {
      if (last) last.next = groups.length;
      groups.push({ t: p.t, x, pos: i, end: i + 1, prev, next: -1 });
    }
  }
  // Heap only contains original neighbours and edges exposed by consumption. Each group
  // disappears once, keeping memory linear even when the tolerance covers the whole window.
  const queue = new PairCandidates();
  const offer = (left: number, right: number) => {
    if (left < 0 || right < 0) return;
    const a = groups[left], b = groups[right];
    const dt = b.t - a.t;
    if (a.x !== b.x && dt <= tol) queue.push({ dt, xi: a.x ? left : right, yi: a.x ? right : left });
  };
  groups.forEach((g, i) => offer(i, g.next));
  for (let edge = queue.pop(); edge; edge = queue.pop()) {
    const a = groups[edge.xi], b = groups[edge.yi];
    if (a.pos >= a.end || b.pos >= b.end) continue;
    while (a.pos < a.end && b.pos < b.end) {
      const x = samples[a.pos++].p, y = samples[b.pos++].p;
      pairs.push({ x: x.v as number, y: y.v as number, tx: x.t, ty: y.t, qx: x.q, qy: y.q });
    }
    const left = Math.min(edge.xi, edge.yi), right = Math.max(edge.xi, edge.yi);
    const before = groups[left].pos === groups[left].end ? groups[left].prev : left;
    const after = groups[right].pos === groups[right].end ? groups[right].next : right;
    if (before >= 0) groups[before].next = after;
    if (after >= 0) groups[after].prev = before;
    offer(before, after);
  }
  pairs.sort((a, b) => a.tx - b.tx);
  return { pairs, unmatchedX: X.length - pairs.length, unmatchedY: Y.length - pairs.length };
}

type PairCandidate = { dt: number; xi: number; yi: number };
function byProximity(a: PairCandidate, b: PairCandidate): number {
  return a.dt - b.dt || a.xi - b.xi || a.yi - b.yi;
}

/** Min heap of adjacent X/Y groups. Indices and tie order stay fixed as samples are consumed. */
class PairCandidates {
  private heap: PairCandidate[] = [];

  push(entry: PairCandidate): void {
    const h = this.heap;
    let i = h.length;
    while (i > 0) {
      const parent = (i - 1) >> 1;
      if (byProximity(h[parent], entry) <= 0) break;
      h[i] = h[parent];
      i = parent;
    }
    h[i] = entry;
  }

  pop(): PairCandidate | undefined {
    const h = this.heap;
    const top = h[0], last = h.pop();
    if (!last || !h.length) return top;
    let i = 0;
    while (2 * i + 1 < h.length) {
      let child = 2 * i + 1;
      if (child + 1 < h.length && byProximity(h[child + 1], h[child]) < 0) child++;
      if (byProximity(last, h[child]) <= 0) break;
      h[i] = h[child];
      i = child;
    }
    h[i] = last;
    return top;
  }
}
