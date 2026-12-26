import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server.browser';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { StatusBadge } from '../src/components/common/StatusBadge';

test('status badges keep the backend state distinct from other states of the same severity', () => {
  for (const label of ['Good', 'Healthy', 'Published', 'Online', 'Fresh', 'Stale', 'Critical', 'Failed', 'Error']) {
    const html = renderToStaticMarkup(<StatusBadge status={label.toUpperCase()} />);
    assert.ok(html.includes('>' + label + '<'), html);
  }
  const custom = renderToStaticMarkup(<StatusBadge status="FAILED" label="Connection failed" />);
  assert.match(custom, />Connection failed</);
});
