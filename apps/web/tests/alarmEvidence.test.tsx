import React from 'react';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { renderToStaticMarkup as render } from 'react-dom/server.browser';
import { ActorLabel, AlarmClockGuide, IncidentPlot, TransitionTimes } from '../src/features/alarms/IncidentEvidence';
import { incidentHistoryWindow, incidentHistoryUrl } from '../src/features/alarms/alarmNavigation';
import { stateFromParams } from '../src/pages/historian/historianModel';
import type { Transition } from '../src/features/alarms/alarmApi';

const owner: Transition = {
  id: 'a', incident_id: 'incident', transition: 'ACK', origin_id: 'edge', sequence: 3,
  occurred_at: '2026-12-28T00:00:00.120Z', received_at: '2026-12-28T00:00:00.110Z',
  actor: 'account', actor_label: 'Owner account', note: null, source_kind: 'signal',
  historian_token: '01234567-89ab-4def-8123-456789abcdef', activated_at: '2026-12-27T23:10:00Z',
};
const range = incidentHistoryWindow(owner)!;

test('history labels preserve both clocks and avoid mapping mirror actors to local accounts', () => {
  const clocks = render(<TransitionTimes row={owner} />);
  assert.match(clocks, /00:00:00.120Z/);
  assert.match(clocks, /00:00:00.110Z/);
  assert.match(render(<AlarmClockGuide />), /transaction/);
  assert.match(render(<ActorLabel row={owner} />), /Owner account/);
  assert.doesNotMatch(render(<ActorLabel row={{ ...owner, replica: true }} />), /Owner account/);
  assert.match(render(<ActorLabel row={{ ...owner, actor: null }} />), /System/);
});

test('history ACK opens a fixed trend centered on activation using the serving token', () => {
  const state = stateFromParams(new URL(incidentHistoryUrl(owner)!, 'https://fixture.invalid').searchParams);
  assert.equal(state.tab, 'trend');
  assert.deepEqual(state.sources, [owner.historian_token]);
  assert.deepEqual(state.range, { kind: 'abs', startMs: range.at - 900000, endMs: range.at + 900000 });
  assert.equal(incidentHistoryUrl({}), null);
});

test('the inline trend plots only numeric evidence from the same source and epoch', () => {
  const point = { ts: owner.activated_at!, record_kind: 'RAW', value: 72, quality: 'GOOD' };
  const series = { series_key: range.token, status: 'OK' as const, truncated: false, fidelity: 'operational', data_epoch: 2,
    points: [point, { ...point, value: -999, quality: 'BAD' }, { ...point, value: 300, ts: owner.occurred_at }] };
  const plot = render(<IncidentPlot series={series} epoch={2} range={range} />);
  assert.match(plot, /cx="150"/);
  assert.equal(plot.split('<circle').length - 1, 1);
  assert.doesNotMatch(plot, /-999/);
  assert.doesNotMatch(render(<IncidentPlot series={series} epoch={1} range={range} />), /<svg/);
  for (const override of [{ series_key: 'other' }, { integer_precision_limited: true },
    { fidelity: 'latest_only' }, { status: 'UNAVAILABLE' as const }, { points: [] }]) {
    assert.doesNotMatch(render(<IncidentPlot series={{ ...series, ...override }} range={range} />), /<svg/);
  }
});
