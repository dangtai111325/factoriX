import { displayTimestamp, offsetLabel } from '../../../lib/displayFormat';
import type { HistoryPoint, SeriesData } from '../types';
import { isNumber, reduce } from '../format';
import { uniqueLabels, unitOf } from './data';

type Period = 'none' | 'hour' | 'day' | 'week' | 'month';
type Reducer = 'count' | 'sum' | 'min' | 'max' | 'avg' | 'first' | 'last';
const DAY = 86400_000;
const dayStamp = (iso: string) => Date.parse(iso.slice(0, 10) + 'T00:00:00Z');
const isoDay = (day: number) => new Date(day).toISOString().slice(0, 10);
const weekDay = (day: number, monday: boolean) => (new Date(day).getUTCDay() + (monday ? 6 : 0)) % 7;

export function periodKey(t: number, bucket: Period) {
  if (bucket === 'none') return 'Total';
  const local = displayTimestamp(t, false);
  if (local === '—') return '';
  if (bucket === 'hour') return local.slice(0, 13) + ':00 ' + offsetLabel(t);
  if (bucket === 'month') return local.slice(0, 7);
  if (bucket === 'week') {
    const day = dayStamp(local);
    return 'W ' + isoDay(day - weekDay(day, true) * DAY);
  }
  return local.slice(0, 10);
}

type Cell = { points: HistoryPoint[]; start: number };

// Local to one reduction. Reuse a wall-clock key only when both ends of this UTC
// quarter-hour agree. This keeps per-signal timestamp jitter from multiplying Intl calls.
function periodResolver(bucket: Period) {
  const windows = new Map<number, string | null>();
  return (t: number) => {
    if (bucket === 'none') return 'Total';
    const span = 15 * 60_000;
    const start = Math.floor(t / span) * span;
    let value = windows.get(start);
    if (value === undefined) {
      const key = periodKey(start, bucket);
      value = periodKey(start + span - 1, bucket) === key ? key : null;
      if (windows.size < 36000) windows.set(start, value);
    }
    return value ?? periodKey(t, bucket);
  };
}

function groupPeriods(s: SeriesData, keyFor: (t: number) => string, reducer: Reducer) {
  const h = s.history;
  const groups = new Map<string, Cell>();
  const notes: string[] = [];
  if (s.error || !h || h.status !== 'OK' || h.truncated || h.next_cursor) {
    return { groups, notes: ['Complete history required'] };
  }
  let excluded = 0;
  for (const p of h.points) {
    if (p.q?.toUpperCase() !== 'GOOD' || p.v == null ||
        (!isNumber(p.v) && !['count', 'first', 'last'].includes(reducer))) {
      excluded++;
      continue;
    }
    const b = p.bucket;
    const start = b ? b.firstTs : p.t;
    const end = b ? b.lastTs : p.t;
    if (!isNumber(start) || !isNumber(end) || end < start || (h.downsampled && !b) ||
        (b && !(b.count && b.count > 0))) {
      return { groups: new Map<string, Cell>(), notes: ['Bucket timing or sample counts unavailable'] };
    }
    const key = keyFor(start);
    if (!key || (start !== end && keyFor(end) !== key)) {
      return { groups: new Map<string, Cell>(), notes: ['Samples span a period boundary · shorten the range or increase Max points'] };
    }
    const group = groups.get(key) ?? { start, points: [] };
    group.points.push(p);
    groups.set(key, group);
  }
  if (excluded) notes.push(`${excluded} invalid or non-GOOD excluded`);
  if (h.downsampled) notes.push('Bucket summaries');
  return { groups, notes };
}

function periodValue(points: HistoryPoint[], reducer: Reducer): number | string | boolean | null {
  if (!points.length) return null;
  if (reducer === 'first' || reducer === 'last') {
    const p = reducer === 'first' ? points[0] : points[points.length - 1];
    const v = p.bucket ? p.bucket[reducer] : p.v;
    return isNumber(v) || typeof v === 'string' || typeof v === 'boolean' ? v : null;
  }
  const value = reduce(points, reducer);
  return isNumber(value) ? value : null;
}

export function pivotPeriods(
  series: SeriesData[], bucket: Period, reducer: Reducer, maxRows: number,
  sort: 'label_asc' | 'label_desc' | 'value_asc' | 'value_desc',
) {
  const notes: string[] = [];
  const keyFor = periodResolver(bucket);
  const names = uniqueLabels(series.map(s => s.label));
  const all = series.map((s, i) => {
    const { groups, notes: issues } = groupPeriods(s, keyFor, reducer);
    if (issues.length) notes.push(names[i] + ' · ' + issues.join(' · '));
    const cells = new Map([...groups].map(([k, g]) => [k, periodValue(g.points, reducer)]));
    const rowTotal = periodValue([...groups.values()].flatMap(g => g.points), reducer);
    return { label: names[i], unit: reducer === 'count' ? '' : unitOf(s) || '', groups, cells, rowTotal };
  });
  const asc = sort === 'label_asc' || sort === 'value_asc';
  all.sort((a, b) => {
    if (sort.startsWith('label')) return a.label.localeCompare(b.label) * (asc ? 1 : -1);
    const x = a.rowTotal, y = b.rowTotal;
    if (x === null || y === null) return Number(x === null) - Number(y === null);
    return (isNumber(x) && isNumber(y) ? x - y : String(x).localeCompare(String(y))) * (asc ? 1 : -1);
  });
  const rows = all.slice(0, maxRows);
  if (all.length > maxRows) notes.unshift(`${rows.length} of ${all.length} rows · column totals use shown rows`);
  const order = new Map<string, number>();
  for (const r of rows) for (const [k, g] of r.groups) order.set(k, Math.min(g.start, order.get(k) ?? Infinity));
  const cols = [...order.keys()].sort((a, b) => order.get(a)! - order.get(b)!).slice(-12);
  if (order.size > 12) notes.unshift(`Last 12 of ${order.size} periods · row summaries use full range`);
  const mixed = new Set(rows.map(r => r.unit)).size > 1;
  if (mixed) notes.unshift('Mixed units · no combined values or heat scale');
  const totals = cols.map(c => {
    const points = rows.flatMap(r => r.groups.get(c)?.points || []);
    if (reducer === 'first' || reducer === 'last') points.sort((a, b) =>
      (a.bucket?.[reducer === 'first' ? 'firstTs' : 'lastTs'] ?? a.t) -
      (b.bucket?.[reducer === 'first' ? 'firstTs' : 'lastTs'] ?? b.t));
    return mixed ? null : periodValue(points, reducer);
  });
  const values = rows.flatMap(r => cols.map(c => r.cells.get(c))).filter(isNumber);
  const minV = values.length ? Math.min(...values) : 0;
  const maxV = values.length && !mixed ? Math.max(...values) : minV;
  return { cols, rows, minV, maxV, notes, totals, mixed };
}

type CalendarOptions = {
  layout: 'weeks' | 'months'; grain: 'day' | 'hour'; monday: boolean; days: number;
  range: { start: number; end: number }; reducer: Reducer;
};
export function calendarPeriods(s: SeriesData, options: CalendarOptions) {
  const { range, days, grain, layout, monday, reducer } = options;
  const { groups, notes } = groupPeriods(s, periodResolver(grain), reducer);
  const last = dayStamp(displayTimestamp(range.end, false));
  const first = Math.max(dayStamp(displayTimestamp(range.start, false)), last - (days - 1) * DAY);
  const daysInView = Array.from({ length: Math.floor((last - first) / DAY) + 1 }, (_, i) => first + i * DAY);
  const column = (day: number) => grain === 'hour' ? isoDay(day) : layout === 'months'
    ? isoDay(day).slice(0, 7) : isoDay(day - weekDay(day, monday) * DAY);
  const x = [...new Set(daysInView.map(column))];
  const hours = new Map<string, number>();
  const pending: { key: string; x: number; y: number; value: number; n: number }[] = [];
  const extra = new Set<number>();
  for (const [key, g] of groups) {
    const day = dayStamp(key);
    if (day < first || day > last) continue;
    const value = periodValue(g.points, reducer);
    if (!isNumber(value)) continue;
    let row: number;
    if (grain === 'hour') {
      const wall = key.slice(0, 13);
      const seen = hours.get(wall) || 0;
      hours.set(wall, seen + 1);
      const hour = Number(key.slice(11, 13));
      if (seen) extra.add(hour);
      row = hour + (seen ? 0.5 : 0);
    } else {
      row = layout === 'months' ? new Date(day).getUTCDate() - 1 : weekDay(day, monday);
    }
    pending.push({ key, x: x.indexOf(column(day)), y: row, value, n: reduce(g.points, 'count') ?? 0 });
  }
  const weekdays = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  const rows = grain === 'hour' ? 24 : layout === 'months' ? 31 : 7;
  const order = Array.from({ length: rows }, (_, i) => extra.has(i) ? [i, i + 0.5] : [i]).flat();
  const y = order.map(i => grain === 'hour' ? String(Math.floor(i)).padStart(2, '0') + ':00' + (i % 1 ? ' (2)' : '')
    : layout === 'months' ? String(i + 1) : weekdays[(i + (monday ? 1 : 0)) % 7]);
  const items = pending.map(row => ({ key: row.key, n: row.n, value: [row.x, order.indexOf(row.y), row.value] }));
  if (extra.size) notes.unshift('Repeated hour split by UTC offset');
  return { x, y, items, notes };
}
