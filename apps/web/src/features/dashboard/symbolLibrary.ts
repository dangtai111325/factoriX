import type { SymbolManifest } from './types';

export type SymbolShelf = { favorites: string[]; recent: string[] };
export type ShelfFilter = 'all' | 'favorites' | 'recent';

export const industryKeywords = {
  Cement: ['cement', 'silo', 'hopper', 'conveyor_belt', 'fan', 'filter_unit', 'separator_unit'],
  Water: ['vessel_vertical', 'tank_rectangular', 'pump_centrifugal', 'pump_pd', 'agitator', 'filter_unit', 'meter_flow', 'meter_level'],
  HVAC: ['fan', 'blower', 'ventilation_unit', 'heat_exchanger', 'cooling_tower', 'compressor', 'meter_temperature'],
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

export function filterSymbols(
  symbols: SymbolManifest[], query: string, industry: string, filter: ShelfFilter, shelf: SymbolShelf,
) {
  const keywords = industryKeywords[industry as keyof typeof industryKeywords];
  const terms = fold(query).trim().split(/\s+/);
  const order = filter === 'all' ? null : shelf[filter];
  const matches = symbols.filter((symbol) => {
    if (order && !order.includes(symbol.id)) return false;
    const tags = [symbol.id, symbol.category, ...symbol.tags];
    if (keywords && !keywords.some((keyword) => tags.includes(keyword))) return false;
    const text = fold([symbol.display_name, ...tags].join(' '));
    return terms.every((term) => text.includes(term));
  });
  return order ? matches.sort((a, b) => order.indexOf(a.id) - order.indexOf(b.id)) : matches;
}
