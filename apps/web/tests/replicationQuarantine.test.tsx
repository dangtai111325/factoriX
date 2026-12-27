import React from 'react';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { renderToStaticMarkup } from 'react-dom/server.browser';
import { listQuarantine } from '../src/features/edge/api';
import type { QuarantinePage, SyncStatusResponse } from '../src/features/edge/types';
import { ReplicationQuarantineTable } from '../src/pages/16_Edge/ReplicationQuarantineTable';

const center = {
  role: 'CENTER', installation_id: 'center-id', display_name: 'Central',
  edges: [{ label: 'Remote', origin_installation_id: '11111111-aaaa' }],
} as SyncStatusResponse;

const sample = {
  id: 'row-a', stream_kind: 'HISTORY', event_key: 'event-a', seq: 12, error_code: 'INVALID',
  origin_installation_id: '11111111-aaaa', updated_at: '2026-12-27T17:00:00.001234+00:00',
  source_epoch: 0, stream_generation: 'generation-a',
};
const page: QuarantinePage = {
  items: [sample, { ...sample, seq: 13, id: 'row-b', origin_installation_id: undefined }],
  scope: 'LOCAL', as_of: '2026-12-27T18:00:00.123456Z', next_cursor: 'opaque',
};

function render(overrides: Partial<React.ComponentProps<typeof ReplicationQuarantineTable>>) {
  return renderToStaticMarkup(<ReplicationQuarantineTable
    page={page} index={1} status={center} busy={false} failed={false} retrying={null}
    latest={() => {}} previous={() => {}} next={() => {}} retry={() => {}} {...overrides}
  />);
}

test('quarantine reads bounded pages and round-trips opaque UTC cursors', async (t) => {
  const urls: URL[] = [];
  t.mock.method(globalThis, 'fetch', async (path: string) => {
    urls.push(new URL(path, 'https://example.test'));
    return Response.json(page);
  });
  const cursor = 'CENTER|2026-12-27T18:00:00.123456+00:00|id&test';
  assert.deepEqual(await listQuarantine(), JSON.parse(JSON.stringify(page)));
  await listQuarantine(cursor);
  assert.equal(urls[0].pathname, '/api/v1/sync/quarantine');
  assert.equal(urls[0].search, '?limit=200');
  assert.equal(urls[1].searchParams.get('cursor'), cursor);
  assert.equal(urls[1].searchParams.get('limit'), '200');
});

test('Center shows per-page count, origin, received time, generation and independent controls', () => {
  const html = render({});
  assert.match(html, /2 shown · Page 2/);
  assert.match(html, /Origin \/ Received/);
  assert.match(html, /Local records · Central · As of 2026-12-27 18:00:00.123456 UTC/);
  assert.match(html, /2026-12-27 17:00:00.001234 UTC/);
  assert.match(html, /Seq 12 · Epoch 0/);
  assert.match(html, /generation-a/);
  assert.match(html, /Retry HISTORY sequence 12 at Remote · 11111111/);
  assert.match(html, /Unknown origin/);
  assert.doesNotMatch(html, /center-id/);
  for (const label of ['Previous quarantine page', 'Next quarantine page', 'Latest']) assert.ok(html.includes(label));
});

test('Edge supports legacy payloads, local origin and read-only users', () => {
  const html = render({
    status: { role: 'EDGE', installation_id: 'local-edge-id', display_name: 'Local Edge' } as SyncStatusResponse,
    page: { items: [{ ...sample, origin_installation_id: undefined, error_message: 'Rejected' }] },
    index: 0, retry: undefined,
  });
  assert.match(html, /Origin \/ Updated/);
  assert.match(html, /local-edge-id/);
  assert.match(html, /Local Edge/);
  assert.match(html, /Rejected/);
  assert.doesNotMatch(html, /Retry|Next quarantine page|Previous quarantine page|Action/);
});

test('no second retry can start on another row during reads, failures or a retry', () => {
  for (const state of [{ retrying: sample.id }, { busy: true }, { failed: true }]) {
    const buttons = render(state).match(/<button[^>]*aria-label="Retry [^>]+>/g);
    assert.equal(buttons?.length, 2);
    for (const html of buttons!) assert.match(html, / disabled=""/);
  }
});

test('unknown or exhausted pages never claim the whole quarantine is empty', () => {
  assert.match(render({ page: null, busy: true }), /Loading quarantine/);
  assert.match(render({ page: null, failed: true }), /Quarantine unavailable/);
  assert.match(render({ page: { items: [] } }), /No more records on this page/);
  assert.match(render({ page: { items: [] }, index: 0 }), /Replication quarantine is empty/);
  for (const props of [{ page: null }, { page: { items: [] } }, { failed: true, page: { items: [] }, index: 0 }]) {
    assert.doesNotMatch(render(props), /quarantine is empty/);
  }
});
