import React from 'react';
import test from 'node:test';
import assert from 'node:assert/strict';
import { renderToStaticMarkup } from 'react-dom/server.browser';
import { isLazyModuleLoadError, LazyModuleLoadError, loadLazyModule } from '../src/lib/lazyModuleLoad';
import { PageErrorBoundary, PageRecovery } from '../src/components/common/RouteContentBoundary';

test('recognizes Vite and browser code-split loading failures without broad network classification', () => {
  const failures = [
    new TypeError('Failed to fetch dynamically imported module: http://example.invalid/assets/StorageObjectDetailPage-old.js'),
    new TypeError('Importing a module script failed.'),
    new TypeError('error loading dynamically imported module: /assets/page.js'),
    new Error('Unable to preload CSS for /assets/page.css'),
    new Error('Loading chunk 24 failed.'),
  ];
  for (const error of failures) assert.equal(isLazyModuleLoadError(error), true, error.message);
  assert.equal(isLazyModuleLoadError(new TypeError('Failed to fetch')), false);
  assert.equal(isLazyModuleLoadError(new TypeError('Cannot read properties of undefined')), false);
  assert.equal(isLazyModuleLoadError(null), false);
});

test('lazy import failures are sanitized and successful imports are preserved', async () => {
  const loaded = { default: () => null };
  assert.equal(await loadLazyModule(async () => loaded), loaded);
  const failed = new TypeError('Failed to fetch dynamically imported module: /assets/old.js?private=secret');
  await assert.rejects(
    loadLazyModule(async () => { throw failed; }),
    (error) => error instanceof LazyModuleLoadError && !error.message.includes('private') && !error.message.includes('old.js'),
  );
  const unrelated = new Error('A component did not initialize');
  await assert.rejects(loadLazyModule(async () => { throw unrelated; }), (error) => error === unrelated);
});

test('route failures stay inside the content boundary until explicit refresh or different navigation', () => {
  let reloads = 0;
  let navigations = 0;
  const callbacks = {
    onRefresh: () => { reloads++; },
    onOverview: () => { navigations++; },
    children: React.createElement('span', null, 'healthy page'),
  };
  const props = { ...callbacks, resetKey: 'storage-detail' };
  const boundary = new PageErrorBoundary(props);
  assert.equal(boundary.render(), props.children);

  const failure = PageErrorBoundary.getDerivedStateFromError(new LazyModuleLoadError());
  boundary.state = { ...boundary.state, ...failure };
  const recovery = boundary.render() as React.ReactElement<{
    failure: string; onRefresh: () => void; onOverview: () => void;
  }>;
  assert.equal(recovery.type, PageRecovery);
  assert.equal(recovery.props.failure, 'module');
  assert.equal(reloads, 0);
  assert.equal(navigations, 0);
  assert.equal(PageErrorBoundary.getDerivedStateFromProps(props, boundary.state), null);
  assert.deepEqual(PageErrorBoundary.getDerivedStateFromProps({ ...props, resetKey: 'overview' }, boundary.state),
    { resetKey: 'overview', failure: null });
  assert.deepEqual(PageErrorBoundary.getDerivedStateFromError(new Error('Not a module error')), { failure: 'render' });

  recovery.props.onRefresh();
  assert.equal(reloads, 1);
  recovery.props.onOverview();
  assert.equal(navigations, 1);
});

test('recovery panel provides accessible user-initiated actions and unsaved-change warning', () => {
  let effects = 0;
  const html = renderToStaticMarkup(
    <PageRecovery failure="module" onRefresh={() => { effects++; }} onOverview={() => { effects++; }} />,
  );
  assert.match(html, /role="alert"/);
  assert.match(html, /This page could not load/);
  assert.match(html, /Refresh page/);
  assert.match(html, /Return to Overview/);
  assert.match(html, /Refreshing may discard unsaved changes/);
  assert.equal(effects, 0);
});
