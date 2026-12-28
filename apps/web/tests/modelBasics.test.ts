import assert from 'node:assert/strict';
import test from 'node:test';
import { validateBasics } from '../src/pages/13_DataModels/wizard/validateBasics';

test('Basics reports both errors so a correction does not hide the next invalid field', () => {
  const invalid = validateBasics('   ', false, null, NaN);
  assert.equal(invalid.nameError, 'Name is required.');
  assert.match(invalid.sampleError ?? '', /200 ms/);
  assert.deepEqual(validateBasics('Process', false, null, 199), { ...invalid, nameError: null });
});

test('Basics reports local name conflicts and a conflict discovered on save', () => {
  assert.match(validateBasics('Process', true, null, 1000).nameError ?? '', /already uses/);
  assert.equal(validateBasics('Process', false, 'Taken', 1000).nameError, 'Taken');
  assert.match(validateBasics('x'.repeat(201), false, null, 1000).nameError ?? '', /200/);
});

test('Basics accepts both sampling boundaries and rejects a value above the maximum', () => {
  for (const ms of [200, 3600000]) {
    assert.deepEqual(validateBasics('A', false, null, ms), { nameError: null, sampleError: null });
  }
  assert.match(validateBasics('A', false, null, 3600001).sampleError ?? '', /3600/);
});
