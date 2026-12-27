import type { SeriesData } from '../types';
import { isNumber, type ValueMode } from '../format';
import { isNumericSeries, modeValue, uniqueLabels, unitOf } from './data';

type Range = { start: number; end: number };

export function measuredValue(s: SeriesData, mode: ValueMode, range: Range): number | null {
  if (s.error || s.resolved?.ok === false || !isNumericSeries(s)) return null;
  if (mode !== 'latest') {
    const h = s.history;
    if (!h || h.status?.toUpperCase() !== 'OK' || h.truncated || h.next_cursor) return null;
    if (h.downsampled && h.points.some(p => p.v != null && !(p.bucket?.count && p.bucket.count > 0))) return null;
  }
  const mv = modeValue(s, mode, range);
  return mv.state === 'good' && isNumber(mv.value) ? mv.value : null;
}

interface Contribution {
  source: SeriesData;
  index: number;
  label: string;
  value: number;
}

export function contributions(series: SeriesData[], mode: ValueMode, range: Range, listZeros = false) {
  const labels = uniqueLabels(series.map(s => s.label || 'Signal'));
  const entries: Contribution[] = [];
  const zero: string[] = [];
  const negative: string[] = [];
  const invalid: string[] = [];
  const units = new Set<string>();
  series.forEach((source, index) => {
    const label = labels[index];
    const value = measuredValue(source, mode, range);
    if (value === null) invalid.push(label);
    else if (value < 0) negative.push(label);
    else if (value === 0) zero.push(label);
    else {
      units.add(mode === 'count' ? 'samples' : unitOf(source)?.trim() || '');
      entries.push({ source, index, label, value });
    }
  });
  const total = entries.reduce((sum, e) => sum + e.value, 0);
  const unit = [...units][0] || '';
  const notes = [
    invalid.length ? `${invalid.length} unavailable, poor quality or incomplete (${invalid.join(', ')})` : '',
    negative.length ? `${negative.length} negative excluded (${negative.join(', ')})` : '',
    zero.length ? `${zero.length} zero${listZeros ? ' (' + zero.join(', ') + ')' : ''}` : '',
  ].filter(Boolean);
  const error = !entries.length ? 'No positive weights'
    : !isNumber(total) ? 'Sum outside the numeric range'
    : units.size > 1 ? 'Use the same unit for all weights' : '';
  if (units.size > 1) notes.unshift([...units].map(u => u || 'unknown unit').join(' / '));
  return { entries, total, unit, notes, error };
}

/** A resource name may be shared by several plants. Never merge resources by name. */
export function byResource(entries: Contribution[]) {
  const groups = new Map<string, Contribution[]>();
  for (const e of entries) {
    const resource = e.source.resolved?.resource;
    const key = resource?.id ? JSON.stringify([resource.origin_installation_id, resource.id]) : '';
    const members = groups.get(key) ?? [];
    members.push(e);
    groups.set(key, members);
  }
  const labels = uniqueLabels([...groups].map(([key, members]) => {
    const resource = members[0].source.resolved?.resource;
    return key ? resource?.name || resource?.code || 'Resource' : 'Unassigned';
  }));
  return [...groups.values()].map((members, i) => ({
    label: labels[i], members, value: members.reduce((sum, e) => sum + e.value, 0),
  }));
}

/** The graph depicts containment, never an inferred pipe path or direction of mass transfer. */
export function contributionGraph(entries: Contribution[]) {
  const groups = byResource(entries);
  const names = uniqueLabels(['Included total', ...groups.map(g => g.label), ...entries.map(e => e.label)]);
  const leaves = new Map(entries.map((e, i) => [e.index, names[1 + groups.length + i]]));
  const nodes = [{ name: names[0], value: entries.reduce((sum, e) => sum + e.value, 0), sourceIndex: -1 }];
  const links: { source: string; target: string; value: number }[] = [];
  groups.forEach((g, i) => {
    const name = names[i + 1];
    nodes.push({ name, value: g.value, sourceIndex: -1 });
    links.push({ source: names[0], target: name, value: g.value });
    for (const e of g.members) {
      const target = leaves.get(e.index)!;
      nodes.push({ name: target, value: e.value, sourceIndex: e.index });
      links.push({ source: name, target, value: e.value });
    }
  });
  return { nodes, links };
}

/** A missing axis changes the meaning of the whole polygon, so omit the entire profile. */
export function radarProfile(series: SeriesData[], mode: ValueMode, range: Range, normalize: boolean) {
  const missing: string[] = [];
  const names = uniqueLabels(series.map(s => s.label || 'Signal'));
  const axes: { name: string; value: number; min: number; max: number; unit: string }[] = [];
  let useRanges = normalize && mode !== 'count' && mode !== 'sum' && mode !== 'delta';
  series.forEach((source, i) => {
    const value = measuredValue(source, mode, range);
    if (value === null) {
      missing.push(names[i]);
      return;
    }
    const lo = useRanges ? measuredValue(source, 'min', range) : null;
    const hi = useRanges ? measuredValue(source, 'max', range) : null;
    const min = Math.min(0, value, lo ?? 0), max = Math.max(0, value, hi ?? 0);
    if (lo === null || hi === null || min === max) useRanges = false;
    axes.push({ name: names[i], value, min, max, unit: mode === 'count' ? 'samples' : unitOf(source) || '' });
  });
  if (!useRanges) {
    const min = Math.min(0, ...axes.map(a => a.value));
    const max = Math.max(0, ...axes.map(a => a.value));
    for (const a of axes) {
      a.min = min;
      a.max = min === max ? 1 : max;
    }
  }
  return { axes, missing, useRanges };
}
