import React from 'react';
import test from 'node:test';
import assert from 'node:assert/strict';
import { renderToStaticMarkup } from 'react-dom/server.browser';
import { indexCatalog } from '../src/pages/13_DataModels/rules';
import type { CatalogResource, CatalogSignal, PreviewField } from '../src/pages/13_DataModels/types';
import { searchModelSources } from '../src/pages/13_DataModels/wizard/modelSearch';
import { needsReview, PreviewFields } from '../src/pages/13_DataModels/wizard/PreviewFields';
import { PreviewPane } from '../src/pages/13_DataModels/wizard/PreviewPane';

const resource = (id: string, name: string, parentId: string | null): CatalogResource =>
  ({ id, name, parentId, type: parentId ? 'machine' : 'site', code: id });
const signal = (resourceId: string, key: string) =>
  ({ id: resourceId + key, key, name: key, resourceId } as CatalogSignal);
const site = resource('west', 'Main Workshop', null);
const other = resource('east', 'Auxiliary Hall', null);
const first = resource('machine1', 'DV-407', site.id);
const second = resource('machine2', 'DV 407', other.id);
const third = resource('machine3', 'Pump', other.id);
const roots = [
  { resource: site, children: [{ resource: first, children: [] }] },
  { resource: other, children: [{ resource: second, children: [] }, { resource: third, children: [] }] },
];
const index = indexCatalog({
  resources: [site, other, first, second, third],
  signals: [signal(first.id, 'Oil_Flow'), signal(first.id, 'Power'), signal(second.id, 'Power'), signal(third.id, 'Speed')],
  typeNames: {},
});

test('equipment searches preserve both sites, descendants and all matching machine inputs', () => {
  for (const query of ['dv407', 'DV-407', ' dv 407 ', 'DV_407', 'DV‑407']) {
    const found = searchModelSources(roots, index, query);
    assert.equal(found.count, 3);
    assert.deepEqual(found.roots.map(r => r.resource.name), ['Main Workshop', 'Auxiliary Hall']);
    assert.deepEqual(found.signals.get(first.id)?.map(s => s.key), ['Oil_Flow', 'Power']);
    assert.ok(!found.signals.has(third.id));
  }
  assert.equal(searchModelSources(roots, index, 'machine2').count, 1);
  assert.equal(searchModelSources(roots, index, 'AuxiliaryHall').count, 2);
  assert.equal(searchModelSources(roots, index, '').count, 4);
  assert.equal(searchModelSources(roots, index, 'invalid').roots.length, 0);
});

test('signal search retains ancestors but omits unrelated signals and branches', () => {
  const found = searchModelSources(roots, index, 'oil-flow');
  assert.equal(found.count, 1);
  assert.deepEqual(found.signals.get(first.id)?.map(s => s.key), ['Oil_Flow']);
  assert.deepEqual(found.roots.map(r => r.resource.name), ['Main Workshop']);
});

const fields: PreviewField[] = [
  { path: '/a', value: 0, error: null, quality: 'good' },
  { path: '/b', value: false, error: null, quality: 'good' },
  { path: '/c', value: null, error: null, quality: 'missing' },
  { path: '/d', value: 42, error: null, quality: 'stale', qualityReason: 'Input is stale' },
];

test('field view preserves zero and false, distinguishes missing and stale, shows the reason', () => {
  assert.deepEqual(fields.filter(needsReview).map(f => f.path), ['/c', '/d']);
  const html = renderToStaticMarkup(<PreviewFields fields={fields} onJump={() => {}} />);
  for (const term of ['>0<', '>false<', 'No value', 'Input is stale', '2 of 4']) assert.ok(html.includes(term), term);
});

test('invalid preview disables copying and retains row diagnostics', () => {
  const html = renderToStaticMarkup(<PreviewPane
    result={{ fields, quality: null, body: '{"a":0}', sampledAt: null, errors: [{ path: '/c', message: 'Missing' }] }}
    error={null} running={false} unsupported={false} paused={false} onPause={() => {}} onRefresh={() => {}}
    sampleMs={1000} errors={[]} onJump={() => {}} emptyBody={false} />);
  assert.match(html, /disabled=""[^>]*>.*?Copy JSON/);
  assert.match(html, /Preview fields/);
});
