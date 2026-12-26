import assert from 'node:assert/strict';
import test from 'node:test';
import { clampSignalPage } from '../src/pages/08_SignalsCatalog/signalPagination';

test('page remains selected on refresh and clamps when results shrink', () => {
  assert.equal(clampSignalPage(4, 9), 4);
  assert.equal(clampSignalPage(4, 3), 2);
  assert.equal(clampSignalPage(4, 0), 0);
  assert.equal(clampSignalPage(0, 9), 0);
});
