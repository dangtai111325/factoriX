import React from 'react';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { renderToStaticMarkup as render } from 'react-dom/server.browser';
import { EmptyState } from '../src/pages/13_DataModels/ModelCatalog';

test('the first model has one creation action and explains the workflow in order', () => {
  const html = render(<EmptyState onCreate={() => {}} />);
  assert.equal(html.match(/<button\b/g)?.length, 1);
  assert.match(html, /Create model/);
  assert.match(html, /Basics.*Body.*Review.*Save paused/);
});

test('a reader without model creation rights gets a handoff, with no unusable controls', () => {
  const html = render(<EmptyState />);
  assert.match(html, /Ask a model editor/);
  assert.doesNotMatch(html, /<button\b|Create model|Save paused/);
});
