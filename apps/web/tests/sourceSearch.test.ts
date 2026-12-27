import test from 'node:test';
import assert from 'node:assert/strict';
import { batchCandidates, dashboardUsage, matchesSource, normalizeSearch } from '../src/features/dashboard/sourceSearch';
import type { DashboardDocument, SourceItem, SourceResource } from '../src/features/dashboard/types';

const usage = dashboardUsage({
  widgets: [{ title: 'Power', bindings: [
    { label: 'Áp suất', source: { kind: 'signal', signal_id: 's1' } },
    { label: 'Unresolved', source: { kind: 'role', role: 's1' } },
  ] }],
  objects: [{ label: 'Pump', bindings: [
    { label: 'Speed', source: { kind: 'model_field', model_id: 'm', field_path: 'rpm' } },
  ] }],
} as DashboardDocument);

test('only exact references contribute labels in a draft', () => {
  assert.deepEqual([...usage], [['s1', ['Power · Áp suất']], ['mod:m:rpm', ['Pump · Speed']]]);
});

test('aliases, usage, origin and quality are matched on one source at a time', () => {
  const resource = { name: 'PT-642', path: ['Khu đóng gói', 'Zone'] } as SourceResource;
  const item = { token: 's1', unit: 'bar', quality: 'GOOD', origin_label: 'Site West' } as SourceItem;
  const words = normalizeSearch('Khu dong goi PT-642 Bar good Ap Suat').split(' ');
  assert.ok(matchesSource(item, resource, words, usage));
  assert.equal(matchesSource({ ...item, token: 's2', origin_label: 'Site East' }, resource, words, usage), false);
  assert.equal(matchesSource(item, resource, ['bad'], usage), false);
  assert.equal(matchesSource({ ...item, unit: null }, resource, ['bar'], usage), false);
});

test('multi-add deduplicates and refuses mixed origins, asset mismatch and unassigned sources', () => {
  const signal = (id: string) => ({
    token: id, source: { kind: 'signal', signal_id: id }, kind: 'signal', resource_id: 'machine',
    origin_installation_id: 'one',
  } as SourceItem);
  const a = signal('a');
  const b = signal('b');
  assert.deepEqual(batchCandidates([a, b, a], new Set(['b'])), [a]);
  assert.deepEqual(batchCandidates([a, { ...b, origin_installation_id: 'two' }], undefined), []);
  assert.deepEqual(batchCandidates([a, { ...b, resource_id: 'other' }], undefined), []);
  assert.deepEqual(batchCandidates([{ ...a, resource_id: null }], undefined), []);
  assert.deepEqual(batchCandidates([{ ...a, source: null }], undefined), []);
});
