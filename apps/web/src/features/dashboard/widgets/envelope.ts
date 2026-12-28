import { contains, validateVertices, type Region, type RegionKind } from '../regionGeometry';
import type { HistoryData } from '../types';
import { gapThreshold, numericPoints, pairByTime } from './data';

export function rawHistoryIssue(history?: HistoryData | null): string | null {
  if (!history || history.status !== 'OK') return 'A complete history response is required.';
  if (history.downsampled || history.truncated || history.next_cursor || history.bucket_ms
      || history.points.some(p => p.bucket)) return 'Select a shorter range or increase Max points for raw samples.';
  return null;
}

type EnvelopeSettings = {
  regions?: unknown; kind: RegionKind; inclusive: boolean; logX: boolean; logY: boolean; tolerance: number;
};

export function envelope(
  x: HistoryData | null, y: HistoryData | null,
  { regions: configured, kind, inclusive, logX, logY, tolerance }: EnvelopeSettings,
) {
  const regions: Region[] = [];
  const error = rawHistoryIssue(x) || rawHistoryIssue(y);
  if (error || !x || !y) return { error: error || 'History is unavailable.' } as const;
  const entries = configured ?? [];
  if (!Array.isArray(entries) || entries.length > 5) return { error: 'Choose up to five regions.' } as const;
  if (entries.length && kind === 'polygon' && (logX || logY)) {
    return { error: 'Use linear X and Y scales for polygon edges, or select a rectangular region.' } as const;
  }
  for (const [index, entry] of entries.entries()) {
    const checked = validateVertices(entry?.vertices, kind);
    if (checked.error) return { error: 'Region ' + (index + 1) + ' · ' + checked.error } as const;
    if (checked.vertices.some(([x, y]) => (logX && x <= 0) || (logY && y <= 0))) {
      return { error: 'Logarithmic scales require positive coordinates on that axis.' } as const;
    }
    regions.push({
      id: entry.id || 'r' + index, label: entry.label || 'Region ' + (index + 1),
      color: entry.color || null, vertices: checked.vertices,
    });
  }

  const xs = numericPoints(x.points), ys = numericPoints(y.points);
  const indexX = new Map(xs.map((p, i) => [p.t, i]));
  const indexY = new Map(ys.map((p, i) => [p.t, i]));
  if (indexX.size !== xs.length || indexY.size !== ys.length) {
    return { error: 'Distinct sample times are required to track XY pairs.' } as const;
  }
  const xGap = gapThreshold([...indexX.keys()], null), yGap = gapThreshold([...indexY.keys()], null);
  const { pairs } = pairByTime(xs, ys, tolerance);
  const points = pairs.filter(p => p.qx?.toUpperCase() === 'GOOD' && p.qy?.toUpperCase() === 'GOOD'
      && (!logX || p.x > 0) && (!logY || p.y > 0) && Math.max(Math.abs(p.x), Math.abs(p.y)) <= 1e150)
    .map(p => ({ ...p, inside: regions.length ? regions.some(r => contains(r.vertices, [p.x, p.y], inclusive)) : null }));
  if (!points.length) return { error: 'No valid GOOD pairs. Check tolerance and log scales.' } as const;
  const breaks = new Set<number>();
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1], b = points[i];
    if (indexX.get(b.tx)! !== indexX.get(a.tx)! + 1 || indexY.get(b.ty)! !== indexY.get(a.ty)! + 1
        || (xGap && b.tx - a.tx > xGap) || (yGap && b.ty - a.ty > yGap)) breaks.add(i);
  }
  const inside = regions.length ? points.filter(p => p.inside).length : null;
  const omitted = x.points.length + y.points.length - 2 * points.length;
  return { regions, points, breaks, inside, omitted };
}
