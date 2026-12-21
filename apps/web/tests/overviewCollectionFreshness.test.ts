import test from 'node:test';
import assert from 'node:assert/strict';
import { signalFreshnessNotice } from '../src/pages/01_Overview/collectionFreshness';
import { summarizeQualities, type QualitySummary } from '../src/pages/01_Overview/signalSummary';

function summary(overrides: Partial<QualitySummary> = {}): QualitySummary {
  return { total: 450, active: 450, good: 450, stale: 0, delayed: 0, nodata: 0,
    bad: 0, uncertain: 0, paused: 0, disabled: 0, noConnection: 0, ...overrides };
}

test('online connections do not make 450 stale signals look normal', () => {
  const status = signalFreshnessNotice(summary({ good: 0, stale: 450 }), true);
  assert.equal(status?.label, 'Data stale');
  assert.equal(status?.tone, 'warning');
  assert.match(status?.hint ?? '', /connections are online.*450 stale/);
});

test('mixed stale, delayed and absent values remain visible', () => {
  const status = signalFreshnessNotice(summary({ good: 300, stale: 100, delayed: 7, nodata: 50 }), true);
  assert.match(status?.hint ?? '', /100 stale.*7 delayed.*50 without data/);
  assert.equal(signalFreshnessNotice(summary({ delayed: 7 }), true)?.label, 'Data delayed');
  assert.equal(signalFreshnessNotice(summary({ good: 0, nodata: 450 }), true)?.label, 'Waiting for signal data');
});

test('normal current signals and inactive signals are distinct from unknown values', () => {
  assert.equal(signalFreshnessNotice(summary(), true), null);
  assert.equal(signalFreshnessNotice(summary(), false)?.label, 'Checking signal freshness');
  assert.equal(signalFreshnessNotice(summary({ active: 0, good: 0, paused: 300, disabled: 150 }), true)?.label, 'No active signals');
  assert.equal(signalFreshnessNotice(summary({ good: 0, noConnection: 450 }), true)?.label, 'Signal freshness unknown');
});

test('installation freshness includes signals outside the selected plant', () => {
  const selectedPlant = [{ quality: 'GOOD', freshness: 'FRESH' }];
  const otherPlant = [{ quality: 'STALE', freshness: 'STALE' }];
  assert.equal(signalFreshnessNotice(summarizeQualities(selectedPlant), true), null);
  const installation = summarizeQualities([...selectedPlant, ...otherPlant]);
  assert.equal(installation.active, 2);
  assert.equal(signalFreshnessNotice(installation, true)?.label, 'Data stale');
});
