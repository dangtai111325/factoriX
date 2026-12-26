import { Select as SelectControl } from '../../components/common/FormControls';
import { AppPointInspector } from './AppPointInspector';
import React, { useEffect, useState } from 'react';
import { Activity, History, ScanSearch } from 'lucide-react';
import { ApiError } from '../../api/client';
import { SearchField } from '../../components/common/SearchPicker';
import { DataTable } from '../../components/common/DataTable';
import { InlineNotice } from '../../components/common/InlineNotice';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { searchPoints, type Point, type PointPage } from './explorerApi';
import { historyModes, type HistoryMode } from './explorerHistory';

export function PointBrowser({ applicationId, assetId, canReadLatest, canHistory, onLatest, onHistory, onDenied }: {
  applicationId: string; assetId?: string; canReadLatest: boolean; canHistory: boolean; onLatest: (point: Point) => void;
  onHistory: (point: Point, mode: HistoryMode) => void; onDenied: () => void;
}) {
  const [query, setQuery] = useState('');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [page, setPage] = useState<PointPage | null>(null);
  const [retry, setRetry] = useState(0);
  const [selected, setSelected] = useState('');
  const [inspect,setInspect]=useState(false);
  const [mode, setMode] = useState<HistoryMode>('operational');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const cursor = cursors[cursors.length - 1];

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setPage(null);
    setError('');
    setSelected('');
    const timer = window.setTimeout(() => {
      searchPoints(applicationId, query.trim(), cursor, controller.signal, assetId).then(next => {
        if (!controller.signal.aborted) setPage(next);
      }).catch(err => {
        if (controller.signal.aborted) return;
        if (err instanceof ApiError && err.status === 409 && cursor) {
          setCursors([null]);
          return;
        }
        setError(err instanceof Error ? err.message : 'Could not load points.');
        if (err instanceof ApiError && [401, 403].includes(err.status)) onDenied();
      }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    }, 250);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [applicationId, assetId, query, cursor, onDenied, retry]);

  const point = page?.items.find(item => item.id === selected);
  const modes = historyModes(point?.capabilities.history_modes);
  const activeMode = modes.includes(mode) ? mode : modes[0];
  return (
    <div id="data-points">
    <Card title="Data points" subtitle="Search the selected application's permitted sources.">
      <div className="mb-4 max-w-sm">
        <SearchField label="Search data points" placeholder="Search name or code" value={query}
          onChange={value => { setInspect(false); setQuery(value); setCursors([null]); }} />
      </div>
      {loading && <p role="status" className="py-3 text-fx-muted">Loading points…</p>}
      {error && <InlineNotice>{error} <Button size="sm" variant="outline" onClick={() => setRetry(n => n + 1)}>Retry</Button></InlineNotice>}
      {page && <>
        {page.items.length ? <div className="max-h-80 overflow-auto">
          <DataTable label="Data points" minWidth={660} rows={page.items} rowKey={item => item.id} columns={[
            { key: 'name', label: 'Point', render: item => <button type="button" aria-pressed={selected === item.id}
              className={'text-left font-semibold hover:text-fx-primary ' + (selected === item.id ? 'text-fx-primary' : 'text-fx-ink')}
              onClick={() => { setInspect(false); setSelected(item.id); }}>
              {item.name || item.code}
              {item.name && item.code !== item.name && <span className="block text-[12px] font-normal text-fx-muted">{item.code}</span>}
            </button> },
            { key: 'origin', label: 'Origin / asset', render: item => <div className="text-[12px]">
              <code>{item.origin_id}</code>{item.asset_id && <code className="block text-fx-muted">{item.asset_id}</code>}
            </div> },
            { key: 'type', label: 'Type / unit', render: item => <>{item.data_type} · {item.unit || 'No unit'}</> },
            { key: 'actions', label: 'Actions', className: 'text-right', render: item =>
              <Button size="sm" variant="outline" icon={<ScanSearch size={14} />} onClick={() => { setSelected(item.id); setInspect(true); }}>Inspect</Button> },
          ]} />
        </div> : <p className="py-6 text-center text-fx-muted">No points match this search and scope.</p>}
        {(cursors.length > 1 || page.next_cursor) && <div className="mt-3 flex items-center justify-end gap-2">
          <Button size="sm" variant="secondary" disabled={cursors.length < 2}
            onClick={() => setCursors(old => old.slice(0, -1))}>Previous</Button>
          <span className="text-[13px] text-fx-muted">Page {cursors.length}</span>
          <Button size="sm" variant="secondary" disabled={!page.next_cursor}
            onClick={() => { if (page.next_cursor) setCursors(old => [...old, page.next_cursor]); }}>Next</Button>
        </div>}
      </>}
      {point && <div className="mt-4 space-y-2 rounded-control bg-fx-app-bg p-3 text-[13px] text-fx-body">
        <h3 className="font-bold">{point.name || point.code}</h3>
        <p className="break-all">Point ID · <code>{point.id}</code></p>
        <p className="break-all">Source · {point.source_type} · <code>{point.source_id}</code>{point.field_id ? ' / ' + point.field_id : ''}</p>
        <p>Schema revision · {point.schema_revision}</p>
        <div className="flex flex-wrap items-center gap-2">
        {inspect && <AppPointInspector key={point.id} applicationId={applicationId} pointId={point.id}
          canReadLatest={canReadLatest} canHistory={canHistory} onDenied={onDenied} onClose={()=>setInspect(false)}/>}
        <Button size="sm" icon={<Activity size={14} />} disabled={!canReadLatest || !point.capabilities.latest} onClick={() => onLatest(point)}>Read latest</Button>
        {(!canReadLatest || !point.capabilities.latest) && <p>Latest values require permission to read current values.</p>}
        {canHistory && activeMode && <div className="flex flex-wrap items-center gap-2">
          <label className="fx-field-label flex items-center gap-2">History mode
            <SelectControl value={activeMode} onChange={e => setMode(e.target.value as HistoryMode)}>
              {modes.map(item => <option key={item} value={item}>{item}</option>)}
            </SelectControl>
          </label>
          <Button size="sm" variant="secondary" icon={<History size={14} />} onClick={() => onHistory(point, activeMode)}>Query history</Button>
        </div>}
        </div>
        {canHistory && !activeMode && <p>No supported history mode is available for this point.</p>}
      </div>}
    </Card>
    </div>
  );
}
