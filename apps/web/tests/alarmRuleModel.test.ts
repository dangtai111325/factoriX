import assert from 'node:assert/strict';
import test from 'node:test';
import { conditionChoices, ruleInitial, rulePayload } from '../src/features/alarms/ruleModel';

test('alarm conditions follow the selected source type', () => {
  assert.equal(conditionChoices('signal', 'float64')[0], 'HIGH');
  assert.equal(conditionChoices('signal', 'boolean')[0], 'BOOLEAN');
  assert.equal(conditionChoices('model_field', 'string')[0], 'STATE');
  assert.deepEqual(conditionChoices('connection'), ['CONNECTION_LOST']);
  assert.deepEqual(conditionChoices('edge'), ['EDGE_OFFLINE']);
  assert.ok(!conditionChoices('signal', 'unknown').includes('HIGH'));
});

test('alarm thresholds enforce strict clear bands and quality conditions', () => {
  const draft = { ...ruleInitial(), name: 'Kiln', source_id: 'source', condition: 'HIGH' as const,
    threshold: 1500, clear_threshold: 1480 };
  assert.equal(rulePayload(draft).threshold, 1500);
  assert.throws(() => rulePayload({ ...draft, clear_threshold: 1500 }));
  assert.throws(() => rulePayload({ ...draft, activation_delay_ms: -1 }));
  assert.throws(() => rulePayload({ ...draft, condition: 'LOW', clear_threshold: 1480 }));
  assert.equal(rulePayload({ ...draft, condition: 'BOOLEAN', threshold: false }).threshold, false);
  assert.throws(() => rulePayload({ ...draft, condition: 'STATE', threshold: '' }));
});
