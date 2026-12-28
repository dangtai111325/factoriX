import test from 'node:test';
import assert from 'node:assert/strict';
import type { HistoryData } from '../src/features/dashboard/types';
import { observedActivity } from '../src/features/dashboard/widgets/activity';

const range = { start: 0, end: 1000 };
function raw(values: Array<[number, unknown, string?]>): HistoryData {
  return {
    status: 'OK', points: values.map(([t, v, q]) => ({ t, v, q: q ?? 'GOOD' })),
    downsampled: false, truncated: false, bucket_ms: null, next_cursor: null, notes: [], fidelity: 'recorded',
  };
}
const good = (start: number, end: number) => ({ start, end, quality: 'GOOD' });
const spans = (history: HistoryData) => observedActivity(history, range).observations.map(o => [o.start, o.end, o.value]);

test('half-open history excludes the boundary and never holds the last sample to the end', () => {
  const history = raw([[-1, 7], [0, 0], [200, 0], [450, 1], [999, 1], [1000, 2]]);
  history.qualitySegments = [good(-1, 1001)];
  assert.deepEqual(spans(history), [[0, 450, 0], [450, 999, 1]]);
  assert.deepEqual(spans(raw([[995, true]])), [[995, 995, true]]);
});

test('sparse change events require supporting quality intervals for an elapsed duration', () => {
  const sparse = raw([[10, true], [950, false]]);
  assert.deepEqual(spans(sparse), [[10, 10, true], [950, 950, false]]);
  sparse.qualitySegments = [good(10, 1000)];
  assert.deepEqual(spans(sparse), [[10, 950, true], [950, 950, false]]);
  sparse.qualitySegments = [good(10, 30), { start: 30, end: 950, quality: 'STALE' }, good(950, 1000)];
  assert.deepEqual(spans(sparse), [[10, 10, true], [950, 950, false]]);
  assert.deepEqual(observedActivity(sparse, { start: 50, end: 70 }).unavailable,
    [{ start: 50, end: 70, quality: 'STALE' }]);
});

test('BAD observations, nulls, conflicting server quality and cadence gaps break state runs', () => {
  const samples = raw([[10, true], [20, false, 'BAD'], [30, true], [40, null], [50, true], [60, true], [800, true], [810, false]]);
  assert.deepEqual(spans(samples), [[10, 10, true], [30, 30, true], [50, 60, true], [800, 810, true], [810, 810, false]]);
  assert.equal(observedActivity(samples, range).excluded, 2);
  assert.equal(observedActivity(samples, range).gaps, 1);
  samples.qualitySegments = [good(10, 50), { start: 50, end: 60, quality: 'BAD' }, good(60, 900)];
  assert.deepEqual(spans(samples), [[10, 10, true], [30, 30, true], [60, 60, true], [800, 810, true], [810, 810, false]]);
});

test('reject duplicate or unordered timestamps, corrupt quality spans and incomplete history', () => {
  const history = raw([[10, 'Open'], [20, 'Closed']]);
  for (const invalid of [
    raw([[1, true], [1, false]]), raw([[5, 4], [3, 2]]),
    { ...history, qualitySegments: [good(1, 9), good(2, 8)] },
    { ...history, qualitySegments: [good(NaN, 10)] }, { ...history, status: 'PARTIAL' },
    { ...history, downsampled: true }, { ...history, truncated: true }, { ...history, next_cursor: 'next' },
  ]) {
    assert.ok(observedActivity(invalid, range).issue);
    assert.deepEqual(spans(invalid), []);
  }
});
