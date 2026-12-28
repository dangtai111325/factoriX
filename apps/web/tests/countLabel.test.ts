import test from 'node:test';
import assert from 'node:assert/strict';
import { countLabel } from '../src/lib/countLabel';

test('English counts agree with labels, irregular nouns and actions', () => {
  assert.equal(countLabel(0, 'signal'), '0 signals');
  assert.equal(countLabel(1, 'signal'), '1 signal');
  assert.equal(countLabel(2, 'copy', 'copies'), '2 copies');
  assert.equal(countLabel(1, 'field needs attention', 'fields need attention'), '1 field needs attention');
  assert.equal(countLabel(5, 'field needs attention', 'fields need attention'), '5 fields need attention');
});
