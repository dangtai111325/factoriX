import test from 'node:test';
import assert from 'node:assert/strict';
import { DashboardRuntimeStore, type RawHistory, type RawPoint, type HistoryParams } from '../src/features/dashboard/runtime/store';
import type { Binding } from '../src/features/dashboard/types';
import { measuredAt, trendCsv, trendData, trendWindow, visibleCursor } from '../src/features/dashboard/runtime/trend';

const binding = { scale: 2, offset: 1 } as Binding;
const range = { start: 1000, end: 4000 };
const point = (t: number, v: number | null, q = 'GOOD'): RawPoint => ({ t, v, q, epoch: 1 });
const raw = (points: RawPoint[]): RawHistory => ({
  status: 'OK', points, downsampled: false, truncated: false, bucket_ms: null,
  fidelity: 'raw', next_cursor: null, notes: [],
});
const entry = (points: RawPoint[]) => ({ data: raw(points), loading: false, error: null });

test('Ad hoc trends never reuse another interval or an errored response and respect binding transforms', () => {
  const input = entry([point(0, 999), point(1000, 3), point(4000, 5)]);
  const result = trendData(input, binding, range);
  assert.equal(result.exact, true);
  assert.deepEqual(result.gapped.data, [[1000, 7], [4000, 11]]);
  assert.equal(result.st.avg, 9);
  assert.equal(input.data.points[1].v, 3);
  assert.equal(trendData(null, binding, range).loading, true);
  assert.equal(trendData({ ...input, error: 'Failed' }, binding, range).raw.length, 0);
  assert.equal(visibleCursor(999, range), null);
  assert.equal(visibleCursor(1000, range), 1000);
});

test('Cursor values require an exact good timestamp and never carry adjacent readings into gaps', () => {
  const pts = [point(1000, 0), point(2000, 500, 'BAD'), point(3000, 7), point(4000, 9)];
  assert.equal(measuredAt(pts, 1000), 0);
  assert.equal(measuredAt(pts, 2000), null);
  assert.equal(measuredAt(pts, 3500), null);
  assert.equal(measuredAt(pts, 4010), null);
  assert.equal(measuredAt([point(0, 1), point(0, 2)], 0), null);
  assert.equal(trendWindow(pts, 3000, 1000).avg, 3.5);
});

test('Bucket summaries can be plotted but cannot replace raw samples for A/B or export', () => {
  const bucket = { ...point(1000, 2), bucket: { first: 1, last: 3, firstTs: 1010, lastTs: 1019, count: 3, min: 1, max: 3 } };
  const input = entry([bucket, point(2000, 10)]);
  const r = trendData(input, binding, range);
  assert.equal(r.st.avg, 9);
  assert.equal(r.st.min, 3);
  assert.equal(r.st.last, 21);
  assert.equal(measuredAt(r.pts, 1000), null);
  assert.equal(trendCsv([{ caption: 'Speed', ...r }]), null);
  for (const change of [{ truncated: true }, { status: 'PARTIAL' }, { next_cursor: 'more' }, { downsampled: true }]) {
    const visible = trendData({ ...input, data: { ...raw([point(2000, 10)]), ...change } }, binding, range);
    assert.equal(visible.exact, false);
  }
});

test('CSV preserves UTC, scaled values and quality without overwriting repeated timestamps', () => {
  const r = trendData(entry([point(1000, 1), point(2000, 4, 'BAD')]), binding, range);
  assert.deepEqual(r.gapped.data, [[1000, 3], [2000, null]]);
  const csv = trendCsv([{ caption: ' =Line "1"', ...r }])!;
  assert.match(csv, /"' =Line ""1"""/);
  assert.match(csv, /1970-01-01T00:00:01.000Z,3,"GOOD"/);
  assert.match(csv, /1970-01-01T00:00:02.000Z,9,"BAD"/);
  const repeated = trendData(entry([point(1000, 1), point(1000, 2)]), binding, range);
  assert.equal(repeated.exact, false);
  assert.equal(trendCsv([{ caption: 'A', ...repeated }]), null);
});

test('Live point evictions flag truncation and retry targets only failed retained history', t => {
  const store = new DashboardRuntimeStore();
  t.mock.method(store as any, 'emit', () => {});
  const params: HistoryParams = {
    range: { kind: 'relative', last: '1h' }, mode: 'operational', resolution: 'auto', maxPoints: 10, liveAppend: true,
  };
  const key = store.retainHistory('S', params), other = store.retainHistory('T', params);
  const ok = store['entries'].get(key)!, failed = store['entries'].get(other)!;
  ok.data = { ...raw([]), endpointPolicy: 'numeric_contributors' };
  ok.stale = false;
  failed.error = 'failed';
  failed.stale = false;
  const now = Date.now();
  for (let i = 13; i > 0; i--) store['appendTo'](ok, now - i, 2, 'GOOD', 1);
  assert.equal(ok.data!.points.length, 12);
  assert.ok(ok.data!.points.every(p => p.endpointPolicy === 'numeric_contributors'));
  assert.equal(ok.data!.truncated, true);
  store.retryHistory([key, other]);
  assert.equal(ok.stale, false);
  assert.equal(failed.error, null);
  assert.equal(failed.stale, true);
});

test('Unverified model snapshots are visible separately and never contribute to measurements', () => {
  const unknown = { ...point(1000, 0), q: null };
  const input = entry([unknown, point(2000, 6, 'BAD'), point(3000, 3), point(4000, 5)]);
  input.data.fidelity = 'model_snapshots';
  const result = trendData(input, binding, range);
  assert.deepEqual(result.unknown, [[1000, 1], [2000, null], [3000, null], [4000, null]]);
  assert.deepEqual(result.gapped.data, [[1000, null], [2000, null], [3000, 7], [4000, 11]]);
  assert.equal(result.st.count, 2);
  assert.equal(result.st.avg, 9);
  assert.equal(measuredAt(result.pts, 1000), null);
  assert.equal(trendWindow(result.pts, 1000, 3000).avg, 7);
  assert.match(trendCsv([{ caption: 'Field', ...result }])!, /01.000Z,1,"UNKNOWN"/);
  assert.match(result.notes.join(' '), /1 missing or non-GOOD/);
  assert.equal(trendData(entry([unknown]), binding, range).unknown, null);
});

test('Unknown-only model history cannot enable A/B or export and never substitutes invalid samples', () => {
  const input = entry([{ ...point(1000, 3), q: null }, { ...point(2000, null), q: null },
    point(3000, 8, 'UNCERTAIN'), { ...point(4000, 9), q: null }]);
  input.data.fidelity = 'model_snapshots';
  const result = trendData(input, binding, range);
  assert.deepEqual(result.unknown, [[1000, 7], [2000, null], [3000, null], [4000, 19]]);
  assert.equal(result.st.count, 0);
  assert.equal(result.exact, false);
  assert.equal(trendCsv([{ caption: 'Field', ...result }]), null);
  assert.match(result.notes.join(' '), /2 model snapshots with unknown quality/);
  assert.equal(trendData({ ...input, error: 'Failed' }, binding, range).unknown, null);
  input.data.points = [{ ...point(1000, 2), q: null, bucket: {
    first: 1, last: 3, firstTs: 1000, lastTs: 1010, count: 3, min: 1, max: 3,
  } }];
  assert.equal(trendData(input, binding, range).unknown, null);
});
