import React from 'react';
import { renderToStaticMarkup as render } from 'react-dom/server.browser';
import test from 'node:test';
import assert from 'node:assert/strict';
import { configureDisplay, displayTimeZone } from '../src/lib/displayFormat';
import type { FleetEdgeItem } from '../src/features/edge/types';
import type { EdgeSignalState } from '../src/types';
import { EdgeDiagnostics, EdgeReadings, age, deliveryLabel, edgeName, fleetDisplayNames, fleetSampleAges, historyApplied, signalSnapshot, stamp } from '../src/pages/16_Edge/edgePresentation';

const edge = {
  id: 'e1', label: 'https://edge.local:8000', peer_endpoint: 'https://edge.local:8000',
  origin_installation_id: 'abcdefgh-1', link_status: 'ONLINE', mount_status: 'ACTIVE', mount_alias: 'Main unit',
  last_seen_at: '2026-12-27T10:00:09Z', last_successful_sync_at: '2026-12-27T10:00:08Z',
  sync_state: 'UP_TO_DATE', sync_progress: 'TRANSMITTING', tls_fingerprint: 'tls',
} as FleetEdgeItem;
const states: EdgeSignalState[] = [
  { id: 'a', originInstallationId: edge.origin_installation_id, quality: 'GOOD', freshness: 'FRESH', lastAcquiredAt: '2026-12-27T10:00:00Z' },
  { id: 'b', originInstallationId: edge.origin_installation_id, quality: 'GOOD', freshness: 'DELAYED', lastAcquiredAt: '2026-12-27T09:58:00Z' },
  { id: 'c', originInstallationId: 'another', quality: 'GOOD', freshness: 'FRESH', lastAcquiredAt: '2026-12-27T10:00:05Z' },
  { id: 'd', originInstallationId: edge.origin_installation_id, quality: 'DISABLED', lastAcquiredAt: '2026-12-27T10:00:08Z' },
  { id: 'e', originInstallationId: edge.origin_installation_id, quality: 'BAD', freshness: 'FRESH', receivedTime: 'bad' },
];

test('Edge alias prefers the active mount and disambiguates collisions even on common prefixes', () => {
  assert.equal(edgeName(edge), 'Main unit');
  assert.equal(edgeName({ ...edge, mount_status: 'DETACHED' }), 'edge.local');
  const other = { ...edge, id: 'e2', origin_installation_id: 'abcdefgh-2' };
  const labels = fleetDisplayNames([edge, other]);
  assert.notEqual(labels.get(edge.id), labels.get(other.id));
  assert.equal(deliveryLabel(edge), 'Transmitting');
  assert.equal(deliveryLabel({ ...edge, link_status: 'OFFLINE' }), 'Unknown');
  assert.equal(deliveryLabel({ ...edge, sync_progress: 'EMPTY' }), 'No pending sends');
  const diagnostic = render(<EdgeDiagnostics edge={edge} />);
  assert.match(diagnostic, /<details /);
  assert.doesNotMatch(diagnostic, /<details[^>]* open/);
  assert.equal((diagnostic.match(/aria-label="Copy /g) || []).length, 3);
});

test('Heartbeat, acquisition and sync have separate clocks and cannot imply a history write', () => {
  const now = Date.parse('2026-12-27T10:00:10Z');
  const view = (item: FleetEdgeItem) => render(<EdgeReadings edge={item} states={states} ready now={now} />);
  assert.deepEqual(signalSnapshot(edge, states, now), { active: 3, fresh: 1, latest: states[0].lastAcquiredAt });
  const current = view(edge);
  for (const text of ['10 s ago', '1 s ago', '1 of 3', 'Last history write', 'Not confirmed']) assert.ok(current.includes(text), current);
  assert.doesNotMatch(current, /https|abcdefgh|UP_TO_DATE/);
  assert.equal(age('2026-12-27T10:00:20Z', now), 'Clock ahead');
  assert.equal(age(null, now), 'Not reported');
  assert.doesNotMatch(view({ ...edge, link_status: 'OFFLINE' }), /good and fresh/);
  const revoked = { ...edge, enrollment_state: 'REVOKED' };
  assert.deepEqual(signalSnapshot(revoked, states), { active: 0, fresh: 0, latest: null });
  assert.doesNotMatch(view(revoked), /ago|Last successful sync/);
});

test('fleet rows separate live, offline, revoked and clock-skewed origins and use the profile time zone', () => {
  const now = Date.parse('2026-12-27T10:00:10Z');
  const offline = { ...edge, id: 'e2', origin_installation_id: 'another', link_status: 'OFFLINE' } as FleetEdgeItem;
  const revoked = { ...edge, id: 'e3', enrollment_state: 'REVOKED' } as FleetEdgeItem;
  const ages = fleetSampleAges([edge, offline, revoked], states, true, now);
  assert.equal(ages.get('e1'), '10 s ago · 1/3 good and fresh');
  assert.equal(ages.get('e2'), 'Last known · 5 s ago');
  assert.equal(ages.get('e3'), 'Trust revoked');
  assert.equal(fleetSampleAges([edge], states, false, now).get('e1'), 'Checking…');
  const future = { ...states[0], lastAcquiredAt: '2026-12-27T10:00:11Z' };
  assert.equal(fleetSampleAges([edge], [future], true, now).get('e1'), 'Clock ahead · 0/1 good and fresh');
  try {
    configureDisplay({ timezone: 'UTC' });
    assert.equal(stamp(edge.last_seen_at), '2026-12-27 10:00:09 UTC');
  } finally { configureDisplay(); }
});

test('Only a confirmed Center history write sets the Edge clock, even if the link is now offline', () => {
  const applied = { ...edge, last_history_applied_at: '2026-12-27T09:57:04.123456Z' };
  try {
    configureDisplay({ timezone: 'Asia/Ho_Chi_Minh' });
    const clock = '2026-12-27 16:57:04.123 ' + displayTimeZone();
    assert.equal(historyApplied(applied), clock);
    assert.equal(historyApplied({ ...applied, link_status: 'OFFLINE' }), clock);
    const detail = render(<EdgeReadings edge={applied} states={[]} ready={false} />);
    assert.ok(detail.includes(clock) && detail.includes('including backfill'));
    for (const value of [undefined, null, '', 'invalid']) {
      assert.equal(historyApplied({ ...edge, last_history_applied_at: value }), 'Not confirmed');
    }
    assert.equal(historyApplied({ ...applied, enrollment_state: 'REVOKED' }), 'Unavailable');
    assert.equal(historyApplied({ ...applied, link_status: 'REVOKED' }), 'Unavailable');
  } finally { configureDisplay(); }
});
