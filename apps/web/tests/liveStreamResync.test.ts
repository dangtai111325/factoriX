import test from 'node:test';
import assert from 'node:assert/strict';
import { getPushedSignalIds, onStreamResync, subscribeCatalog, subscribeSignals, subscribeSubtables } from '../src/lib/liveStream';

test('burst loss requests one snapshot without swallowing adjacent events or losing signal coverage', async (t) => {
  const trailing = new Map<number, () => void>();
  const frames: Array<{ op: string; signal_ids?: string[] }> = [];
  let ws: FakeSocket;
  class FakeSocket {
    static OPEN = 1;
    readyState = 1;
    onopen?: () => void;
    onmessage?: (event: { data: string }) => void;
    constructor() { ws = this; }
    send(data: string) { frames.push(JSON.parse(data)); }
    close() {}
    emit(...messages: unknown[]) {
      this.onmessage?.({ data: JSON.stringify({ type: 'batch', messages }) });
    }
  }
  const original = Object.getOwnPropertyDescriptor(globalThis, 'WebSocket');
  const oldWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  Object.defineProperty(globalThis, 'WebSocket', { configurable: true, value: FakeSocket });
  Object.defineProperty(globalThis, 'window', { configurable: true, value: {
    setTimeout(fn: () => void) { trailing.set(7, fn); return 7; },
    clearTimeout(id: number) { trailing.delete(id); },
    location: { protocol: 'https:', host: 'example.invalid' }, setInterval: () => 1, clearInterval() {},
  } });
  t.after(async () => {
    stopSignal();
    stopTable();
    stopResync();
    stopCatalog();
    await Promise.resolve();
    if (original) Object.defineProperty(globalThis, 'WebSocket', original);
    else Reflect.deleteProperty(globalThis, 'WebSocket');
    if (oldWindow) Object.defineProperty(globalThis, 'window', oldWindow);
    else Reflect.deleteProperty(globalThis, 'window');
  });
  const seen: unknown[] = [];
  const stopCatalog = subscribeCatalog(() => seen.push('catalog'));
  const stopSignal = subscribeSignals(['s'], (msg) => seen.push(msg.value));
  const stopTable = subscribeSubtables(['db.table'], (msg) => seen.push(msg.ts));
  let losses = 0;
  const stopResync = onStreamResync(() => losses++);
  await Promise.resolve();
  ws!.onopen?.();
  frames.length = 0;
  const loss = { type: 'resync', reason: 'stream_overflow' };
  ws!.emit({ type: 'latest', signal_id: 's', value: 0 }, loss, loss,
    { type: 'subtable_row', subtable_key: 'db.table', ts: 'row' },
    { type: 'latest', signal_id: 's', value: false });
  await Promise.resolve();
  await Promise.resolve();
  assert.deepEqual(seen, [0, 'row', false]);
  assert.equal(losses, 1);
  assert.deepEqual(frames.filter((f) => f.op === 'subscribe'), [{ op: 'subscribe', signal_ids: ['s'] }]);
  ws!.emit({ type: 'subscribed', count: 1 }, { type: 'subscribed', subtable_count: 1 }, loss);
  await Promise.resolve();
  await Promise.resolve();
  assert.deepEqual([...getPushedSignalIds()], ['s']);
  assert.equal(losses, 1);
  assert.equal(frames.filter((f) => f.op === 'subscribe').length, 1);
  assert.equal(trailing.size, 1);
  ws!.emit(loss, { type: 'catalog_changed', domain: 'signals' }, loss);
  assert.equal(seen.at(-1), 'catalog');
  assert.equal(trailing.size, 1);
  trailing.get(7)!();
  trailing.clear();
  await Promise.resolve();
  assert.equal(losses, 2);
  assert.equal(frames.filter((f) => f.op === 'subscribe').length, 2);

  stopSignal();
  stopTable();
  await Promise.resolve();
  frames.length = 0;
  ws!.emit(loss);
  trailing.get(7)!();
  trailing.clear();
  await Promise.resolve();
  assert.equal(frames.filter((f) => f.op === 'subscribe_catalog').length, 1);
  ws!.emit(loss);
  stopCatalog();
  await Promise.resolve();
  assert.equal(trailing.size, 0, 'disconnect cancels obsolete recovery');
});
