import { validateAggregate } from '../src/features/integrations/explorerHistory';
import assert from 'node:assert/strict';
import test from 'node:test';
import { historyModes, inputUtc, validateHistory } from '../src/features/integrations/explorerHistory';

const id = '12345678-1234-1234-1234-123456789abc';
const from = '2026-12-26T01:00';
const to = '2026-12-26T02:00';
const series = JSON.stringify([{ point_id: id, mode: 'operational' }]);

test('history inputs are explicitly UTC and only supported modes are offered', () => {
  assert.equal(inputUtc(from), '2026-12-26T01:00:00.000Z');
  assert.throws(() => inputUtc('2026-02-31T01:00'));
  assert.deepEqual(historyModes(['reconstructed', 'recorded']), ['recorded']);
  assert.deepEqual(historyModes(undefined), []);
  assert.deepEqual(validateHistory(from, to, series, '100'), {
    from: '2026-12-26T01:00:00.000Z', to: '2026-12-26T02:00:00.000Z',
    series: [{ point_id: id, mode: 'operational' }], limit: 100,
  });
});

test('history rejects invalid windows, duplicate series and excessive sample budgets', () => {
  assert.throws(() => validateHistory(to, from, series, '100'));
  assert.throws(() => validateHistory(from, '2027-01-27T02:00', series, '100'));
  assert.throws(() => validateHistory(from, to, series, '1001'));
  assert.throws(() => validateHistory(from, to, JSON.stringify([
    { point_id: id, mode: 'operational' }, { point_id: id, mode: 'operational' },
  ]), '100'));
  assert.throws(() => validateHistory(from, to, JSON.stringify(
    Array.from({ length: 6 }, (_, i) => ({ point_id: id.slice(0, -1) + i, mode: 'recorded' })),
  ), '1000'));
  assert.throws(() => validateHistory(from, to, '[{"point_id":"not-a-uuid","mode":"recorded"}]', '1'));
  assert.throws(() => validateHistory(from, to, '[{"point_id":"' + id + '","mode":"reconstructed"}]', '1'));
});

test('aggregate requests require complete windows and bounded buckets', () => {
  const series = JSON.stringify([{ point_id: '11111111-1111-1111-1111-111111111111', mode: 'snapshot' }]);
  const from = '2026-12-01T00:00', to = '2026-12-01T01:00';
  assert.equal(validateAggregate(from, to, series, '100', 'avg', '60000').bucket_ms, 60000);
  assert.throws(() => validateAggregate(from, to, series, '100', 'avg', '999'));
  assert.throws(() => validateAggregate(from, to, series, '100', 'median', '60000'));
  const cursor = JSON.stringify([{ point_id: '11111111-1111-1111-1111-111111111111', mode: 'snapshot', cursor: 'opaque' }]);
  assert.throws(() => validateAggregate(from, to, cursor, '100', 'avg', '60000'));
});
