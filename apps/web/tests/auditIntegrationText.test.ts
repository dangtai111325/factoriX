import { test } from 'node:test';
import assert from 'node:assert/strict';
import { describeAudit } from '../src/utils/auditText';

function format(event: string, name?: string) {
  return describeAudit({
    id: 'event', event_type: event, actor_id: 'actor', entity_id: 'entity',
    occurred_at: '2026-12-26T00:00:00Z',
  }, { currentActorId: 'actor', names: new Map(name ? [['entity', name]] : []) });
}

test('integration state changes use grammatical labels with and without names', () => {
  assert.equal(format('INTEGRATION_APPLICATION_STATE', 'Plant client').action, 'changed the state of Plant client');
  assert.equal(format('INTEGRATION_OUTPUT_STATE', 'Telemetry').action, 'changed the state of Telemetry');
  assert.equal(format('INTEGRATION_OUTPUT_STATE').action, 'changed the state of an integration output');
  assert.equal(format('INTEGRATION_APPLICATION_STATE').action, 'changed the state of an integration application');
});

test('new audit events describe the recorded action', () => {
  for (const [event, action] of [
    ['INTEGRATION_KEY_ROTATED', 'rotated the key for Client'],
    ['INTEGRATION_DELIVERY_REPLAY', 'requested a delivery replay for Client'],
    ['ALARM_ACKNOWLEDGED', 'acknowledged Client'],
    ['REPORT_DOWNLOADED', 'downloaded a report Client'],
    ['SYSTEM_DIAGNOSTICS_DOWNLOADED', 'downloaded system diagnostics'],
  ]) {
    const result = format(event, 'Client');
    assert.equal(result.actor, 'You');
    assert.equal(result.action, action, event);
  }
});

test('unknown event codes and bulk actions do not fabricate verbs', () => {
  for (const event of ['INTEGRATION_FROBNICATED', 'CALIBRATE_SENSOR', 'SIGNAL_BULK_FROBNICATE']) {
    assert.equal(format(event, 'Client').action, 'performed an unrecognized action');
  }
  assert.equal(format('SIGNAL_BULK_DELETE').action, 'deleted several signals');
});

test('dashboard audit events distinguish archive, removal, draft restore, and template changes', () => {
  for (const [event, verb] of [
    ['UPDATE', 'updated'], ['IMPORT', 'imported'], ['DUPLICATE', 'duplicated'],
    ['RESTORE', 'restored a draft revision of'], ['ARCHIVE', 'archived'],
    ['UNARCHIVE', 'unarchived'], ['DELETE', 'permanently deleted'],
  ]) {
    assert.equal(format('DASHBOARD_' + event).action, verb + ' a dashboard');
    assert.equal(format('DASHBOARD_' + event, 'Overview').action, verb + ' Overview');
  }
  assert.equal(format('DASHBOARD_DELETE').tone, 'warning');
  for (const [event, verb] of [['CREATE', 'created'], ['UPDATE', 'updated'], ['DELETE', 'deleted']]) {
    assert.equal(format('DASHBOARD_TEMPLATE_' + event).action, verb + ' a dashboard template');
  }
});
