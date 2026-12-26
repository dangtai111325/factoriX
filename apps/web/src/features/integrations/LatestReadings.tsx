import { formatValue } from '../../lib/format';
import { DataTable } from '../../components/common/DataTable';
import { StatusBadge } from '../../components/common/StatusBadge';

type Reading = {
  point_id: string; status?: string; value?: unknown; unit?: string;
  freshness?: string; quality?: string; usable?: boolean; acquired_at?: string; age_ms?: number;
};

export function LatestReadings({ payload }: { payload: unknown }) {
  if (!payload || typeof payload !== 'object') return null;
  const items = 'items' in payload && Array.isArray(payload.items) ? payload.items : [payload];
  const rows = items.filter((item): item is Reading => !!item && typeof item.point_id === 'string');
  return <div className="p-3">
    {!rows.length ? <p>No readings returned.</p> : <DataTable label="Latest readings" rows={rows} minWidth={620}
      rowKey={row => row.point_id} columns={[
        { key: 'point', label: 'Point ID', render: row => <code className="text-[12px]">{row.point_id}</code> },
        { key: 'value', label: 'Value', render: row => row.value == null ? '—' : <span className="break-words font-semibold">
          {formatValue(row.value)}{row.unit && <span className="ml-1 text-[0.85em] font-medium">{' '}{row.unit}</span>}
        </span> },
        { key: 'quality', label: 'Quality', render: row => <StatusBadge status={row.quality || 'UNKNOWN'} /> },
        { key: 'freshness', label: 'Freshness', render: row => <StatusBadge status={row.freshness || 'UNKNOWN'} /> },
        { key: 'age', label: 'Age', render: row => row.age_ms == null ? '—' : (row.age_ms / 1000).toLocaleString() + ' s' },
        { key: 'status', label: 'Use', render: row => row.status === 'NOT_AVAILABLE' ? 'Unavailable' :
          row.usable ? 'Usable' : 'Check reading' },
      ]} />}
  </div>;
}
