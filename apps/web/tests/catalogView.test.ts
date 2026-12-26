import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  changeFactory, factoryBranch, factoryCatalog, previousCatalog, rememberCatalog, type CatalogReturn,
} from '../src/pages/08_SignalsCatalog/catalogView';
import type { ConnectionItem, ResourceNode, SignalItem } from '../src/types';

function resource(id: string, type: ResourceNode['type'], parentId?: string): ResourceNode {
  return { id, name: 'Motor', code: 'M1', type, parentId, status: 'idle' };
}
const resources = [
  resource('root', 'enterprise'), resource('first', 'plant', 'root'), resource('second', 'site', 'root'),
  resource('first-motor', 'machine', 'first'), resource('second-motor', 'machine', 'second'),
  resource('other', 'machine'),
];
const signals = ['first-motor', 'second-motor', 'root', 'other'].map(resourceId => ({
  id: resourceId, resourceId, sourceConnectionId: 'c-' + resourceId,
})) as SignalItem[];
const connections = signals.map(s => ({ id: s.sourceConnectionId })) as ConnectionItem[];

test('factory scope retains ancestors for navigation without admitting their signals or changing global data', () => {
  const local = factoryBranch(resources, 'second');
  assert.deepEqual(local.resources.map(r => r.id), ['root', 'second', 'second-motor']);
  const selected = factoryCatalog(signals, connections, local.members);
  assert.deepEqual(selected.signals, [signals[1]]);
  assert.deepEqual(selected.connections, [connections[1]]);
  const all = factoryBranch(resources, '');
  assert.equal(all.resources, resources);
  assert.equal(factoryCatalog(signals, connections, all.members).signals, signals);
  assert.equal(signals.length, 4);
  assert.deepEqual(factoryCatalog(signals, connections, factoryBranch(resources, 'first').members).signals, [signals[0]]);
});

test('a missing factory or machine id cannot silently widen a catalog export', () => {
  for (const id of ['missing', 'first-motor']) {
    const selection = factoryBranch(resources, id);
    assert.deepEqual(selection.resources, []);
    assert.deepEqual(factoryCatalog(signals, connections, selection.members), { signals: [], connections: [] });
  }
});

test('selecting a factory removes incompatible deep links and preserves the current view', () => {
  const original = new URLSearchParams('view=live&resourceId=r&connectionId=c&signalId=s');
  const filtered = changeFactory(original, 'first');
  assert.equal(filtered.toString(), 'view=live&factoryId=first');
  assert.equal(changeFactory(filtered, '').toString(), 'view=live');
  assert.equal(original.get('signalId'), 's');
});

test('returning from history restores only the same navigation entry and authenticated session', () => {
  const session = { login: 'demo' };
  const view: CatalogReturn = {
    key: 'on-signals', page: 7, sortKey: 'quality', sortDir: 'desc',
    kind: 'all', quality: 'all', search: 'Motor', tree: 'all',
  };
  rememberCatalog(session, view);
  assert.deepEqual(previousCatalog(session, view.key), view);
  assert.equal(previousCatalog(session, 'other-entry'), undefined);
  assert.equal(previousCatalog({ login: 'demo' }, view.key), undefined);
  assert.equal(previousCatalog(null, view.key), undefined);
});
