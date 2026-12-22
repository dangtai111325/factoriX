import test from 'node:test';
import assert from 'node:assert/strict';
import { filterSymbols, updateShelf, type SymbolShelf } from '../src/features/dashboard/symbolLibrary';
import { normalizedPort, resolveEndpoint } from '../src/features/dashboard/canvas/connectionGeometry';
import type { CanvasObject, SymbolManifest } from '../src/features/dashboard/types';

const top = { id: 'top', x: 50, y: 0 };
const tank = {
  id: 'tank', port_space: 'view_box_v1', view_box: [0, 0, 100, 160], ports: [top],
  display_name: 'Tank', category: 'vessels', tags: ['bồn đứng'],
} as SymbolManifest;
const belt = { ...tank, id: 'belt', display_name: 'Belt Weigh Feeder', tags: ['cân băng định lượng', 'cement'] };

test('view box anchors stay aligned on resize, rotation and absolute legacy paths', () => {
  const objects = new Map([['a', { geometry: { x: 30, y: 10, w: 200, h: 100, rotation: 90 }, symbol_ref: { id: 'tank' } } as CanvasObject]]);
  const symbols = new Map([['tank', tank]]);
  const ep = { object_id: 'a', port_id: 'top' };
  assert.deepEqual(resolveEndpoint(ep, objects, symbols, false), [130, 10]);
  assert.deepEqual(resolveEndpoint(ep, objects, symbols, true).map(Math.round), [180, 60]);
  assert.deepEqual(resolveEndpoint({ x: 42, y: 9 }, objects, symbols, true), [42, 9]);
  assert.deepEqual(normalizedPort({ ...tank, port_space: undefined }, { ...top, x: 0.5 }), [0.5, 0]);
  assert.deepEqual(normalizedPort({ ...tank, view_box: [10, -20, 80, 40] }, top), [0.5, 0.5]);
});

test('Vietnamese aliases, accentless words, category and industry compose with favorites', () => {
  const shelf = updateShelf({ recent: [], favorites: [] }, belt.id, 'toggle');
  for (const query of ['can bang', 'Cân Băng', 'dinh luong', 'weigh feeder']) {
    assert.deepEqual(filterSymbols([tank, belt], query, 'Cement', 'favorites', shelf), [belt]);
  }
  assert.deepEqual(filterSymbols([tank, belt], 'bon dung', '', 'all', shelf), [tank]);
  assert.deepEqual(filterSymbols([tank, belt], '', 'Water', 'favorites', shelf), []);
  assert.deepEqual(updateShelf(shelf, belt.id, 'toggle').favorites, []);
});

test('recent list deduplicates, drops unavailable symbols and keeps only twelve IDs', () => {
  let shelf: SymbolShelf = { recent: [], favorites: [] };
  for (const id of [...Array.from({ length: 15 }, (_, i) => String(i)), 'belt', 'tank', 'belt']) {
    shelf = updateShelf(shelf, id, 'use');
  }
  assert.equal(shelf.recent.length, 12);
  assert.deepEqual(filterSymbols([tank, belt], '', '', 'recent', shelf), [belt, tank]);
});
