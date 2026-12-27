import test from 'node:test';
import assert from 'node:assert/strict';
import { configureDisplay } from '../src/lib/displayFormat';
import { widgetNeedsHistory } from '../src/features/dashboard/registry';
import { calendarPeriods, periodKey, pivotPeriods } from '../src/features/dashboard/widgets/periods';
import type { HistoryPoint, SeriesData, WidgetTypeDef } from '../src/features/dashboard/types';

const base = Date.parse('2026-11-01T05:00:00Z');
const minute = 60000;
const range = { start: base, end: base + 120 * minute };
function reading(label: string, points: HistoryPoint[], unit = 'kW') {
  return {
    label, unit, value_kind: 'number', binding: {}, latest: { value: 999, state: 'good' },
    history: { status: 'OK', points },
  } as unknown as SeriesData;
}
const sample = (m: number, v: number): HistoryPoint => ({ t: base + m * minute, v, q: 'GOOD' });
const source = () => reading('Meter', [sample(0, 1), sample(1, 3), sample(2, 10), sample(61, 30)]);

test('Optional-history widgets request the reductions their charts need', () => {
  const def = (type: string) => ({ type, data: { max_bindings: 50, history: 'optional' } }) as WidgetTypeDef;
  assert.equal(widgetNeedsHistory(def('pivot_table'), { reducer: 'avg' }), true);
  for (const kind of ['sankey', 'treemap']) {
    assert.equal(widgetNeedsHistory(def(kind), { weight_mode: 'sum' }), true);
    assert.equal(widgetNeedsHistory(def(kind), { weight_mode: 'latest' }), false);
  }
  assert.equal(widgetNeedsHistory(def('radar'), { normalization: 'range' }), true);
  assert.equal(widgetNeedsHistory(def('radar'), { normalization: 'none', value_mode: 'latest' }), false);
});

test('Fall-back hours stay separate and the daily average weights each contributing sample', () => {
  try {
    configureDisplay({ timezone: 'America/New_York' });
    const common = { reducer: 'avg', layout: 'weeks', monday: true, days: 4, range } as const;
    const hours = calendarPeriods(source(), { ...common, grain: 'hour' });
    assert.deepEqual(hours.items.map(i => i.key), ['2026-11-01 01:00 UTC-04:00', '2026-11-01 01:00 UTC-05:00']);
    assert.deepEqual(hours.items.map(i => i.value), [[0, 1, 14 / 3], [0, 2, 30]]);
    const day = calendarPeriods(source(), { ...common, grain: 'day' });
    assert.deepEqual(day.items[0].value, [0, 6, 11]);
    assert.equal(day.items[0].n, 4);
    const month = calendarPeriods(source(), { ...common, layout: 'months', grain: 'day' });
    assert.deepEqual(month.items[0].value, [0, 0, 11]);
    const pivot = pivotPeriods([source()], 'hour', 'avg', 10, 'label_asc');
    assert.deepEqual(pivot.cols, hours.items.map(i => i.key));
    assert.equal(pivot.rows[0].rowTotal, 11);
    assert.equal(periodKey(base, 'week'), 'W 2026-10-26');
  } finally { configureDisplay(); }
});

test('Server buckets retain contributor counts and reject ambiguous period splits', () => {
  const a = sample(1, 2);
  a.bucket = { count: 3, first: 1, last: 3, min: 1, max: 3, firstTs: base, lastTs: base + minute };
  const b = sample(2, 10);
  const meter = reading('A', [a, b]);
  assert.equal(pivotPeriods([meter], 'none', 'avg', 10, 'label_asc').rows[0].rowTotal, 4);
  assert.equal(pivotPeriods([meter], 'none', 'count', 10, 'label_asc').rows[0].rowTotal, 4);
  a.bucket.lastTs = base + 65 * minute;
  const split = pivotPeriods([meter], 'hour', 'avg', 10, 'label_asc');
  assert.equal(split.cols.length, 0);
  assert.match(split.notes.join(' '), /boundary/);
});

test('Pivot sorts before slicing, never backfills latest, and retains engineering units', () => {
  const a = reading('A', [sample(1, 9)]), b = reading('B', [sample(1, 12)], 'V');
  const c = reading('C', []), d = reading('D', [sample(1, 3), sample(2, 5)]);
  assert.equal(pivotPeriods([c], 'none', 'avg', 3, 'label_asc').rows[0].rowTotal, null);
  assert.equal(pivotPeriods([a, d], 'none', 'avg', 3, 'label_asc').totals[0], 17 / 3);
  const limited = pivotPeriods([d, c, b, a], 'none', 'max', 2, 'value_desc');
  assert.deepEqual(limited.rows.map(r => r.label), ['B', 'A']);
  assert.equal(limited.mixed, true);
  assert.equal(limited.totals[0], null);
  assert.match(limited.notes.join(' '), /2 of 4/);
});
