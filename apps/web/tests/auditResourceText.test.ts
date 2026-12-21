import test from 'node:test';
import assert from 'node:assert/strict';
import { describeAudit, type AuditRow } from '../src/utils/auditText';

const lookups = {
  names: new Map([['resource', 'this resource'], ['target', 'Shared Machine']]),
  currentActorId: 'admin',
};

function activity(event: string, before?: AuditRow['before_json'], after?: AuditRow['after_json']) {
  return describeAudit({
    id: 'audit', event_type: event, entity_type: 'resource', entity_id: 'resource',
    actor_id: 'admin', occurred_at: '2026-12-21T00:00:00Z', before_json: before, after_json: after,
  }, lookups);
}

test('insert activity names the new level and its position', () => {
  assert.equal(activity('RESOURCE_INSERT', { mode: 'wrap_resource' }, { new_resource_name: 'Binh Duong' }).action,
    'inserted Binh Duong above this resource');
  assert.equal(activity('RESOURCE_INSERT', { mode: 'under_parent' }, { new_resource_name: 'Area A' }).action,
    'inserted Area A under this resource');
  assert.equal(activity('RESOURCE_INSERT').action, 'inserted a hierarchy level at this resource');
});

test('all resource mutation events have grammatical descriptions', () => {
  const expected = {
    RESOURCE_CREATE: 'added this resource',
    RESOURCE_UPDATE: 'updated this resource',
    RESOURCE_MOVE: 'moved this resource',
    RESOURCE_ARCHIVE: 'archived this resource',
    RESOURCE_RESTORE: 'restored this resource',
    RESOURCE_PROMOTE: 'archived this resource',
    RESOURCE_DELETE: 'permanently deleted this resource',
    RESOURCE_DELETE_LINEAGE: 'recorded containment history for this resource',
    RESOURCE_REFERENCE_ADD: 'added a reference on this resource',
    RESOURCE_REFERENCE_REMOVE: 'removed a reference from this resource',
    RESOURCE_ATTRIBUTE_RESET: 'reset an inherited property on this resource',
    RESOURCE_CLONE: 'created a copy as this resource',
  };
  for (const [event, action] of Object.entries(expected)) {
    const result = activity(event);
    assert.equal(result.actor, 'You');
    assert.equal(result.action, action, event);
  }
});

test('resource activity identifies preserved children and secondary reference targets', () => {
  assert.equal(activity('RESOURCE_PROMOTE', null, { promoted_children: [{ id: 'machine' }] }).detail, 'Promoted 1 direct child');
  assert.equal(activity('RESOURCE_REFERENCE_ADD', null, { target_id: 'target' }).detail, 'References Shared Machine');
  assert.equal(activity('RESOURCE_ATTRIBUTE_RESET', null, { attribute: 'timezone' }).detail, 'timezone now uses its inherited value');
});
