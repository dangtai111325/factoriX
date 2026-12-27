import React, { useMemo, useState } from 'react';
import { Card } from '../../components/common/Card';
import { TablePagination } from '../../components/common/DataTable';
import { SearchField } from '../../components/common/SearchPicker';
import type { EdgeMirrorTabsResponse } from '../../features/edge/types';
import { resourceChoices, searchResource } from '../../utils/resourceIdentity';

const PAGE = 50;
type Mirror = Pick<EdgeMirrorTabsResponse, 'resources' | 'signals'>;

export function mirrorSignalRows(mirror: Mirror, origin: string) {
  const tree = mirror.resources.map(resource => ({
    id: resource.center_id, parentId: resource.mapped_parent_id || undefined,
    code: resource.code, name: resource.name,
  }));
  const devices = new Map(resourceChoices(tree, tree, origin).map(({ id, label }) => [id, label]));
  return mirror.signals.map(signal => {
    const device = devices.get(signal.mapped_resource_id) || origin + ' · Device unavailable · ' + signal.mapped_resource_id;
    const text = [device, signal.key, signal.display_name].join(' ').toLowerCase();
    return { signal, device, text, compact: searchResource(text) };
  });
}

export function MirrorSignals({ mirror, origin }: { mirror: Mirror; origin: string }) {
  const [query, search] = useState('');
  const [page, setPage] = useState(0);
  const rows = useMemo(() => mirrorSignalRows(mirror, origin), [mirror, origin]);
  const filtered = useMemo(() => {
    const term = query.trim().toLowerCase();
    const compact = searchResource(term);
    return term ? rows.filter(row => row.text.includes(term) || (compact && row.compact.includes(compact))) : rows;
  }, [rows, query]);
  const pages = Math.max(1, Math.ceil(filtered.length / PAGE));
  const shown = Math.min(page, pages - 1);
  return <Card className="p-5 space-y-3">
    <h2 className="text-[15px] font-bold text-[#111B37]">Mirrored signals ({filtered.length} of {rows.length})</h2>
    <SearchField label="Search mirrored signals" value={query} onChange={text => { search(text); setPage(0); }}
      placeholder="Site, device or signal · e.g. UNIT-MAIN or temperature" />
    <div className="overflow-x-auto max-h-96">
      <table className="w-full text-left text-[12px]">
        <thead className="sticky top-0 bg-[#F8FAFC] border-b border-[#E3EAF3] text-[#657794] uppercase">
          <tr>
            <th className="px-3 py-2">Device path</th>
            <th className="px-3 py-2">Signal</th>
            <th className="px-3 py-2">Key</th>
            <th className="px-3 py-2">Type</th>
            <th className="px-3 py-2">Unit</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-[#EEF2F7]">
          {filtered.slice(shown * PAGE, (shown + 1) * PAGE).map(({ signal, device }) =>
            <tr key={signal.center_id}>
              <td className="px-3 py-2 min-w-[13rem] max-w-sm [overflow-wrap:anywhere]">{device}</td>
              <td className="px-3 py-2 font-medium text-[#111B37]">{signal.display_name}</td>
              <td className="px-3 py-2 font-mono">{signal.key}</td>
              <td className="px-3 py-2">{signal.data_type}</td>
              <td className="px-3 py-2">{signal.unit || '—'}</td>
            </tr>)}
          {!filtered.length && <tr><td colSpan={5} className="px-3 py-6 text-center text-fx-muted">
            {rows.length ? 'No matching signals. Try a shorter code or clear the search.' : 'No visible signals. Check sharing on the Edge and catalog sync.'}
          </td></tr>}
        </tbody>
      </table>
    </div>
    {pages > 1 && <TablePagination page={shown} count={pages} onPage={setPage} />}
  </Card>;
}
