import test from 'node:test';
import { readStrictCatalog } from '../src/pages/13_DataModels/wizard/strictCatalog';
import assert from 'node:assert/strict';
import { indexCatalog, signalRef } from '../src/pages/13_DataModels/rules';
import type { Catalog, StrictSpec } from '../src/pages/13_DataModels/types';
import { randomUUID } from 'node:crypto';
import { emptyRoot, newField, normalizeStrictSpec, specFingerprint, toApi } from '../src/pages/13_DataModels/spec';
import {
  STRICT_FIXED_OUTPUT_KEYS,
  addStrictOrigin,
  removeStrictOrigin,
  confirmedOriginOptions,
  draftFromStrict,
  eligibleMirrorSignals,
  evaluateStrictDraft,
  normalizeMirrorResponse,
  suggestedFactoryKey,
  strictOutputKeys,
  strictSignalLabel,
  syncStrictOutputFields,
  withStrictOrigin,
} from '../src/pages/13_DataModels/wizard/strictModel';
import type {
  StrictDraft,
  StrictValidationContext,
} from '../src/pages/13_DataModels/wizard/strictModel';

const ORIGIN_A = '11111111-1111-4111-8111-111111111111';
const ORIGIN_B = '22222222-2222-4222-8222-222222222222';
const ORIGIN_C = '33333333-3333-4333-8333-333333333333';
const EDGE_A = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const EDGE_B = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
const EDGE_C = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc';
const A_RATE = '44444444-4444-4444-8444-444444444444';
const A_POWER = '55555555-5555-4555-8555-555555555555';
const B_RATE = '66666666-6666-4666-8666-666666666666';
const B_POWER = '77777777-7777-4777-8777-777777777777';
const B_POWER_W = '88888888-8888-4888-8888-888888888888';
const B_INACTIVE_RATE = '99999999-9999-4999-8999-999999999999';

const EDGES = [
  {
    id: EDGE_A,
    origin_installation_id: ORIGIN_A.toUpperCase(),
    label: 'Line North',
    enrollment_state: 'CONFIRMED',
    link_status: 'ONLINE',
    revoked_at: null,
  },
  {
    id: EDGE_B,
    origin_installation_id: ORIGIN_B,
    label: 'Line South',
    enrollment_state: 'CONFIRMED',
    link_status: 'OFFLINE',
    revoked_at: null,
  },
  {
    id: EDGE_C,
    origin_installation_id: ORIGIN_C,
    label: 'Pending Line',
    enrollment_state: 'REGISTERED',
    link_status: 'ONLINE',
    revoked_at: null,
  },
  {
    id: 'dddddddd-dddd-4ddd-8ddd-dddddddddddd',
    origin_installation_id: 'local',
    label: 'Invalid origin',
    enrollment_state: 'CONFIRMED',
    link_status: 'ONLINE',
    revoked_at: null,
  },
] as unknown as Parameters<typeof confirmedOriginOptions>[0];

function mirror(origin: string, label: string, signals: Array<Record<string, unknown>>) {
  return normalizeMirrorResponse({
    origin_installation_id: origin,
    label,
    link_status: 'ONLINE',
    catalog_revision: 1,
    last_catalog_sync_at: null,
    resources: [],
    connections: [],
    signals,
    models: [],
    dashboards: [],
    storage: [],
  } as unknown as Parameters<typeof normalizeMirrorResponse>[0]);
}

function signal(id: string, key: string, unit: string | null, status = 'ACTIVE') {
  return {
    center_id: id,
    origin_id: '00000000-0000-4000-8000-000000000000',
    mapped_resource_id: '10000000-0000-4000-8000-000000000000',
    key,
    display_name: key,
    data_type: 'float64',
    unit,
    status,
    history_capable: true,
  };
}

const MIRROR_A = mirror(ORIGIN_A, 'Line North', [
  signal(A_RATE, 'rate', 'units/h'),
  signal(A_POWER, 'power', 'kW'),
  signal('12121212-1212-4121-8121-121212121212', 'rate_wrong_unit', 'kg/h'),
  signal('13131313-1313-4131-8131-131313131313', 'rate_inactive', 'units/h', 'DISABLED'),
]);

const MIRROR_B = mirror(ORIGIN_B, 'Line South', [
  signal(B_RATE, 'rate', 'units/h'),
  signal(B_POWER, 'power', 'kW'),
  signal(B_POWER_W, 'power_w', 'W'),
  signal(B_INACTIVE_RATE, 'rate_off', 'units/h', 'DISABLED'),
]);

const ORIGINS = confirmedOriginOptions(EDGES);

function validDraft(): StrictDraft {
  return {
    enabled: true,
    productionUnit: 'units/h',
    powerUnit: 'kW',
    specificEnergyUnit: 'kWh/unit',
    factories: [
      { key: 'north_line', originId: ORIGIN_A, productionRateSignalId: A_RATE, powerSignalId: A_POWER },
      { key: 'south_line', originId: ORIGIN_B, productionRateSignalId: B_RATE, powerSignalId: B_POWER },
    ],
  };
}

function context(overrides: Partial<StrictValidationContext> = {}): StrictValidationContext {
  return {
    originOptions: ORIGINS,
    originsLoading: false,
    originsError: null,
    mirrors: { [ORIGIN_A]: MIRROR_A, [ORIGIN_B]: MIRROR_B },
    mirrorLoading: {},
    mirrorErrors: {},
    ...overrides,
  };
}

test('confirmed origin options keep only CONFIRMED valid Edge origins and deduplicate by origin id', () => {
  assert.deepEqual(
    ORIGINS.map((o) => [o.originInstallationId, o.edgeId, o.label, o.linkStatus]),
    [
      [ORIGIN_A, EDGE_A, 'Line North', 'ONLINE'],
      [ORIGIN_B, EDGE_B, 'Line South', 'OFFLINE'],
    ],
  );

  const duplicate = confirmedOriginOptions([
    { ...(EDGES[0] as object), id: 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee', link_status: 'OFFLINE' },
    EDGES[0],
  ] as typeof EDGES);
  assert.equal(duplicate.length, 1);
  assert.equal(duplicate[0].edgeId, EDGE_A);
  assert.equal(duplicate[0].linkStatus, 'ONLINE');
});

test('eligible mirror signals require the exact unit, ACTIVE state and stable UUID', () => {
  const rates = eligibleMirrorSignals(MIRROR_A, ORIGIN_A, 'units/h');
  assert.deepEqual(rates.map((s) => s.id), [A_RATE]);
  const powers = eligibleMirrorSignals(MIRROR_A, ORIGIN_A, 'kW');
  assert.deepEqual(powers.map((s) => s.id), [A_POWER]);
  assert.deepEqual(eligibleMirrorSignals(MIRROR_A, ORIGIN_A, 'kg/h').map((s) => s.id), ['12121212-1212-4121-8121-121212121212']);
  assert.deepEqual(eligibleMirrorSignals(MIRROR_A, ORIGIN_A, 'W'), []);
  assert.deepEqual(eligibleMirrorSignals(MIRROR_A, ORIGIN_B, 'units/h'), []);
  assert.deepEqual(eligibleMirrorSignals(undefined, ORIGIN_A, 'units/h'), []);
});

test('strict draft builds a stable two-origin spec with user factory keys and output keys', () => {
  const result = evaluateStrictDraft(validDraft(), context());
  assert.equal(result.valid, true);
  assert.equal(result.pending, false);
  assert.deepEqual(result.issues, []);
  assert.deepEqual(result.spec, {
    mode: 'multi_edge_summary',
    production_unit: 'units/h',
    power_unit: 'kW',
    specific_energy_unit: 'kWh/unit',
    factories: [
      { key: 'north_line', origin_installation_id: ORIGIN_A, production_rate_signal_id: A_RATE, power_signal_id: A_POWER },
      { key: 'south_line', origin_installation_id: ORIGIN_B, production_rate_signal_id: B_RATE, power_signal_id: B_POWER },
    ],
  });
  assert.deepEqual(result.outputKeys, [
    'north_line_production_rate',
    'north_line_power',
    'south_line_production_rate',
    'south_line_power',
    ...STRICT_FIXED_OUTPUT_KEYS,
  ]);

  const disabled = evaluateStrictDraft({ ...validDraft(), enabled: false }, context());
  assert.deepEqual(disabled, { enabled: false, valid: true, pending: false, issues: [], outputKeys: [] });
});

test('strict validation rejects duplicate/unconfirmed origins, duplicate signals, mismatched units and invalid keys', () => {
  const dupOrigin = validDraft();
  dupOrigin.factories[1].originId = ORIGIN_A;
  const dupOriginResult = evaluateStrictDraft(dupOrigin, context());
  assert.equal(dupOriginResult.valid, false);
  assert.ok(dupOriginResult.issues.some((it) => it.code === 'STRICT_ORIGIN_DUPLICATE' && it.factoryIndex === 1));
  assert.equal(dupOriginResult.spec, undefined);

  const unconfirmed = validDraft();
  unconfirmed.factories[1].originId = ORIGIN_C;
  const unconfirmedResult = evaluateStrictDraft(unconfirmed, context());
  assert.equal(unconfirmedResult.valid, false);
  assert.ok(unconfirmedResult.issues.some((it) => it.code === 'STRICT_ORIGIN_UNCONFIRMED' && it.factoryIndex === 1));
  assert.ok(unconfirmedResult.spec);

  const dupSignal = validDraft();
  dupSignal.factories[1].productionRateSignalId = A_RATE;
  const dupSignalResult = evaluateStrictDraft(dupSignal, context());
  assert.equal(dupSignalResult.valid, false);
  assert.ok(dupSignalResult.issues.some((it) => it.code === 'STRICT_SIGNAL_DUPLICATE' && it.factoryIndex === 1));
  assert.equal(dupSignalResult.spec, undefined);

  const wrongUnit = validDraft();
  wrongUnit.factories[1].powerSignalId = B_POWER_W;
  const wrongUnitResult = evaluateStrictDraft(wrongUnit, context());
  assert.equal(wrongUnitResult.valid, false);
  assert.ok(wrongUnitResult.issues.some((it) => it.code === 'STRICT_UNIT_MISMATCH' && it.factoryIndex === 1 && it.role === 'power'));
  assert.ok(wrongUnitResult.spec);

  const changedUnit = validDraft();
  changedUnit.productionUnit = 'units/day';
  const changedUnitResult = evaluateStrictDraft(changedUnit, context());
  assert.equal(changedUnitResult.valid, false);
  assert.ok(changedUnitResult.issues.some((it) => it.code === 'STRICT_UNIT_MISMATCH' && it.factoryIndex === 0 && it.role === 'production'));
  assert.ok(changedUnitResult.issues.some((it) => it.code === 'STRICT_UNIT_MISMATCH' && it.factoryIndex === 1 && it.role === 'production'));

  const inactive = validDraft();
  inactive.factories[1].productionRateSignalId = B_INACTIVE_RATE;
  const inactiveResult = evaluateStrictDraft(inactive, context());
  assert.equal(inactiveResult.valid, false);
  assert.ok(inactiveResult.issues.some((it) => it.code === 'STRICT_SIGNAL_INACTIVE' && it.factoryIndex === 1));

  const conflict = validDraft();
  conflict.factories[1].key = 'total';
  const conflictResult = evaluateStrictDraft(conflict, context());
  assert.equal(conflictResult.valid, false);
  assert.ok(conflictResult.issues.some((it) => it.code === 'STRICT_KEY_OUTPUT_CONFLICT' && it.factoryIndex === 1));
  assert.equal(conflictResult.spec, undefined);
});

test('strict validation blocks while origins or mirrors are pending and reports mirror failures', () => {
  const loadingOrigins = evaluateStrictDraft(validDraft(), context({ originOptions: [], originsLoading: true }));
  assert.equal(loadingOrigins.pending, true);
  assert.equal(loadingOrigins.valid, false);

  const loadingMirror = evaluateStrictDraft(validDraft(), context({ mirrorLoading: { [ORIGIN_A]: true } }));
  assert.equal(loadingMirror.pending, true);
  assert.equal(loadingMirror.valid, false);

  const mirrorError = evaluateStrictDraft(validDraft(), context({ mirrorErrors: { [ORIGIN_A]: 'gateway down' } }));
  assert.equal(mirrorError.valid, false);
  assert.ok(mirrorError.issues.some((it) => it.code === 'STRICT_MIRROR_UNAVAILABLE' && it.factoryIndex === 0));
});

test('origin selection clears signals and suggests editable keys from the Edge label', () => {
  const start: StrictDraft = {
    enabled: true,
    productionUnit: 'units/h',
    powerUnit: 'kW',
    specificEnergyUnit: 'kWh/unit',
    factories: [
      { key: '', originId: '', productionRateSignalId: '', powerSignalId: '' },
      { key: '', originId: '', productionRateSignalId: '', powerSignalId: '' },
    ],
  };
  const afterA = withStrictOrigin(start, 0, ORIGIN_A, ORIGINS);
  assert.equal(afterA.factories[0].key, 'Line_North');
  assert.equal(afterA.factories[0].originId, ORIGIN_A);

  const withSignals: StrictDraft = {
    ...afterA,
    factories: afterA.factories.map((f, i) =>
      i === 0 ? { ...f, productionRateSignalId: A_RATE, powerSignalId: A_POWER } : f,
    ),
  };
  const afterB = withStrictOrigin(withSignals, 0, ORIGIN_B, ORIGINS);
  assert.equal(afterB.factories[0].key, 'Line_South');
  assert.equal(afterB.factories[0].productionRateSignalId, '');
  assert.equal(afterB.factories[0].powerSignalId, '');

  const customKey: StrictDraft = { ...withSignals, factories: withSignals.factories.map((f, i) => (i === 0 ? { ...f, key: 'my_line' } : f)) };
  const kept = withStrictOrigin(customKey, 0, ORIGIN_B, ORIGINS);
  assert.equal(kept.factories[0].key, 'my_line');
  assert.equal(suggestedFactoryKey('Line North', ['Line_North'], 1), 'Line_North_2');
});

test('factory output keys use the configured key verbatim without an implicit factory_ prefix', () => {
  const base: StrictSpec = {
    mode: 'multi_edge_summary',
    production_unit: 'units/h',
    power_unit: 'kW',
    specific_energy_unit: 'kWh/unit',
    factories: [
      { key: 'source_alpha', origin_installation_id: ORIGIN_A, production_rate_signal_id: A_RATE, power_signal_id: A_POWER },
      { key: 'source_beta', origin_installation_id: ORIGIN_B, production_rate_signal_id: B_RATE, power_signal_id: B_POWER },
    ],
  };
  assert.deepEqual(strictOutputKeys(base), [
    'source_alpha_production_rate',
    'source_alpha_power',
    'source_beta_production_rate',
    'source_beta_power',
    ...STRICT_FIXED_OUTPUT_KEYS,
  ]);
  const arbitrary: StrictSpec = {
    ...base,
    factories: [
      { ...base.factories[0], key: 'line_west' },
      { ...base.factories[1], key: 'line_east' },
    ],
  };
  assert.deepEqual(strictOutputKeys(arbitrary).slice(0, 4), [
    'line_west_production_rate',
    'line_west_power',
    'line_east_production_rate',
    'line_east_power',
  ]);
});

test('strict output fields follow user factory keys, map bound signals and preserve unrelated fields', () => {
  const draft = evaluateStrictDraft(validDraft(), context());
  const spec = draft.spec as StrictSpec;
  const custom = newField('existing_signal', { signalId: A_POWER });
  const root = { ...emptyRoot(), children: [custom] };

  const synced = syncStrictOutputFields(root, undefined, spec, null);
  assert.notEqual(synced, root);
  const fieldKeys = synced.children.filter((n) => n.type === 'field').map((n) => n.key);
  assert.equal(fieldKeys[0], 'existing_signal');
  assert.deepEqual(fieldKeys.slice(1), [
    'north_line_production_rate',
    'north_line_power',
    'south_line_production_rate',
    'south_line_power',
    ...STRICT_FIXED_OUTPUT_KEYS,
  ]);

  const byKey = new Map(synced.children.map((n) => [n.key, n]));
  const northRate = byKey.get('north_line_production_rate');
  assert.ok(northRate && northRate.type === 'field');
  assert.equal(northRate.mode, 'mapping');
  assert.equal(northRate.valueType, 'float');
  assert.equal(northRate.signalId, A_RATE);
  const southPower = byKey.get('south_line_power');
  assert.ok(southPower && southPower.type === 'field');
  assert.equal(southPower.signalId, B_POWER);

  const totalRate = byKey.get('total_production_rate');
  assert.ok(totalRate && totalRate.type === 'field');
  assert.equal(totalRate.mode, 'calculated');
  assert.equal(totalRate.exprText, `({{sig:${A_RATE}}}) + ({{sig:${B_RATE}}})`);
  const ratio = byKey.get('specific_energy_rate');
  assert.ok(ratio && ratio.type === 'field');
  assert.match(ratio.exprText, /\/ \(\(/);
  const sourceTs = byKey.get('source_timestamp');
  assert.ok(sourceTs && sourceTs.type === 'field');
  assert.match(sourceTs.exprText, /^latest_ts\(/);

  for (const node of synced.children) {
    if (node.type === 'field' && node.key !== 'existing_signal') {
      if (node.mode === 'mapping') assert.ok(node.signalId);
      else assert.ok(node.exprText.trim());
    }
  }

  // No-op when already in sync; legacy specs stay without strict config.
  assert.equal(syncStrictOutputFields(synced, spec, spec, null), synced);
  assert.equal(syncStrictOutputFields(synced, undefined, undefined, null), synced);
  const legacyApi = toApi(root);
  assert.equal('strict' in legacyApi, false);
  const api = toApi(synced, undefined, spec);
  assert.deepEqual(api.strict, spec);

  // Renaming a factory key replaces its per-factory output fields and keeps other fields.
  const renamed: StrictSpec = {
    ...spec,
    factories: [spec.factories[0], { ...spec.factories[1], key: 'south_line_b' }],
  };
  const resynced = syncStrictOutputFields(synced, spec, renamed, null);
  const renamedKeys = resynced.children.map((n) => n.key);
  assert.equal(renamedKeys.includes('south_line_production_rate'), false);
  assert.equal(renamedKeys.includes('south_line_power'), false);
  assert.equal(renamedKeys.includes('south_line_b_production_rate'), true);
  assert.equal(renamedKeys.includes('south_line_b_power'), true);
  assert.equal(renamedKeys.includes('existing_signal'), true);
  assert.equal(renamedKeys.includes('north_line_production_rate'), true);
});

test('strict output expressions use catalog signal references when available', () => {
  const catalog: Catalog = {
    resources: [{ id: 'res-a', parentId: null, type: 'station', name: 'Station A', code: 'A' }],
    signals: [
      {
        id: A_RATE,
        resourceId: 'res-a',
        key: 'rate',
        name: 'Rate',
        dataType: 'float64',
        unit: 'units/h',
        value: null,
        quality: null,
        receivedTime: null,
        sourceTime: null,
        protocol: '',
        connectionName: '',
        group: '',
        ref: '$station[Station A].rate',
      },
      {
        id: B_RATE,
        resourceId: 'res-a',
        key: 'rate_b',
        name: 'Rate B',
        dataType: 'float64',
        unit: 'units/h',
        value: null,
        quality: null,
        receivedTime: null,
        sourceTime: null,
        protocol: '',
        connectionName: '',
        group: '',
        ref: '$station[Station A].rate_b',
      },
    ],
    typeNames: {},
  };
  const index = indexCatalog(catalog);
  const draft = evaluateStrictDraft(validDraft(), context());
  const spec = draft.spec as StrictSpec;
  const synced = syncStrictOutputFields(emptyRoot(), undefined, spec, index);
  const totalRate = synced.children.find((n) => n.key === 'total_production_rate');
  assert.ok(totalRate && totalRate.type === 'field');
  const rateA = signalRef(index, A_RATE);
  const rateB = signalRef(index, B_RATE);
  assert.ok(rateA && rateB);
  assert.equal(totalRate.exprText, `(${rateA}) + (${rateB})`);
});

test('draftFromStrict round-trips saved strict config with arbitrary factory keys', () => {
  const spec: StrictSpec = {
    mode: 'multi_edge_summary',
    production_unit: 'units/h',
    power_unit: 'kW',
    specific_energy_unit: 'kWh/unit',
    factories: [
      { key: 'alpha', origin_installation_id: ORIGIN_A.toUpperCase(), production_rate_signal_id: A_RATE.toUpperCase(), power_signal_id: A_POWER },
      { key: 'beta', origin_installation_id: ORIGIN_B, production_rate_signal_id: B_RATE, power_signal_id: B_POWER },
    ],
  };
  const draft = draftFromStrict(spec);
  assert.equal(draft.enabled, true);
  assert.equal(draft.factories[0].originId, ORIGIN_A);
  assert.equal(draft.factories[0].productionRateSignalId, A_RATE);
  const result = evaluateStrictDraft(draft, context());
  assert.deepEqual(result.spec, {
    ...spec,
    factories: [
      { ...spec.factories[0], origin_installation_id: ORIGIN_A, production_rate_signal_id: A_RATE, power_signal_id: A_POWER },
      spec.factories[1],
    ],
  });
});

test('same-named power inputs show their asset paths and keep Center signal IDs', () => {
  const mirror = normalizeMirrorResponse({
    origin_installation_id: ORIGIN_A,
    resources: ['DV-407', 'PT-642'].map((code) => ({ center_id: code, name: code, code })),
    signals: ['DV-407', 'PT-642'].map((code, i) => ({
      center_id: i ? B_POWER : A_POWER, mapped_resource_id: code, status: 'ACTIVE',
      key: 'power', display_name: 'power', unit: 'kW',
    })),
  } as unknown as Parameters<typeof normalizeMirrorResponse>[0]);
  assert.deepEqual(mirror.signals.map(strictSignalLabel), ['DV-407 · power · kW · 55555555…', 'PT-642 · power · kW · 77777777…']);
  assert.equal(mirror.signals[0].id, A_POWER);
});

test('new strict drafts leave all units for the operator', () => {
  const draft = draftFromStrict();
  assert.deepEqual([draft.productionUnit, draft.powerUnit, draft.specificEnergyUnit], ['', '', '']);
});

for (const count of [2, 3, 5, 16]) {
  test(`strict summary round-trips ${count} origins including the final pair`, () => {
    const draft = validDraft();
    const ctx = context();
    const mirrors = { ...ctx.mirrors };
    ctx.originOptions = [...ctx.originOptions];
    for (let i = 2; i < count; i += 1) {
      const originId = randomUUID();
      const key = `source_${i}`;
      const productionRateSignalId = randomUUID();
      const powerSignalId = randomUUID();
      ctx.originOptions.push({ edgeId: randomUUID(), originInstallationId: originId, label: key, linkStatus: 'ONLINE' });
      mirrors[originId] = mirror(originId, key, [
        signal(productionRateSignalId, 'rate', draft.productionUnit),
        signal(powerSignalId, 'power', draft.powerUnit),
      ]);
      draft.factories.push({ key, originId, productionRateSignalId, powerSignalId });
    }
    ctx.mirrors = mirrors;
    const { valid, spec, issues } = evaluateStrictDraft(draft, ctx);
    assert.deepEqual(issues, []);
    assert.ok(valid && spec);
    assert.deepEqual(draftFromStrict(spec), draft);
    const root = syncStrictOutputFields(emptyRoot(), undefined, spec, null);
    assert.equal(syncStrictOutputFields(root, spec, spec, null), root);
    assert.equal(root.children.length, 2 * count + STRICT_FIXED_OUTPUT_KEYS.length);
    const wire = toApi(root, undefined, spec);
    assert.deepEqual(normalizeStrictSpec(wire.strict), spec);
    const expr = (key: string) => {
      const node = root.children.find(n => n.key === key);
      assert.ok(node?.type === 'field');
      return node.exprText;
    };
    for (const source of draft.factories) {
      assert.ok(expr('total_power').includes(source.powerSignalId));
      assert.ok(expr('total_production_rate').includes(source.productionRateSignalId));
      for (const key of ['specific_energy_rate', 'source_timestamp', 'coverage', 'status', 'reason']) {
        assert.ok(expr(key).includes(source.powerSignalId) && expr(key).includes(source.productionRateSignalId));
      }
    }
    assert.ok(expr('coverage').includes(`'/${count}'`));
    const changed = structuredClone(spec);
    changed.factories[count - 1].power_signal_id = randomUUID();
    assert.notEqual(specFingerprint(root, spec), specFingerprint(root, changed));
    const last = draft.factories[count - 1];
    delete mirrors[last.originId];
    const waiting = evaluateStrictDraft(draft, ctx);
    assert.ok(waiting.pending && !waiting.valid);
    last.originId = draft.factories[0].originId;
    assert.equal(evaluateStrictDraft(draft, ctx).spec, undefined);
    changed.factories[count - 1].power_signal_id = last.productionRateSignalId;
    assert.equal(normalizeStrictSpec(changed), undefined);
  });
}

test('adding and removing sources honors both limits and preserves surviving inputs', () => {
  let draft = validDraft();
  assert.equal(removeStrictOrigin(draft, 0), draft);
  draft = addStrictOrigin(draft);
  assert.equal(draft.factories.length, 3);
  assert.equal(evaluateStrictDraft(draft, context()).valid, false);
  assert.deepEqual(removeStrictOrigin(draft, 2), validDraft());
  for (let i = 3; i < 16; i++) draft = addStrictOrigin(draft);
  assert.equal(draft.factories.length, 16);
  assert.equal(addStrictOrigin(draft), draft);
  draft.factories.push(draft.factories[0]);
  const invalid = evaluateStrictDraft(draft, context());
  assert.ok(invalid.issues.some(i => i.code === 'STRICT_ORIGIN_LIMIT'));
  assert.equal(invalid.spec, undefined);
});

test('a timed out mirror read releases its slot and the same origin can be retried', async () => {
  let cancelled = false;
  await assert.rejects(readStrictCatalog(signal => new Promise((_resolve, reject) => {
    signal.addEventListener('abort', () => {
      cancelled = true;
      reject(signal.reason);
    }, { once: true });
  }), 10), /timed out.*retry/);
  assert.ok(cancelled);
  assert.equal(await readStrictCatalog(async () => MIRROR_A), MIRROR_A);
  await assert.rejects(readStrictCatalog(async () => { throw new Error('unavailable'); }), /unavailable/);
});
