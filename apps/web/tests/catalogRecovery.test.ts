import assert from 'node:assert/strict';
import test from 'node:test';
import { LatestReads } from '../src/store/latestReads';
import { plantTree } from '../src/store/plantTree';
import type { ResourceNode } from '../src/types';

const noop = () => false;
const ids = (n: number) => Array.from({ length: n }, (_, i) => String(i));
const page = async (chunk: string[]) => ({ items: chunk.map(signal_id => ({ signal_id })) });

test('10,000 active signals rotate through a complete REST check, while ACK without samples still needs REST', async t => {
  let now = 100;
  t.mock.method(Date, 'now', () => now);
  const reads = new LatestReads();
  const all = ids(10_000);
  const covered = new Set(all);
  reads.reconcile(all);
  assert.equal(reads.periodicIds(all, covered).length, all.length);
  await reads.read(all, page, noop, noop);
  assert.equal(reads.periodicIds(all, covered).length, all.length);
  const checked = new Set<string>();
  let requests = 0;
  for (let tick = 0; tick < 4; tick++) {
    now += 30_000;
    for (const id of all) reads.pushed(id);
    const selected = reads.periodicIds(all, covered);
    assert.equal(selected.length, 2500);
    await reads.read(selected, chunk => {
      requests++;
      for (const id of chunk) checked.add(id);
      return page(chunk);
    }, noop, noop);
  }
  assert.equal(requests, 100);
  assert.equal(checked.size, 10_000);
  assert.ok(reads.recentPush('1', now, 5000));
  now += 30_000;
  assert.equal(reads.recentPush('1', now, 5000), false);
  assert.deepEqual(reads.periodicIds(all, covered), all);
  await reads.read(all, page, noop, noop);
  assert.deepEqual(reads.periodicIds(all, new Set()), []);
  now += 2100;
  assert.deepEqual(reads.periodicIds(all, new Set()), all);
});

test('Reconnect requires confirmation and cannot accept a delayed previous response', async () => {
  const reads = new LatestReads();
  const all = ids(1001);
  reads.reconcile(all);
  all.forEach(id => reads.pushed(id));
  let first = true;
  await reads.read(all, async chunk => {
    if (first) {
      first = false;
      reads.disconnected();
    }
    return page(chunk);
  }, () => assert.fail('old HTTP confirmation'), noop);
  assert.deepEqual(reads.periodicIds(all, new Set(all)), all);
  assert.ok(all.every(id => reads.reason(id) === 'LATEST_READ_PENDING'));
  reads.pushed('0');
  assert.equal(reads.reason('0'), undefined);
  await reads.read(all.slice(1), page, noop, noop);
  assert.ok(all.every(id => !reads.reason(id)));
});

test('An unread device beyond page 100 takes priority over earlier verified IDs', async () => {
  const reads = new LatestReads();
  const all = ids(10001);
  reads.reconcile(all);
  all.slice(0, -1).forEach(id => reads.pushed(id));
  let calls = 0, active = 0, peak = 0;
  await reads.read(all, async chunk => {
    if (!calls++) assert.equal(chunk[0], all.at(-1));
    peak = Math.max(peak, ++active);
    await Promise.resolve();
    active--;
    return page(chunk);
  }, noop, noop);
  assert.equal(calls, 101);
  assert.equal(peak, 4);
});

const resource = (id: string, parentId?: string, type: ResourceNode['type'] = 'machine'): ResourceNode =>
  ({ id, parentId, type, name: id, code: id, status: 'idle' });

test('Site counts fold nested branches and keep unassigned assets without recursion', () => {
  const flat = [resource('hq', undefined, 'enterprise'), resource('north', 'hq', 'site'),
    resource('second', 'north', 'plant'), resource('line', 'second'), resource('south', 'hq', 'site'),
    resource('press', 'south'), resource('floating', 'missing')];
  const tree = plantTree(flat);
  const counts = tree.descendantCounts();
  assert.equal(counts.get('hq'), 6);
  assert.equal(counts.get('north'), 3);
  assert.equal(counts.get('second'), 2);
  assert.equal(tree.nearest('line')?.id, 'second');
  assert.deepEqual(tree.scope('north').map(r => r.id), ['hq', 'north', 'second', 'line', 'floating']);
  assert.deepEqual(tree.scope('second').map(r => r.id), ['hq', 'north', 'second', 'line', 'floating']);
  const chain = plantTree(ids(10000).map((id, i) => resource(id, i ? String(i - 1) : undefined, i ? 'machine' : 'site')));
  assert.equal(chain.descendantCounts().get('0'), 10000);
  assert.equal(chain.nearest('9999')?.id, '0');
  assert.equal(chain.scope('0').length, 10000);
});

test('A malformed cycle cannot freeze the browser or multiply its branches', () => {
  const broken = plantTree([resource('a', 'b', 'site'), resource('b', 'a'), resource('x', 'a'),
    resource('y', 'x'), resource('z', 'z')]);
  const counts = broken.descendantCounts();
  assert.equal(counts.get('a'), 4);
  assert.equal(counts.get('b'), 4);
  assert.equal(counts.get('x'), 2);
  assert.equal(counts.get('z'), 1);
  assert.equal(broken.scope('a').length, 5);
  assert.equal(broken.nearest('z'), undefined);
});

test('reconnect reads the visible catalog page first without skipping, duplicating or reviving hidden IDs', async () => {
  const reads = new LatestReads();
  const all = ids(10_000);
  reads.reconcile(all);
  all.forEach(id => reads.pushed(id));
  const unwatchPrevious = reads.prioritize(all.slice(100, 200));
  const current = all.slice(-100);
  const unwatch = reads.prioritize([...current, current[0], 'retired']);
  unwatchPrevious();
  reads.disconnected();
  const pages: string[][] = [];
  const collect = async (chunk: string[]) => { pages.push(chunk); return page(chunk); };
  await reads.read(all, collect, noop, noop);
  assert.deepEqual(pages[0], current);
  assert.equal(pages.length, 100);
  assert.equal(pages.flat().length, all.length);
  assert.deepEqual(new Set(pages.flat()), new Set(all));
  assert.ok(all.every(id => !reads.reason(id)));
  pages.length = 0;
  await reads.read(all.slice(0, 50), collect, noop, noop);
  assert.deepEqual(pages, [all.slice(0, 50)], 'a scoped read must stay scoped');
  unwatch();
  pages.length = 0;
  await reads.read(all, collect, noop, noop);
  assert.deepEqual(pages[0], all.slice(0, 100));
});
