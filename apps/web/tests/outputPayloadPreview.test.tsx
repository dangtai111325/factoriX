import React from 'react';
import assert from 'node:assert/strict';
import test from 'node:test';
import { renderToStaticMarkup as render } from 'react-dom/server.browser';
import { exampleBody, OutputPayloadPreview } from '../src/features/integrations/OutputPayloadPreview';
import { deliveryMonitorLink, replayBlockReason, type Delivery, type Output } from '../src/features/integrations/outputsApi';
import examples from '../src/features/integrations/output-v1.examples.json';

for (const trigger of ['periodic', 'change', 'alarm', 'report'] as const) {
  test(trigger + ' preview is a local example and never submits the enclosing form', () => {
    const policy = { kind: 'webhook', trigger } as const;
    const extra = { username: 'dummy-user', password: 'dummy-password', endpoint: 'https://dummy.invalid',
      point_ids: ['dummy-point'], topic: 'dummy-topic', webhook_secret: 'dummy-secret' };
    const html = render(<OutputPayloadPreview {...policy} {...extra} />);
    assert.match(html, /Local examples only/);
    assert.match(html, /sends nothing/);
    assert.doesNotMatch(html, /dummy-|dummy\.invalid|type="submit"|<form|<a /);
    const buttons = html.match(/<button[^>]*>/g) ?? [];
    assert.equal(buttons.length, 2);
    for (const button of buttons) assert.match(button, /type="button"/);
    assert.ok(html.includes(examples[trigger].event_id));
    const body = exampleBody(policy, trigger, false);
    assert.deepEqual(JSON.parse(body.raw), examples[trigger]);
    assert.equal(body.message.test, false);
    assert.equal(body.message.replay, false);
    for (const scenario of body.options) {
      const replay = exampleBody(policy, scenario, true);
      assert.equal(replay.message.event_id, examples[scenario].event_id);
      assert.equal(replay.message.replay, scenario !== 'test');
      assert.equal(replay.message.test, scenario === 'test');
    }
  });
}

test('preview handles point identity, counter precision, event discriminator and report permissions', () => {
  assert.deepEqual(examples.change.items.map(item => item.value), ['9007199254740993', '0012']);
  assert.equal(examples.unusable.items.every(item => !item.usable), true);
  assert.equal(examples.unusable.items[1].value, null);
  assert.equal(examples.alarm.value, '9007199254740993');
  assert.equal(examples.alarm.type, 'alarm.transition');
  assert.equal(examples.alarm.incident_id, examples.alarm_ack.incident_id);
  assert.notEqual(examples.alarm.event_id, examples.alarm_ack.event_id);
  for (const report of [examples.report, examples.partial]) {
    assert.equal(report.run_id, report.event_id);
    assert.equal(report.event, 'report.' + report.status.toLowerCase());
    assert.equal('url' in report || 'file' in report, false);
  }
  assert.equal('items' in examples.test, false);
});

test('a stale selection resets to the current trigger and QoS 0 never shows a replay', () => {
  const policy = { trigger: 'change', kind: 'mqtt', qos: 0 } as const;
  const result = exampleBody(policy, 'alarm_ack', true);
  assert.equal(result.key, 'change');
  assert.equal(result.canReplay, false);
  assert.equal(result.message.replay, false);
  const html = render(<OutputPayloadPreview {...policy} />);
  assert.match(html, /QoS 0 is best effort/);
  assert.doesNotMatch(html, /Show manual replay|A retry may arrive|webhook signature/);
});

const output = { id: 'out', revision: 5, state: 'ACTIVE', kind: 'webhook' } as Output;
const failed = {
  output_id: 'out', event_id: 'event', id: 'delivery', status: 'FAILED', revision: 5, test: false,
  expires_at: '2026-01-02T00:00:00Z', attempts: 19, body_retained: true,
} as Delivery;

test('replay checks current policy, retained body and both terminal limits before showing the action', () => {
  const now = Date.parse(failed.expires_at) - 1;
  assert.equal(replayBlockReason(output, failed, now), null);
  assert.equal(replayBlockReason(output, { ...failed, body_retained: undefined }, now), null);
  const cases: Array<[Partial<Output>, Partial<Delivery>, RegExp]> = [
    [{ id: 'different' }, {}, /original/], [{ revision: 6 }, {}, /revision/],
    [{ state: 'REVOKED' }, {}, /revoked/], [{ state: 'PAUSED' }, {}, /active/],
    [{ kind: 'mqtt', qos: 0 }, {}, /QoS 0/], [{}, { status: 'SUCCESS' }, /failed/],
    [{}, { test: true }, /test/], [{}, { attempts: 20 }, /20-attempt/],
    [{}, { body_retained: false }, /body/],
  ];
  for (const [route, item, reason] of cases) {
    assert.match(replayBlockReason({ ...output, ...route }, { ...failed, ...item }, now) ?? '', reason);
  }
  assert.match(replayBlockReason(output, failed, now + 1) ?? '', /window/);
});

test('test and replay tracking uses the original event and clears any previous failed filter', () => {
  const path = deliveryMonitorLink(failed);
  assert.equal(path, '/integrations/deliveries?output=out&trace_id=event');
});

test('revoked-only installations explain the empty current view and offer direct access to history', async () => {
  const { OutputTable } = await import('../src/features/integrations/OutputTable');
  const items = Array.from({ length: 29 }, (_, i) => ({
    id: String(i), name: 'Previous ' + i, endpoint: 'https://example.invalid', state: 'REVOKED',
  })) as Output[];
  const html = render(<OutputTable items={items} select={() => assert.fail('no mutations')} />);
  assert.match(html, /29 revoked/);
  assert.match(html, /No current outputs/);
  assert.match(html, /New output/);
  assert.match(html, /View revoked outputs/);
  assert.doesNotMatch(html, /0 of 29|No outputs match|Previous 1|https:\/\/example.invalid/);
});

test('setup and delivery hints give a next step without reflecting provider details', async () => {
  const { outputSetupHint, outputEndpointValid } = await import('../src/features/integrations/outputsApi');
  const { troubleshooting } = await import('../src/features/integrations/OutputTable');
  assert.match(outputSetupHint('OUTPUT_TOPIC_CONFLICT')!, /input subscriptions/);
  assert.match(outputSetupHint('OUTPUT_ENDPOINT_FORBIDDEN')!, /allowed host and port/);
  assert.match(outputSetupHint('HTTPS_REQUIRED')!, /HTTPS/);
  assert.equal(outputSetupHint('sensitive connector detail'), null);
  assert.match(troubleshooting('BROKER_REJECTED')!, /credentials/);
  assert.match(troubleshooting('HTTP_REJECTED')!, /401 or 403/);
  assert.match(troubleshooting('TLS_REJECTED')!, /certificate/);
  assert.equal(troubleshooting('sensitive connector detail'), null);
  for (const address of ['https://localhost', 'https://edge.localhost', 'https://host.internal',
    'https://host:0', 'https://host/a/../b', 'https://host/%2e', 'https://host/a//b', 'https://host?',
    'https://host#', 'https:host', 'https://@host', 'https://host/raw space']) {
    assert.equal(outputEndpointValid(address, 'webhook'), false, address);
  }
  assert.equal(outputEndpointValid('https://receiver.example/report/line-A', 'webhook'), true);
  assert.equal(outputEndpointValid('mqtts://broker.example:8883/', 'mqtt'), true);
});
