import test from 'node:test';
import assert from 'node:assert/strict';
import { DashboardRuntimeStore, type HistoryParams } from '../src/features/dashboard/runtime/store';

const params: HistoryParams = {
  range: { kind: 'absolute', start: '2026-01-01T00:00:00Z', end: '2026-01-02T00:00:00Z' },
  mode: 'operational', resolution: 'raw', maxPoints: 100, liveAppend: false,
};

test('an Edge epoch reset detaches only that origin from a pending mixed history response', async (t) => {
  const store = new DashboardRuntimeStore();
  const timers: Array<() => void> = [];
  const calls: Array<{ sources: string[]; finish: (response: Response) => void }> = [];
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
  t.mock.method(globalThis, 'fetch', (_url: string, init: RequestInit) =>
    new Promise<Response>((finish) => calls.push({ sources: init.body ? JSON.parse(String(init.body)).sources : [], finish })));
  const flush = () => { while (timers.length) timers.shift()!(); };
  const signal = (id: string, epoch: number, origin?: string) => {
    const frame = { type: 'latest' as const, signal_id: id, value: 1, data_epoch: epoch,
      provenance: origin ? { origin_installation_id: origin } : undefined };
    // Feed the actual socket callback. Later snapshots can omit provenance.
    store['onLatest'](frame);
  };
  store.start();
  signal('a', 2, 'one');
  signal('b', 1, 'two');
  signal('c', 2, 'one');
  const a = store.retainHistory('a', params);
  const b = store.retainHistory('b', params);
  const c = store.retainHistory('c', params);
  flush();
  assert.deepEqual(calls.map((call) => call.sources), [['a', 'b', 'c']]);
  signal('a', 2);
  signal('b', 1);
  flush();
  assert.equal(calls.length, 1);
  signal('a', 3);
  signal('c', 2);
  flush();
  assert.equal(store.getLatestSignal('c'), null, 'a stale sibling frame must not undo a reset');
  assert.equal(store.getLatestSignal('b')?.epoch, 1);
  assert.deepEqual(calls[1].sources, ['a', 'c']);
  calls[0].finish(Response.json({ series_list: calls[0].sources.map((series_key) => ({
    series_key, points: [{ ts: params.range.kind === 'absolute' ? params.range.start : '', value: 42 }],
  })) }));
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(store.getHistory(b)?.data?.points[0]?.v, 42);
  assert.equal(store.getHistory(a)?.data, null);
  assert.equal(store.getHistory(c)?.data, null);
  calls[1].finish(Response.json({ series_list: [] }));
  await new Promise((resolve) => setImmediate(resolve));
  const push = (epoch: number | null, time: string | null, value: number | null) =>
    store['onLatest']({ type: 'latest', signal_id: 'b', data_epoch: epoch, source_time: time, value });
  push(1, '2026-01-01T00:02:00Z', 3);
  push(1, '2026-01-01T00:01:00Z', 2);
  push(null, '2026-01-01T00:01:00Z', 1);
  push(null, null, 0);
  assert.equal(store.getLatestSignal('b')?.value, 3, 'a late or undated value cannot replace a dated sample');
  push(1, '2026-01-01T00:02:00Z', 0);
  assert.equal(store.getLatestSignal('b')?.value, 0);
  const delayed = store['refreshLatest'](['b', 'a']);
  push(1, '2026-01-01T00:02:00Z', 9);
  calls.at(-1)!.finish(Response.json({ items: [
    { signal_id: 'b', data_epoch: 1, source_time: '2026-01-01T00:02:00Z', value: 0 },
    { signal_id: 'a', data_epoch: 3, source_time: '2026-01-01T00:02:00Z', value: 8 },
  ] }));
  await delayed;
  assert.equal(store.getLatestSignal('b')?.value, 9, 'same-time HTTP response cannot overwrite a newer push');
  assert.equal(store.getLatestSignal('a')?.value, 8, 'other origins still settle');
  const empty = store['refreshLatest'](['b']);
  push(1, '2026-01-01T00:03:00Z', 10);
  calls.at(-1)!.finish(Response.json({ items: [{ signal_id: 'b', value: null }] }));
  await empty;
  assert.equal(store.getLatestSignal('b')?.value, 10, 'old HTTP no-data cannot hide a recent push');
  push(null, null, null);
  assert.equal(store.getLatestSignal('b')?.found, false, 'explicit no-data is not a late numeric sample');

  signal('local-1', 3);
  signal('local-2', 3);
  signal('local-1', 4);
  assert.equal(store.getLatestSignal('local-2'), null);
  assert.equal(store.getLatestSignal('b')?.found, false);
  assert.equal(store.getHistory(b)?.data?.points[0]?.v, 42);
});
