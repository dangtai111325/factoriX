import { isNumber, numericSummary, scaleHistoryPoint } from '../format';
import type { Binding, HistoryPoint } from '../types';
import { numericPoints, withGaps } from '../widgets/data';
import type { RawHistory } from './store';

type Entry = { data: RawHistory | null; error: string | null; loading: boolean } | null;
type Window = { start: number; end: number };

export function visibleCursor(t: number | null, range: Window) {
  return t !== null && t >= range.start && t <= range.end ? t : null;
}

/** Never carry or interpolate a reading into an empty timestamp or substitute a bucket mean. */
export function measuredAt(points: HistoryPoint[], target: number | null) {
  if (target == null) return null;
  let result: number | null = null;
  for (const p of points) {
    if (p.t < target) continue;
    if (p.t > target) break;
    if (result !== null || p.bucket || p.q?.toUpperCase() !== 'GOOD' || !isNumber(p.v)) return null;
    result = p.v;
  }
  return result;
}

export function trendData(entry: Entry, binding: Binding, range: Window) {
  const history = entry?.data;
  const failed = !!entry?.error || (history && !['OK', 'PARTIAL', 'NO_DATA'].includes(history.status));
  const loading = !failed && !history;
  const partial = history?.truncated || history?.next_cursor || history?.status === 'PARTIAL';
  const raw: HistoryPoint[] = [];
  const notes: string[] = [];
  let excluded = 0, duplicate = false, invalid = false;
  let aggregated = !!history?.downsampled;
  for (const p of (!failed && history?.points) || []) {
    if (!isNumber(p.t)) { invalid = true; continue; }
    if ((p.bucket?.lastTs ?? p.t) < range.start || (p.bucket?.firstTs ?? p.t) > range.end) continue;
    if (p.t === raw[raw.length - 1]?.t) duplicate = true;
    if (p.bucket) {
      aggregated = true;
      if (!p.bucket.count || p.bucket.count < 1) { invalid = true; continue; }
    }
    const point = scaleHistoryPoint(p, binding.scale ?? 1, binding.offset ?? 0);
    if (p.v != null && !isNumber(point.v)) invalid = true;
    raw.push(point);
  }
  // A model snapshot without a recorded verdict may be inspected, never measured as GOOD.
  // Keep nulls at every other instant in both traces so they cannot bridge each other.
  const numbers = numericPoints(raw);
  const model = history?.fidelity === 'model_snapshots';
  const unverified = (p: typeof numbers[number]) => model && !p.bucket && p.q === null && p.v !== null;
  let unknownCount = 0;
  const pts = numbers.map(p => {
    if (p.q?.toUpperCase() === 'GOOD' && p.v !== null) return p;
    if (unverified(p)) unknownCount++;
    else excluded++;
    return { ...p, v: null };
  });
  const unknown = unknownCount
    ? withGaps(numbers.map(p => unverified(p) ? p : { ...p, v: null }), history?.bucket_ms).data
    : null;
  const st = numericSummary(pts);
  if (failed) notes.push('History unavailable');
  else if (loading) notes.push('Loading history…');
  else if (!st.count && !unknown) notes.push('No GOOD numeric samples');
  if (partial) notes.push('Partial history · shorten the range');
  if (aggregated) notes.push('Bucket means · review raw for individual samples');
  if (duplicate) notes.push('Repeated timestamps · exact comparison unavailable');
  if (invalid) notes.push('Non-numeric samples or invalid bucket metadata');
  if (excluded) notes.push(excluded + ' missing or non-GOOD samples excluded from chart');
  if (unknown) notes.push(unknownCount + ' model snapshot' + (unknownCount === 1 ? '' : 's') + ' with unknown quality');
  else if (model) notes.push('Model snapshots only');
  const exact = !failed && !loading && !partial && !aggregated && !duplicate && !invalid && st.count > 0;
  return { raw, pts, st, notes, unknown, exact, loading, failed: !!failed, gapped: withGaps(pts, history?.bucket_ms) };
}

export function trendWindow(points: HistoryPoint[], tA: number, tB: number) {
  const start = Math.min(tA, tB), end = Math.max(tA, tB);
  const inside = points.filter(p => !p.bucket && p.t >= start && p.t <= end && p.q?.toUpperCase() === 'GOOD');
  return numericSummary(inside);
}

function csvText(label: string) {
  const text = /^[\s\u0000-\u001f]*[=+@-]/.test(label) ? "'" + label : label;
  return '"' + text.replace(/"/g, '""') + '"';
}

/** Keep the wide UTC layout. Append quality for every measurement, including excluded points. */
export function trendCsv(series: { caption: string; raw: HistoryPoint[]; exact: boolean }[]) {
  if (!series.length || series.some(s => !s.exact)) return null;
  const rows = new Map<number, string[]>();
  const count = series.length;
  for (const [i, s] of series.entries()) {
    for (const p of s.raw) {
      if (!isNumber(p.t) || p.bucket || (p.v != null && !isNumber(p.v))) return null;
      const row = rows.get(p.t) ?? new Array<string>(2 * count).fill('');
      if (row[count + i]) return null;
      row[i] = p.v == null ? '' : String(p.v);
      row[count + i] = csvText(p.q || 'UNKNOWN');
      rows.set(p.t, row);
    }
  }
  const header = ['timestamp_iso', ...series.map(s => csvText(s.caption)),
    ...series.map((s, i) => csvText('Quality ' + (i + 1) + ' · ' + s.caption))];
  const lines = [header.join(',')];
  for (const t of [...rows.keys()].sort((a, b) => a - b)) {
    lines.push(new Date(t).toISOString() + ',' + rows.get(t)!.join(','));
  }
  return lines.join('\r\n');
}
