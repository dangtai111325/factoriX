import assert from 'node:assert/strict';
import test from 'node:test';
import { missingWindow, timeCoverage, coverageFields, bindSource, displayedRange, displayUtc, emptyScope, mappingAdvice, makeBlock, missingEvidence, moveItem, scopeIsNarrower, templateSkeleton, utcRange, validateTemplate } from '../src/features/reports/reportModel';
import { blockLabels, methodLabels, metricLabel, qualityPolicyLabels, sourceLabels } from '../src/features/reports/reportLabels';
import type { ReportSource } from '../src/features/reports/reportTypes';

const source: ReportSource = { id: 'point', kind: 'signal', origin_id: 'origin', label: 'Power', path: '/power',
  data_type: 'float64', unit: 'kW', schema_revision: 2, history_modes: ['recorded'], expected_interval_ms: 1000,
  available_from: null, available_to: null, latest_only: false };
test('report skeletons have unique block identities and require real mappings', () => {
  const draft = templateSkeleton('energy');
  draft.name = 'Energy';
  assert.equal(new Set(draft.blocks.map(b => b.id)).size, draft.blocks.length);
  assert.ok(validateTemplate(draft));
  for (const block of draft.blocks) if ('bindings' in block) block.bindings = block.kind === 'kpi' && block.calculation === 'ratio' ? [{ ...bindSource(source), method: 'integral', interpolation: 'step' }, { ...bindSource(source), method: 'integral', interpolation: 'step' }] : [bindSource(source)];
  assert.equal(validateTemplate(draft), null);
  const kpi = draft.blocks.find(b => b.kind === 'kpi');
  if (kpi?.kind !== 'kpi') throw new Error('Missing KPI');
  kpi.calculation = 'ratio';
  assert.match(validateTemplate(draft) || '', /pair/);
  kpi.bindings.push(bindSource(source));
  assert.match(validateTemplate(draft) || '', /integral/);
  kpi.bindings = kpi.bindings.map(b => ({ ...b, method: 'integral' }));
  assert.match(validateTemplate(draft) || '', /interpolation/);
  kpi.bindings = kpi.bindings.map(b => ({ ...b, interpolation: 'linear' }));
  assert.equal(validateTemplate(draft), null);
});
test('report evidence defaults to unavailable and never turns a missing reset into a rollover', () => {
  const draft = templateSkeleton('blank');
  draft.name = 'Production';
  const block = makeBlock('kpi', 'Quantity');
  if (block.kind !== 'kpi') throw new Error('Missing KPI');
  draft.blocks.push(block);
  const binding = bindSource(source);
  block.bindings = [binding];
  binding.method = 'batch_sum';
  assert.match(validateTemplate(draft) || '', /Quantity.*batch IDs/);
  assert.equal(missingEvidence(binding, ['batch_id']), null);
  binding.method = 'counter_delta';
  binding.reset_policy = 'declared_reset';
  assert.match(validateTemplate(draft, 50, 100, ['batch_id']) || '', /reset markers/);
  assert.equal(validateTemplate(draft, 50, 100, ['reset_marker']), null);
  assert.equal(binding.reset_policy, 'declared_reset');
  binding.reset_policy = 'none';
  assert.equal(validateTemplate(draft), null);
  binding.reset_policy = 'declared_rollover';
  assert.match(validateTemplate(draft) || '', /rollover value/);
  binding.rollover_value = 1000;
  assert.equal(validateTemplate(draft), null);
  assert.doesNotMatch(mappingAdvice({ ...source, unit: 'kg' }, 'Production quantity')?.note || '', /Batch total/);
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


test('all six templates require explicit mappings and suggest only supported evidence', () => {
  for (const kind of ['production', 'energy', 'equipment_downtime', 'alarm_event', 'data_quality_connectivity', 'integration'] as const) {
    const draft = templateSkeleton(kind);
    draft.name = kind;
    assert.ok(draft.blocks.some(b => 'bindings' in b));
    assert.ok(validateTemplate(draft));
  }
  assert.equal(mappingAdvice(source, 'Energy consumption')?.method, 'integral');
  assert.equal(mappingAdvice(source, 'Power peak')?.method, 'max');
  assert.equal(mappingAdvice({ ...source, unit: 't/h' }, 'Production rate minimum')?.method, 'min');
  assert.equal(mappingAdvice({ ...source, unit: 'kWh' }, 'Energy consumption')?.method, 'counter_delta');
  assert.equal(mappingAdvice({ ...source, data_type: 'bool' }, 'Operating state duration')?.method, 'state_duration');
  assert.equal(mappingAdvice({ ...source, kind: 'alarm_journal' }, 'Alarm summary')?.method, 'alarm_summary');
  assert.equal(mappingAdvice(source, 'Data quality summary')?.method, 'quality_summary');
  assert.equal(mappingAdvice({ ...source, kind: 'operational_metric' }, 'Integration summary')?.method, 'metric_summary');
  assert.equal(mappingAdvice({ ...source, latest_only: true }, 'Energy consumption'), null);
  assert.equal(mappingAdvice({ ...source, unit: 'unknown' }, 'Energy consumption'), null);
});

test('preview min and max use only displayed numeric observations of one source and unit', () => {
  const row = { source_id: 'a', origin_id: 'o', unit: 'kW', metric: 'observation' };
  assert.equal(displayedRange([{ ...row, value: null }]), null);
  assert.equal(displayedRange([{ ...row, value: 0 }, { ...row, source_id: 'b', value: 4 }]), null);
  assert.deepEqual(displayedRange([{ ...row, value: 0 }, { ...row, value: 4 }]), { min: 0, max: 4, count: 2 });
  assert.equal(displayedRange([{ ...row, metric: 'integral', value: 9 }]), null);
});

test('fixed sources outside selected origins are rejected before preview', () => {
  const draft = templateSkeleton('production');
  draft.name = 'Production'; draft.scope.origin_ids = ['other'];
  for (const block of draft.blocks) if ('bindings' in block) block.bindings = [bindSource(source)];
  assert.match(validateTemplate(draft) || '', /outside/);
});


test('journal coverage does not present events as missing samples', () => {
  const coverage = { valid_sources: 1, required_sources: 1, valid_samples: 0, expected_samples: null,
    time_fraction: null, longest_gap_ms: null };
  assert.deepEqual(coverageFields(coverage, ['alarm_journal']), [['Valid sources', '1 / 1']]);
  assert.deepEqual(coverageFields({ ...coverage, required_sources: 0 }, []), []);
  const signal = Object.fromEntries(coverageFields(coverage, ['signal']));
  assert.equal(signal['Valid samples'], '0 / Unknown');
  assert.equal(signal['Time coverage'], 'Unknown');
  assert.equal(signal['Longest gap'], 'Unknown');
  const mixed = Object.fromEntries(coverageFields(coverage, ['signal', 'operational_metric']));
  assert.equal(mixed['Valid samples'], undefined);
  assert.equal(mixed['Measured minutes'], undefined);
  assert.equal(mixed['Time coverage'], 'Unknown');
  const metrics = Object.fromEntries(coverageFields({ ...coverage, valid_samples: 12, expected_samples: 15,
    time_fraction: 0.8, longest_gap_ms: 180000 }, ['operational_metric']));
  assert.equal(metrics['Measured minutes'], '12 / 15');
  assert.equal(metrics['Time coverage'], '80.0%');
  assert.equal(metrics['Longest gap'], '180000 ms');
});

test('report display labels preserve API method, source and user text', () => {
  const binding = bindSource({ ...source, kind: 'alarm_journal', label: 'My_ALARM_name' });
  assert.equal(methodLabels[binding.method], 'Alarm summary');
  assert.equal(sourceLabels[binding.kind], 'Alarm journal');
  assert.equal(blockLabels.alarm_table, 'Alarm table');
  assert.equal(qualityPolicyLabels[binding.quality_policy], 'Valid only');
  assert.equal(metricLabel('active_duration'), 'Active duration');
  assert.equal(metricLabel('mqtt.attempt.p95_upper_ms'), 'MQTT · Attempt · P95 upper bound');
  assert.equal(binding.method, 'alarm_summary');
  assert.equal(binding.kind, 'alarm_journal');
  assert.equal(binding.quality_policy, 'valid_only');
});


test('combined energy ratios accept complete pairs and reject duplicate sources', () => {
  const draft = templateSkeleton('blank');
  draft.name = 'Intensity';
  const block = makeBlock('kpi', 'Intensity');
  if (block.kind !== 'kpi') throw new Error('Missing KPI');
  block.calculation = 'ratio';
  draft.blocks = [block];
  block.bindings = ['powerA', 'rateA', 'powerB', 'rateB'].map(id => ({
    ...bindSource({ ...source, id, unit: id.startsWith('rate') ? 't/h' : 'kW' }),
    method: 'integral', interpolation: 'step',
  }));
  assert.equal(validateTemplate(draft), null);
  block.bindings[2] = block.bindings[0];
  assert.match(validateTemplate(draft) || '', /only once/);
  block.bindings.pop();
  assert.match(validateTemplate(draft) || '', /pair/);
});

test('rounding never upgrades partial report evidence to complete or no coverage', () => {
  assert.equal(timeCoverage(1), '100.0%');
  assert.equal(timeCoverage(0.99), '99.0%');
  assert.equal(timeCoverage(0.999999), '>99.9% and below 100%');
  assert.equal(timeCoverage(0.000001), '<0.1%');
  assert.equal(timeCoverage(0), '0.0%');
  assert.equal(timeCoverage(null), 'Unknown');
  assert.equal(timeCoverage(1.1), 'Unknown');
  assert.equal(missingWindow('2026-12-28T05:00:00+07:00', '2026-12-28T05:00:01+07:00'),
    '2026-12-27T22:00:00.000Z to 2026-12-27T22:00:01.000Z');
  assert.equal(missingWindow('invalid', 'invalid'), null);
  assert.equal(missingWindow(), null);
});
