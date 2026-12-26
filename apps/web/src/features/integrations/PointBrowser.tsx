import { AppPointInspector } from './AppPointInspector';
import React, { useEffect, useState } from 'react';
import { Search } from 'lucide-react';
import { ApiError } from '../../api/client';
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
  }, [applicationId, assetId, query, cursor, onDenied]);

  const point = page?.items.find(item => item.id === selected);
  const modes = historyModes(point?.capabilities.history_modes);
  const activeMode = modes.includes(mode) ? mode : modes[0];
  return (
    <div id="data-points">
    <Card title="Data points" subtitle="Search the selected application's permitted sources.">
      <label className="relative block max-w-lg">
        <Search size={16} className="absolute left-3 top-2.5 text-[#657794]" aria-hidden="true" />
        <input className="fx-input w-full pl-9" aria-label="Search data points" placeholder="Search name or code"
          value={query} maxLength={256} onChange={e => { setInspect(false); setQuery(e.target.value); setCursors([null]); }} />
      </label>
      {loading && <p role="status" className="mt-3 text-[13px] text-[#657794]">Loading points…</p>}
      {error && <p role="alert" className="mt-3 text-[13px] text-[#A61119]">{error}</p>}
      {page && <>
        <div className="mt-3 max-h-80 overflow-auto rounded-lg border border-[#E3EAF3]">
          <table className="w-full text-left text-[13px] text-[#334568]">
            <thead className="sticky top-0 bg-[#F6F8FC] text-[#657794]">
              <tr><th className="p-2">Point</th><th className="p-2">Origin / asset</th><th className="p-2">Type / unit</th></tr>
            </thead>
            <tbody>{page.items.map(item => (
              <tr key={item.id} className={'border-t border-[#E3EAF3] ' + (selected === item.id ? 'bg-[#FEF2F2]' : '')}>
                <td className="p-2"><button type="button" aria-pressed={selected === item.id}
                  className="text-left font-semibold text-[#D9141D] hover:underline" onClick={() => setSelected(item.id)}>
                  {item.name || item.code}</button><span className="block text-xs">{item.code}</span></td>
                <td className="break-all p-2 text-xs">{item.origin_id}<span className="block">{item.asset_id || 'No asset'}</span></td>
                <td className="p-2">{item.data_type} · {item.unit || 'No unit'}</td>
              </tr>
            ))}</tbody>
          </table>
          {!page.items.length && <p className="p-3 text-[13px] text-[#657794]">No points match this search and scope.</p>}
        </div>
        <div className="mt-3 flex items-center gap-2">
          <Button size="sm" variant="secondary" disabled={cursors.length < 2}
            onClick={() => setCursors(old => old.slice(0, -1))}>Previous</Button>
          <span className="text-[13px] text-[#657794]">Page {cursors.length}</span>
          <Button size="sm" variant="secondary" disabled={!page.next_cursor}
            onClick={() => { if (page.next_cursor) setCursors(old => [...old, page.next_cursor]); }}>Next</Button>
        </div>
      </>}
      {point && <div className="mt-4 space-y-2 rounded-lg bg-[#F6F8FC] p-3 text-[13px] text-[#334568]">
        <h3 className="font-bold">{point.name || point.code}</h3>
        <p className="break-all">Point ID · <code>{point.id}</code></p>
        <p className="break-all">Source · {point.source_type} · <code>{point.source_id}</code>{point.field_id ? ' / ' + point.field_id : ''}</p>
        <p>Schema revision · {point.schema_revision}</p>
        <Button size="sm" variant="outline" onClick={()=>setInspect(true)}>Inspect point</Button>
        {inspect && <AppPointInspector key={point.id} applicationId={applicationId} pointId={point.id}
          canReadLatest={canReadLatest} canHistory={canHistory} onDenied={onDenied} onClose={()=>setInspect(false)}/>}
        <Button size="sm" disabled={!canReadLatest || !point.capabilities.latest} onClick={() => onLatest(point)}>Read latest</Button>
        {(!canReadLatest || !point.capabilities.latest) && <p>Latest values require values.read.</p>}
        {canHistory && activeMode && <div className="flex flex-wrap items-center gap-2">
          <label className="flex items-center gap-2">History mode
            <select className="fx-input" value={activeMode} onChange={e => setMode(e.target.value as HistoryMode)}>
              {modes.map(item => <option key={item} value={item}>{item}</option>)}
            </select>
          </label>
          <Button size="sm" variant="secondary" onClick={() => onHistory(point, activeMode)}>Query history</Button>
        </div>}
        {canHistory && !activeMode && <p>No supported history mode is available for this point.</p>}
      </div>}
    </Card>
    </div>
  );
}
