import type { HistorianSeriesPoint } from '../../lib/storagePhysicalApi';

export interface PlotPoint { t: number; v: number | null; aggregate: boolean }

// Aggregated historian buckets carry averages and bounds, but no raw quality verdict.
export function historyPlotPoints(points: HistorianSeriesPoint[]): PlotPoint[] {
  return points.map(p => {
    const aggregate = p.record_kind === 'AGGREGATE';
    const acceptable = aggregate || p.quality?.toUpperCase() === 'GOOD';
    return { t: Date.parse(p.ts), aggregate,
      v: acceptable && typeof p.value === 'number' && Number.isFinite(p.value) ? p.value : null };
  }).sort((a, b) => a.t - b.t);
}

// Keep distinct endpoints visible when the span is smaller than the display precision.
export function historyRange(min: number, max: number): string {
  const label = (n: number) => String(Number(n.toPrecision(6)));
  if (min === max) return label(min);
  return label(min) === label(max) ? min + ' – ' + max : label(min) + ' – ' + label(max);
}
