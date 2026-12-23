export interface StorageHit {
  id: string;
  physical_name: string;
  display_name?: string;
  object_type: string;
  parent_name?: string;
  status?: string;
}

export interface StoragePage {
  query: string;
  items: StorageHit[];
  total: number;
}

// Filter before rendering. The keyboard handler and the menu must see the same page,
// even on the render before the previous request's effect cleanup runs.
export function viewStorageSearch(query: string, page: StoragePage | null) {
  if (query.length < 2) return { items: [], total: 0, loading: false };
  if (page?.query !== query) return { items: [], total: 0, loading: true };
  return { items: page.items, total: page.total, loading: false };
}
