import test from 'node:test';
import assert from 'node:assert/strict';
import { dashboardUsage, matchesSource, normalizeSearch } from '../src/features/dashboard/sourceSearch';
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
  const resource = { name: 'KF-301', path: ['Bình Dương', 'Zone'] } as SourceResource;
  const item = { token: 's1', unit: 'bar', quality: 'GOOD', origin_label: 'Factory 1' } as SourceItem;
  const words = normalizeSearch('Binh Duong KF-301 Bar good Ap Suat').split(' ');
  assert.ok(matchesSource(item, resource, words, usage));
  assert.equal(matchesSource({ ...item, token: 's2', origin_label: 'Factory 2' }, resource, words, usage), false);
  assert.equal(matchesSource(item, resource, ['bad'], usage), false);
  assert.equal(matchesSource({ ...item, unit: null }, resource, ['bar'], usage), false);
});
