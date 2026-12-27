import test from 'node:test';
import assert from 'node:assert/strict';
import {
  emptyRoot,
  normalizeStrictSpec,
  specFingerprint,
  strictFromApi,
  toApi,
} from '../src/pages/13_DataModels/spec';
import type { ApiSpec, StrictSpec } from '../src/pages/13_DataModels/types';

const ORIGIN_A = '11111111-1111-4111-8111-111111111111';
const ORIGIN_B = '22222222-2222-4222-8222-222222222222';
const SIG_A_RATE = '33333333-3333-4333-8333-333333333333';
const SIG_A_POWER = '44444444-4444-4444-8444-444444444444';
const SIG_B_RATE = '55555555-5555-4555-8555-555555555555';
const SIG_B_POWER = '66666666-6666-4666-8666-666666666666';

const STRICT: StrictSpec = {
  mode: 'multi_edge_summary',
  production_unit: 'units/h',
  power_unit: 'kW',
  specific_energy_unit: 'kWh/unit',
  factories: [
    {
      key: 'source_alpha',
      origin_installation_id: ORIGIN_A,
      production_rate_signal_id: SIG_A_RATE,
      power_signal_id: SIG_A_POWER,
    },
    {
      key: 'source_beta',
      origin_installation_id: ORIGIN_B,
      production_rate_signal_id: SIG_B_RATE,
      power_signal_id: SIG_B_POWER,
    },
  ],
};

test('legacy model spec stays byte-identical without strict config', () => {
  const spec = toApi(emptyRoot());
  assert.deepEqual(Object.keys(spec), ['version', 'root']);
  assert.equal('strict' in spec, false);
  assert.equal(specFingerprint(emptyRoot(), undefined), specFingerprint(emptyRoot()));
});

test('strict two-origin config carries through toApi and fingerprint', () => {
  const spec = toApi(emptyRoot(), undefined, STRICT);
  assert.deepEqual(spec.strict, STRICT);
  assert.equal(JSON.stringify(spec).includes('"strict"'), true);
  assert.notEqual(specFingerprint(emptyRoot(), STRICT), specFingerprint(emptyRoot()));

  const changed = {
    ...STRICT,
    factories: STRICT.factories.map((f, i) => (i === 1 ? { ...f, origin_installation_id: '77777777-7777-4777-8777-777777777777' } : f)),
  };
  assert.notEqual(specFingerprint(emptyRoot(), STRICT), specFingerprint(emptyRoot(), changed));
});

test('loaded strict config normalizes and invalid shapes are ignored', () => {
  const api: ApiSpec = {
    version: 2,
    root: { type: 'object', children: [] },
    strict: {
      ...STRICT,
      factories: STRICT.factories.map((f) => ({ ...f, origin_installation_id: f.origin_installation_id.toUpperCase() })),
    },
  };
  assert.deepEqual(strictFromApi(api), STRICT);

  // Duplicate origins, wrong factory count, duplicate signals, and invalid UUIDs are rejected.
  assert.equal(
    normalizeStrictSpec({
      ...STRICT,
      factories: STRICT.factories.map((f) => ({ ...f, origin_installation_id: ORIGIN_A })),
    }),
    undefined,
  );
  assert.equal(normalizeStrictSpec({ ...STRICT, factories: STRICT.factories.slice(0, 1) }), undefined);
  assert.equal(
    normalizeStrictSpec({
      ...STRICT,
      factories: [
        STRICT.factories[0],
        { ...STRICT.factories[1], power_signal_id: SIG_A_POWER },
      ],
    }),
    undefined,
  );
  assert.equal(
    normalizeStrictSpec({
      ...STRICT,
      factories: [{ ...STRICT.factories[0], origin_installation_id: 'local' }, STRICT.factories[1]],
    }),
    undefined,
  );
});
