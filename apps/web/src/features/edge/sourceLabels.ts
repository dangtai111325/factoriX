export type ResourceRow = { id: string; parent_id?: string | null; code: string; name: string; status?: string };
export type SignalRow = {
  id: string; resource_id: string; key: string; display_name?: string; unit?: string | null;
  data_type?: string; status?: string;
};

export function resourcePaths(resources: ResourceRow[]) {
  const parents = new Map(resources.map((r) => [r.id, r]));
  const path = (id: string) => {
    const names: string[] = [];
    const seen = new Set<string>();
    let row = parents.get(id);
    while (row && !seen.has(row.id)) {
      seen.add(row.id);
      names.push(row.code && row.code !== row.name ? `${row.name} (${row.code})` : row.name);
      row = row.parent_id ? parents.get(row.parent_id) : undefined;
    }
    return names.reverse().join(' / ');
  };
  return new Map(resources.map((r) => [r.id, path(r.id)]));
}

export function signalLabel(paths: Map<string, string>, s: Omit<SignalRow, 'id'>) {
  const name = s.display_name && s.display_name !== s.key ? `${s.display_name} (${s.key})` : s.key;
  const detail = [s.data_type, s.unit].filter(Boolean).join(' · ');
  return [paths.get(s.resource_id) || s.resource_id, [name, detail].filter(Boolean).join(' · ')].filter(Boolean).join(' / ');
}
