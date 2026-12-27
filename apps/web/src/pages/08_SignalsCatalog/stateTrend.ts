import type { HistorianSeriesPoint, HistorianSeriesResult } from '../../lib/storagePhysicalApi';
import { isDiscreteType, normQ, type Pt, type QualitySeg, type Series } from '../historian/historianModel';

const OLDER_PAGES = 5;
const PAGE_SIZE = 5000;
const MAX_RUNS = 2000;
const MAX_TEXT = 128;

export type StateCache = { points: HistorianSeriesPoint[]; truncated: boolean; loadedAt: number; epoch?: number };
export interface StateTimeline extends Series {
  stateWindow?: {
    changes: number;
    initial: string | null;
    goodMs: number;
    coveragePct: number;
    measuredFrom: number;
    measuredUntil: number;
    missingMs: number;
    durations: Map<string, number>;
  };
}

function smallState(p: HistorianSeriesPoint) {
  return p.value == null || typeof p.value === 'boolean' || (typeof p.value === 'string' && p.value.length <= MAX_TEXT);
}

/** Auto returns the newest text/boolean readings. Walk backwards through half-open windows
 * once per selection, then reuse the overlapping prefix. No extrapolation from a partial response. */
export async function extendStateHistory(
  row: HistorianSeriesResult,
  startMs: number,
  cache: Map<string, StateCache>,
  older: (end: string, limit: number) => Promise<HistorianSeriesResult | undefined>,
): Promise<HistorianSeriesResult> {
  const key = row.series_key;
  if (!row.truncated || !row.points.length || row.status !== 'OK' || row.fidelity !== 'operational_full' ||
      !isDiscreteType(row.value_type) || !row.points.every(smallState)) {
    cache.delete(key);
    return row;
  }
  const old = cache.get(key);
  const first = row.points[0];
  const now = Date.now();
  // Match a real overlapping sample before reusing older readings. Periodically retry
  // an incomplete prefix, without reloading all history every five seconds.
  if (old && row.data_epoch != null && row.data_epoch === old.epoch &&
      (!old.truncated || now - old.loadedAt < 60_000)) {
    const overlap = old.points.findIndex((p) => p.ts === first.ts && p.data_epoch === first.data_epoch &&
      p.quality === first.quality && p.value === first.value);
    if (overlap >= 0) {
      const previous = old.points.slice(0, overlap).filter((p) => Date.parse(p.ts) >= startMs);
      const points = previous.concat(row.points).slice(-PAGE_SIZE * (OLDER_PAGES + 1));
      const truncated = old.truncated || points.length < previous.length + row.points.length;
      cache.set(key, { points, truncated, loadedAt: old.loadedAt, epoch: row.data_epoch });
      return { ...row, points, truncated };
    }
  }
  let points = row.points;
  let truncated = true;
  let attempted = false;
  for (let pass = 0; pass < OLDER_PAGES && truncated; pass++) {
    if (Date.parse(points[0].ts) <= startMs) break;
    const page = await older(points[0].ts, PAGE_SIZE).catch(() => { attempted = true; return undefined; });
    if (page) attempted = true;
    if (!page || page.series_key !== key || page.status !== 'OK' || page.fidelity !== row.fidelity || page.data_epoch !== row.data_epoch ||
        !page.points.length || page.downsampled || !page.points.every(smallState) ||
        Date.parse(page.points[page.points.length - 1].ts) >= Date.parse(points[0].ts)) break;
    points = page.points.concat(points);
    truncated = page.truncated;
  }
  if (attempted) cache.set(key, { points, truncated, loadedAt: now, epoch: row.data_epoch });
  return { ...row, points, truncated };
}

/** Retain every observed transition and quality change. Time beyond the server's hold
 * threshold is an explicit gap, never a continuation of the previous state. */
export function stateTimeline(series: Series, startMs: number, endMs: number): StateTimeline {
  if (!series.discrete || series.changeOnly || !series.points.length || series.downsampled || series.fidelity !== 'operational_full') return series;
  const hold = series.serverStats?.gap_threshold_ms;
  if (!hold || !Number.isFinite(hold) || hold <= 0 || !(endMs > startMs)) return series;
  const runs: Pt[] = [];
  for (let i = 0; i < series.points.length; i++) {
    const point = series.points[i];
    const from = Math.max(startMs, point.t);
    const until = Math.min(series.points[i + 1]?.t ?? endMs, point.t + hold, endMs);
    if (until <= from) continue;
    const prev = runs[runs.length - 1];
    if (prev && prev.stateEndMs === from && prev.raw === point.raw && prev.q === point.q && prev.epoch === point.epoch) {
      prev.stateEndMs = until;
    } else runs.push({ ...point, t: from, stateEndMs: until });
  }
  if (!runs.length) return series;
  const points = runs.slice(-MAX_RUNS);
  const durations = new Map<string, number>();
  const segments: QualitySeg[] = [];
  const usable = (p: Pt) => p.q === 'GOOD' && p.raw != null;
  const initial = points[0].t === startMs && usable(points[0]) ? String(points[0].raw) : null;
  let goodMs = 0;
  let missingMs = points[0].t - startMs;
  let changes = 0;
  const append = (start: number, end: number, q: QualitySeg['q']) => {
    const last = segments[segments.length - 1];
    if (last && last.q === q && last.endMs === start) last.endMs = end;
    else segments.push({ startMs: start, endMs: end, q });
  };
  if (missingMs > 0) append(startMs, points[0].t, 'GAP');
  points.forEach((p, i) => {
    const until = p.stateEndMs!;
    const next = points[i + 1];
    const nextTime = next?.t ?? endMs;
    if (usable(p)) {
      const label = String(p.raw);
      goodMs += until - p.t;
      durations.set(label, (durations.get(label) ?? 0) + until - p.t);
    }
    if (p.q) append(p.t, until, normQ(p.q));
    if (until < nextTime) {
      missingMs += nextTime - until;
      append(until, nextTime, 'GAP');
    } else if (next && usable(p) && usable(next) && p.raw !== next.raw && p.epoch === next.epoch) changes++;
  });
  return { ...series, points, segments, truncated: series.truncated || runs.length > MAX_RUNS,
    stateWindow: {
      initial, changes, missingMs, goodMs, durations,
      // Never round a small interruption up to 100% coverage.
      coveragePct: Math.floor(1000 * goodMs / (endMs - startMs)) / 10,
      measuredFrom: points[0].t, measuredUntil: points[points.length - 1].stateEndMs!,
    } };
}
