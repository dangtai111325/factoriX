import assert from 'node:assert/strict';
import test from 'node:test';
import { bindSource, displayUtc, emptyScope, makeBlock, moveItem, scopeIsNarrower, templateSkeleton, utcRange, validateTemplate } from '../src/features/reports/reportModel';
import type { ReportSource } from '../src/features/reports/reportTypes';

const source: ReportSource = { id: 'point', kind: 'signal', origin_id: 'origin', label: 'Power', path: '/power',
  data_type: 'float64', unit: 'kW', schema_revision: 2, history_modes: ['recorded'], expected_interval_ms: 1000,
  available_from: null, available_to: null, latest_only: false };
test('report skeletons have unique block identities and require real mappings', () => {
  const draft = templateSkeleton('energy');
  draft.name = 'Energy';
  assert.equal(new Set(draft.blocks.map(b => b.id)).size, draft.blocks.length);
  assert.ok(validateTemplate(draft));
  for (const block of draft.blocks) if ('bindings' in block) block.bindings = [bindSource(source)];
  assert.equal(validateTemplate(draft), null);
  const kpi = draft.blocks.find(b => b.kind === 'kpi');
  if (kpi?.kind !== 'kpi') throw new Error('Missing KPI');
  kpi.calculation = 'ratio';
  assert.match(validateTemplate(draft) || '', /two/);
  kpi.bindings.push(bindSource(source));
  assert.match(validateTemplate(draft) || '', /integral/);
  kpi.bindings = kpi.bindings.map(b => ({ ...b, method: 'integral' }));
  assert.equal(validateTemplate(draft), null);
});
test('source binding preserves identity, history mode and unit', () => {
  const binding = bindSource(source);
  assert.equal(binding.source_id, source.id);
  assert.equal(binding.mode, 'recorded');
  assert.equal(binding.unit, 'kW');
  assert.equal(bindSource({ ...source, latest_only: true }).mode, null);
  assert.equal(bindSource({ ...source, kind: 'alarm_journal' }).method, 'alarm_summary');
  assert.equal(bindSource({ ...source, kind: 'operational_metric' }).method, 'metric_summary');
});
test('UTC ranges are bounded and ordered', () => {
  assert.equal(utcRange('2026-01-01T00:00', '2026-01-02T00:00', 'UTC', 1).to, '2026-01-02T00:00:00.000Z');
  assert.throws(() => utcRange('2026-01-02T00:00', '2026-01-01T00:00', 'UTC', 1));
  assert.throws(() => utcRange('2026-01-01T00:00', '2026-01-03T00:00', 'UTC', 1));
  assert.equal(displayUtc(null), '—');
});
test('block ordering preserves ordered ratio inputs', () => {
  assert.deepEqual(moveItem(['a', 'b', 'c'], 0, 2), ['b', 'c', 'a']);
  assert.deepEqual(moveItem(['a', 'b'], -1, 1), ['a', 'b']);
  assert.equal(makeBlock('table').kind, 'table');
});

test('temporary scope cannot remove or broaden saved restrictions', () => {
  const base = { ...emptyScope(), origin_ids: ['a', 'b'] };
  assert.equal(scopeIsNarrower(base, { ...base, origin_ids: ['a'] }), true);
  assert.equal(scopeIsNarrower(base, { ...base, origin_ids: [] }), false);
  assert.equal(scopeIsNarrower(base, { ...base, origin_ids: ['c'] }), false);
});
