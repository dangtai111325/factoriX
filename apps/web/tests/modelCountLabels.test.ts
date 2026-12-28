import test from 'node:test';
import assert from 'node:assert/strict';
import { countLabel, qualityHeadline } from '../src/pages/13_DataModels/ui';

test('Data Model counts retain zero, singular and plural values in labels', () => {
  assert.equal(countLabel(0, 'field'), '0 fields');
  assert.equal(countLabel(1, 'signal'), '1 signal');
  assert.equal(countLabel(12, 'unmatched input'), '12 unmatched inputs');
  assert.equal(countLabel(1, 'copy', 'copies'), '1 copy');
  assert.equal(countLabel(2, 'copy', 'copies'), '2 copies');
});

test('quality labels count only missing or paused fields and preserve other affected counts', () => {
  const base = { affectedFields: 3, staleSources: [], pausedSources: [] };
  const missing = qualityHeadline({ ...base, status: 'missing', counts: { missing: 1 } });
  assert.equal(missing?.text, '1 field with missing data points');
  const several = qualityHeadline({ ...base, status: 'missing', counts: {} });
  assert.equal(several?.text, '3 fields with missing data points');
  const paused = qualityHeadline({ ...base, status: 'paused', counts: { paused: 2 }, pausedSources: ['Source'] });
  assert.equal(paused?.text, '1 source paused · 2 fields paused · 1 other field affected');
});
