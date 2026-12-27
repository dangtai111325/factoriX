import React from 'react';
import assert from 'node:assert/strict';
import test from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server.browser';
import { ValidationSummary } from '../src/pages/15_Dashboards/studio/ValidationSummary';
import type { DashboardDocument } from '../src/features/dashboard/types';

function render(objects: unknown[], widgets: unknown[] = [], layout = 'canvas') {
  const doc = { widgets, objects, settings: { layout_mode: layout } } as DashboardDocument;
  return renderToStaticMarkup(<ValidationSummary doc={doc} />);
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
