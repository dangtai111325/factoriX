import test from 'node:test';
import assert from 'node:assert/strict';
import {
  DashboardRuntimeStore, historyWindow, previousHistoryParams, type HistoryParams,
} from '../src/features/dashboard/runtime/store';
import { bucketBounds, previousPeriod } from '../src/features/dashboard/widgets/comparison';
import type { HistoryData, HistoryBucket } from '../src/features/dashboard/types';

const range = { start: 120, end: 220 };
const history: HistoryData = {
  status: 'OK', downsampled: false, truncated: false, fidelity: '', notes: [], bucket_ms: null, next_cursor: null,
  points: [19, 20, 40, 60, 80, 100, 120].map((t, i) => ({ t, v: i, q: i === 2 ? 'BAD' : i === 4 ? null : 'GOOD' })),
};
const bucket: HistoryBucket = { first: 5, last: 6, firstTs: 128, lastTs: 154, min: 2, max: 9, count: 4 };

test('compare translates only the preceding half-open window, preserves gaps and follows playback', () => {
  const result = previousPeriod(history, range);
  assert.deepEqual(result.line?.data, [[120, 1], [140, null], [160, 3], [180, null], [200, 5]]);
  assert.match(result.note!, /omitted/);
  assert.deepEqual(previousPeriod(history, range, 160).line?.data, [[120, 1], [140, null], [160, 3]]);
  assert.match(previousPeriod(null, range).note!, /Loading/);
  for (const patch of [{ status: 'NO_DATA' }, { status: 'ERROR' }, { status: 'PARTIAL' }, { truncated: true }, { next_cursor: 'p2' }]) {
    const partial = previousPeriod({ ...history, ...patch }, range);
    assert.ok(partial.note);
    assert.equal(partial.line, null);
  }
});

test('bucket bounds use actual sample times, real extrema and finite ordered intervals', () => {
  const point = { t: 120, v: 5.5, q: null, bucket };
  const invalid = [{ lastTs: 127 }, { firstTs: null }, { count: 0 }, { max: 1 }, { min: NaN }, { max: null }];
  assert.deepEqual(bucketBounds([
    point, { ...point, q: 'BAD' }, { ...point, bucket: undefined },
    ...invalid.map(patch => ({ ...point, bucket: { ...bucket, ...patch } })),
  ], range), [[128, 154, 2, 9]]);
  assert.deepEqual(bucketBounds([point], { ...range, end: 145 }), []);
  const aggregated = previousPeriod({ ...history, downsampled: true, points: [point] }, { start: 220, end: 320 });
  assert.deepEqual(aggregated.line?.data, [[220, 5.5]]);
  assert.match(aggregated.note!, /averages/);
  const playback = previousPeriod({ ...history, downsampled: true, points: [point] }, { start: 220, end: 320 }, 250);
  assert.equal(playback.line, null);
});

const params: HistoryParams = {
  range: { kind: 'relative', last: '1h' }, mode: 'operational', resolution: 'auto', maxPoints: 100, liveAppend: true,
};
const enabled = { compare_range: 'previous_equal' };
test('only opted-in time series retain a second window, never with a live subscription', () => {
  assert.equal(previousHistoryParams('timeseries', {}, params), null);
  assert.equal(previousHistoryParams('timeseries', { compare_range: 'none' }, params), null);
  assert.equal(previousHistoryParams('bar', enabled, params), null);
  const prev = previousHistoryParams('timeseries', enabled, params)!;
  assert.equal(prev.liveAppend, false);
  const now = Date.parse('2026-10-25T02:30:00Z');
  assert.deepEqual(historyWindow(prev, now), { start: now - 7200000, end: now - 3600000 });
  assert.deepEqual(historyWindow(params, now), { start: now - 3600000, end: now });
});

test('history queue batches each period, shares retained sources and aborts only the released comparison', t => {
  const store = new DashboardRuntimeStore();
  const timers: Array<() => void> = [];
  const calls: Array<{ sources: string[]; start: string; end: string; signal: AbortSignal }> = [];
  const savedWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const savedDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
  Object.defineProperty(globalThis, 'window', { configurable: true, value: {
    setTimeout(fn: () => void) { return timers.push(fn); },
    setInterval() { return 1; }, clearInterval() {}, clearTimeout() {},
  } });
  Object.defineProperty(globalThis, 'document', { configurable: true, value: {
    cookie: '', addEventListener() {}, removeEventListener() {},
  } });
  t.after(() => {
    store.stop();
    if (savedWindow) Object.defineProperty(globalThis, 'window', savedWindow);
    else Reflect.deleteProperty(globalThis, 'window');
    if (savedDocument) Object.defineProperty(globalThis, 'document', savedDocument);
    else Reflect.deleteProperty(globalThis, 'document');
  });
  t.mock.method(globalThis, 'fetch', (_url: string, init: RequestInit) => {
    calls.push({ ...JSON.parse(String(init.body)), signal: init.signal });
    return new Promise<Response>(() => {});
  });
  const flush = () => { while (timers.length) timers.shift()!(); };
  store.start();
  const current = store.retainHistory('a', params);
  assert.equal(store.retainHistory('a', params), current);
  store.retainHistory('b', params);
  const prev = previousHistoryParams('timeseries', enabled, params)!;
  const prior = store.retainHistory('a', prev);
  assert.equal(store.retainHistory('a', prev), prior);
  assert.notEqual(current, prior);
  flush();
  assert.equal(calls.length, 2);
  assert.deepEqual(calls[0].sources, ['a', 'b']);
  assert.deepEqual(calls[1].sources, ['a']);
  assert.equal(calls[1].end, calls[0].start);
  assert.equal(Date.parse(calls[0].end) - Date.parse(calls[1].start), 7200000);
  store.releaseHistory(prior);
  flush();
  assert.equal(calls[1].signal.aborted, false);
  store.releaseHistory(prior);
  flush();
  assert.equal(calls[1].signal.aborted, true);
  assert.equal(calls[0].signal.aborted, false);
  assert.equal(calls.length, 2);
});
