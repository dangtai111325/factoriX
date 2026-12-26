import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server.browser';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { HistoryEditor } from '../src/features/integrations/HistoryEditor';
import { LatestReadings } from '../src/features/integrations/LatestReadings';

test('history editor uses shared controls and labels its UTC window', () => {
  const html = renderToStaticMarkup(<HistoryEditor value={{
    from: '2026-12-26T01:00', to: '2026-12-26T02:00', series: '[]', limit: '100',
  }} onChange={() => {}} />);
  assert.match(html, /From \(UTC\)/);
  assert.match(html, /To \(UTC\)/);
  assert.match(html, /type="datetime-local"/);
  assert.match(html, /fx-input/);
  assert.match(html, /border-fx-border/);
  assert.match(html, /text-fx-muted/);
  assert.match(html, /<textarea/);
});

test('latest readings keep quality and freshness visible and do not turn missing values into zero', () => {
  const html = renderToStaticMarkup(<LatestReadings payload={{ items: [
    { point_id: 'point-a', value: null, quality: 'BAD', freshness: 'UNKNOWN' },
    { point_id: 'point-b', value: 0, unit: 'bar', quality: 'GOOD', freshness: 'FRESH' },
  ] }} />);
  assert.match(html, /Latest readings/);
  assert.match(html, /Bad/);
  assert.match(html, /Unknown/);
  assert.match(html, /0<span[^>]*> bar<\/span>/);
  assert.match(html, /—/);
});

test('latest readings preserve source precision and separate units from values', () => {
  const payload = { items: [{ point_id: 'point-c', value: 5.199999809265137, unit: 'A',
    quality: 'GOOD', freshness: 'FRESH' }] };
  const html = renderToStaticMarkup(<LatestReadings payload={payload} />);
  assert.match(html, /5\.199999809265137<span[^>]*> A<\/span>/);
  assert.equal(payload.items[0].value, 5.199999809265137);
});
