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

// Only implement the DOM operations used by the two views under test.
class Element {
  constructor(tag, text = '') {
    this.tag = tag;
    this.dataset = {};
    this.children = [];
    this.textContent = text;
    this.events = {};
  }
  setAttribute(key, value) { this[key] = value; }
  addEventListener(type, fn) { this.events[type] = fn; }
  append(...nodes) { this.children.push(...nodes); }
  get firstChild() { return this.children[0]; }
  removeChild(node) { this.children.splice(this.children.indexOf(node), 1); }
  remove() { this.removed = true; }
  click() { if (!this.disabled) return this.events.click(); }
  descendants() { return [this, ...this.children.flatMap(c => c.descendants())]; }
  text() { return this.descendants().map(c => c.textContent).join(' '); }
}

function mountDocument(t) {
  const original = globalThis.Node;
  globalThis.Node = Element;
  globalThis.document = {
    cookie: '', createElement: tag => new Element(tag),
    createTextNode: text => new Element('text', text),
  };
  t.after(() => {
    globalThis.Node = original;
    globalThis.document = { cookie: '' };
  });
}

test('Manager keeps available installations usable and shows recovery for incomplete metadata', async t => {
  mountDocument(t);
  const { createManager } = await import('../../apps/bootstrap/ui/assets/manager.js');
  const rail = new Element('nav');
  const stage = new Element('main');
  const manager = createManager({ rail, stage });
  const items = [{ id: 'west', label: 'Station W' }, { id: 'east', label: 'Station E' }];
  for (const instances of [items, []]) {
    responses({ ...start, action: 'instances' },
      { ...done, action: 'instances', result: { instances, unavailable: ['interrupted-id'] } });
    await manager.refresh();
    assert.match(stage.text(), /Restore the matching installation record and journal/);
    assert.match(stage.text(), /interrupted-id/);
    if (instances.length) {
      assert.match(stage.text(), /Station W/);
      await rail.descendants().find(n => n.tag === 'button' && n.text().includes('Station E')).click();
      assert.match(stage.text(), /Station E/);
      assert.match(stage.text(), /Operations/);
    } else {
      assert.match(stage.text(), /Refresh/);
      assert.doesNotMatch(stage.text(), /Start setup/);
    }
  }
});

test('a closed cancellation window stays visible after progress and never targets a later attempt', async t => {
  mountDocument(t);
  const { operationStrip } = await import('../../apps/bootstrap/ui/assets/operation.js');
  for (const code of [200, 409]) {
    const strip = operationStrip('Starting');
    t.after(strip.stopClock);
    const button = strip.node.descendants().find(n => n.tag === 'button');
    assert.equal(button.disabled, true);
    let calls = 0;
    globalThis.fetch = async path => {
      assert.equal(path, '/api/operations/first/cancel');
      calls++;
      return new Response(JSON.stringify(code === 409 ? { error: { code: 'too_late' } }
        : { accepted: false, answer: { message: 'Window closed' } }), { status: code });
    };
    strip.bind('first');
    await button.click();
    strip.progress({ stage: 'Starting application' });
    assert.equal(button.textContent, 'Cancellation closed');
    assert.equal(button.disabled, true);
    strip.bind('second');
    strip.requestCancel();
    assert.equal(calls, 1);
    strip.finish('succeeded', 'Application ready');
    assert.equal(button.removed, true);
  }
});
