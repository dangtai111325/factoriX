import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildSubtableSpec,
  coherentModelInterval,
  type SubtableWizardData,
} from '../src/pages/storage-management/wizards/SubtableWizardSteps';
import { draftSpecFor, wizardDataFromSpec } from '../src/pages/storage-management/wizards/serverDrafts';

const MODEL_A = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const MODEL_B = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
const SIGNAL_ID = '11111111-1111-4111-8111-111111111111';

function modelBinding(column: string, field: string, modelId = MODEL_A) {
  return {
    column_name: column,
    source_kind: 'model_field' as const,
    source_id: `mod:${modelId}:${field}`,
    source_path: field,
    model_id: modelId,
    field_path: field,
    signal_id: null,
  };
}

function signalBinding() {
  return {
    column_name: 'value_a',
    source_kind: 'signal' as const,
    source_id: `sig:${SIGNAL_ID}`,
    source_path: 'direct_signal',
    model_id: null,
    field_path: null,
    signal_id: SIGNAL_ID,
  };
}

function data(overrides: Partial<SubtableWizardData> = {}): SubtableWizardData {
  return {
    stable_id: 'fx_t_x.st_model_periodic',
    stable_name: 'st_model_periodic',
    database_name: 'fx_t_x',
    physical_name: 'periodic_body_1',
    display_name: 'Periodic body',
    description: '',
    tag_values: [{ tag_name: 'machine_ref', value: 'm-1' }],
    bindings: [
      modelBinding('value_a', 'a'),
      modelBinding('value_b', 'b'),
      modelBinding('value_d', 'd'),
    ],
    row_assembly_policy: 'ATOMIC_EVENT',
    recording_mode: 'INTERVAL',
    interval_ms: 5000,
    start_recording: false,
    no_binding: false,
    ...overrides,
  };
}

test('coherentModelInterval accepts only all model fields from one model', () => {
  assert.equal(coherentModelInterval(data().bindings), true);
  assert.equal(coherentModelInterval([modelBinding('value_a', 'a')]), true);
  assert.equal(coherentModelInterval([modelBinding('value_a', 'a', MODEL_A), modelBinding('value_b', 'b', MODEL_B)]), false);
  assert.equal(coherentModelInterval([signalBinding()]), false);
  assert.equal(coherentModelInterval([modelBinding('value_a', 'a'), signalBinding()]), false);
  assert.equal(coherentModelInterval([]), false);
});

test('model-field interval builds atomic same-body spec while direct signal stays independent', () => {
  const modelSpec = buildSubtableSpec(data());
  const modelRec = modelSpec.recording as Record<string, unknown>;
  assert.equal(modelRec.mode, 'INTERVAL');
  assert.equal(modelRec.row_assembly, 'ATOMIC_EVENT');
  assert.equal(modelRec.interval_ms, 5000);

  const signalSpec = buildSubtableSpec(data({
    bindings: [signalBinding()],
    row_assembly_policy: 'INDEPENDENT_EVENTS',
  }));
  const signalRec = signalSpec.recording as Record<string, unknown>;
  assert.equal(signalRec.mode, 'INTERVAL');
  assert.equal(signalRec.row_assembly, 'INDEPENDENT_EVENTS');
  assert.equal(signalRec.interval_ms, 5000);

  const incoherent = buildSubtableSpec(data({
    bindings: [modelBinding('value_a', 'a', MODEL_A), modelBinding('value_b', 'b', MODEL_B)],
    row_assembly_policy: 'INDEPENDENT_EVENTS',
  }));
  assert.equal((incoherent.recording as Record<string, unknown>).row_assembly, 'INDEPENDENT_EVENTS');
});

test('model-field periodic draft round-trips mode, interval and atomic assembly', () => {
  const source = data();
  const spec = draftSpecFor('subtable', source);
  const rec = spec.recording as Record<string, unknown>;
  assert.equal(rec.row_assembly, 'ATOMIC_EVENT');
  assert.equal(rec.interval_ms, 5000);
  const reopened = wizardDataFromSpec('subtable', spec, data({
    recording_mode: 'ON_CHANGE',
    row_assembly_policy: 'INDEPENDENT_EVENTS',
    interval_ms: null,
  }));
  assert.equal(reopened.recording_mode, 'INTERVAL');
  assert.equal(reopened.interval_ms, 5000);
  assert.equal(reopened.row_assembly_policy, 'ATOMIC_EVENT');
  assert.equal(reopened.bindings.length, 3);

  const fromServerSpec = wizardDataFromSpec('subtable', {
    database: 'fx_t_x',
    stable: 'st_model_periodic',
    physical_name: 'periodic_body_1',
    bindings: [modelBinding('value_a', 'a'), modelBinding('value_b', 'b'), modelBinding('value_d', 'd')],
    recording: { mode: 'INTERVAL', interval_ms: 2500, row_assembly: 'ATOMIC_EVENT' },
  }, data({
    recording_mode: 'ON_CHANGE',
    row_assembly_policy: 'INDEPENDENT_EVENTS',
    interval_ms: null,
  }));
  assert.equal(fromServerSpec.recording_mode, 'INTERVAL');
  assert.equal(fromServerSpec.interval_ms, 2500);
  assert.equal(fromServerSpec.row_assembly_policy, 'ATOMIC_EVENT');
});
