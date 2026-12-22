import test from 'node:test';
import assert from 'node:assert/strict';
import {
  adaptHierarchySources,
  buildSubtableSpec,
  normalizeBindingIntent,
  type SubtableWizardData,
} from '../src/pages/storage-management/wizards/SubtableWizardSteps';

const KD_RES = '550e8400-e29b-41d4-a716-446655440001';
const KF_RES = '550e8400-e29b-41d4-a716-446655440002';
const KD_SIG = '11111111-1111-4111-8111-111111111111';
const KF_SIG = '22222222-2222-4222-8222-222222222222';
const EXTRA_SIG = '33333333-3333-4333-8333-333333333333';
const OTHER_SIG = '44444444-4444-4444-8444-444444444444';

function signalLeaf(overrides: Record<string, unknown> = {}) {
  return {
    kind: 'signal',
    id: `sig:${KD_SIG}`,
    canonical_id: `sig:${KD_SIG}`,
    signal_id: KD_SIG,
    key: 'outlet_tph',
    name: 'outlet_tph',
    display_name: 'KD-301 / outlet_tph',
    path: 'KD-301 / outlet_tph',
    data_type: 'float64',
    unit: 't/h',
    status: 'ACTIVE',
    quality: 'GOOD',
    freshness: 'FRESH',
    resource_id: KD_RES,
    resource_name: 'KD-301',
    bound_to: null,
    ...overrides,
  };
}

function resourceGroup(overrides: Record<string, unknown> = {}) {
  return {
    id: KD_RES,
    name: 'KD-301',
    code: 'KD-301',
    site_id: null,
    parent_id: null,
    type_key: 'machine',
    signals: [],
    signals_count: 0,
    ...overrides,
  };
}

test('hierarchy picker reads resource groups from items/groups and signal leaves from sources/leaves', () => {
  const kdSignal = signalLeaf();
  const kfSignal = signalLeaf({
    id: `sig:${KF_SIG}`,
    canonical_id: `sig:${KF_SIG}`,
    signal_id: KF_SIG,
    display_name: 'KF-301 / outlet_tph',
    path: 'KF-301 / outlet_tph',
    resource_id: KF_RES,
    resource_name: 'KF-301',
  });
  const response = {
    view: 'hierarchy',
    items: [
      resourceGroup({ signals: [kdSignal], signals_count: 1 }),
      resourceGroup({ id: KF_RES, name: 'KF-301', code: 'KF-301', signals: [kfSignal], signals_count: 1 }),
    ],
    groups: [
      resourceGroup({ signals: [kdSignal], signals_count: 1 }),
      resourceGroup({ id: KF_RES, name: 'KF-301', code: 'KF-301', signals: [kfSignal], signals_count: 1 }),
    ],
    sources: [kdSignal, kfSignal],
    leaves: [kdSignal, kfSignal],
    total: 2,
  };

  const parsed = adaptHierarchySources(response);

  assert.deepEqual(parsed.signals.map((s) => s.signal_id).sort(), [KD_SIG, KF_SIG].sort());
  assert.equal(parsed.signals.some((s) => s.signal_id === KD_RES || s.signal_id === KF_RES), false);
  assert.equal(parsed.resources.length, 2);

  const kd = parsed.resources.find((r) => r.id === KD_RES);
  const kf = parsed.resources.find((r) => r.id === KF_RES);
  assert.ok(kd && kf);
  assert.deepEqual(kd.signals.map((s) => s.signal_id), [KD_SIG]);
  assert.deepEqual(kf.signals.map((s) => s.signal_id), [KF_SIG]);
  assert.equal(kd.signals[0].id, `sig:${KD_SIG}`);
  assert.equal(kd.signals[0].resource_id, KD_RES);
  assert.equal(kd.signals[0].key, 'outlet_tph');
  assert.equal(kd.signals[0].unit, 't/h');
  // Same display key on two machines stays distinct by native source UUID.
  assert.equal(kf.signals[0].key, 'outlet_tph');
  assert.equal(kf.signals[0].signal_id, KF_SIG);
  assert.equal(kf.signals[0].resource_id, KF_RES);
});

test('legacy resources groups + flat items leaves remain compatible', () => {
  const kdNested = {
    kind: 'signal',
    id: `sig:${KD_SIG}`,
    signal_id: KD_SIG,
    key: 'outlet_tph',
    data_type: 'float64',
    unit: 't/h',
    status: 'ACTIVE',
  };
  const kdFlat = signalLeaf({ resource_id: KD_RES, resource_name: 'KD-301' });
  const kfFlat = signalLeaf({
    id: `sig:${KF_SIG}`,
    signal_id: KF_SIG,
    key: 'outlet_tph',
    data_type: 'float64',
    unit: 't/h',
    resource_id: KF_RES,
    resource_name: 'KF-301',
  });
  const response = {
    resources: [
      resourceGroup({ signals: [kdNested], signals_count: 1 }),
      resourceGroup({ id: KF_RES, name: 'KF-301', code: 'KF-301', signals: [], signals_count: 0 }),
    ],
    items: [kdFlat, kfFlat],
  };

  const parsed = adaptHierarchySources(response);

  assert.deepEqual(parsed.signals.map((s) => s.signal_id).sort(), [KD_SIG, KF_SIG].sort());
  assert.equal(parsed.resources.length, 2);
  const kd = parsed.resources.find((r) => r.id === KD_RES);
  const kf = parsed.resources.find((r) => r.id === KF_RES);
  assert.ok(kd && kf);
  // Nested signal learns its resource context; flat duplicate does not double-count.
  assert.deepEqual(kd.signals.map((s) => s.signal_id), [KD_SIG]);
  assert.equal(kd.signals[0].resource_id, KD_RES);
  assert.equal(kd.signals[0].resource_name, 'KD-301');
  assert.deepEqual(kf.signals.map((s) => s.signal_id), [KF_SIG]);
  assert.equal(kf.signals[0].resource_id, KF_RES);
});

test('signal leaves for resources outside the first page are grouped with native ids and origin metadata', () => {
  const extra = signalLeaf({
    id: `sig:${EXTRA_SIG}`,
    signal_id: EXTRA_SIG,
    key: 'inlet_tph',
    display_name: 'Edge 01 · KF-301 / inlet_tph',
    resource_id: KF_RES,
    resource_name: 'KF-301',
    origin_label: 'Edge 01',
    read_only: true,
    provenance: { owner_kind: 'EDGE_MIRROR', origin_label: 'Edge 01' },
    bound_to: { database: 'cement_realtime', subtable: 'raw_samples', column: 'value_f64' },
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
  const synthesized = parsed.resources.find((r) => r.id === KF_RES);
  assert.ok(synthesized);
  assert.equal(synthesized.name, 'KF-301');
  assert.equal(synthesized.read_only, true);
  assert.equal(synthesized.origin_label, 'Edge 01');
  assert.deepEqual(synthesized.signals.map((s) => s.signal_id), [EXTRA_SIG]);
  assert.equal(parsed.signals[0].read_only, true);
  assert.equal(parsed.signals[0].origin_label, 'Edge 01');
  assert.deepEqual(parsed.signals[0].bound_to, { database: 'cement_realtime', subtable: 'raw_samples', column: 'value_f64' });
});

test('ambiguous and malformed rows are rejected instead of becoming fake signals', () => {
  const kdSignal = signalLeaf();
  const kfSignal = signalLeaf({
    id: `sig:${KF_SIG}`,
    signal_id: KF_SIG,
    resource_id: KF_RES,
    resource_name: 'KF-301',
  });
  const response = {
    view: 'hierarchy',
    items: [
      resourceGroup({
        signals: [
          kdSignal,
          { id: KD_SIG, name: 'bare-resource-uuid-is-not-a-signal', data_type: 'float64' },
          { kind: 'signal', id: 'sig:not-a-uuid', signal_id: 'not-a-uuid', key: 'bad-uuid' },
          { kind: 'signal', id: `sig:${KD_SIG}`, signal_id: OTHER_SIG, key: 'conflicting-ids' },
        ],
        signals_count: 4,
      }),
    ],
    groups: [
      { id: 'not-a-uuid', name: 'Malformed resource', type_key: 'machine', signals: [] },
      resourceGroup({ id: KF_RES, name: 'KF-301', code: 'KF-301', signals: [kfSignal], signals_count: 1 }),
    ],
    sources: [
      // A resource group row placed in the leaf list must never become a signal.
      resourceGroup({ id: KF_RES, name: 'KF-301', signals: [], signals_count: 0 }),
      { kind: 'model', id: 'mod:00000000-0000-4000-8000-000000000000:value', key: 'value', data_type: 'float64' },
      { kind: 'signal', id: `sig:${OTHER_SIG}`, signal_id: 'not-a-uuid', key: 'bad-id-field' },
      kfSignal,
    ],
    leaves: [kfSignal],
    total: 2,
  };

  const parsed = adaptHierarchySources(response);

  assert.deepEqual(parsed.signals.map((s) => s.signal_id).sort(), [KD_SIG, KF_SIG].sort());
  assert.equal(parsed.signals.some((s) => s.signal_id === KD_RES || s.signal_id === KF_RES), false);
  assert.equal(parsed.signals.some((s) => s.key === 'not-a-uuid' || s.key === 'conflicting-ids' || s.key === 'bad-uuid'), false);
  assert.deepEqual(parsed.resources.map((r) => r.id).sort(), [KD_RES, KF_RES].sort());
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
    stable_id: 'cement_realtime.analog_samples',
    database_name: 'cement_realtime',
    physical_name: 'kd_301_outlet',
    display_name: 'KD-301 outlet',
    description: '',
    tag_values: [],
    bindings: [binding],
    row_assembly_policy: 'INDEPENDENT_EVENTS',
    recording_mode: 'ON_CHANGE',
  };
  const spec = buildSubtableSpec(data);
  assert.deepEqual(spec.bindings, [{
    source_kind: 'signal',
    source_id: `sig:${KD_SIG}`,
    model_id: undefined,
    // normalizeBindingIntent keeps the signal key in field_path for legacy payload compatibility.
    field_path: 'outlet_tph',
    signal_id: KD_SIG,
    column_name: 'value_f64',
  }]);
});

test('truncated hierarchy retains explicit ancestor context without inventing a signal', () => {
  const parsed = adaptHierarchySources({
    view: 'hierarchy', truncated: true,
    items: [resourceGroup({ parent_id: KF_RES, signals: [signalLeaf()] })],
    ancestors: [resourceGroup({ id: KF_RES, name: 'Bình Dương', code: 'BD', type_key: 'site' })],
    leaves: [signalLeaf()],
  });
  assert.equal(parsed.resources.find((r) => r.id === KD_RES)?.parent_id, KF_RES);
  assert.equal(parsed.resources.find((r) => r.id === KF_RES)?.signals.length, 0);
  assert.deepEqual(parsed.signals.map((s) => s.signal_id), [KD_SIG]);
});
