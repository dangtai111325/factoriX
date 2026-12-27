import type { HistorianSeriesPoint } from '../../lib/storagePhysicalApi';

export interface PlotPoint { t: number; v: number | null; unverified: number | null; aggregate: boolean }

// Aggregated historian buckets carry averages and bounds, but no raw quality verdict.
export function historyPlotPoints(points: HistorianSeriesPoint[]): PlotPoint[] {
  return points.map(p => {
    const aggregate = p.record_kind === 'AGGREGATE';
    const acceptable = aggregate || p.quality?.toUpperCase() === 'GOOD';
    const value = typeof p.value === 'number' && Number.isFinite(p.value) ? p.value : null;
    return { t: Date.parse(p.ts), aggregate, v: acceptable ? value : null,
      unverified: !aggregate && !p.quality ? value : null };
  }).sort((a, b) => a.t - b.t);
}

// Keep distinct endpoints visible when the span is smaller than the display precision.
export function historyRange(min: number, max: number): string {
  const label = (n: number) => String(Number(n.toPrecision(6)));
  if (min === max) return label(min);
  return label(min) === label(max) ? min + ' – ' + max : label(min) + ' – ' + label(max);
}

/** Separate SVG paths prevent a missing verdict, rejected point or missing bucket bridging a run. */
export function historyPlotLayers(points: PlotPoint[], bucketMs: number | null | undefined) {
  const timed = points.filter((p) => Number.isFinite(p.t));
  const values = timed.flatMap((p) => p.v != null ? [p.v] : p.unverified != null ? [p.unverified] : []);
  if (!values.length) return null;
  const min = Math.min(...values), max = Math.max(...values);
  const t0 = timed[0].t, t1 = timed[timed.length - 1].t, dt = Math.max(1, t1 - t0);
  const layer = (field: 'v' | 'unverified') => {
    let previous: number | null = null;
    const dots: Array<[number, number]> = [];
    const path: string[] = [];
    for (const point of timed) {
      const value = point[field];
      if (value === null) { previous = null; continue; }
      const x = 5 + (point.t - t0) / dt * 290;
      const y = max === min ? 35 : 65 - (value - min) / (max - min) * 60;
      const gap = previous === null || (bucketMs && point.t - previous > bucketMs * 1.5);
      path.push((gap ? 'M' : 'L') + x + ' ' + y);
      dots.push([x, y]);
      previous = point.t;
    }
    return { path: path.join(' '), dots };
  };
  return { t0, t1, min, max, main: layer('v'), unknown: layer('unverified'), aggregate: timed.some((p) => p.aggregate) };
}
