import test from 'node:test';
import assert from 'node:assert/strict';
import {
  computeStats,
  missingHistoryMetric,
  normalizeSeries,
  historianEventQuery,
  historianRecordCount,
  historianSeriesLabel,
  historianFollowOn,
  historianLinkForSubtable,
  modeForSources,
  paramsFromState,
  stateFromParams,
  historianQueryKey,
  historianStreamOn,
  type ViewState,
} from '../src/pages/historian/historianModel';

test('gap coverage distinguishes short silences from gaps and unavailable history', () => {
  const series = normalizeSeries({
    series_key: 'flow', display_name: 'Flow', source_kind: 'signal', status: 'OK', fidelity: 'raw',
    points: [], total: 0, truncated: false, downsampled: false, coverage_notes: [],
    stats: { min: null, max: null, avg: null, last: null, last_ts: null, count: 0, total: 0,
      good_pct: null, gap_count: 1, gap_threshold_ms: 12000, coverage_pct: 0, max_silence_ms: 10000 },
  }, '#123456', 'Flow');
  const stats = (s: typeof series) => computeStats(s, 'operational', 0, 10000);
  assert.equal(stats(series).coveragePct, 0);
  assert.equal(stats({ ...series, fidelity: 'latest_only' }).gaps, null);
  assert.equal(stats({ ...series, truncated: true }).coveragePct, null);
  assert.equal(stats({ ...series, compare: true }).maxSilenceMs, null);
  assert.equal(stats({ ...series, downsampled: true }).maxSilenceMs, null);
  const raw = stats({ ...series, serverStats: { ...series.serverStats!, gap_count: 0, coverage_pct: 100, max_silence_ms: 7310 } });
  assert.deepEqual([raw.gaps, raw.coveragePct, raw.gapThresholdMs, raw.maxSilenceMs], [0, 100, 12000, 7310]);
});

const SIGNAL = '11111111-1111-4111-8111-111111111111';
const MODEL = 'mod:22222222-2222-4222-8222-222222222222:total';
const TABLE = 'subtable:samples.state_samples:value';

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
  assert.equal(historianStreamOn(view({ sources: [TABLE] })), false);
  assert.equal(historianStreamOn(view({ sources: [TABLE, SIGNAL] })), true);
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


test('storage deep links and older physical-only URLs open Stored and preserve the exact physical token', () => {
  const table = 'subtable:samples.unit_input_rate';
  const url = new URL(historianLinkForSubtable(table), 'http://localhost');
  assert.equal(url.searchParams.get('mode'), 'recorded');
  assert.equal(url.searchParams.get('sources'), table);
  assert.equal(stateFromParams(url.searchParams).mode, 'recorded');
  const legacy = stateFromParams(new URLSearchParams({ sources: table, range: '24h' }));
  assert.deepEqual(legacy.sources, [table]);
  assert.equal(legacy.mode, 'recorded');
  assert.equal(paramsFromState(legacy).get('mode'), 'recorded');
  const column = stateFromParams(new URL(historianLinkForSubtable(TABLE), 'http://localhost').searchParams);
  assert.deepEqual(column.sources, [TABLE]);
  assert.equal(column.mode, 'recorded');
  const oldRawLink = stateFromParams(new URLSearchParams({ source_id: 'samples.state_samples:value', kind: 'subtable', mode: 'operational' }));
  assert.equal(oldRawLink.mode, 'recorded');
  assert.deepEqual(oldRawLink.sources, [TABLE]);
  const bareLink = stateFromParams(new URLSearchParams({ sources: 'samples.state_samples:value' }));
  assert.deepEqual(bareLink.sources, [TABLE]);
  assert.equal(bareLink.mode, 'recorded');
});

test('mixed series preserve explicitly selected modes and never rewrite tokens', () => {
  const sources = [SIGNAL, TABLE, MODEL];
  for (const mode of ['operational', 'recorded', 'reconstructed'] as const) {
    const selected = stateFromParams(new URLSearchParams({ sources: sources.join(','), mode }));
    assert.equal(selected.mode, mode);
    assert.equal(modeForSources(sources, mode), mode);
    assert.deepEqual(selected.sources, sources);
    assert.equal(paramsFromState(selected).get('mode'), mode);
  }
  assert.equal(modeForSources([TABLE], 'reconstructed'), 'recorded');
  assert.equal(modeForSources([SIGNAL], 'reconstructed'), 'reconstructed');
});

test('Historian live and selected labels identify the same source during and after loading', () => {
  const local = { label: 'UNIT-MAIN · input_rate' };
  assert.equal(historianSeriesLabel(local), local.label);
  assert.equal(historianSeriesLabel(local, 'Edge Alpha'), `Edge Alpha · ${local.label}`);
  const mirror = { ...local, provenance: { origin_label: 'Edge Beta' } };
  const expected = `Edge Beta · ${local.label}`;
  assert.equal(historianSeriesLabel(mirror, 'Edge Alpha'), expected);
  assert.equal(historianSeriesLabel({ ...mirror, label: expected }), expected);
  assert.equal(historianSeriesLabel({ label: 'flow', resourceName: 'UNIT-MAIN' }), 'UNIT-MAIN / flow');
});

test('Records counts displayed buckets and raw points separately from the number of stored readings', () => {
  const series = [{ total: 7200, points: Array(1440) }, { total: 3, points: Array(3) }];
  assert.equal(historianRecordCount(series), 1443);
  assert.equal(historianRecordCount([]), 0);
});

test('bucket endpoints survive normalization, zeroes and zoom without displaying a mean as Last', () => {
  const iso = (ms: number) => new Date(ms).toISOString();
  const bucket = (t: number, value: number, first: number, last: number) => ({
    ts: iso(t), value, count: 2, quality: null, record_kind: 'AGGREGATE', first, last, last_ts: iso(t + 500),
  });
  const series = normalizeSeries({
    series_key: 'flow', display_name: 'Flow', source_kind: 'signal', status: 'OK', fidelity: 'operational_full',
    points: [bucket(0, 50, 10, 90), bucket(1000, 2, 4, 0)],
    total: 4, downsampled: true, bucket_ms: 1000, truncated: false, coverage_notes: [],
    stats: { min: 0, max: 90, avg: 26, last: 0, last_ts: iso(1500), count: 4, total: 4, good_pct: null },
  }, '#123456', 'Flow');
  const stats = computeStats(series, 'operational', 0, 1000);
  assert.deepEqual([stats.first, stats.avg, stats.last, stats.lastTs], [10, 50, 90, 500]);
  assert.equal(series.points[0].v, 50);
  assert.equal(missingHistoryMetric(series, stats, 'quality'), 'Aggregated');
  assert.equal(missingHistoryMetric({ ...series, truncated: true }, stats, 'time'), 'Partial results');
  assert.equal(computeStats(series, 'operational', 0, 400).last, null);
  assert.equal(computeStats(series, 'operational', 2000, 3000).count, 0);
  assert.equal(computeStats(series, 'operational', 0, 2000).last, 0);
  const legacy = { ...series, points: [{ ...series.points[0], last: undefined, lastTs: null }] };
  assert.equal(computeStats(legacy, 'operational', 0, 2000).last, null);
  assert.equal(computeStats(legacy, 'operational', 0, 2000).lastTs, null);
});

test('model snapshots distinguish unknown quality, GOOD numeric counts and actual read mode', () => {
  const s = normalizeSeries({
    series_key: MODEL, display_name: 'Load', source_kind: 'model_field', status: 'OK', fidelity: 'model_snapshots',
    requested_mode: 'operational', effective_mode: 'operational', total: 4, truncated: false, downsampled: false, coverage_notes: [],
    points: [0, 10, 40, 100].map((value, i) => ({ ts: new Date(i * 1000).toISOString(), value,
      record_kind: 'MODEL_SAMPLE', quality: ['GOOD', 'GOOD', null, 'BAD'][i] })),
    stats: { min: 0, max: 100, avg: 37.5, last: 100, last_ts: null, count: 4, total: 4, good_pct: null },
  }, '#123456', 'Load');
  const result = computeStats(s, 'operational', 0, 4000);
  assert.equal(result.avg, 37.5);
  assert.equal(result.verifiedCount, 2);
  assert.equal(result.verifiedAvg, 5);
  assert.equal(result.qualityRows, 3);
  assert.equal(result.goodPct, (2 / 3) * 100);
  const zoom = computeStats({ ...s, serverStats: { ...s.serverStats!, good_pct: 100 } }, 'operational', 2000, 3000);
  assert.equal(zoom.goodPct, null);
  assert.equal(missingHistoryMetric(s, zoom, 'quality'), 'No quality data');
  assert.match(s.notes.join(' '), /Dashed/);
  assert.equal(s.effectiveMode, 'operational');
  assert.equal(computeStats(s, 'operational', 2000, 3000).verifiedAvg, null);
});

test('unsafe integer text remains exact in Records and cannot be charted or averaged as a nearby value', () => {
  const values = [9007199254740991, '9007199254740992', '9007199254740993'];
  for (const integer_precision_limited of [true, undefined]) {
    const s = normalizeSeries({
      series_key: SIGNAL, display_name: 'Counter', source_kind: 'signal', status: 'OK', fidelity: 'operational_full',
      value_type: 'int64', integer_precision_limited, total: 3, truncated: false, downsampled: false, coverage_notes: [],
      points: values.map((value, i) => ({ ts: new Date(i * 1000).toISOString(), value, record_kind: 'RAW_OPERATIONAL', quality: 'GOOD' })),
      stats: { min: values[0], max: values[2], avg: values[1], last: values[2], last_ts: null, count: 3, total: 3, good_pct: 100 },
    }, '#123456', 'Counter');
    assert.deepEqual(s.points.map((p) => p.raw), values);
    assert.deepEqual(s.points.map((p) => p.v), [null, null, null]);
    const stats = computeStats(s, 'operational', 0, 3000);
    assert.equal(stats.last, '9007199254740993');
    assert.equal(stats.avg, null);
    assert.equal(stats.verifiedAvg, null);
    assert.match(s.notes.join(' '), /large integers/);
  }
});
