import React from 'react';
import test from 'node:test';
import assert from 'node:assert/strict';
import { renderToStaticMarkup } from 'react-dom/server.browser';
import { JobFields, fieldSummary } from '../src/pages/05_Connections/JobFields';

test('configured fields remain distinct from active bindings regardless of paused Job status', () => {
  assert.match(fieldSummary({ field_count: 423, active_field_count: 225 }), /^225 .*423 configured$/);
  assert.match(fieldSummary({ field_count: 423, active_field_count: 0 }), /^0 .*423 configured$/);
  assert.equal(fieldSummary({ field_count: 423 }), '423 configured fields');
  const html = renderToStaticMarkup(<JobFields connectionId="one" job={{
    id: 'job', name: 'Line 1', field_count: 423, active_field_count: 225, inactive_field_count: 198, unbound_field_count: 0,
    mode: 'POLL', enabled: false, version: 3, interval_ms: 1000, timeout_ms: 3000, source_config_json: {},
  }} />);
  assert.match(html, /Inspect field bindings for Line 1/);
  assert.doesNotMatch(html, /423 reads|423 signals|423 active/);
});
