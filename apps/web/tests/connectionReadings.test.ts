import test from 'node:test';
import assert from 'node:assert/strict';
import { indexConnectionReadings } from '../src/pages/05_Connections/connectionReadings';

const source = { sourceConnectionId: 'line', originInstallationId: 'a' };
const lastAcquiredAt = '2026-12-21T19:00:00Z';

test('the newest acquisition survives out-of-order and invalid timestamps, even at constant value', () => {
  const readings = indexConnectionReadings([
    { ...source, lastAcquiredAt, lastValueChangedAt: '2026-01-01T00:00:00Z' },
    { ...source, lastAcquiredAt: '2026-12-22T01:00:00+07:00' },
    { ...source, lastAcquiredAt: 'invalid' },
  ]);
  assert.equal(readings({ id: 'line', originInstallationId: 'a' })?.lastRead, lastAcquiredAt);
});

test('mirror, other origin and local signal groups stay separate including missing readings', () => {
  const readings = indexConnectionReadings([
    source,
    { ...source, originInstallationId: 'b', receivedTime: lastAcquiredAt },
    { sourceConnectionId: '', connectionId: 'line', lastAcquiredAt },
    { sourceConnectionId: '', receivedTime: lastAcquiredAt },
  ]);
  assert.equal(readings({ id: 'line', originInstallationId: 'a' })?.lastRead, undefined);
  assert.equal(readings({ id: 'line', originInstallationId: 'a' })?.signals.length, 1);
  assert.equal(readings({ id: 'line', originInstallationId: 'b' })?.lastRead, lastAcquiredAt);
  assert.equal(readings({ id: 'line' })?.signals.length, 1);
  assert.equal(readings({ id: '' }), undefined);
});
