import type { MarkerPosition, SeriesData } from './types';
import { isNumber } from './format';

type Space = MarkerPosition['space'];
export function markerSpace(type: string, options: Record<string, unknown>): Space | null {
  if (type === 'spatial_heatmap') return options.coordinate_mode === 'pixels' ? 'pixels' : 'normalized';
  if (type === 'geomap' || type === 'node_graph') return 'normalized';
  return null;
}

export function parsePosition(x: string, y: string, space: Space): MarkerPosition | null {
  const max = space === 'pixels' ? 8192 : 100;
  if (!x.trim() || !y.trim()) return null;
  const a = Number(x), b = Number(y);
  if (![a, b].every(n => Number.isFinite(n) && n >= 0 && n <= max)) return null;
  return { x: a, y: b, space };
}

/** An unresolved, untrusted or stale reading must never inherit the minimum scale color. */
export function markerValue(s: SeriesData) {
  if (s.error || s.resolved?.ok === false || s.latest?.state !== 'good') return null;
  const v = s.latest.value;
  return isNumber(v) || typeof v === 'boolean' || typeof v === 'string' ? v : null;
}

export function resourceGroup(s: SeriesData) {
  const r = s.resolved?.resource;
  return r?.id && !s.error && s.resolved?.ok ? JSON.stringify([r.origin_installation_id, r.id]) : '';
}

export interface MarkerPoint { x: number; y: number; index: number }
export interface Unplaced { index: number; reason: string }

export function placeMarkers(series: SeriesData[], space: Space, width: number, height: number, fit = false) {
  const placed: MarkerPoint[] = [];
  const unplaced: Unplaced[] = [];
  series.forEach((s, index) => {
    const p = s.binding.position;
    if (!p || !isNumber(p.x) || !isNumber(p.y) || !parsePosition(String(p.x), String(p.y), p.space)) {
      unplaced.push({ index, reason: 'No X/Y' });
    } else if (p.space !== space) {
      unplaced.push({ index, reason: 'Check coordinate units' });
    } else if (space === 'pixels' && (p.x > width || p.y > height)) {
      unplaced.push({ index, reason: 'Outside panel' });
    } else {
      placed.push({ x: p.x, y: p.y, index });
    }
  });
  if (space === 'normalized') {
    const xs = placed.map(p => p.x), ys = placed.map(p => p.y);
    const left = fit ? Math.min(...xs) : 0, right = fit ? Math.max(...xs) : 100;
    const top = fit ? Math.min(...ys) : 0, bottom = fit ? Math.max(...ys) : 100;
    const zoom = fit ? 100 / (Math.max(right - left, bottom - top) || 100) : 1;
    for (const p of placed) {
      p.x = width * (0.5 + (p.x - (left + right) / 2) * zoom / 100);
      p.y = height * (0.5 + (p.y - (top + bottom) / 2) * zoom / 100);
    }
  }
  return { placed, unplaced };
}

/** A cluster always opens a list. Its count and anchor never act as an averaged reading or location. */
export function clusterMarkers(placed: MarkerPoint[], threshold: number) {
  const groups: MarkerPoint[][] = [];
  for (const p of placed) {
    const near = groups.find(([a]) => Math.hypot(p.x - a.x, p.y - a.y) <= threshold);
    if (near) near.push(p);
    else groups.push([p]);
  }
  return groups;
}
