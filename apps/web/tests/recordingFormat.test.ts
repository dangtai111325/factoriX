import test from 'node:test';
import assert from 'node:assert/strict';
import { assetCaption, cadence, formatRetention } from '../src/pages/storage-management/recordingFormat';

test('KEEP collapses identical tiers only and keeps missing retention unknown', () => {
  assert.equal(formatRetention('90d,90d,90d'), '90d');
  assert.equal(formatRetention('7d, 30d, 90d'), '7d / 30d / 90d');
  assert.equal(formatRetention('7d,7d,90d'), '7d / 7d / 90d');
  assert.equal(formatRetention(undefined, 30), '30d');
  assert.equal(formatRetention(null), 'Unknown');
});

test('captions remove redundant equipment names without hiding different assets', () => {
  assert.equal(assetCaption('UNIT-MAIN', 'UNIT MAIN'), 'UNIT-MAIN');
  assert.equal(assetCaption('UNIT-MAIN', 'Main unit'), 'UNIT-MAIN · Main unit');
  assert.equal(assetCaption(undefined, 'Unit'), 'Unit');
});

test('recording cadence preserves milliseconds exactly', () => {
  assert.equal(cadence(60_000), '1 min');
  assert.equal(cadence(5000), '5 s');
  assert.equal(cadence(1250), '1250 ms');
  assert.equal(cadence(0), 'Unknown');
});
