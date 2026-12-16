import assert from 'node:assert/strict';
import { test } from 'node:test';
import { clearFirstRunHandoff, firstRunHeader, loadFirstRunHandoff } from '../src/features/installation/firstRun';

test('a first-run proof disappears from the URL and stays scoped to setup', () => {
  const issued = Math.floor(Date.now() / 1000);
  const proof = `v1.${issued}.${'0'.repeat(32)}.${'a'.repeat(64)}`;
  const location = { pathname: '/setup', search: '', hash: `#first-run=${proof}` };
  const fakeWindow = {
    location,
    history: { replaceState: (_state: unknown, _title: string, target: string) => {
      assert.equal(target, '/setup');
      location.hash = '';
    } },
    addEventListener: () => {},
  };
  Object.defineProperty(globalThis, 'window', { value: fakeWindow, configurable: true });
  try {
    loadFirstRunHandoff();
    assert.equal(location.hash, '');
    assert.equal(firstRunHeader(), proof);
    location.pathname = '/overview';
    assert.equal(firstRunHeader(), undefined);
    location.pathname = '/setup';
    location.hash = '#first-run=v1.invalid';
    loadFirstRunHandoff();
    assert.equal(location.hash, '');
    assert.equal(firstRunHeader(), undefined);
  } finally {
    clearFirstRunHandoff();
    Reflect.deleteProperty(globalThis, 'window');
  }
});
