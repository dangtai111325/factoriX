import test from 'node:test';
import assert from 'node:assert/strict';
import {
  MAX_INTERVAL_MS,
  MIN_INTERVAL_MS,
  buildSubtableSpec,
  intervalMsError,
  type SubtableWizardData,
} from '../src/pages/storage-management/wizards/SubtableWizardSteps';
import { draftSpecFor, subtableIntent, wizardDataFromSpec } from '../src/pages/storage-management/wizards/serverDrafts';

const SIGNAL_ID = '11111111-1111-4111-8111-111111111111';

function subtableData(overrides: Partial<SubtableWizardData> = {}): SubtableWizardData {
  return {
    stable_id: 'fx_t_x.st_direct',
    stable_name: 'st_direct',
    database_name: 'fx_t_x',
    physical_name: 'rate_direct',
    display_name: 'Direct rate',
    description: '',
    tag_values: [{ tag_name: 'machine_ref', value: 'm-1' }],
    bindings: [{
      column_name: 'value_f64',
      source_kind: 'signal',
      source_id: `sig:${SIGNAL_ID}`,
      source_path: 'output_rate',
      model_id: null,
      field_path: null,
      signal_id: SIGNAL_ID,
    }],
    row_assembly_policy: 'INDEPENDENT_EVENTS',
    recording_mode: 'INTERVAL',
    interval_ms: 5000,
    start_recording: false,
    no_binding: false,
    ...overrides,
  };
}

test('periodic interval wizard bounds match the storage validation contract', () => {
  assert.equal(MIN_INTERVAL_MS, 100);
  assert.equal(MAX_INTERVAL_MS, 86_400_000);
  for (const ok of [100, 5000, 86_400_000]) {
    assert.equal(intervalMsError(ok), null);
  }
  for (const bad of [null, undefined, '', 0, -1, 99, 86_400_001, 1.5, true, false, 'fast', Number.NaN]) {
    assert.ok(intervalMsError(bad), `expected interval error for ${String(bad)}`);
  }
});

test('buildSubtableSpec propagates interval_ms only for periodic interval mode', () => {
  const intervalRec = buildSubtableSpec(subtableData()).recording as Record<string, unknown>;
  assert.equal(intervalRec.mode, 'INTERVAL');
  assert.equal(intervalRec.row_assembly, 'INDEPENDENT_EVENTS');
  assert.equal(intervalRec.interval_ms, 5000);

  const missing = buildSubtableSpec(subtableData({ interval_ms: null })).recording as Record<string, unknown>;
  assert.equal(missing.interval_ms, null);

  const onChangerec = buildSubtableSpec(subtableData({ recording_mode: 'ON_CHANGE', interval_ms: 5000 })).recording as Record<string, unknown>;
  assert.equal(onChangerec.mode, 'ON_CHANGE');
  assert.equal('interval_ms' in onChangerec, false);
});

test('periodic interval survives server draft save and reopen', () => {
  const data = subtableData();
  assert.equal((subtableIntent(data).recording as Record<string, unknown>).interval_ms, 5000);

  const draftSpec = draftSpecFor('subtable', data);
  assert.equal((draftSpec.recording as Record<string, unknown>).interval_ms, 5000);

  const reopened = wizardDataFromSpec(
    'subtable',
    draftSpec,
    subtableData({ recording_mode: 'ON_CHANGE', interval_ms: null }),
  );
  assert.equal(reopened.recording_mode, 'INTERVAL');
  assert.equal(reopened.interval_ms, 5000);

  // A server draft without the UI snapshot (e.g. created by a failed create) still restores the interval.
  const fromSpec = wizardDataFromSpec('subtable', {
    database: 'fx_t_x',
    stable: 'st_direct',
    physical_name: 'rate_direct',
    bindings: [{
      source_kind: 'signal',
      source_id: `sig:${SIGNAL_ID}`,
      signal_id: SIGNAL_ID,
      column_name: 'value_f64',
    }],
    recording: { mode: 'INTERVAL', interval_ms: 2500, row_assembly: 'INDEPENDENT_EVENTS' },
  }, subtableData({ recording_mode: 'ON_CHANGE', interval_ms: null }));
  assert.equal(fromSpec.recording_mode, 'INTERVAL');
  assert.equal(fromSpec.interval_ms, 2500);
});
