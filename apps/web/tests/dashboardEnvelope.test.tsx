import React from 'react';
import test from 'node:test';
import assert from 'node:assert/strict';
import { renderToStaticMarkup } from 'react-dom/server.browser';
import { bounds, contains, parseVertices, rectangle, validateVertices, type Vertex } from '../src/features/dashboard/regionGeometry';
import { RegionEditor } from '../src/pages/15_Dashboards/studio/RegionEditor';
import { envelope } from '../src/features/dashboard/widgets/envelope';
import { historyParamsOf } from '../src/features/dashboard/runtime/RuntimeProvider';
import type { DashboardWidget, HistoryData, RegistryLimits, TimeRange } from '../src/features/dashboard/types';

const triangle: Vertex[] = [[0, 0], [5, 0], [0, 5]];
const history = (values: number[]): HistoryData => ({
  status: 'OK', downsampled: false, truncated: false, bucket_ms: null, next_cursor: null,
  notes: [], fidelity: 'raw', points: values.map((v, i) => ({ v, t: i * 1000, q: 'GOOD' })),
});
const x = history([1, 4, 0, 1]);
const y = history([1, 4, 1, 9]);
const input = { regions: [{ vertices: triangle }], kind: 'polygon' as const, inclusive: true, logX: false, logY: false, tolerance: 0 };

test('Raw XY samples are not automatically assigned operating limits', () => {
  const result = envelope(x, y, { ...input, regions: [] });
  assert.ok(!('error' in result));
  assert.equal(result.inside, null);
  assert.deepEqual(result.regions, []);
  assert.ok(result.points.every(p => p.inside === null));
  assert.match(renderToStaticMarkup(<RegionEditor value={[]} id="r" kind="polygon" onChange={() => {}} />), /Add polygon/);
});

test('Triangle membership follows both boundary policies and counts overlapping regions only once', () => {
  const inclusive = envelope(x, y, input);
  const exclusive = envelope(x, y, { ...input, inclusive: false });
  const union = envelope(x, y, { ...input, regions: [...input.regions, { vertices: rectangle(0, 5, 0, 5) }] });
  for (const [result, flags] of [
    [inclusive, [true, false, true, false]],
    [exclusive, [true, false, false, false]],
    [union, [true, true, true, false]],
  ] as const) {
    assert.ok(!('error' in result));
    assert.deepEqual(result.points.map(p => p.inside), flags);
    assert.equal(result.inside, flags.filter(Boolean).length);
  }
});

test('Concave and reversed polygons distinguish interior, vertex, horizontal edge and notch', () => {
  const polygon: Vertex[] = [[0,0],[4,0],[4,4],[2,2],[0,4]];
  for (const v of [polygon, [...polygon].reverse()]) {
    assert.equal(contains(v, [0.5, 2], false), true);
    assert.equal(contains(v, [2, 3], true), false);
    for (const edge of [[0, 0], [1, 0], [2, 2], [3, 3], [0, 2]] as Vertex[]) {
      assert.equal(contains(v, edge, true), true);
      assert.equal(contains(v, edge, false), false);
    }
  }
});

test('Editor coordinates cannot silently become a fabricated zone', () => {
  assert.deepEqual(parseVertices('0, 0\n5 0\n0, 5\n0, 0').vertices, triangle);
  assert.deepEqual(bounds(rectangle(-1, 3, -5, 0)), [-1, 3, -5, 0]);
  assert.ok(parseVertices('0,\n0,5\n5,0').error);
  assert.ok(validateVertices(triangle, 'rectangle').error);
  for (const invalid of [[], [[0,0],[1,1],[2,2]], [[0,0],[1,1],[0,1],[1,0]],
    [[0,0],[1,1],[1,1]], [[0,0],[2,0],[2,Infinity]], [[0,0],[3,0],[1,0],[0,3]]]) {
    assert.ok(validateVertices(invalid, 'polygon').error);
  }
});

test('Raw-only limits refuse aggregate history, ambiguous timestamps and misleading log polygons', () => {
  for (const bad of [{ ...x, downsampled: true }, { ...x, next_cursor: 'next' }, { ...x, bucket_ms: 1 },
    { ...x, truncated: true }, { ...x, status: 'PARTIAL' }, { ...x, points: [x.points[0], x.points[0]] }]) {
    assert.ok('error' in envelope(bad, y, input));
  }
  assert.ok('error' in envelope(x, y, { ...input, logX: true }));
  assert.ok('error' in envelope(x, y, { ...input, regions: [{ vertices: rectangle(0, 5, 0, 5) }], kind: 'rectangle', logX: true }));
  const limits = {} as RegistryLimits;
  const resolution = (type: string) => historyParamsOf({ type, time: { mode: 'global' } } as DashboardWidget, {}, {} as TimeRange, limits, false).resolution;
  for (const k of ['operating_envelope', 'frequency_spectrum', 'spc', 'capability_distribution', 'wind_rose', 'gantt', 'state_timeline', 'deviation_chart']) assert.equal(resolution(k), 'raw');
  assert.equal(resolution('timeseries'), 'auto');
});

test('Bad or unmatched samples break trajectories and stay outside the denominator', () => {
  const quality = history([1, 4, 0, 1]);
  quality.points[1].q = 'BAD';
  const result = envelope(quality, y, input);
  assert.ok(!('error' in result));
  assert.equal(result.points.length, 3);
  assert.equal(result.inside, 2);
  assert.equal(result.omitted, 2);
  assert.deepEqual([...result.breaks], [1]);
});
