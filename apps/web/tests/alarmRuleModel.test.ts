import assert from 'node:assert/strict';
import test from 'node:test';
import { alarmSourceLabels, alarmStateLabel, conditionLabels, qualityLabel, severityLabels, transitionLabel } from '../src/features/alarms/alarmLabels';
import { conditionChoices, conditionDefaults, ruleInitial, ruleDraftChanged, rulePayload } from '../src/features/alarms/ruleModel';

test('alarm conditions follow the selected source type', () => {
  assert.equal(conditionChoices('signal', 'float64')[0], 'HIGH');
  assert.equal(conditionChoices('signal', 'boolean')[0], 'BOOLEAN');
  assert.equal(conditionChoices('model_field', 'string')[0], 'STATE');
  assert.deepEqual(conditionChoices('connection'), ['CONNECTION_LOST']);
  assert.deepEqual(conditionChoices('system'), ['BAD_QUALITY', 'STALE']);
  assert.ok(conditionChoices('model_field').includes('MODEL_INVALID'));
  assert.deepEqual(conditionChoices('edge'), ['EDGE_OFFLINE']);
  assert.ok(!conditionChoices('signal', 'unknown').includes('HIGH'));
});

test('alarm thresholds enforce strict clear bands and quality conditions', () => {
  const draft = { ...ruleInitial(), name: 'Upper limit', source_id: 'source', condition: 'HIGH' as const,
    threshold: 1500, clear_threshold: 1480 };
  assert.equal(rulePayload(draft).threshold, 1500);
  assert.throws(() => rulePayload({ ...draft, clear_threshold: 1500 }));
  assert.throws(() => rulePayload({ ...draft, activation_delay_ms: -1 }));
  assert.throws(() => rulePayload({ ...draft, condition: 'LOW', clear_threshold: 1480 }));
  assert.equal(rulePayload({ ...draft, condition: 'BOOLEAN', threshold: false }).threshold, false);
  assert.throws(() => rulePayload({ ...draft, condition: 'STATE', threshold: '' }));
});

test('changing source submits the visible Boolean choice and enforces server limits', () => {
  const draft = { ...ruleInitial(), name: 'Trip', source_id: 'source', ...conditionDefaults('BOOLEAN') };
  assert.equal(rulePayload(draft).threshold, true);
  assert.equal(rulePayload({ ...draft, clear_delay_ms: 86_400_000 }).clear_delay_ms, 86_400_000);
  assert.throws(() => rulePayload({ ...draft, clear_delay_ms: 86_400_001 }));
  assert.throws(() => rulePayload({ ...draft, group: 'a'.repeat(101) }));
  assert.throws(() => rulePayload({ ...draft, destination_ids: ['a', 'a'] }));
  assert.throws(() => rulePayload({ ...draft, condition: 'STATE', threshold: 'a'.repeat(129) }));
});


test('alarm display labels are contextual and do not change wire values', () => {
  const rule = rulePayload({ ...ruleInitial(), name: 'My_ALARM_name', source_id: 'point',
    source_kind: 'model_field', condition: 'MODEL_INVALID' });
  assert.equal(conditionLabels[rule.condition], 'Invalid model field');
  assert.equal(conditionLabels.BAD_QUALITY, 'Bad or uncertain quality');
  assert.equal(alarmSourceLabels[rule.source_kind], 'Model field');
  assert.equal(severityLabels[rule.severity], 'Medium');
  assert.equal(alarmStateLabel('ACTIVATE_PENDING'), 'Pending activation');
  assert.equal(transitionLabel('ADMIN_CLOSE'), 'Closed by administrator');
  assert.equal(qualityLabel('NO_DATA'), 'No data');
  assert.equal(qualityLabel('PARTIAL'), 'Partial');
  assert.equal(rule.condition, 'MODEL_INVALID');
  assert.equal(rule.name, 'My_ALARM_name');
});

test('canceling an untouched or reverted alarm rule does not ask to discard', () => {
  const initial = ruleInitial();
  assert.equal(ruleDraftChanged(initial, ruleInitial()), false);
  assert.equal(ruleDraftChanged(initial, { ...initial, name: 'High temperature' }), true);
  assert.equal(ruleDraftChanged(initial, { ...initial, name: '' }), false);
  assert.equal(ruleDraftChanged(initial, initial, '[]', 'Maintenance'), true);
  assert.equal(ruleDraftChanged(initial, initial, '[{"value":1}]'), true);
  assert.equal(ruleDraftChanged({ ...initial, destination_ids: ['a', 'b'] },
    { ...initial, destination_ids: ['b', 'a'] }), false);
});
