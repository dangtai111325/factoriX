import test from 'node:test';
import assert from 'node:assert/strict';
import { backfillIntent, backfillQuery, backfillResult, canCancelBackfill, cancelResult, canRunSync, createSyncReader, currentPreview, edgeGapReport, gapCount, gapOrigin, pinOrigin, queueOrigin, readSyncTab } from '../src/pages/16_Edge/syncRequests';
import type { FleetEdgeItem, SyncStatusResponse } from '../src/features/edge';

const a = { label: 'Plant', origin_installation_id: '11111111-aaaa' } as FleetEdgeItem;
const b = { label: 'Plant', origin_installation_id: '22222222-bbbb' } as FleetEdgeItem;

test('Gap counts describe the local page and do not report an old API page cap as the total', () => {
  assert.equal(gapCount({ items: new Array(28), total: 428, unresolved: 427 }, 400), '401–428 of 428 groups · 427 unresolved');
  assert.equal(gapCount({ items: new Array(200) }, 0), '200 shown · total unavailable');
  assert.equal(gapCount({ items: [], total: 0, unresolved: 0 }, 0), '0 of 0 groups · 0 unresolved');
  const status = { role: 'EDGE', installation_id: 'edge-x', display_name: 'Operations' } as SyncStatusResponse;
  assert.equal(gapOrigin(status, 'edge-x'), 'Operations');
  assert.equal(gapOrigin(status, 'other'), 'other');
});

test('initial origin stays pinned through reorder, removal requires a new explicit choice', () => {
  const initial = pinOrigin(null, [a, b]);
  assert.equal(initial, a.origin_installation_id);
  assert.equal(pinOrigin(initial, [b, a]), initial);
  const removed = pinOrigin(initial, [b]);
  assert.equal(removed, '');
  assert.equal(pinOrigin(removed, [b, a]), '');
  assert.equal(pinOrigin(b.origin_installation_id, [a, b]), b.origin_installation_id);
});

test('preview and retry use the complete request, successful submit ends the intent', () => {
  const from = '2026-01-01T00:00:00Z';
  const to = '2026-01-01T01:00:00Z';
  const make = (origin = 'A', mode = 'signal_operational', start = from, end = to,
    selector = {}, installation = 'local') => backfillQuery(installation, origin, mode, start, end, selector)!;
  const { key, payload } = make();
  assert.equal(payload.origin_installation_id, 'A');
  assert.equal(make('A', undefined, '2026-01-01T07:00:00+07:00').key, key);
  assert.equal(make('A', undefined, to, from), null);
  const previous = backfillIntent(null, key);
  const preview = { key, value: { estimated_missing_records: 7 } };
  assert.equal(currentPreview(preview, key), preview.value);
  assert.equal(currentPreview(preview, null), null);
  assert.equal(backfillIntent(previous, key).clientRequestId, previous.clientRequestId);
  for (const { key: other } of [
    make('B'), make('A', 'signal_recorded'), make('A', undefined, '2026-01-01T00:05:00Z'),
    make('A', undefined, from, '2026-01-01T02:00:00Z'),
    make('A', undefined, from, to, { signal_ids: ['s'] }), make('A', undefined, from, to, {}, 'other'),
  ]) {
    assert.equal(currentPreview(preview, other), null);
    assert.notEqual(backfillIntent(previous, other).clientRequestId, previous.clientRequestId);
  }
  assert.notEqual(backfillIntent(null, key).clientRequestId, previous.clientRequestId);
});

test('only Progress reads queue counts, only Backfill reads jobs', async () => {
  const calls: string[] = [];
  const read = (name: string) => async () => { calls.push(name); return name; };
  for (const tab of ['policies', 'health', 'progress', 'backfill'] as const) {
    calls.length = 0;
    await readSyncTab(tab, read('summary'), read('counts'), read('jobs'));
    assert.deepEqual(calls, tab === 'progress' ? ['summary', 'counts'] : tab === 'backfill' ? ['summary', 'jobs'] : ['summary']);
  }
});

test('stream counts remain attributable for two peers with the same label', () => {
  const status = { role: 'CENTER', edges: [a, b] } as SyncStatusResponse;
  assert.notEqual(queueOrigin(status, a.origin_installation_id), queueOrigin(status, b.origin_installation_id));
  assert.equal(queueOrigin(status, 'missing-origin'), 'missing-origin');
  assert.equal(queueOrigin(status), 'Unknown origin');
  const c = { ...a, origin_installation_id: '11111111-cccc' };
  status.edges = [a, c];
  assert.notEqual(queueOrigin(status, a.origin_installation_id), queueOrigin(status, c.origin_installation_id));
});

test('a cancel racing completion reports the actual terminal status returned by Center', () => {
  for (const state of ['QUEUED', 'RUNNING', 'PAUSED']) assert.equal(canCancelBackfill(state), true);
  for (const state of ['FAILED', 'PARTIAL', 'COMPLETE', 'UNKNOWN']) {
    assert.equal(canCancelBackfill(state), false);
    assert.match(cancelResult(state), new RegExp('not canceled.*' + state));
  }
  assert.equal(canCancelBackfill('CANCELED'), false);
  assert.equal(cancelResult('CANCELED'), 'Backfill job canceled.');
});

test('a stalled sync summary aborts both GETs, shows a retry hint and permits a fresh read', async () => {
  const reader = createSyncReader(10);
  let aborted = 0;
  await assert.rejects(reader.read(signal => {
    const wait = () => new Promise<never>((_, reject) => signal.addEventListener('abort', () => {
      aborted++;
      reject(signal.reason);
    }, { once: true }));
    return readSyncTab('progress', wait, wait, async () => assert.fail('wrong tab'));
  }), /too long to load.*retry/i);
  assert.equal(aborted, 2);
  assert.equal(await reader.read(async () => 'fresh'), 'fresh');
});

test('changing sync tabs or leaving the page discards old responses without cancelling a later read', async () => {
  const reader = createSyncReader();
  let deliver!: (v: string) => void;
  const old = reader.read(() => new Promise<string>(resolve => { deliver = resolve; }));
  const next = reader.read(signal => new Promise<never>((_, reject) => {
    signal.addEventListener('abort', () => reject(signal.reason), { once: true });
  }));
  deliver('out of date');
  await assert.rejects(old, { name: 'AbortError' });
  reader.cancel();
  await assert.rejects(next, { name: 'AbortError' });
  assert.equal(await reader.read(async () => 'active'), 'active');
});

test('Run Sync Now waits for a successful read and stays disabled while an action is pending', () => {
  const ready = { role: 'CENTER' } as SyncStatusResponse;
  assert.equal(canRunSync(null, false, false, null), false);
  assert.equal(canRunSync(ready, true, false, null), false);
  assert.equal(canRunSync(ready, false, true, null), false);
  assert.equal(canRunSync(ready, false, false, 'Timeout'), false);
  assert.equal(canRunSync(ready, false, false, null), true);
});


test('a completed scan distinguishes no readings, missing counts and queued rows', () => {
  const result = (known_count: number | null, produced_count = 0) => backfillResult({ known_count, produced_count });
  assert.equal(result(0).label, 'No source rows found');
  assert.equal(result(0).queued, false);
  assert.match(result(0).hint, /time range/);
  assert.equal(result(null).label, 'No rows queued');
  assert.equal(result(5).label, 'No rows queued');
  assert.equal(result(5, 3).label, 'Scan complete');
  assert.equal(result(null, 1).queued, true);
});

test('Center keeps remote history reports separate, scoped and current', () => {
  const report = (unresolved: unknown, total = 428) => ({
    axes: { sync_health: { signal_history_gaps: { revision: 3, total, unresolved } } },
  });
  const edge = { ...a, link_status: 'ONLINE', desired_policy_revision: 3, applied_policy_revision: 3,
    health_summary: report(427) } as FleetEdgeItem;
  assert.equal(edgeGapReport(edge), '427 unresolved of 428 groups');
  assert.equal(edgeGapReport({ ...edge, health_summary: report(0, 0) }), '0 unresolved of 0 groups');
  assert.equal(edgeGapReport({ ...edge, link_status: 'OFFLINE' }), 'No current report');
  assert.equal(edgeGapReport({ ...edge, desired_paused: true }), 'Sync paused');
  assert.equal(edgeGapReport({ ...edge, desired_policy_revision: 4 }), 'Waiting for current policy');
  assert.equal(edgeGapReport({ ...edge, health_summary: {} }), 'No report for this scope');
  for (const value of [429, -1, 0.5, '0', null]) {
    assert.equal(edgeGapReport({ ...edge, health_summary: report(value) }), 'Report unavailable');
  }
});
