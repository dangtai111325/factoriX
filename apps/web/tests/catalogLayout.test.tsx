import { ModelResources } from '../src/pages/13_DataModels/ModelResources';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server.browser';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { CatalogLayoutToggle, useCatalogLayout } from '../src/components/common/CatalogLayout';

function Models() {
  const view = useCatalogLayout('models');
  return <CatalogLayoutToggle label="Model view" {...view} />;
}

function selected(html: string) {
  assert.match(html, /role="group" aria-label="Model view"/);
  const buttons = html.match(/<button [^>]+>/g) || [];
  assert.equal(buttons.length, 2);
  assert.equal(buttons.filter(b => b.includes('aria-pressed="true"')).length, 1);
  return buttons.find(b => b.includes('aria-pressed="true"'));
}

test('model list is the fallback without browser storage', () => {
  assert.match(selected(renderToStaticMarkup(<Models />))!, /aria-label="List view"/);
});

test('grid choice is catalog-specific and an invalid preference cannot select a third layout', () => {
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'window');
  let value = 'grid';
  try {
    Object.defineProperty(globalThis, 'window', { configurable: true, value: {
      localStorage: { getItem: (key: string) => key === 'factorix.layout.models' ? value : null },
    } });
    assert.match(selected(renderToStaticMarkup(<Models />))!, /aria-label="Grid view"/);
    value = 'removed';
    assert.match(selected(renderToStaticMarkup(<Models />))!, /aria-label="List view"/);
  } finally {
    if (previous) Object.defineProperty(globalThis, 'window', previous);
    else Reflect.deleteProperty(globalThis, 'window');
  }
});

test('model resources stay readable and the entire fleet is available by keyboard', () => {
  const render = (names: string[]) => renderToStaticMarkup(<ModelResources names={names} />);
  assert.equal(render([]), '—');
  assert.match(render(['Line A', 'Line B']), />Line A, Line B</);
  const fleet = Array.from({ length: 64 }, (_, index) => 'Line ' + index);
  const html = render(fleet);
  assert.match(html, /<summary[^>]*>64 resources<\/summary>/);
  assert.doesNotMatch(html, /<details[^>]* open/);
  assert.ok(html.includes(fleet.join(', ')));
  assert.match(render(['x'.repeat(90)]), />1 resource<\/summary>/);
});
