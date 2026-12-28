import test from 'node:test';
import assert from 'node:assert/strict';
import { extendStateHistory, stateTimeline, type StateCache } from '../src/pages/08_SignalsCatalog/stateTrend';
import { findGaps, normalizeSeries, valueAt } from '../src/pages/historian/historianModel';
import type { HistorianSeriesPoint, HistorianSeriesResult } from '../src/lib/storagePhysicalApi';

const hour = 3600;
const make = (seconds: number, pulse = false): HistorianSeriesPoint => ({
  ts: new Date(seconds * 1000).toISOString(), value: pulse ? 'HIGH' : 'LOW', quality: 'GOOD', record_kind: 'RAW_OPERATIONAL',
});
function page(points: HistorianSeriesPoint[], limit: number, epoch = 2): HistorianSeriesResult {
  return {
    series_key: 's', data_epoch: epoch, source_kind: 'signal', display_name: 'Valve', value_type: 'string',
    status: 'OK', fidelity: 'operational_full', points: points.slice(-limit), total: points.length,
    truncated: points.length > limit, downsampled: false, coverage_notes: [],
    stats: { min: null, max: null, avg: null, last: null, last_ts: null, count: points.length,
      total: points.length, good_pct: 100, gap_threshold_ms: 3000 },
  };
}
const timeline = (r: HistorianSeriesResult) => stateTimeline(normalizeSeries(r, '#123', 'Valve'), 0, 6 * hour * 1000);

test('a six-hour constant signal becomes one run and refresh reuses the verified overlapping prefix', async () => {
  const all = Array.from({ length: 6 * hour }, (_, i) => make(i));
  const cache = new Map<string, StateCache>();
  let calls = 0;
  const get = async (end: string, n: number) => {
    calls++;
    return page(all.filter((p) => p.ts < end), n);
  };
  const row = await extendStateHistory(page(all, 600), 0, cache, get);
  assert.equal(calls, 5);
  assert.equal(row.truncated, false);
  const trend = timeline(row);
  assert.equal(trend.points.length, 1);
  assert.equal(trend.stateWindow?.changes, 0);
  assert.equal(trend.stateWindow?.initial, 'LOW');
  assert.equal(trend.stateWindow?.coveragePct, 100);
  assert.equal(trend.stateWindow?.durations.get('LOW'), 21_600_000);
  all.push(...Array.from({ length: 5 }, (_, i) => make(6 * hour + i)));
  const next = await extendStateHistory(page(all, 600), 5000, cache, get);
  assert.equal(calls, 5);
  assert.equal(next.points.length, 21_600);
  assert.equal(next.points[0].ts, make(5).ts);
  const reset = await extendStateHistory(page(all, 600, 3), 5000, cache, async () => undefined);
  assert.equal(reset.points.length, 600, 'earlier epoch must not be reused');
  assert.equal(reset.truncated, true);
});

test('a one-second pulse survives compression and an interruption stays blank after the hold limit', () => {
  const all = Array.from({ length: 6 * hour }, (_, i) => make(i, i === 3600)).filter((_, i) => i < 7200 || i >= 7320);
  const trend = timeline(page(all, all.length));
  assert.equal(trend.stateWindow?.changes, 2);
  assert.equal(trend.stateWindow?.durations.get('HIGH'), 1000);
  assert.equal(valueAt(trend, 3600500, true)?.raw, 'HIGH');
  assert.equal(valueAt(trend, 7205000, true), null);
  assert.deepEqual(findGaps(trend, 0, 21600000), [{ startMs: 7202000, endMs: 7320000 }]);
  assert.equal(trend.stateWindow?.missingMs, 118000);
  assert.equal(trend.stateWindow?.coveragePct, 99.4);
  assert.equal(valueAt(trend, 7320001, true)?.raw, 'LOW');
});

test('failed backfill is partial, does not extrapolate backwards and never pages numeric or mirrored sources', async () => {
  const data = page(Array.from({length: 900}, (_, i) => make(i)), 600);
  const cache = new Map<string, StateCache>();
  const failed = await extendStateHistory(data, 0, cache, async () => { throw Error('offline'); });
  assert.equal(failed.truncated, true);
  assert.equal(valueAt(timeline(failed), 1000, true), null);
  let calls = 0;
  for (const patch of [{ value_type: 'float64' }, { fidelity: 'replica' }, { truncated: false }]) {
    await extendStateHistory({ ...data, ...patch }, 0, cache, async () => { calls++; return undefined; });
  }
  assert.equal(calls, 0);
});

test('high-churn runs are explicitly partial instead of rendering an unbounded SVG', () => {
  const points = Array.from({ length: 4000 }, (_, i) => make(i, i % 2 === 0));
  const trend = timeline(page(points, points.length));
  assert.equal(trend.points.length, 2000);
  assert.equal(trend.truncated, true);
  assert.equal(trend.stateWindow?.measuredFrom, 2000000);
});

test('leading silence and invalid quality never count towards starting state, duration or changes', () => {
  const readings = [make(1), { ...make(2, true), quality: 'BAD' }, { ...make(3), quality: null },
    { ...make(4), value: null }, { ...make(5), quality: 'STALE' }, make(6, true), make(7)];
  const row = normalizeSeries(page(readings, 7), '#123', 'Valve');
  const s = stateTimeline(row, 0, 7000);
  assert.equal(s.stateWindow?.initial, null);
  assert.deepEqual(findGaps(s, 0, 7000), [{ startMs: 0, endMs: 1000 }]);
  assert.equal(s.stateWindow?.missingMs, 1000);
  assert.equal(s.stateWindow?.goodMs, 2000);
  assert.equal(s.stateWindow?.coveragePct, 28.5);
  assert.equal(s.stateWindow?.changes, 0);
  assert.deepEqual([...s.stateWindow!.durations], [['LOW', 1000], ['HIGH', 1000]]);
  assert.equal(stateTimeline(row, 2000, 7000).stateWindow?.initial, null);
  assert.equal(stateTimeline(row, 1000, 7000).stateWindow?.initial, 'LOW');
});

test('false is a real starting state and a clipped start is never displayed as 100% coverage', () => {
  const row = normalizeSeries(page([{ ...make(0), value: false }], 1), '#123', 'Input');
  assert.equal(stateTimeline(row, 0, 3000).stateWindow?.initial, 'false');
  assert.equal(stateTimeline(row, -1, 3000).stateWindow?.coveragePct, 99.9);
  assert.equal(stateTimeline(row, -1, 3000).stateWindow?.initial, null);
});
