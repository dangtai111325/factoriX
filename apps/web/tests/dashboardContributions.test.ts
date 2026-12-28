import test from 'node:test';
import assert from 'node:assert/strict';
import type { SeriesData } from '../src/features/dashboard/types';
import { byResource, contributionGraph, contributions, radarProfile } from '../src/features/dashboard/widgets/contributions';
import { computePareto } from '../src/features/dashboard/widgets/transforms';

const range = { start: 0, end: 100 };
function source(label: string, value: number | null, id = 'id', unit = 'kW') {
  return {
    label, value_kind: 'number', unit, binding: {},
    resolved: { ok: true, resource: { name: 'Line', id } },
    latest: { value, state: value == null ? 'no_data' : 'good' },
    history: { status: 'OK', points: [{ t: 0, v: value, q: 'GOOD' }] },
  } as unknown as SeriesData;
}

test('Positive weights omit bad readings and preserve fractional contributions without rounding', () => {
  const stale = source('Stale', 42);
  stale.latest!.state = 'stale';
  const result = contributions([source('Zero', 0), source('None', null), source('Reversed', -4),
    source('Line', 3), source('Line', 6), source('Included total', 0.001), stale], 'latest', range, true);
  assert.equal(result.error, '');
  assert.equal(result.total, 9.001);
  assert.equal(result.entries.length, 3);
  assert.match(result.notes.join(' '), /2 unavailable.*None, Stale.*1 negative.*Reversed.*1 zero.*Zero/);
  const { nodes, links } = contributionGraph(result.entries);
  assert.deepEqual(links.map(l => l.value), [9.001, 3, 6, 0.001]);
  assert.equal(new Set(nodes.map(n => n.name)).size, 5);
  assert.equal(links.some(l => l.source === l.target), false);
});

test('Grouping preserves distinct resources, units and the zero-only diagnostic', () => {
  const entries = [source('A', 2), source('B', 4, 'different'), source('C', 1, '')];
  const grouped = byResource(contributions(entries, 'latest', range).entries);
  assert.deepEqual(grouped.map(g => [g.label, g.value]), [['Line', 2], ['Line (2)', 4], ['Unassigned', 1]]);
  assert.match(contributions([source('A', 0)], 'latest', range).error, /No positive/);
  const mixed = [source('A', 4), source('B', 3, 'id', 'kWh')];
  assert.match(contributions(mixed, 'latest', range).error, /same unit/);
  const counts = contributions(mixed, 'count', range);
  assert.equal(counts.unit, 'samples');
  assert.equal(counts.total, 2);
});

test('Partial or poor-quality history cannot contribute to a sum', () => {
  const series = ['partial', 'truncated', 'cursor', 'uncertain', 'missing count', 'good'].map(n => source(n, 5));
  series[0].history!.status = 'PARTIAL';
  series[1].history!.truncated = true;
  series[2].history!.next_cursor = 'next';
  series[3].history!.points[0].q = 'UNCERTAIN';
  series[4].history!.downsampled = true;
  const result = contributions(series, 'sum', range);
  assert.equal(result.total, 5);
  assert.deepEqual(result.entries.map(e => e.label), ['good']);
});

test('Pareto ranks all inputs before limiting and always uses the full positive denominator', () => {
  const raw = [1, 2, 10].map((value, i) => ({ label: 'ABC'[i], color: 'red', value }));
  const omitted = computePareto(raw, 2);
  assert.deepEqual(omitted.map(i => i.value), [10, 2]);
  assert.equal(omitted[1].cumPct, 12 / 13 * 100);
  const grouped = computePareto(raw, 2, 'blue');
  assert.deepEqual(grouped.map(i => i.value), [10, 3]);
  assert.deepEqual(grouped.map(i => i.label), ['C', 'Other (2)']);
  assert.equal(grouped[1].cumPct, 100);
  assert.equal(grouped[0].cumPct, omitted[0].cumPct);
  assert.deepEqual(computePareto(raw, 3, 'blue').map(i => i.value), [10, 2, 1]);
});

test('Radar keeps zero and negative values, flags missing axes and discloses shared scales', () => {
  const readings = [source('A', 0), source('B', -4), source('C', 6)];
  const unavailable = radarProfile([...readings, source('D', null)], 'latest', range, true);
  assert.deepEqual(unavailable.missing, ['D']);
  const shared = radarProfile(readings, 'latest', range, true);
  assert.equal(shared.useRanges, false);
  assert.deepEqual(shared.axes.map(a => [a.value, a.min, a.max]), [[0, -4, 6], [-4, -4, 6], [6, -4, 6]]);
  readings[0].history!.points.push({ t: 2, v: 3, q: 'GOOD' });
  const normalized = radarProfile(readings, 'latest', range, true);
  assert.equal(normalized.useRanges, true);
  assert.deepEqual(normalized.axes.map(a => [a.min, a.max]), [[0, 3], [-4, 0], [0, 6]]);
});
