import React from 'react';
import assert from 'node:assert/strict';
import test from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server.browser';
import { ValidationSummary } from '../src/pages/15_Dashboards/studio/ValidationSummary';
import type { DashboardDocument } from '../src/features/dashboard/types';

function render(objects: unknown[], widgets: unknown[] = [], layout = 'canvas', imported = false) {
  const doc = { widgets, objects, settings: { layout_mode: layout } } as DashboardDocument;
  return renderToStaticMarkup(<ValidationSummary doc={doc} imported={imported} />);
}

test('a newly inserted instrument is a static drawing until a source is bound', () => {
  const html = render([{ kind: 'symbol', label: 'Differential pressure', bindings: [] }]);
  assert.match(html, /Static drawing/);
  assert.match(html, /No live data sources connected/);
  for (const action of ['Select a symbol', 'Live data', '+ Source', 'model field', 'Add property', 'Preview']) {
    assert.ok(html.includes(action), action);
  }
  assert.doesNotMatch(html, /every data source resolves/i);
  assert.match(render([{ kind: 'shape' }]), /Add and select a symbol/);
  assert.match(render([]), /draft is empty/);
});

test('a configured binding confirms validation only, never current telemetry or freshness', () => {
  const html = render([{ kind: 'symbol', bindings: [{ id: 'binding' }] }]);
  assert.doesNotMatch(html, /Static drawing/);
  assert.match(html, /1 source binding checked/);
  assert.match(html, /Verify live values, timestamps and quality in Preview/);
  assert.match(render([], [{ bindings: [{}, {}] }], 'grid'), /2 source bindings checked/);
  const indirect = render([], [{ type: 'alarm_summary', bindings: [] }], 'grid');
  assert.match(indirect, /No direct source bindings/);
  assert.doesNotMatch(indirect, /Static drawing/);
});

test('import distinguishes a static drawing from imported bindings and does not claim a validation pass', () => {
  const drawing = render([{ kind: 'symbol', bindings: [] }], [], 'canvas', true);
  assert.match(drawing, /Static drawing/);
  assert.match(drawing, /Open in Studio to connect/);
  assert.match(drawing, /Live data/);
  const bound = render([{ kind: 'symbol', bindings: [{ id: 'b' }] }], [], 'canvas', true);
  assert.match(bound, /1 source binding imported/);
  assert.match(bound, /Verify live values/);
  assert.doesNotMatch(bound, /Static drawing/);
  const indirect = render([], [{ bindings: [] }], 'grid', true);
  assert.match(indirect, /No direct source bindings/);
  assert.doesNotMatch(indirect, /Static drawing/);
  for (const result of [drawing, bound, indirect]) {
    assert.doesNotMatch(result, /Every data source resolved|passed validation|Draft checks passed/i);
  }
});
