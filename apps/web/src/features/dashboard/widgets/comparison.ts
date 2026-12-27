import type { HistoryData } from '../types';
import { isNumber } from '../format';
import { numericPoints, withGaps, type NumPoint } from './data';

export type Bounds = [firstTime: number, lastTime: number, min: number, max: number];
interface Window { start: number; end: number }

function usable(p: NumPoint): boolean {
  if (!isNumber(p.v)) return false;
  if (p.q?.toUpperCase() === 'GOOD') return true;
  // The Historian returns a null quality for AGGREGATE rows. The caller
  // distinguishes this from GOOD in both the chart note and the tooltip.
  return p.q === null && isNumber(p.bucket?.count) && p.bucket.count > 0;
}

/** The horizontal extent covers only observed times, not empty bucket edges. */
export function bucketBounds(points: NumPoint[], range: Window): Bounds[] {
  const out: Bounds[] = [];
  for (const p of points) {
    const b = p.bucket;
    if (!b || !usable(p) || !isNumber(b.count) || b.count < 1 ||
        !isNumber(b.firstTs) || !isNumber(b.lastTs) || !isNumber(b.min) || !isNumber(b.max) ||
        b.firstTs < range.start || b.lastTs > range.end || b.firstTs > b.lastTs || b.min > b.max) continue;
    out.push([b.firstTs, b.lastTs, b.min, b.max]);
  }
  return out;
}

export interface Comparison {
  line: ReturnType<typeof withGaps> | null;
  note: string | null;
}

export function previousPeriod(history: HistoryData | null | undefined, range: Window, until = range.end): Comparison {
  const skip = (note: string): Comparison => ({ line: null, note });
  if (!history) return skip('Loading previous period');
  if (history.truncated || history.next_cursor || history.status === 'PARTIAL') return skip('Previous period incomplete · shorten range or select auto resolution');
  if (history.status === 'NO_DATA') return skip('No data in previous period');
  const span = range.end - range.start;
  if (history.status !== 'OK' || !isNumber(span) || span <= 0) return skip('Previous period unavailable');
  let included = 0;
  let buckets = 0;
  const points = numericPoints(history.points)
    .filter(p => p.t >= range.start - span && p.t < range.start && p.t + span <= until)
    .filter(p => !p.bucket || until === range.end || (isNumber(p.bucket.lastTs) && p.bucket.lastTs + span <= until))
    .map(p => {
      const show = usable(p);
      if (show) {
        included++;
        if (p.bucket) buckets++;
      }
      return { ...p, t: p.t + span, v: show ? p.v : null };
    });
  if (!included) return skip(points.length ? 'No usable values in previous period' : 'No previous data in view');
  const notes: string[] = [];
  if (buckets) notes.push('Previous period includes bucket averages');
  if (included < points.length) notes.push('Missing or unverified previous samples omitted');
  return { line: withGaps(points, history.bucket_ms), note: notes.join(' · ') || null };
}
