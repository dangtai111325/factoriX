import test from 'node:test';
import assert from 'node:assert/strict';
import { LatestReads } from '../src/store/latestReads';
import { qualityLine, summarizeQualities } from '../src/pages/01_Overview/signalSummary';

const ids = (n: number) => Array.from({ length: n }, (_, i) => String(i + 1));
const page = async (chunk: string[]) => ({ items: chunk.map((id) => ({ signal_id: id, quality: 'GOOD' })) });
const noChange = () => false;
const ignore = () => {};

test('latest coverage excludes unread ids, distinguishes empty responses and retries only missing pushed ids', async (t) => {
  let now = 1000;
  t.mock.method(Date, 'now', () => now);
  const reads = new LatestReads();
  const all = ids(101);
  const seen = new Map<string, unknown>();
  const apply = (id: string, row: Record<string, unknown> | undefined) => {
    seen.set(id, row?.quality ?? 'NO_DATA');
    return true;
  };
  const summary = () => summarizeQualities(all.map((id) => ({ reasonCode: reads.reason(id), quality: seen.get(id) })));
  reads.reconcile(all);
  assert.equal(summary().pending, 101);
  assert.equal(summary().nodata, 0);
  now += 30_000;
  assert.equal(summary().late, 101);
  await reads.read(all, async (chunk) => {
    if (chunk.length === 1) throw Error('503');
    return page(chunk);
  }, apply, ignore);
  assert.deepEqual(qualityLine(summary(), true), { text: '100 of 100 checked signals good · 1 unread', tone: 'warning' });
  assert.equal(summary().nodata, 0);
  const retried: string[][] = [];
  const retry = () => reads.read(all.filter((id) => reads.reason(id)), async (chunk) => {
    retried.push(chunk);
    return { items: [] };
  }, apply, ignore);
  await retry();
  assert.deepEqual(retried, []);
  now += 2000;
  await retry();
  assert.deepEqual(retried, [['101']]);
  assert.equal(summary().nodata, 1);
  assert.equal(summary().active, 101);
  await reads.read(all, page, apply, ignore);
  assert.equal(qualityLine(summary(), true).tone, 'good');
  await reads.read(all, async () => { throw Error('offline'); }, apply, ignore);
  assert.deepEqual(qualityLine(summary(), true), { text: '101 signals · 101 unread', tone: 'warning' });
  assert.equal(summary().good, 0);
  assert.equal(qualityLine(summarizeQualities([{ quality: 'NO_CONNECTION' }]), true).tone, 'unknown');
});

test('an accepted push wins over a failed or empty read and a removed id rejects its old response', async () => {
  const reads = new LatestReads();
  reads.reconcile(['s']);
  for (const fail of [true, false]) {
    await reads.read(['s'], async () => {
      reads.pushed('s');
      if (fail) throw Error('timeout');
      return { items: [] };
    }, () => assert.fail('a push cannot become NO_DATA'), ignore);
    assert.equal(reads.reason('s'), undefined);
  }
  await reads.read(['s'], async (chunk) => {
    reads.reconcile([]);
    reads.reconcile(['s']);
    return page(chunk);
  }, () => assert.fail('old catalog response'), ignore);
  assert.equal(reads.reason('s'), 'LATEST_READ_PENDING');
  await reads.read(['s'], async (chunk) => {
    reads.pushed('s');
    return page(chunk);
  }, (_id, _row, changed) => {
    assert.equal(changed, true, 'preserve the epoch and acquisition conflict checks');
    return false;
  }, ignore);
});

test('chunk boundaries, duplicate ids and overlapping polls stay bounded', async () => {
  for (const n of [99, 100, 101, 1201]) {
    const reads = new LatestReads();
    const all = ids(n);
    reads.reconcile(all);
    let active = 0, peak = 0, requests = 0;
    const get = async (chunk: string[]) => {
      requests++;
      peak = Math.max(peak, ++active);
      await Promise.resolve();
      active--;
      return page(chunk);
    };
    await Promise.all([reads.read([...all, '1'], get, noChange, ignore), reads.read(all, get, noChange, ignore)]);
    assert.equal(requests, Math.ceil(n / 100));
    assert.equal(peak, Math.min(4, requests));
  }
});
