import React from 'react';
import test from 'node:test';
import assert from 'node:assert/strict';
import { renderToStaticMarkup as render } from 'react-dom/server.browser';
import { EmptySymbols, FirstWidget } from '../src/pages/15_Dashboards/studio/StudioPrompts';
import { bindingHint, missingReadings, nextRole, roleRemaining, sourceRequirement, widgetMatches } from '../src/features/dashboard/studioGuidance';
import { dashboardSelection } from '../src/features/dashboard/sourceSearch';
import type { Binding, SourceItem, WidgetData, WidgetTypeDef } from '../src/features/dashboard/types';

const trend = {
  type: 'timeseries', label: 'Time series', description: 'Line, area or bar chart',
  data: { min_bindings: 1, max_bindings: 20, value_kinds: ['number'], history: 'required' },
} as WidgetTypeDef;

test('First-widget choices are available from the registry and explain the next step', () => {
  const html = render(<FirstWidget defs={new Map([[trend.type, trend]])} add={() => {}} />);
  assert.match(html, /Plot a trend/);
  assert.match(html, /choose a signal or Data Model field/);
  assert.doesNotMatch(html, /Read a value/);
  assert.equal(sourceRequirement(trend), '1–20 numeric sources · history required');
  assert.match(bindingHint(trend), /temperature trends/);
  assert.equal(widgetMatches(trend, 'nhiet do', 'Trends'), true);
  assert.equal(widgetMatches(trend, 'NHIỆT độ', 'Trends'), true);
  assert.equal(widgetMatches(trend, 'trend LINE', 'Trends'), true);
  assert.equal(widgetMatches(trend, 'trend FFT', 'Trends'), false);
});

test('Symbol filters can be reset, including an empty favorites shelf', () => {
  const html = render(<EmptySymbols hint="No match" choose={() => {}} />);
  for (const term of ['PT', 'FT', 'van', 'bẫy hơi', 'Clear filters and show all']) assert.ok(html.includes(term));
});

test('Required roles take priority, and the next source cannot displace an assigned role', () => {
  const roles = [
    { id: 'optional', label: 'Other', required: false, max: 2 },
    { id: 'x', label: 'Horizontal', required: true },
    { id: 'y', label: 'Vertical', required: true },
  ];
  const bindings = [{ role: 'x' }] as Binding[];
  assert.equal(nextRole(roles, bindings), 'y');
  assert.equal(roleRemaining(roles[1], bindings), 0);
  bindings.push({ role: 'y' } as Binding, { role: 'optional' } as Binding);
  assert.equal(nextRole(roles, bindings), 'optional');
  bindings.push({ role: 'optional' } as Binding);
  assert.equal(nextRole(roles, bindings), undefined);
});

test('A selection can contain signal and model tokens regardless of the visible filter', () => {
  const signal = { point_id: 'p', kind: 'signal' as const, model_id: null, field_path: null };
  const field = { point_id: 'q', kind: 'model_field' as const, model_id: 'm', field_path: 'bearing.temp,1' };
  const token = 'mod:m:bearing.temp,1';
  const items = [{ kind: 'signal', token: 'p', source: { kind: 'signal' } },
    { kind: 'model_field', token, source: { kind: 'model_field' } }] as SourceItem[];
  const catalog = new Map(items.map(item => [item.token, item]));
  assert.deepEqual(dashboardSelection([field, signal], catalog, () => true), [items[1], items[0]]);
  assert.throws(() => dashboardSelection([signal, field], catalog, it => it.kind === 'signal'), /accepted/);
  assert.throws(() => dashboardSelection([signal, signal], catalog, () => true), /already/);
  assert.throws(() => dashboardSelection([field], catalog, () => true, new Set([token])), /already/);
  catalog.delete(token);
  assert.throws(() => dashboardSelection([signal, field], catalog, () => true), /unavailable/);
});

test('Offline, waiting for the first sample, empty range and unavailable history have distinct actions', () => {
  const data = { status: 'loading', series: [{ latest: { value: 7 } }] } as WidgetData;
  assert.equal(missingReadings(trend, data, false), null);
  assert.match(missingReadings(trend, data, true)!.text, /Reconnect/);
  data.status = 'ready';
  data.series[0].history = { status: 'NO_DATA', points: [] } as any;
  assert.match(missingReadings(trend, data, false)!.text, /longer time range/);
  data.series[0].history!.status = 'UNAVAILABLE';
  assert.match(missingReadings(trend, data, false)!.text, /replication/);
  data.series[0].history!.status = 'OK';
  data.series[0].history!.points.push({ t: 3, v: 0, q: 'GOOD' });
  assert.equal(missingReadings(trend, data, true), null);
});
