import test from 'node:test';
import assert from 'node:assert/strict';
import { parseEdgeList } from '../src/features/dashboard/numericEdges';
import type { HistoryData } from '../src/features/dashboard/types';
import { polarDistribution, polarStart } from '../src/features/dashboard/widgets/polarDistribution';

const history = (values: number[]): HistoryData => ({
  status: 'OK', points: values.map((v, t) => ({ t, q: 'GOOD', v })),
  downsampled: false, truncated: false, fidelity: 'recorded', notes: [], bucket_ms: null, next_cursor: null,
});
const settings = { sectors: 4, radians: false, tolerance: 0, edges: [0, 5, 10], percent: true };

test('magnitude edges cover zero, exact thresholds and overflow, normalize over valid pairs only', () => {
  const result = polarDistribution(history([0, 90, 180, 270, 359, 0]), history([1, 5, 10, 9, 7, -1]), settings);
  assert.equal(result.error, null);
  assert.equal(result.used, 5);
  assert.equal(result.negative, 1);
  assert.equal(result.means[0], 4);
  assert.equal(result.peak[0], 7);
  assert.deepEqual(result.bands.map(b => b.values), [[20, 0, 0, 0], [20, 20, 0, 20], [0, 0, 20, 0]]);
  const total = result.bands.flatMap(b => b.values).reduce((n, v) => n + v, 0);
  assert.equal(total, 100);
});

test('sector centres align to each compass origin and direction, including radians and negative angles', () => {
  assert.equal(polarStart(4, true, true) - 45, 90);
  assert.equal(polarStart(4, false, false) + 45, 0);
  const angle = history([0, -Math.PI / 2, Math.PI / 4, -Math.PI / 4, Math.PI * 2]);
  const result = polarDistribution(angle, history([0, 2, 4, 5, 7]), { ...settings, radians: true, edges: [2, 5], percent: false });
  assert.equal(result.error, null);
  assert.deepEqual(result.bands.map(b => b.values), [[1, 0, 0, 0], [0, 1, 0, 1], [2, 0, 0, 0]]);
});

test('polar distribution refuses incomplete samples and accounts for invalid or unmatched inputs', () => {
  const x = history([0, 45, 90, 95]), y = history([4, 1, 5]);
  x.points[0].q = 'BAD';
  y.points[1].v = null;
  const result = polarDistribution(x, y, { ...settings, edges: [] });
  assert.equal(result.error, null);
  assert.equal(result.rejected, 1);
  assert.equal(result.unmatched, 3);
  assert.equal(result.used, 1);
  assert.equal(result.bands.length, 1);
  for (const patch of [{ downsampled: true }, { status: 'PARTIAL' }, { truncated: true }, { next_cursor: 'more' }]) {
    assert.ok(polarDistribution({ ...x, ...patch }, y, settings).error);
  }
  x.points[1].t = 0;
  assert.match(polarDistribution(x, y, settings).error!, /distinct/);
});

test('edge editors never discard a malformed part or save silently reordered bins', () => {
  assert.deepEqual(parseEdgeList(' 0, 2.5, 1e1 ', true).values, [0, 2.5, 10]);
  assert.deepEqual(parseEdgeList(' ', true).values, []);
  assert.deepEqual(parseEdgeList('-1, 0, 1', false).values, [-1, 0, 1]);
  assert.equal(parseEdgeList('1, 2', false).values, null);
  for (const text of ['0, 1oops, 2', '1,,3', '1, -5', '-1, 0', '1, 1', '1, 0x10', '1, 1e999', '0', '0,1,']) {
    assert.equal(parseEdgeList(text, true).values, null);
  }
  assert.equal(parseEdgeList(Array.from({ length: 102 }, (_, i) => i).join(','), true).values, null);
});
