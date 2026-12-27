import test from 'node:test';
import assert from 'node:assert/strict';
import {
  adaptHierarchySources,
  buildSubtableSpec,
  normalizeBindingIntent,
  type SubtableWizardData,
} from '../src/pages/storage-management/wizards/SubtableWizardSteps';

const PRIMARY_RES = '550e8400-e29b-41d4-a716-446655440001';
const SPARE_RES = '550e8400-e29b-41d4-a716-446655440002';
const PRIMARY_SIG = '11111111-1111-4111-8111-111111111111';
const SPARE_SIG = '22222222-2222-4222-8222-222222222222';
const EXTRA_SIG = '33333333-3333-4333-8333-333333333333';
const OTHER_SIG = '44444444-4444-4444-8444-444444444444';

function signalLeaf(overrides: Record<string, unknown> = {}) {
  return {
    kind: 'signal',
    id: `sig:${PRIMARY_SIG}`,
    canonical_id: `sig:${PRIMARY_SIG}`,
    signal_id: PRIMARY_SIG,
    key: 'output_rate',
    name: 'output_rate',
    display_name: 'UNIT-MAIN / output_rate',
    path: 'UNIT-MAIN / output_rate',
    data_type: 'float64',
    unit: 'kg/h',
    status: 'ACTIVE',
    quality: 'GOOD',
    freshness: 'FRESH',
    resource_id: PRIMARY_RES,
    resource_name: 'UNIT-MAIN',
    bound_to: null,
    ...overrides,
  };
}

function resourceGroup(overrides: Record<string, unknown> = {}) {
  return {
    id: PRIMARY_RES,
    name: 'UNIT-MAIN',
    code: 'UNIT-MAIN',
    site_id: null,
    parent_id: null,
    type_key: 'machine',
    signals: [],
    signals_count: 0,
    ...overrides,
  };
}

test('hierarchy picker reads resource groups from items/groups and signal leaves from sources/leaves', () => {
  const primarySignal = signalLeaf();
  const spareSignal = signalLeaf({
    id: `sig:${SPARE_SIG}`,
    canonical_id: `sig:${SPARE_SIG}`,
    signal_id: SPARE_SIG,
    display_name: 'UNIT-SPARE / output_rate',
    path: 'UNIT-SPARE / output_rate',
    resource_id: SPARE_RES,
    resource_name: 'UNIT-SPARE',
  });
  const response = {
    view: 'hierarchy',
    items: [
      resourceGroup({ signals: [primarySignal], signals_count: 1 }),
      resourceGroup({ id: SPARE_RES, name: 'UNIT-SPARE', code: 'UNIT-SPARE', signals: [spareSignal], signals_count: 1 }),
    ],
    groups: [
      resourceGroup({ signals: [primarySignal], signals_count: 1 }),
      resourceGroup({ id: SPARE_RES, name: 'UNIT-SPARE', code: 'UNIT-SPARE', signals: [spareSignal], signals_count: 1 }),
    ],
    sources: [primarySignal, spareSignal],
    leaves: [primarySignal, spareSignal],
    total: 2,
  };

  const parsed = adaptHierarchySources(response);

  assert.deepEqual(parsed.signals.map((s) => s.signal_id).sort(), [PRIMARY_SIG, SPARE_SIG].sort());
  assert.equal(parsed.signals.some((s) => s.signal_id === PRIMARY_RES || s.signal_id === SPARE_RES), false);
  assert.equal(parsed.resources.length, 2);

  const primary = parsed.resources.find((r) => r.id === PRIMARY_RES);
  const spare = parsed.resources.find((r) => r.id === SPARE_RES);
  assert.ok(primary && spare);
  assert.deepEqual(primary.signals.map((s) => s.signal_id), [PRIMARY_SIG]);
  assert.deepEqual(spare.signals.map((s) => s.signal_id), [SPARE_SIG]);
  assert.equal(primary.signals[0].id, `sig:${PRIMARY_SIG}`);
  assert.equal(primary.signals[0].resource_id, PRIMARY_RES);
  assert.equal(primary.signals[0].key, 'output_rate');
  assert.equal(primary.signals[0].unit, 'kg/h');
  // Same display key on two machines stays distinct by native source UUID.
  assert.equal(spare.signals[0].key, 'output_rate');
  assert.equal(spare.signals[0].signal_id, SPARE_SIG);
  assert.equal(spare.signals[0].resource_id, SPARE_RES);
});

test('legacy resources groups + flat items leaves remain compatible', () => {
  const primaryNested = {
    kind: 'signal',
    id: `sig:${PRIMARY_SIG}`,
    signal_id: PRIMARY_SIG,
    key: 'output_rate',
    data_type: 'float64',
    unit: 'kg/h',
    status: 'ACTIVE',
  };
  const primaryFlat = signalLeaf({ resource_id: PRIMARY_RES, resource_name: 'UNIT-MAIN' });
  const spareFlat = signalLeaf({
    id: `sig:${SPARE_SIG}`,
    signal_id: SPARE_SIG,
    key: 'output_rate',
    data_type: 'float64',
    unit: 'kg/h',
    resource_id: SPARE_RES,
    resource_name: 'UNIT-SPARE',
  });
  const response = {
    resources: [
      resourceGroup({ signals: [primaryNested], signals_count: 1 }),
      resourceGroup({ id: SPARE_RES, name: 'UNIT-SPARE', code: 'UNIT-SPARE', signals: [], signals_count: 0 }),
    ],
    items: [primaryFlat, spareFlat],
  };

  const parsed = adaptHierarchySources(response);

  assert.deepEqual(parsed.signals.map((s) => s.signal_id).sort(), [PRIMARY_SIG, SPARE_SIG].sort());
  assert.equal(parsed.resources.length, 2);
  const primary = parsed.resources.find((r) => r.id === PRIMARY_RES);
  const spare = parsed.resources.find((r) => r.id === SPARE_RES);
  assert.ok(primary && spare);
  // Nested signal learns its resource context; flat duplicate does not double-count.
  assert.deepEqual(primary.signals.map((s) => s.signal_id), [PRIMARY_SIG]);
  assert.equal(primary.signals[0].resource_id, PRIMARY_RES);
  assert.equal(primary.signals[0].resource_name, 'UNIT-MAIN');
  assert.deepEqual(spare.signals.map((s) => s.signal_id), [SPARE_SIG]);
  assert.equal(spare.signals[0].resource_id, SPARE_RES);
});

test('signal leaves for resources outside the first page are grouped with native ids and origin metadata', () => {
  const extra = signalLeaf({
    id: `sig:${EXTRA_SIG}`,
    signal_id: EXTRA_SIG,
    key: 'input_rate',
    display_name: 'Edge Source · UNIT-SPARE / input_rate',
    resource_id: SPARE_RES,
    resource_name: 'UNIT-SPARE',
    origin_label: 'Edge Source',
    read_only: true,
    provenance: { owner_kind: 'EDGE_MIRROR', origin_label: 'Edge Source' },
    bound_to: { database: 'process_realtime', subtable: 'raw_samples', column: 'value_f64' },
  });
  const response = {
    view: 'hierarchy',
    items: [resourceGroup({ signals: [], signals_count: 0 })],
    sources: [extra],
    leaves: [extra],
    total: 501,
  };

  const parsed = adaptHierarchySources(response);

  assert.deepEqual(parsed.signals.map((s) => s.signal_id), [EXTRA_SIG]);
  const synthesized = parsed.resources.find((r) => r.id === SPARE_RES);
  assert.ok(synthesized);
  assert.equal(synthesized.name, 'UNIT-SPARE');
  assert.equal(synthesized.read_only, true);
  assert.equal(synthesized.origin_label, 'Edge Source');
  assert.deepEqual(synthesized.signals.map((s) => s.signal_id), [EXTRA_SIG]);
  assert.equal(parsed.signals[0].read_only, true);
  assert.equal(parsed.signals[0].origin_label, 'Edge Source');
  assert.deepEqual(parsed.signals[0].bound_to, { database: 'process_realtime', subtable: 'raw_samples', column: 'value_f64' });
});

test('ambiguous and malformed rows are rejected instead of becoming fake signals', () => {
  const primarySignal = signalLeaf();
  const spareSignal = signalLeaf({
    id: `sig:${SPARE_SIG}`,
    signal_id: SPARE_SIG,
    resource_id: SPARE_RES,
    resource_name: 'UNIT-SPARE',
  });
  const response = {
    view: 'hierarchy',
    items: [
      resourceGroup({
        signals: [
          primarySignal,
          { id: PRIMARY_SIG, name: 'bare-resource-uuid-is-not-a-signal', data_type: 'float64' },
          { kind: 'signal', id: 'sig:not-a-uuid', signal_id: 'not-a-uuid', key: 'bad-uuid' },
          { kind: 'signal', id: `sig:${PRIMARY_SIG}`, signal_id: OTHER_SIG, key: 'conflicting-ids' },
        ],
        signals_count: 4,
      }),
    ],
    groups: [
      { id: 'not-a-uuid', name: 'Malformed resource', type_key: 'machine', signals: [] },
      resourceGroup({ id: SPARE_RES, name: 'UNIT-SPARE', code: 'UNIT-SPARE', signals: [spareSignal], signals_count: 1 }),
    ],
    sources: [
      // A resource group row placed in the leaf list must never become a signal.
      resourceGroup({ id: SPARE_RES, name: 'UNIT-SPARE', signals: [], signals_count: 0 }),
      { kind: 'model', id: 'mod:00000000-0000-4000-8000-000000000000:value', key: 'value', data_type: 'float64' },
      { kind: 'signal', id: `sig:${OTHER_SIG}`, signal_id: 'not-a-uuid', key: 'bad-id-field' },
      spareSignal,
    ],
    leaves: [spareSignal],
    total: 2,
  };

  const parsed = adaptHierarchySources(response);

  assert.deepEqual(parsed.signals.map((s) => s.signal_id).sort(), [PRIMARY_SIG, SPARE_SIG].sort());
  assert.equal(parsed.signals.some((s) => s.signal_id === PRIMARY_RES || s.signal_id === SPARE_RES), false);
  assert.equal(parsed.signals.some((s) => s.key === 'not-a-uuid' || s.key === 'conflicting-ids' || s.key === 'bad-uuid'), false);
  assert.deepEqual(parsed.resources.map((r) => r.id).sort(), [PRIMARY_RES, SPARE_RES].sort());
  assert.equal(parsed.resources.some((r) => r.id === 'not-a-uuid'), false);
  assert.equal(parsed.resources.some((r) => r.name === 'bare-resource-uuid-is-not-a-signal'), false);
  assert.deepEqual(adaptHierarchySources({ view: 'models', items: [resourceGroup()] }), { resources: [], signals: [] });
  assert.deepEqual(adaptHierarchySources(null), { resources: [], signals: [] });
});

test('adaptHierarchySources keeps native signal_id for an unassigned leaf without inventing a resource signal', () => {
  const unassigned = signalLeaf({
    id: `sig:${EXTRA_SIG}`,
    signal_id: EXTRA_SIG,
    resource_id: null,
    resource_name: null,
  });

  const parsed = adaptHierarchySources({ view: 'hierarchy', items: [], sources: [unassigned], leaves: [] });

  assert.deepEqual(parsed.signals.map((s) => s.signal_id), [EXTRA_SIG]);
  assert.equal(parsed.signals[0].resource_id, null);
  assert.equal(parsed.resources.length, 1);
  assert.equal(parsed.resources[0].id, '__unassigned__');
  assert.equal(parsed.resources[0].name, 'Unassigned');
  assert.deepEqual(parsed.resources[0].signals.map((s) => s.signal_id), [EXTRA_SIG]);
});

test('adapted signal leaves produce a compatible signal binding spec', () => {
  const parsed = adaptHierarchySources({
    view: 'hierarchy',
    items: [resourceGroup({ signals: [signalLeaf()], signals_count: 1 })],
    sources: [signalLeaf()],
    leaves: [],
    total: 1,
  });
  const signal = parsed.signals[0];
  const binding = normalizeBindingIntent({
    column_name: 'value_f64',
    source_kind: 'signal',
    source_id: `sig:${signal.signal_id}`,
    source_path: signal.key,
    signal_id: signal.signal_id,
  });
  const data: SubtableWizardData = {
    stable_id: 'process_realtime.analog_samples',
    database_name: 'process_realtime',
    physical_name: 'unit_main_output',
    display_name: 'UNIT-MAIN output',
    description: '',
    tag_values: [],
    bindings: [binding],
    row_assembly_policy: 'INDEPENDENT_EVENTS',
    recording_mode: 'ON_CHANGE',
  };
  const spec = buildSubtableSpec(data);
  assert.deepEqual(spec.bindings, [{
    source_kind: 'signal',
    source_id: `sig:${PRIMARY_SIG}`,
    model_id: undefined,
    // normalizeBindingIntent keeps the signal key in field_path for legacy payload compatibility.
    field_path: 'output_rate',
    signal_id: PRIMARY_SIG,
    column_name: 'value_f64',
  }]);
});

test('truncated hierarchy retains explicit ancestor context without inventing a signal', () => {
  const parsed = adaptHierarchySources({
    view: 'hierarchy', truncated: true,
    items: [resourceGroup({ parent_id: SPARE_RES, signals: [signalLeaf()] })],
    ancestors: [resourceGroup({ id: SPARE_RES, name: 'Cơ sở mẫu', code: 'BASE', type_key: 'site' })],
    leaves: [signalLeaf()],
  });
  assert.equal(parsed.resources.find((r) => r.id === PRIMARY_RES)?.parent_id, SPARE_RES);
  assert.equal(parsed.resources.find((r) => r.id === SPARE_RES)?.signals.length, 0);
  assert.deepEqual(parsed.signals.map((s) => s.signal_id), [PRIMARY_SIG]);
});
