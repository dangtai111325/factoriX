import React from 'react';
import test from 'node:test';
import assert from 'node:assert/strict';
import { renderToStaticMarkup } from 'react-dom/server.browser';
import type { MarkerPosition, SeriesData, WidgetRendererProps } from '../src/features/dashboard/types';
import { BUILTIN_TOKENS } from '../src/features/dashboard/theme';
import { clusterMarkers, markerSpace, markerValue, parsePosition, placeMarkers } from '../src/features/dashboard/markers';
import { PositionedMarkers } from '../src/features/dashboard/widgets/PositionedMarkers';

function source(label: string, value: number | null, position?: MarkerPosition) {
  return {
    label, unit: 'kW', binding: { id: label, position },
    latest: { value, state: value === null ? 'no_data' : 'good' },
  } as unknown as SeriesData;
}

test('Local X/Y require complete finite pairs in the indicated space', () => {
  assert.equal(markerSpace('kpi', {}), null);
  assert.equal(markerSpace('geomap', {}), 'normalized');
  assert.equal(markerSpace('spatial_heatmap', { coordinate_mode: 'pixels' }), 'pixels');
  assert.equal(markerSpace('node_graph', {}), 'normalized');
  for (const x of [' ', 'Infinity', '-1', '100.1', 'missing']) assert.equal(parsePosition(x, '1', 'normalized'), null);
  assert.equal(parsePosition('0', '', 'pixels'), null);
  assert.equal(parsePosition('0', '8193', 'pixels'), null);
  assert.deepEqual(parsePosition('0', '100', 'normalized'), { x: 0, y: 100, space: 'normalized' });
});

test('Marker positions follow bindings across reorder, resize, wrong units and overflow', () => {
  const px = source('pixels', 5, { x: 121, y: 45, space: 'pixels' });
  const pct = source('percent', 2, { x: 25, y: 80, space: 'normalized' });
  const other = source('no position', 1);
  const first = placeMarkers([px, pct, other], 'normalized', 400, 200);
  assert.deepEqual(first.placed, [{ x: 100, y: 160, index: 1 }]);
  assert.deepEqual(first.unplaced.map(u => u.reason), ['Check coordinate units', 'No X/Y']);
  assert.deepEqual(placeMarkers([pct, px], 'pixels', 400, 200).placed, [{ x: 121, y: 45, index: 1 }]);
  assert.equal(placeMarkers([px], 'pixels', 120, 200).unplaced[0].reason, 'Outside panel');
  assert.deepEqual(placeMarkers([pct], 'normalized', 400, 200, true).placed, [{ x: 200, y: 100, index: 0 }]);
});

test('Clusters retain every marker and never average or relabel a missing measurement', () => {
  const a = { x: 0, y: 0, index: 0 };
  const b = { x: 1, y: 1, index: 1 };
  assert.deepEqual(clusterMarkers([a, b], 2), [[a, b]]);
  assert.deepEqual(clusterMarkers([a, b], 0), [[a], [b]]);
  const stale = source('Old', 22);
  stale.latest!.state = 'stale';
  assert.equal(markerValue(stale), null);
  assert.equal(markerValue(source('Zero', 0)), 0);
});

test('Legacy maps list unplaced sources. Only positioned readings appear on the local plane', () => {
  const shown = source('Signal A', 0);
  const empty = source('Signal B', null);
  const props = {
    options: { show_labels: true }, data: { series: [shown, empty] },
    size: { width: 400, height: 300 }, theme: BUILTIN_TOKENS.factorix_light,
  } as WidgetRendererProps;
  const unplaced = renderToStaticMarkup(<PositionedMarkers kind="geomap" {...props} />);
  assert.match(unplaced, /Unplaced signals/);
  assert.doesNotMatch(unplaced, /aria-label="Local marker/);
  shown.binding.position = { x: 121, y: 45, space: 'pixels' };
  props.options.coordinate_mode = 'pixels';
  const partial = renderToStaticMarkup(<PositionedMarkers kind="spatial_heatmap" {...props} />);
  assert.match(partial, /left:121px;top:45px/);
  assert.match(partial, /1 unplaced/);
  assert.match(partial, /Signal A · 0 kW/);
  assert.match(partial, /Signal B · no data/);
  assert.doesNotMatch(partial, /Signal B · 0 kW/);
});
