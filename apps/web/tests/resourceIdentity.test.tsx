import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server.browser';
import test from 'node:test';
import assert from 'node:assert/strict';
import { resourceChoices, searchResource } from '../src/utils/resourceIdentity';
import { MirrorSignals, mirrorSignalRows } from '../src/pages/16_Edge/MirrorSignals';

test('Resource choices preserve mapped IDs and label identical devices with origin and site', () => {
  const machines = ['e1', 'e2'].map(id => ({
    id, name: 'ITEM 73', code: 'ITEM-73', parentId: 'site-' + id, originLabel: 'Edge ' + id,
  }));
  const sites = machines.map(m => ({ id: m.parentId, name: 'Operations', code: 'OPS' }));
  const options = resourceChoices(machines, [...machines, ...sites], 'Center');
  assert.deepEqual(options.map(o => o.id), ['e1', 'e2']);
  assert.deepEqual(options.map(o => o.label), [
    'Edge e1 · Operations (OPS) / ITEM 73 (ITEM-73)', 'Edge e2 · Operations (OPS) / ITEM 73 (ITEM-73)',
  ]);
  const duplicate = resourceChoices(machines, machines.map(m => ({ ...m, originLabel: 'Same' })), 'Center');
  assert.notEqual(duplicate[0].label, duplicate[1].label);
  assert.ok(resourceChoices(machines, [], 'Center').every(o => o.label.includes('Path unavailable')));
  const cycle = resourceChoices(machines, machines.map(m => ({ ...m, parentId: m.id })), 'Center');
  assert.ok(cycle.every(c => c.label.includes('…')));
  for (const spelling of ['ITEM-73', 'item 73', 'ITEM_73', 'ITEM‑73', 'ITEM73']) {
    assert.equal(searchResource(spelling), 'item73');
  }
});

test('The same signal key on two devices resolves through mapped IDs and remains paged', () => {
  const resources = ['site', 'ITEM-73', 'ITEM-74'].map(name => ({
    center_id: name, origin_id: 'o-' + name, mapped_parent_id: name === 'site' ? null : 'site',
    type_key: name === 'site' ? 'site' : 'machine', name, code: name, status: 'ACTIVE', revision: 1,
  }));
  const signals = Array.from({ length: 51 }, (_, i) => ({
    center_id: String(i), origin_id: 's' + i, mapped_resource_id: i === 0 ? 'ITEM-73' : i === 1 ? 'ITEM-74' : 'lost',
    key: 'flow_rate', display_name: 'Flow rate', data_type: 'double', unit: 'm³/s', status: 'ACTIVE', history_capable: true,
  }));
  const mirror = { resources, signals };
  const rows = mirrorSignalRows(mirror, 'West');
  assert.equal(rows[0].device, 'West · site / ITEM-73');
  assert.equal(rows[1].device, 'West · site / ITEM-74');
  assert.equal(rows.filter(row => row.compact.includes('item74')).length, 1);
  assert.match(rows[2].device, /Device unavailable/);
  const html = renderToStaticMarkup(<MirrorSignals origin="West" mirror={mirror} />);
  assert.ok(html.includes('West · site / ITEM-73') && html.includes('West · site / ITEM-74'));
  assert.equal((html.match(/>flow_rate</g) || []).length, 50);
  assert.match(html, /Page 1 of 2/);
});
