import test from 'node:test';
import assert from 'node:assert/strict';
import type { ExportScope } from '../src/features/edge/types';
import { buildSharingCatalog, loadSharingCatalog, sharingPage, SHARING_PAGE_SIZE, toggleDeny } from '../src/pages/16_Edge/sharingScopeCatalog';

const resources = [
  { id: 'plant', name: 'Factory', code: 'ORG', path_code: 'ORG' },
  { id: 'a', name: 'Process unit', code: 'UNIT-PRIMARY', parent_id: 'plant', path_code: 'ORG/UNIT-PRIMARY' },
  { id: 'b', name: 'Process unit', code: 'UNIT-BACKUP', parent_id: 'plant', path_code: 'ORG/UNIT-BACKUP' },
];
const signals = Array.from({ length: 450 }, (_, i) => ({
  id: `signal-${i}`, resource_id: i === 0 ? 'a' : 'b',
  key: i < 2 ? 'run_feedback' : i === 449 ? 'net_rate' : `measurement_${i}`,
  display_name: i < 2 ? 'run_feedback' : i === 449 ? 'Net rate' : `Measurement ${i}`,
}));

test('follows both authenticated catalog cursors and finds a signal beyond the first page', async (t) => {
  const requests: string[] = [];
  const originalFetch = globalThis.fetch;
  t.after(() => { globalThis.fetch = originalFetch; });
  globalThis.fetch = async (input) => {
    const url = new URL(String(input), 'http://fake');
    requests.push(url.pathname + url.search);
    const cursor = url.searchParams.get('cursor');
    let page;
    if (url.pathname === '/api/v1/resources') {
      assert.equal(url.searchParams.get('view'), 'all');
      page = cursor ? { items: resources.slice(1) } : { items: resources.slice(0, 1), next_cursor: 'resource next' };
    } else {
      assert.equal(url.pathname, '/api/v1/signals');
      page = cursor ? { items: signals.slice(100) } : { items: signals.slice(0, 100), next_cursor: 'signal next' };
    }
    return new Response(JSON.stringify(page), { status: 200, headers: { 'Content-Type': 'application/json' } });
  };
  const catalog = await loadSharingCatalog();
  assert.equal(requests.length, 4);
  assert.equal(catalog.resources.length, 3);
  assert.equal(catalog.signals.length, 450);
  const result = sharingPage(catalog.signals, 'unit-backup NET_rate', new Set(), false, 0);
  assert.deepEqual(result.rows.map((row) => row.id), ['signal-449']);
  assert.match(result.rows[0].label, /Factory.*UNIT-BACKUP.*Net rate/);
});

test('identical signal labels have distinct local paths; read-only and archived rows are excluded', () => {
  const catalog = buildSharingCatalog([
    ...resources,
    { id: 'mirror', name: 'Remote', code: 'Remote', mirrored: true },
    { id: 'archived', name: 'Archived', code: 'Archived', status: 'ARCHIVED' },
  ], [
    ...signals,
    { id: 'mirror-signal', resource_id: 'mirror', key: 'run_feedback', read_only: true },
    { id: 'duplicate', resource_id: 'a', key: 'archived', status: 'ARCHIVED' },
    { ...signals[0] },
  ]);
  const duplicates = sharingPage(catalog.signals, 'run_feedback', new Set(), false, 0).rows;
  assert.equal(catalog.resources.length, 3);
  assert.equal(catalog.signals.length, 450);
  assert.equal(duplicates.length, 2);
  assert.notEqual(duplicates[0].label, duplicates[1].label);
  assert.ok(duplicates.some((row) => row.label.includes('UNIT-PRIMARY')));
  assert.ok(duplicates.some((row) => row.label.includes('UNIT-BACKUP')));
  assert.ok(duplicates.every((row) => !row.label.includes('run_feedback (run_feedback)')));
  assert.equal(sharingPage(catalog.resources, 'ORG/UNIT-BACKUP', new Set(), false, 0).rows[0].id, 'b');
});

test('bounded pages enumerate all local rows and denied-only filtering retains selections across pages', () => {
  const catalog = buildSharingCatalog(resources, signals);
  const selected = new Set(['signal-0', 'signal-449', 'unavailable']);
  const first = sharingPage(catalog.signals, '', selected, false, 0);
  const ids = new Set<string>();
  for (let page = 0; page < first.pageCount; page++) {
    const result = sharingPage(catalog.signals, '', selected, false, page);
    assert.ok(result.rows.length <= SHARING_PAGE_SIZE);
    result.rows.forEach((row) => ids.add(row.id));
  }
  assert.equal(ids.size, 450);
  const denied = sharingPage(catalog.signals, '', selected, true, 200);
  assert.deepEqual(new Set(denied.rows.map((row) => row.id)), new Set(['signal-0', 'signal-449']));
  assert.equal(denied.matched, 2);
  assert.equal(denied.pageIndex, 0);
  const filtered = sharingPage(catalog.signals, 'net rate', selected, true, 0);
  assert.equal(filtered.rows[0].id, 'signal-449');
  assert.equal(selected.size, 3);
});

test('toggling one deny preserves the selected mode, include list, unrelated and unavailable denies', () => {
  const scope: ExportScope = {
    mode: 'SELECTED', resource_ids: ['plant'], denied_resource_ids: ['unknown-resource'],
    denied_signal_ids: ['signal-0', 'unavailable'], denied_field_paths: ['model:output'],
  };
  const changed = toggleDeny(scope, 'denied_signal_ids', 'signal-449');
  assert.deepEqual(changed, { ...scope, denied_signal_ids: ['signal-0', 'unavailable', 'signal-449'] });
  assert.deepEqual(toggleDeny(changed, 'denied_signal_ids', 'signal-0').denied_signal_ids, ['unavailable', 'signal-449']);
  assert.deepEqual(toggleDeny(changed, 'denied_resource_ids', 'b'), { ...changed, denied_resource_ids: ['unknown-resource', 'b'] });
  assert.deepEqual(scope.denied_signal_ids, ['signal-0', 'unavailable']);
});
