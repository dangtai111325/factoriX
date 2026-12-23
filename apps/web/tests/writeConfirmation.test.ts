import assert from 'node:assert/strict';
import test from 'node:test';
import { api, ApiError } from '../src/api/client';
import { archiveDashboard, dashboardWriteUnconfirmed, patchDashboard, publishDashboard, restoreRevision, unarchiveDashboard } from '../src/features/dashboard/api';

test('an interrupted success body cannot confirm a dashboard write or trigger an automatic retry', async t => {
  const fetch = globalThis.fetch;
  const prior = Object.getOwnPropertyDescriptor(globalThis, 'document');
  t.after(() => {
    globalThis.fetch = fetch;
    if (prior) Object.defineProperty(globalThis, 'document', prior);
    else Reflect.deleteProperty(globalThis, 'document');
  });
  Object.defineProperty(globalThis, 'document', { configurable: true, value: { cookie: '' } });
  let calls = 0;
  const responses = [
    () => new Response('{"version":'),
    () => new Response(new ReadableStream({ start(ctrl) { ctrl.error(new TypeError('connection closed')); } })),
    () => new Response(''),
    () => { throw new TypeError('offline'); },
    () => new Response('gateway error', { status: 502 }),
    () => new Response('{"error":{"code":"CONFLICT"}}', { status: 409 }),
    () => new Response('null'),
    () => new Response('{"id":"example","version":7,"document":{}}'),
    () => new Response('{"id":"other","version":8,"document":{}}'),
    () => new Response('{"id":"example","version":8}'),
    () => new Response('{"id":"example","version":8,"document":{}}'),
    () => new Response('{"id":"example","version":8,"document":{"widgets":[]}}'),
    () => new Response(null, { status: 204 }),
    () => new Response('null'),
  ];
  globalThis.fetch = async () => responses[calls++]();
  const save = () => patchDashboard('example', { version: 7, name: 'edit' });
  for (let i = 0; i < 5; i++) {
    await assert.rejects(save(), dashboardWriteUnconfirmed);
    assert.equal(calls, i + 1);
  }
  await assert.rejects(save(), (e: unknown) => e instanceof ApiError && e.status === 409 && !dashboardWriteUnconfirmed(e));
  for (let i = 0; i < 5; i++) await assert.rejects(save(), dashboardWriteUnconfirmed);
  assert.equal((await save()).version, 8);
  assert.equal(await api<void>('/example', { method: 'DELETE' }), undefined);
  assert.equal(await api('/nullable'), null);

  // Versioned operations must keep their original payload and use the new revision.
  const writes: [string, unknown][] = [];
  globalThis.fetch = async (path, init) => {
    assert.equal(init?.method, 'POST');
    writes.push([String(path).split('/').at(-1)!, JSON.parse(String(init?.body))]);
    return Response.json({ id: 'example', version: 8, document: { widgets: [] } });
  };
  await publishDashboard('example', { version: 7, note: 'note' });
  await restoreRevision('example', { version: 7, revision: 2 });
  await archiveDashboard('example', 7);
  await unarchiveDashboard('example', 7);
  assert.deepEqual(writes, [
    ['publish', { version: 7, note: 'note' }],
    ['restore', { version: 7, revision: 2 }],
    ['archive', { version: 7 }],
    ['unarchive', { version: 7 }],
  ]);
});
