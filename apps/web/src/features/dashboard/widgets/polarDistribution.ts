import type { HistoryData } from '../types';
import { edgeListIssue } from '../numericEdges';
import { numericPoints, pairByTime } from './data';
import { rawHistoryIssue } from './envelope';

interface Settings {
  sectors: number;
  radians: boolean;
  tolerance: number;
  edges: unknown;
  percent: boolean;
}

/** ECharts places the first category at the middle of its band. Align that
 * centre with the configured zero bearing, for either direction of rotation. */
export function polarStart(sectors: number, north: boolean, clockwise: boolean) {
  return (north ? 90 : 0) + (clockwise ? 1 : -1) * (180 / sectors);
}

export function polarDistribution(angle: HistoryData | null, magnitude: HistoryData | null, settings: Settings) {
  const { sectors, radians, tolerance, edges, percent } = settings;
  const error = edgeListIssue(edges, true) || rawHistoryIssue(angle) || rawHistoryIssue(magnitude);
  if (error || !angle || !magnitude) return { error: error || 'Waiting for both readings.' } as const;
  if (!Number.isInteger(sectors) || sectors < 4 || sectors > 36) return { error: 'Choose 4 to 36 sectors.' } as const;
  const xs = numericPoints(angle.points), ys = numericPoints(magnitude.points);
  if ([xs, ys].some(points => new Set(points.map(p => p.t)).size !== points.length)) {
    return { error: 'Use distinct timestamps for each source to pair readings.' } as const;
  }
  const { pairs } = pairByTime(xs, ys, tolerance);
  // Edge values are lower bounds. Include the band below the first threshold
  // and the open-ended highest band, so no valid observation disappears.
  const lower = [0, ...(edges as number[]).filter(e => e > 0)];
  const counts = lower.map(() => new Array<number>(sectors).fill(0));
  const total = new Array<number>(sectors).fill(0);
  const peak = new Array<number>(sectors).fill(0);
  const means = new Array<number>(sectors).fill(0);
  let used = 0, negative = 0, rejected = 0;
  const cycle = radians ? 2 * Math.PI : 360;
  for (const pair of pairs) {
    if (pair.qx?.toUpperCase() !== 'GOOD' || pair.qy?.toUpperCase() !== 'GOOD') {
      rejected++;
      continue;
    }
    if (pair.y < 0) {
      negative++;
      continue;
    }
    const sector = (Math.floor((pair.x % cycle) / cycle * sectors + 0.5) + sectors) % sectors;
    let band = 0;
    while (band + 1 < lower.length && pair.y >= lower[band + 1]) band++;
    counts[band][sector]++;
    total[sector]++;
    means[sector] += (pair.y - means[sector]) / total[sector];
    peak[sector] = Math.max(peak[sector], pair.y);
    used++;
  }
  if (used === 0) return { error: 'Use GOOD angle and nonnegative magnitude samples within the pairing tolerance.' } as const;
  const bands = lower.map((low, i) => ({
    low, high: lower[i + 1] ?? null, counts: counts[i],
    values: counts[i].map(n => percent ? n * 100 / used : n),
  }));
  return {
    error: null, bands, total, peak, means, used, negative, rejected,
    unmatched: angle.points.length + magnitude.points.length - 2 * pairs.length,
  } as const;
}
