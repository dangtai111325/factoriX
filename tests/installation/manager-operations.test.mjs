import assert from 'node:assert/strict';
import test from 'node:test';
import { run } from '../../apps/bootstrap/ui/assets/ops.js';

globalThis.document = { cookie: '' };

function responses(...values) {
  globalThis.fetch = async () => {
    assert.ok(values.length, 'unexpected operation poll');
    const value = values.shift();
    return new Response(typeof value === 'string' ? value : JSON.stringify(value));
  };
}

const id = 'fixture';
const action = 'install';
const start = { operation_id: id, action, status: 'running' };
const result = { instance: 'target', state: 'AWAITING_FIRST_RUN', url: 'http://127.0.0.1' };
const done = { id, action, status: 'succeeded', result };
const invalid = { code: 'invalid_operation' };

test('a malformed start cannot be mistaken for a queued operation', async () => {
  for (const bad of ['', '<html>', null, {}, { ...start, action: 'stop' }, { ...start, operation_id: '' }]) {
    responses(bad);
    await assert.rejects(run(action), invalid);
  }
});

test('invalid replies never imply successful installation', async () => {
  for (const bad of ['', '<html>', null, {}, [], { ...done, id: 'other' }, { ...done, action: 'restart' },
    { ...done, status: 'unknown' }, { ...done, error: { message: 'failed' } },
    ...[null, {}, true, [], { status: 'ok' }, { ...result, state: 'VERIFICATION_INCOMPLETE' },
      { ...result, state: 'FAILED' }, { ...result, instance: 'other' }].map(result => ({ ...done, result }))]) {
    responses(start, bad);
    await assert.rejects(run(action, { instance: 'target' }), invalid);
  }
});

test('an actual terminal response preserves failure, cancellation and the exact successful result', async () => {
  for (const status of ['failed', 'cancelled']) {
    responses(start, { id, action, status });
    await assert.rejects(run(action), { status });
  }
  responses(start, { id, action, status: 'running' }, done);
  assert.deepEqual(await run(action), result);
});

test('instance discovery, preflight, operation status and removal preview keep their distinct shapes', async () => {
  for (const [action, result] of [
    ['instances', { instances: [] }], ['preflight', { checks: [], blocked: false }],
    ['operation', { instance: 'a', stage: 'StartingApplication', status: 'IN_PROGRESS' }],
    ['uninstall-preview', { instance: 'a', fingerprint: 'test', containers: { app: 'one' } }],
    ['start-first-run', { already_initialized: true, url: 'http://127.0.0.1' }],
    ['verify', { instance: 'a', state: 'VERIFICATION_INCOMPLETE', checks: {} }],
  ]) {
    responses({ ...start, action }, { ...done, action, result });
    assert.deepEqual(await run(action), result);
  }
});
