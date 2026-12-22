import test from 'node:test';
import assert from 'node:assert/strict';
import { formatGoodQualityPercent } from '../src/lib/format';
import { signalFreshnessNotice, summarizeSignalFreshness } from '../src/pages/01_Overview/collectionFreshness';

function notice(signals: Array<{ quality: string; freshness?: string }>, ready = true) {
  return signalFreshnessNotice(summarizeSignalFreshness(signals), ready);
}

test('online connections do not make 450 stale signals look normal', () => {
  const status = notice(Array.from({ length: 450 }, () => ({ quality: 'STALE', freshness: 'STALE' })));
  assert.equal(status?.label, 'Data stale');
  assert.equal(status?.tone, 'warning');
  assert.match(status?.hint ?? '', /connections are online.*450 stale/);
});

test('mixed stale, delayed and absent values remain visible independently of quality', () => {
  const status = notice([
    { quality: 'BAD', freshness: 'STALE' }, { quality: 'UNCERTAIN', freshness: 'DELAYED' },
    { quality: 'NO_DATA', freshness: 'NO_DATA' }, { quality: 'GOOD', freshness: 'FRESH' },
  ]);
  assert.match(status?.hint ?? '', /1 stale.*1 delayed.*1 without data/);
  assert.equal(notice([{ quality: 'GOOD', freshness: 'DELAYED' }])?.label, 'Data delayed');
  assert.equal(notice([{ quality: 'NO_DATA' }])?.label, 'Waiting for signal data');
});

test('normal current signals and inactive signals are distinct from unknown values', () => {
  const fresh = [{ quality: 'GOOD', freshness: 'FRESH' }];
  assert.equal(notice(fresh), null);
  assert.equal(notice(fresh, false)?.label, 'Checking signal freshness');
  assert.equal(notice([{ quality: 'DISABLED' }, { quality: 'PAUSED' }])?.label, 'No active signals');
  assert.equal(notice([{ quality: 'NO_CONNECTION' }])?.label, 'Signal freshness unknown');
  assert.equal(notice([{ quality: 'UNCERTAIN', freshness: 'UNKNOWN' }])?.label, 'Signal freshness unknown');
  assert.equal(notice([{ quality: 'BAD', freshness: 'FRESH' }]), null);
});

test('installation freshness includes signals outside the selected plant', () => {
  const selectedPlant = [{ quality: 'GOOD', freshness: 'FRESH' }];
  const otherPlant = [{ quality: 'STALE', freshness: 'STALE' }];
  assert.equal(notice(selectedPlant), null);
  const installation = summarizeSignalFreshness([...selectedPlant, ...otherPlant]);
  assert.equal(installation.active, 2);
  assert.equal(signalFreshnessNotice(installation, true)?.label, 'Data stale');
});

test('Overview only reports full signal quality when all active signals are good', () => {
  assert.equal(formatGoodQualityPercent(447, 450), '99.33%');
  assert.equal(formatGoodQualityPercent(897, 900), '99.67%');
  assert.equal(formatGoodQualityPercent(900, 900), '100%');
  assert.equal(formatGoodQualityPercent(0, 900), '0%');
  assert.equal(formatGoodQualityPercent(0, 0), '—');
  assert.equal(formatGoodQualityPercent(99999, 100000), '>99.99%');
  assert.equal(formatGoodQualityPercent(1, 100000), '<0.01%');
});
