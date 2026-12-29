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
const belt = { ...tank, id: 'belt', display_name: 'Belt Weigh Feeder', tags: ['cân băng định lượng', 'bulk solids'] };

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
    assert.deepEqual(filterSymbols([tank, belt], query, 'Bulk solids', 'favorites', shelf), [belt]);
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

test('instrument tags ignore loop numbers without bypassing the selected industry or favorites', () => {
  const shelf = { favorites: ['steam_trap'], recent: [] };
  const symbols = [
    { ...tank, id: 'steam_trap', category: 'piping', tags: ['steam', 'bẫy hơi'] },
    { ...tank, id: 'transmitter_dp', category: 'instruments', tags: ['steam', 'chênh áp'] },
    { ...tank, id: 'transmitter', category: 'instruments', tags: ['field'] },
    { ...tank, id: 'valve_safety_relief', category: 'valves', tags: ['steam', 'psv'] },
  ];
  const find = (term: string, industry = 'Process') => filterSymbols(symbols, term, industry, 'all', shelf).map(s => s.id);
  assert.deepEqual(find('bay hoi', 'Steam'), ['steam_trap']);
  assert.deepEqual(find('pdt_101B'), ['transmitter_dp']);
  assert.deepEqual(find('chênh áp'), ['transmitter_dp']);
  assert.deepEqual(find('PT-101'), ['transmitter']);
  assert.deepEqual(find('PSV432'), ['valve_safety_relief']);
  assert.deepEqual(find('PT', 'Bulk solids'), []);
  assert.deepEqual(filterSymbols(symbols, 'pt', 'Process', 'favorites', shelf), []);
  assert.deepEqual(find('PT-XYZ'), []);
});

const instrumentSuggestions: Record<string, string[]> = {
  PT: ['transmitter'], TT: ['transmitter'], FT: ['transmitter', 'meter_flow'],
  LT: ['meter_level'], PI: ['meter_pressure'], TI: ['meter_temperature'],
  FI: ['meter_flow'], FE: ['orifice_plate'],
  PDT: ['transmitter_dp'], PDIT: ['transmitter_dp'], DPT: ['transmitter_dp'],
  PSV: ['valve_safety_relief'], SRV: ['valve_safety_relief'],
  PCV: ['valve_reducing', 'valve_control'], PRV: ['valve_reducing'], MOV: ['valve_motorized'],
  FCV: ['valve_control'], TCV: ['valve_control'], LCV: ['valve_control'],
  LS: ['level_switch'], LSH: ['level_switch'], LSL: ['level_switch'],
  LSHH: ['level_switch'], LSLL: ['level_switch'],
  LIC: ['loop_controller'], FIC: ['loop_controller'], TIC: ['loop_controller'], PIC: ['loop_controller'],
};

test('all 28 instrument aliases preserve catalog order across case and loop-number formats', () => {
  const ids = new Set(Object.values(instrumentSuggestions).flat());
  const symbols = [...ids].map(id => ({ ...tank, id, category: 'instruments' }));
  const shelf = { favorites: [], recent: [] };
  for (const [alias, expected] of Object.entries(instrumentSuggestions)) {
    for (const query of [alias, alias.toLowerCase(), alias + '101', alias.toLowerCase() + '-101b', alias + '_42A']) {
      const matches = filterSymbols(symbols, query, 'Process', 'all', shelf);
      assert.deepEqual(matches.map(s => s.id), expected, query);
    }
  }
});

test('multi-result aliases follow shelf order and intersect industry and saved IDs', () => {
  const symbols = ['transmitter', 'meter_flow'].map(id => ({ ...tank, id, category: 'instruments' }));
  const shelf = { favorites: ['transmitter'], recent: ['meter_flow', 'missing', 'transmitter'] };
  assert.deepEqual(filterSymbols(symbols, 'FT-201', 'Process', 'recent', shelf), [symbols[1], symbols[0]]);
  assert.deepEqual(filterSymbols(symbols, 'ft201', 'Water', 'recent', shelf), [symbols[1]]);
  assert.deepEqual(filterSymbols(symbols, 'FT', 'Process', 'favorites', shelf), [symbols[0]]);
  assert.deepEqual(filterSymbols(symbols, 'FT', 'Water', 'favorites', shelf), []);
});

test('old and new library names find the same IDs on both shelves', () => {
  const names = [
    ['loop_controller', 'Loop Controller', 'Loop Controller (Main Panel)'],
    ['sight_glass', 'Sight Glass', 'In-line Sight Glass'],
    ['pipe_elbow', 'Pipe Elbow 90', '90° Pipe Elbow'],
    ['workstation', 'Workstation / Station', 'Workstation', 'workstation / station'],
    ['valve_control', 'Control Valve (Diaphragm)', 'Control Valve (Diaphragm Actuator)', '(diaphragm)'],
    ['rupture_disc', 'Rupture Disc', 'Pressure Rupture Disc'],
  ];
  const symbols = names.map(([id, , display_name, keyword]) => ({
    ...tank, id, display_name, tags: keyword ? [keyword] : [],
  }));
  symbols.push({ ...tank, id: 'machine_enclosure', display_name: 'Machine Enclosure / Cell', tags: ['workstation'] });
  const ids = symbols.map(s => s.id);
  const shelf = { favorites: ids, recent: [...ids].reverse() };
  for (const [id, oldName, newName] of names) {
    for (const query of [oldName, newName]) {
      for (const filter of ['all', 'favorites', 'recent'] as const) {
        const matches = filterSymbols(symbols, query, '', filter, shelf);
        const expected = id === 'workstation' ? [id, 'machine_enclosure'] : [id];
        assert.deepEqual(matches.map(s => s.id).sort(), expected.sort(), query);
      }
    }
  }
});
