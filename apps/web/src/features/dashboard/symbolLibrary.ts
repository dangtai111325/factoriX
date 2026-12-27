import type { SymbolManifest } from './types';

export type SymbolShelf = { favorites: string[]; recent: string[] };
export type ShelfFilter = 'all' | 'favorites' | 'recent';

export const industryKeywords = {
  'Bulk solids': ['bulk solids', 'silo', 'hopper', 'conveyor_belt', 'fan', 'filter_unit', 'separator_unit'],
  Process: ['instruments', 'piping', 'valves', 'vessels', 'thermal', 'rupture_disc', 'pump_centrifugal', 'pump_pd', 'compressor', 'agitator'],
  Steam: ['steam', 'boiler', 'heat_exchanger', 'valve_gate', 'valve_check', 'valve_control', 'meter_pressure', 'meter_temperature', 'meter_flow'],
  Water: ['water', 'valve_butterfly', 'valve_gate', 'valve_check', 'valve_ball', 'vessel_vertical', 'tank_rectangular', 'pump_centrifugal', 'pump_pd', 'agitator', 'filter_unit', 'meter_flow', 'meter_level'],
  HVAC: ['hvac', 'fan', 'blower', 'ventilation_unit', 'heat_exchanger', 'cooling_tower', 'compressor', 'meter_temperature'],
  Power: ['electrical', 'motor', 'turbine'],
  Manufacturing: ['manufacturing', 'material_handling', 'safety_utility'],
};

export function readShelf(key: string): SymbolShelf {
  try {
    const parsed = JSON.parse(localStorage.getItem(key) || '{}');
    const ids = (list: unknown): string[] =>
      Array.isArray(list) ? [...new Set(list.filter((s): s is string => typeof s === 'string'))] : [];
    return { favorites: ids(parsed.favorites), recent: ids(parsed.recent).slice(0, 12) };
  } catch {
    return { favorites: [], recent: [] };
  }
}

export function updateShelf(shelf: SymbolShelf, id: string, action: 'toggle' | 'use'): SymbolShelf {
  const without = (ids: string[]) => ids.filter((item) => item !== id);
  if (action === 'use') return { ...shelf, recent: [id, ...without(shelf.recent)].slice(0, 12) };
  const favorites = shelf.favorites.includes(id) ? without(shelf.favorites) : [id, ...shelf.favorites];
  return { ...shelf, favorites };
}

function fold(text: string) {
  return text.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/đ/g, 'd').replace(/[_-]/g, ' ');
}

// Match common equipment tags exactly. For instance PT-101 should suggest a
// transmitter without returning every word containing the letters 'pt'.
const instrumentTags: Record<string, string[]> = {
  pt: ['transmitter'], tt: ['transmitter'], ft: ['meter_flow', 'transmitter'],
  lt: ['meter_level'], pi: ['meter_pressure'], ti: ['meter_temperature'],
  fi: ['meter_flow'], fe: ['orifice_plate'], pdt: ['transmitter_dp'], pdit: ['transmitter_dp'],
  dpt: ['transmitter_dp'], psv: ['valve_safety_relief'], srv: ['valve_safety_relief'],
  pcv: ['valve_control', 'valve_reducing'], prv: ['valve_reducing'], mov: ['valve_motorized'],
  fcv: ['valve_control'], tcv: ['valve_control'], lcv: ['valve_control'],
  ls: ['level_switch'], lsh: ['level_switch'], lsl: ['level_switch'], lshh: ['level_switch'], lsll: ['level_switch'],
  lic: ['loop_controller'], fic: ['loop_controller'], tic: ['loop_controller'], pic: ['loop_controller'],
};

export function filterSymbols(
  symbols: SymbolManifest[], query: string, industry: string, filter: ShelfFilter, shelf: SymbolShelf,
) {
  const keywords = industryKeywords[industry as keyof typeof industryKeywords];
  const normalized = fold(query).trim();
  const tag = /^([a-z]{2,4})(?:\s*\d+[a-z]?)?$/.exec(normalized)?.[1];
  const exact = tag && Object.prototype.hasOwnProperty.call(instrumentTags, tag) ? instrumentTags[tag] : undefined;
  const terms = normalized.split(/\s+/);
  const order = filter === 'all' ? null : shelf[filter];
  const matches = symbols.filter((symbol) => {
    if (order && !order.includes(symbol.id)) return false;
    const tags = [symbol.id, symbol.category, ...symbol.tags];
    if (keywords && !keywords.some((keyword) => tags.includes(keyword))) return false;
    if (exact) return exact.includes(symbol.id);
    const text = fold([symbol.display_name, ...tags].join(' '));
    return terms.every((term) => text.includes(term));
  });
  return order ? matches.sort((a, b) => order.indexOf(a.id) - order.indexOf(b.id)) : matches;
}
