import { catalogSearch } from '../src/lib/catalogSearch';
import test from 'node:test';
import assert from 'node:assert/strict';
import type { SignalItem } from '../src/types';
import { exportSelection, indexResources, matchesSignal, signalCsv, sortSignals } from '../src/pages/08_SignalsCatalog/signalCatalog';

const resources = indexResources([
  { id: 'plant', code: 'P1', name: 'Factory' },
  { id: 'machine', parentId: 'plant', code: 'RM-201', name: 'Raw Mill' },
]);

function signal(n: number): SignalItem {
  return {
    id: String(n), key: 'S' + n, name: 'feed', tag: 'feed', resourceId: 'machine', resourcePath: '',
    quality: 'GOOD', dataType: 'number', lastUpdated: '', sourceConnectionId: 'conn', sourceConnectionName: 'OPC UA',
    originLabel: 'Edge 01', originInstallationId: 'one', originId: 'remote-' + n, value: -42,
  };
}

test('1,029 signals remain searchable and exportable in numeric order across pages', () => {
  const all = Array.from({ length: 1029 }, (_, i) => signal(1029 - i));
  const sorted = sortSignals(all, resources.byId, 'signal', 'asc');
  const ids = ['999', '1000', '1001', '1029'];
  assert.deepEqual(ids.map(id => sorted[Number(id) - 1].id), ids);
  assert.equal(signalCsv(exportSelection(sorted, new Set()), resources.byId).split('\r\n').length, 1030);
  assert.deepEqual(exportSelection(sorted, new Set(ids)).map(s => s.id), ids);
  const query = catalogSearch('s1029', sorted);
  const found = sorted.filter(s => matchesSignal(s, resources.byId.get(s.resourceId), query));
  assert.deepEqual(found.map(s => s.id), ['1029']);
  assert.equal(exportSelection(found, new Set(['999'])).length, 0);
  for (const q of ['edge 01', 'raw mill', 'rm-201', 'opc ua']) assert.ok(matchesSignal(found[0], resources.byId.get('machine'), catalogSearch(q, sorted)));
});

test('export distinguishes mirrored lookalikes and treats units and labels as text', () => {
  const one = { ...signal(1), unit: 'm³/h', displayName: '  =1+1' };
  const two = { ...signal(1), id: '2', originLabel: 'Edge 02', originInstallationId: 'two', unit: '' };
  const [, first, second] = signalCsv([one, two], resources.byId).split('\r\n');
  assert.ok(first.includes("'  =1+1"));
  assert.ok(first.includes('"-42","m³/h"'));
  assert.ok(first.includes('"Edge 01","OPC UA","RM-201","1","one","remote-1"'));
  assert.ok(second.includes('"-42",""'));
  assert.ok(second.includes('"Edge 02","OPC UA","RM-201","2","two","remote-1"'));
});

test('a cycle or missing parent does not duplicate subtree counts', () => {
  assert.deepEqual([...resources.ancestors.get('machine')!], ['machine', 'plant']);
  const broken = indexResources([
    { id: 'a', name: 'A', code: 'A', parentId: 'b' },
    { id: 'b', name: 'B', code: 'B', parentId: 'a' },
    { id: 'c', name: 'C', code: 'C', parentId: 'other' },
  ]);
  assert.deepEqual([...broken.ancestors.get('a')!], ['a', 'b']);
  assert.deepEqual([...broken.ancestors.get('c')!], ['c']);
});

test('global, graph and signal search distinguish exact labels even when the asset contains the same digits', () => {
  const origins = ['Edge 01', 'Edge 02', 'Edge 01 South'].map(originLabel => ({ originLabel }));
  const find = catalogSearch('SL-401  Edge 01', origins);
  assert.equal(find('Edge 01', 'SL-401 Z04'), true);
  assert.equal(find('Edge 02', 'SL-401 Z04'), false);
  assert.equal(find('Edge 01 South', 'SL-401 Z04'), false);
  assert.equal(find('Edge 01', 'RM-201 Z01'), false);
  assert.ok(catalogSearch('edge 01 south SL-401', origins)('Edge 01 South', 'SL-401'));
  assert.ok(catalogSearch('sl-401', origins)('Edge 02', 'SL-401'));
  assert.ok(catalogSearch('z04 sl-401', [])(undefined, 'SL-401 · Z04'));
});

test('source timestamps never stand in for change evidence on mirrors', () => {
  const sourceTime = '2026-12-22T15:00:00Z';
  const changed = '2026-12-18T00:00:00Z';
  const known = { ...signal(1), lastValueChangedAt: changed };
  const unknown = { ...signal(2), sourceTime, lastAcquiredAt: sourceTime };
  assert.deepEqual(sortSignals([unknown, known], resources.byId, 'change', 'desc'), [known, unknown]);
  const [, first, second] = signalCsv([known, unknown], resources.byId).split('\r\n');
  assert.equal(first.split(',')[7], '"' + changed + '"');
  assert.equal(second.split(',')[6], '"' + sourceTime + '"');
  assert.equal(second.split(',')[7], '""');
});

test('live timestamp sorting resolves each key once, keeps ties stable and leaves input untouched', () => {
  let reads = 0;
  const rows = [3, 1, 2, 4].map(n => ({
    ...signal(n),
    get lastAcquiredAt() {
      reads++;
      return n === 4 ? 'invalid' : n === 1 ? '2026-01-01T00:00:00Z' : '2026-02-01T00:00:00Z';
    },
  }));
  const result = sortSignals(rows, resources.byId, 'read', 'desc');
  assert.deepEqual(result.map(row => row.id), ['3', '2', '1', '4']);
  assert.deepEqual(rows.map(row => row.id), ['3', '1', '2', '4']);
  assert.equal(reads, rows.length);
});
