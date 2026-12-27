import test from 'node:test';
import assert from 'node:assert/strict';
import { historyPlotLayers, historyPlotPoints, historyRange } from '../src/features/dataSources/recentHistoryPlot';
import type { HistorianSeriesPoint } from '../src/lib/storagePhysicalApi';

const point = (patch: Partial<HistorianSeriesPoint>): HistorianSeriesPoint => ({
  ts: '2026-12-26T00:00:00Z', value: 10, quality: 'GOOD', record_kind: 'RAW_OPERATIONAL', ...patch,
});

test('numeric aggregate buckets are plotted without claiming raw quality', () => {
  const [bucket] = historyPlotPoints([point({ record_kind: 'AGGREGATE', quality: null, value: 113.8, min: 112, max: 115, count: 35 })]);
  assert.equal(bucket.v, 113.8);
  assert.equal(bucket.aggregate, true);
});

test('raw bad, unknown and nonnumeric values do not become good samples', () => {
  const points = historyPlotPoints([
    point({ quality: 'BAD' }), point({ quality: null }), point({ value: '12' }),
    point({ value: false }), point({ value: Infinity }), point({ quality: 'good', value: 0 }),
    point({ record_kind: 'AGGREGATE', value: null }),
  ]);
  assert.deepEqual(points.map(p => p.v), [null, null, null, null, null, 0, null]);
});

test('points are sorted chronologically', () => {
  const points = historyPlotPoints([point({ ts: '2026-12-26T01:00:00Z', value: 2 }), point({ value: 1 })]);
  assert.deepEqual(points.map(p => p.v), [1, 2]);
});

test('history caption remains compact without collapsing narrow ranges', () => {
  assert.equal(historyRange(113.73833262, 115.3966659), '113.738 – 115.397');
  assert.equal(historyRange(1.0000001, 1.0000002), '1.0000001 – 1.0000002');
  assert.equal(historyRange(0, 0), '0');
});

test('missing quality has its own trace without claiming GOOD or splicing through bad readings', () => {
  const points = historyPlotPoints([
    point({ value: 0 }), point({ value: 2, quality: null }), point({ value: 3, quality: null }),
    point({ value: 999, quality: 'BAD' }), point({ value: 4, quality: null }), point({ value: 5 }),
  ].map((p, i) => ({ ...p, ts: new Date(i * 1000).toISOString() })));
  const layers = historyPlotLayers(points, null)!;
  assert.equal(layers.main.dots.length, 2);
  assert.equal(layers.unknown.dots.length, 3);
  assert.equal(layers.unknown.path.match(/M/g)?.length, 2);
  assert.equal(layers.main.path.includes('L'), false);
  assert.deepEqual([layers.min, layers.max], [0, 5]);
  assert.equal(historyPlotLayers([], null), null);
});
