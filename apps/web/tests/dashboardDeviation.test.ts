import test from 'node:test';
import assert from 'node:assert/strict';
import type { HistoryData, SeriesData } from '../src/features/dashboard/types';
import { deviationTrace, deviationReadings } from '../src/features/dashboard/widgets/deviation';

function series(values: Array<number | null>, options: Partial<HistoryData> = {}): SeriesData {
  return {
    value_kind: 'number', unit: 'kW',
    history: {
      status: 'OK', downsampled: false, truncated: false, bucket_ms: null, next_cursor: null,
      notes: [], fidelity: 'raw', points: values.map((v, i) => ({ t: i * 10, v, q: 'GOOD' })),
      ...options,
    },
  } as SeriesData;
}
const options = { mode: 'percent' as const, tolerance: 0, constant: 1, start: 0, end: 100 };

test('a BAD value of 6 paired with 2 is a gap, never a reported 200 percent', () => {
  const actual = series([2, 1, 6, 8]);
  actual.history!.points[2].q = 'BAD';
  const result = deviationTrace(actual, series([1, 0, 2, 3]), options);
  assert.equal(result.error, null);
  assert.deepEqual(result.data, [[0, 100], [10, null], [20, null], [30, (5 / 3) * 100]]);
  assert.equal(result.valid, 2);
  assert.equal(result.details[1], null);
  assert.equal(result.details[2], null);
  assert.deepEqual(result.details[3], { actual: 8, reference: 3, referenceTime: 30 });
  assert.ok(result.notes.some(n => n.includes('Zero reference')));
  assert.ok(result.notes.some(n => n.includes('Unverified')));
});

test('time matching consumes an invalid closest reading instead of substituting a healthy neighbour', () => {
  for (const q of ['BAD', 'UNCERTAIN', 'STALE', null]) {
    const ref = series([1, 2, 3]);
    ref.history!.points[1].q = q;
    const actual = series([6, 8]);
    actual.history!.points.forEach(p => { p.t += 10; });
    const result = deviationTrace(actual, ref, { ...options, tolerance: 12 });
    assert.equal(result.error, null);
    assert.equal(result.data[0][1], null);
    assert.equal(result.valid, 1);
    assert.equal(result.details[1]?.referenceTime, 20);
  }
  const missing = deviationTrace(series([6]), series([null, 2]), { ...options, tolerance: 12 });
  assert.ok(missing.error);
  const aligned = series([2]);
  aligned.history!.points[0].t = 4;
  const allowed = deviationTrace(series([6]), aligned, { ...options, tolerance: 4 });
  assert.equal(allowed.error, null);
  assert.equal(allowed.details[0]?.referenceTime, 4);
  assert.ok(deviationTrace(series([6]), aligned, { ...options, tolerance: 3 }).error);
});

test('zero is valid for signed differences only and tiny finite denominators remain meaningful', () => {
  const actual = series([6]);
  for (const mode of ['percent', 'ratio'] as const) {
    assert.match(deviationTrace(actual, undefined, { ...options, mode, constant: 0 }).error!, /nonzero/);
    assert.match(deviationTrace(actual, series([0]), { ...options, mode }).error!, /Zero reference/);
  }
  const signed = deviationTrace(actual, undefined, { ...options, mode: 'absolute', constant: 0 });
  assert.equal(signed.error, null);
  assert.deepEqual(signed.data, [[0, 6]]);
  assert.equal(signed.details[0]?.referenceTime, null);
  const negatives = deviationTrace(series([-1]), series([-2]), options);
  assert.equal(negatives.error, null);
  assert.deepEqual(negatives.data, [[0, 50]]);
  const small = deviationTrace(series([2e-12]), series([1e-12]), { ...options, mode: 'ratio' });
  assert.equal(small.error, null);
  assert.deepEqual(small.data, [[0, 2]]);
  assert.ok(deviationTrace(actual, undefined, { ...options, constant: Number.MIN_VALUE }).error);
  assert.ok(deviationTrace(actual, undefined, { ...options, constant: null }).error);
});

test('unreadable, ambiguous, aggregated and incompatible reference sources never fall back to a constant', () => {
  const actual = series([3, 4]);
  const duplicate = series([1, 1]);
  duplicate.history!.points[1].t = 0;
  for (const ref of [
    duplicate, series([2], { truncated: true }), series([2], { downsampled: true }),
    series([2], { next_cursor: 'more' }), series([2], { status: 'PARTIAL' }),
    { ...series([2]), history: null }, { ...series([2]), unit: 'W' },
    { ...series([2]), value_kind: 'string' as const },
  ]) assert.ok(deviationTrace(actual, ref, options).error);
  assert.ok(deviationTrace(series([3], { status: 'ERROR' }), series([2]), options).error);
});

test('quality gaps, discontinuous references and the half-open time range break the line', () => {
  const x = series([1, 2, 3, 4], { qualitySegments: [{ start: 4, end: 9, quality: 'STALE' }] });
  const result = deviationTrace(x, undefined, { ...options, start: 0, end: 30 });
  assert.equal(result.error, null);
  assert.deepEqual(result.data, [[0, 0], [5, null], [10, 100], [20, 200]]);
  assert.equal(result.details[1], null);
  const y = series([1, 2, 3]);
  const missing = series([3, 6]);
  missing.history!.points[1].t = 20;
  const gap = deviationTrace(missing, y, options);
  assert.equal(gap.error, null);
  assert.deepEqual(gap.data, [[0, 200], [10, null], [20, 100]]);
  const stale = series([2], { qualitySegments: [{ start: 0, end: 1, quality: 'BAD' }] });
  assert.ok(deviationTrace(series([6]), stale, options).error);
});

test('show inputs toggles the tooltip, including exact reference time or a constant label', () => {
  const detail = { actual: 2, reference: 1, referenceTime: 0 };
  const fmt = (n: number) => n + ' kW';
  const time = (t: number) => 't=' + t;
  assert.deepEqual(deviationReadings(detail, false, fmt, time), []);
  assert.deepEqual(deviationReadings(detail, true, fmt, time), ['Actual 2 kW', 'Reference 1 kW · t=0']);
  assert.deepEqual(deviationReadings({ ...detail, referenceTime: null }, true, fmt, time), ['Actual 2 kW', 'Reference 1 kW (constant)']);
});
