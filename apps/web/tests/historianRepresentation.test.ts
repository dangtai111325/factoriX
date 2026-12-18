import test from 'node:test';
import assert from 'node:assert/strict';
import {
  historianEventQuery,
  historianFollowOn,
  historianQueryKey,
  historianStreamOn,
  type ViewState,
} from '../src/pages/historian/historianModel';

const SIGNAL = '11111111-1111-4111-8111-111111111111';
const MODEL = 'mod:22222222-2222-4222-8222-222222222222:total';
const TABLE = 'subtable:cement.state_samples:value';

function view(overrides: Partial<ViewState> = {}): ViewState {
  return {
    sources: [SIGNAL],
    mode: 'operational',
    range: { kind: 'preset', preset: '15m' },
    live: true,
    compare: '',
    layout: 'overlay',
    hidden: [],
    tab: 'trend',
    ...overrides,
  };
}

test('historian query key separates representation, sources, range and comparison only', () => {
  const base = historianQueryKey(view());
  assert.notEqual(base, historianQueryKey(view({ mode: 'recorded' })));
  assert.notEqual(base, historianQueryKey(view({ mode: 'reconstructed' })));
  assert.notEqual(base, historianQueryKey(view({ sources: [SIGNAL, MODEL] })));
  assert.notEqual(base, historianQueryKey(view({ range: { kind: 'preset', preset: '1h' } })));
  assert.notEqual(base, historianQueryKey(view({ range: { kind: 'abs', startMs: 1_000, endMs: 2_000 } })));
  assert.notEqual(base, historianQueryKey(view({ compare: '1d' })));
  assert.equal(base, historianQueryKey({ ...view(), layout: 'lanes', hidden: [SIGNAL], tab: 'records', live: false }));
});

test('live stream is Raw-only while Stored and Reconstructed follow use bounded refresh', () => {
  const raw = view();
  assert.equal(historianFollowOn(raw), true);
  assert.equal(historianStreamOn(raw), true);
  for (const mode of ['recorded', 'reconstructed'] as const) {
    const history = view({ mode });
    assert.equal(historianFollowOn(history), true);
    assert.equal(historianStreamOn(history), false);
  }
  assert.equal(historianStreamOn(view({ live: false })), false);
  assert.equal(historianFollowOn(view({ live: false })), false);
  assert.equal(historianStreamOn(view({ range: { kind: 'abs', startMs: 1, endMs: 2 } })), false);
  assert.equal(historianFollowOn(view({ range: { kind: 'abs', startMs: 1, endMs: 2 } })), false);
  assert.equal(historianStreamOn(view({ sources: [] })), false);
  assert.equal(historianFollowOn(view({ sources: [] })), false);
});

test('historian events are scoped by representation and fixed UTC window', () => {
  const startMs = Date.parse('2026-12-18T00:00:00.000Z');
  const endMs = Date.parse('2026-12-18T00:15:00.000Z');
  const raw = historianEventQuery('operational', [SIGNAL, MODEL, TABLE], startMs, endMs);
  assert.deepEqual(raw, {
    start: '2026-12-18T00:00:00.000Z',
    end: '2026-12-18T00:15:00.000Z',
    types: ['EPOCH_RESET', 'STORAGE_OPERATION', 'QUALITY_TRANSITION'],
    signal_ids: [SIGNAL],
    limit: 500,
  });
  for (const mode of ['recorded', 'reconstructed'] as const) {
    const history = historianEventQuery(mode, [SIGNAL, MODEL, TABLE], startMs, endMs);
    assert.deepEqual(history.types, ['EPOCH_RESET', 'STORAGE_OPERATION']);
    assert.deepEqual(history.signal_ids, []);
    assert.equal(history.start, raw.start);
    assert.equal(history.end, raw.end);
    assert.equal(history.limit, 500);
  }
  const nonSignalRaw = historianEventQuery('operational', [MODEL, TABLE], startMs, endMs);
  assert.deepEqual(nonSignalRaw.types, ['EPOCH_RESET', 'STORAGE_OPERATION']);
  assert.deepEqual(nonSignalRaw.signal_ids, []);
});
