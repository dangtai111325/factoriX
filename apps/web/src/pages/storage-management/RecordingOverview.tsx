import { assetCaption, cadence, formatRetention } from './recordingFormat';
import React, { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { Database, Shield } from 'lucide-react';
import { Button } from '../../components/common/Button';
import {
  listDatabases, listRecordingStreams, queryHistorianSeries,
  type HistorianSeriesResult, type RecordingPage, type RecordingStream, type TDDatabase,
} from '../../lib/storagePhysicalApi';
import { EmptyState, ErrorBanner, FilterBar, LoadingBlock, SearchInput, Segmented, TimeCell } from '../historian/hsUi';
import { historianLinkForSubtable } from '../historian/historianModel';

type Lane = 'managed' | 'raw';
type Props = {
  refreshVersion: number;
  onSelectObject: (id: string) => void;
  onOpenErrors: () => void;
};

const states: Record<string, string> = {
  INHERIT: 'Inherits Raw', OFF: 'Raw off', INSTALLATION_OFF: 'Installation off',
  ENABLED: 'Enabled', PENDING: 'Pending writes', ERROR: 'Write error',
  PAUSED: 'Paused', RETIRED: 'Retired', UNKNOWN: 'Unknown',
};
const selectStyle = 'min-w-0 max-w-full rounded-lg border border-[#D4DFEC] bg-white px-3 py-2 text-sm text-[#334568]';
const actionStyle = 'font-semibold text-[#155AA8] hover:underline focus-visible:underline';

function retention(db?: TDDatabase) {
  if (!db) return 'Unknown';
  return formatRetention(db.keep, db.retention_days);
}

function Evidence({ row, lane }: { row: RecordingStream; lane: Lane }) {
  const [series, setSeries] = useState<HistorianSeriesResult>();
  const [error, setError] = useState<unknown>();
  useEffect(() => {
    const controller = new AbortController();
    const end = Date.now();
    queryHistorianSeries({
      sources: [row.token], start: new Date(end - 900_000).toISOString(), end: new Date(end).toISOString(),
      mode: lane === 'raw' ? 'operational' : 'recorded', resolution: 'raw', max_points: 2000,
    }, controller.signal).then((res) => {
      if (controller.signal.aborted) return;
      const match = res.series_list.find((s) => s.series_key === row.token);
      if (match) setSeries(match);
      else setError(new Error('The selected series was not returned.'));
    }).catch((e) => { if (!controller.signal.aborted) setError(e); });
    return () => controller.abort();
  }, [row.token, lane]);
  if (error) return <ErrorBanner error={error} subject="stored samples" />;
  if (!series) return <LoadingBlock label="Reading stored samples…" />;
  const receipt = row.target_receipt;
  const physical = series.points.filter((p) => !p.virtual);
  const last = physical[physical.length - 1];
  return (
    <div className="flex flex-wrap gap-x-8 gap-y-2 py-2 text-xs">
      <div>
        <strong>Last 15 minutes · {lane === 'raw' ? 'Raw' : 'Stored'}</strong>
        {series.status !== 'OK' && series.status !== 'NO_DATA' ? <p>{series.status}</p>
          : series.downsampled ? <p>Only aggregates available. Open Historian to inspect the range.</p>
          : last ? <>
            <p>{physical.length.toLocaleString()} {physical.length === 1 ? 'sample' : 'samples'} returned{series.truncated ? ' · partial range' : ''}</p>
            <p>First returned <TimeCell iso={physical[0].ts} withDate /></p>
            <p>Last returned <TimeCell iso={last.ts} withDate /> · <span className="break-all">{String(last.value)}</span> {row.unit} · {last.quality || 'Quality unknown'}</p>
          </> : <p>No samples in this window. An unchanged value may not produce a new row.</p>}
      </div>
      {receipt && <div>
        <strong>Retained writer confirmations · entire subtable</strong>
        <p>First <TimeCell iso={receipt.first_ack} withDate /> · Last <TimeCell iso={receipt.last_ack} withDate /></p>
        <p>{receipt.pending} pending · {receipt.failed} failed</p>
      </div>}
      {row.raw_changed_at && <p>Raw policy changed <TimeCell iso={row.raw_changed_at} withDate /></p>}
    </div>
  );
}

export const RecordingOverview: React.FC<Props> = ({ refreshVersion, onSelectObject, onOpenErrors }) => {
  const [lane, setLane] = useState<Lane>('managed');
  const [search, setSearch] = useState('');
  const [kind, setKind] = useState('');
  const [status, setStatus] = useState('');
  const [page, setPage] = useState(1);
  const [retry, setRetry] = useState(0);
  const [data, setData] = useState<RecordingPage>();
  const [error, setError] = useState<unknown>();
  const [dbError, setDbError] = useState<unknown>();
  const [databases, setDatabases] = useState<TDDatabase[]>([]);
  const [selected, setSelected] = useState<string>();
  const raw = lane === 'raw';
  const dbIndex = useMemo(() => new Map(databases.map((d) => [d.physical_name, d])), [databases]);
  const reload = () => setRetry((r) => r + 1);

  useEffect(() => {
    const controller = new AbortController();
    setDbError(undefined);
    setDatabases([]);
    listDatabases(controller.signal).then((res) => {
      if (!controller.signal.aborted) setDatabases(res.items);
    }).catch((e) => { if (!controller.signal.aborted) setDbError(e); });
    return () => controller.abort();
  }, [refreshVersion, retry]);

  useEffect(() => {
    const controller = new AbortController();
    setError(undefined);
    setData(undefined);
    setSelected(undefined);
    const timer = window.setTimeout(() => {
      const params = new URLSearchParams({ lane, search: search.trim(), page: String(page) });
      if (kind) params.set('kind', kind);
      if (status) params.set('state', status);
      listRecordingStreams(params, controller.signal).then((result) => {
        if (controller.signal.aborted) return;
        if (!result.items.length && page > 1) setPage(1);
        else setData(result);
      }).catch((e) => { if (!controller.signal.aborted) setError(e); });
    }, search ? 250 : 0);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [lane, search, kind, status, page, refreshVersion, retry]);

  const userDbs = databases.filter((db) => !db.is_system && !db.is_tenant_default);
  const system = databases.find((db) => db.is_system || db.is_tenant_default);
  const pages = data ? Math.ceil(data.total / data.page_size) : 0;
  const filtered = Boolean(search.trim() || kind || status);
  return <div className="space-y-3">
    {dbError != null && <ErrorBanner subject="database retention" error={dbError} onRetry={reload} />}
    <div className="rounded-xl border border-[#D4DFEC] bg-white px-4 py-3 text-sm text-[#334568]">
      <div className="flex flex-wrap items-center gap-3">
        <Database size={16} /><strong>User databases</strong>
        {userDbs.map((db) => <button key={db.physical_name} className={actionStyle + ' min-w-0 text-left [overflow-wrap:anywhere]'}
          onClick={() => onSelectObject('db:' + db.physical_name)}>{db.display_name || db.physical_name}</button>)}
        {!userDbs.length && system && <span>None yet. Live and Raw work without a user database.</span>}
      </div>
      <details className="mt-2 border-t border-[#E3EAF3] pt-2 text-xs">
        <summary className="cursor-pointer font-semibold"><Shield className="inline" size={14} /> Operational History · System · Read-only</summary>
        <div className="mt-2 flex flex-wrap items-center gap-4">
          {system && <button className={actionStyle} onClick={() => onSelectObject('db:' + system.physical_name)}>{system.physical_name}</button>}
          <span>Retention · {retention(system)}</span>
          <span>Installation Raw · {data ? (data.raw_enabled ? 'Enabled' : 'Off') : 'Unknown'}</span>
          {system && <span>Observed <TimeCell iso={system.observed_at} withDate /></span>}
        </div>
      </details>
    </div>

    <FilterBar>
      <Segmented<Lane> ariaLabel="Recording source" value={lane}
        options={[{ id: 'managed', label: 'Managed' }, { id: 'raw', label: 'Local Raw' }]}
        onChange={(v) => { setLane(v); setPage(1); setKind(''); setStatus(''); }} />
      <SearchInput ariaLabel="Search recording sources" className="flex-1 basis-48" value={search}
        onChange={(v) => { setSearch(v.slice(0, 200)); setPage(1); }}
        placeholder={raw ? 'Signal or asset' : 'Asset, source, Edge or target'} />
      {!raw && <select className={selectStyle} aria-label="Source type" value={kind}
        onChange={(e) => { setKind(e.target.value); setPage(1); }}>
        <option value="">All sources</option><option value="signal">Signal</option><option value="model_field">Model field</option>
      </select>}
      <select className={selectStyle} aria-label="Recording status" value={status}
        onChange={(e) => { setStatus(e.target.value); setPage(1); }}>
        <option value="">All states</option>
        {(raw ? ['INHERIT', 'OFF', 'INSTALLATION_OFF'] : ['ENABLED', 'PENDING', 'PAUSED', 'ERROR', 'RETIRED', 'UNKNOWN'])
          .map((k) => <option value={k} key={k}>{states[k]}</option>)}
      </select>
    </FilterBar>
    <p className="text-xs text-[#526584]">
      {raw ? 'Raw follows the installation policy for local signals. Switching it off preserves earlier history and does not stop Managed recording.'
        : 'Enabled describes the configuration. Check samples to verify a column. Pending writes and errors refer to the whole subtable.'}
    </p>
    {error != null ? <ErrorBanner subject="recording streams" error={error} onRetry={reload} />
      : !data ? <LoadingBlock label="Loading recording streams…" />
      : !data.items.length ? <EmptyState
        title={filtered ? 'No matching streams' : raw ? 'No local signals' : 'No Managed bindings'}
        action={filtered && <Button variant="outline" size="sm" onClick={() => {
          setSearch(''); setKind(''); setStatus(''); setPage(1);
        }}>Clear filters</Button>}>
        {filtered ? 'Try another search or clear the filters.' : raw
          ? 'Shared Edge signals retain their own Raw policy at the source.'
          : 'Bind a signal or model field to a subtable to configure Managed recording.'}
      </EmptyState> : <>
        <div className="overflow-x-auto rounded-xl border border-[#D4DFEC] bg-white">
          <table className="fx-table">
            <thead><tr><th>Source</th><th>Target</th><th>Policy</th><th>Retention</th><th>State</th><th>Inspect</th></tr></thead>
            <tbody>{data.items.map((r) => {
              const history = raw ? '/historian/historian?' + new URLSearchParams({ sources: r.token, mode: 'operational', range: '24h' })
                : historianLinkForSubtable(r.token);
              const duplicate = r.raw_policy === 'INHERIT' && (raw ? Boolean(r.managed_count) : r.recording === 'ACTIVE' && r.binding_status === 'ACTIVE');
              return <React.Fragment key={r.token}>
                <tr>
                  <td><strong>{r.model_name ? [r.model_name, r.field_path].join(' · ') : r.signal_key || r.token}</strong>
                    <div className="text-xs text-[#526584]" title={r.origin_installation_id}>{[r.origin_label || 'Local', assetCaption(r.machine?.code, r.machine?.name), r.unit].filter(Boolean).join(' · ')}</div></td>
                  <td><button className={actionStyle} onClick={() => onSelectObject(raw ? 'db:' + r.database : 'subtable:' + r.database + '.' + r.subtable)}>
                    {raw ? 'Operational History' : r.database + '.' + r.subtable}</button>
                    <div className="text-xs">{raw ? 'System' : r.column}</div></td>
                  <td>{raw ? 'Raw' : (r.mode || 'Unknown').replace(/_/g, ' ')}
                    {r.interval_ms != null && <div>{cadence(r.interval_ms)}</div>}
                    {raw && r.expected_interval_ms != null && <div>Expected input · {cadence(r.expected_interval_ms)}</div>}
                    {!raw && r.raw_policy && <div>{states[r.raw_policy]}</div>}
                    {duplicate && <div className="text-xs font-semibold text-amber-800">Raw + Managed configured</div>}</td>
                  <td>{retention(dbIndex.get(r.database))}
                    {!raw && r.raw_policy && <div className="text-xs">Raw · {retention(system)}</div>}</td>
                  <td><strong>{states[r.state] || r.state}</strong>
                    {r.target_receipt?.failed ? <div><button className={actionStyle} onClick={onOpenErrors}>View errors</button></div> : null}</td>
                  <td><div className="flex flex-wrap gap-3">
                    <button className={actionStyle} aria-expanded={selected === r.token} onClick={() => setSelected(selected === r.token ? undefined : r.token)}>
                      {selected === r.token ? 'Close' : 'Check samples'}</button>
                    <Link className={actionStyle} to={history}>Historian</Link>
                  </div></td>
                </tr>
                {selected === r.token && <tr className="bg-slate-50"><td colSpan={6}><Evidence row={r} lane={lane} /></td></tr>}
              </React.Fragment>;
            })}</tbody>
          </table>
        </div>
        <div className="flex flex-wrap items-center justify-end gap-3 text-xs" aria-live="polite">
          <span>{data.total.toLocaleString()} {data.total === 1 ? 'stream' : 'streams'} · Page {page} of {pages}</span>
          <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</Button>
          <Button variant="outline" size="sm" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</Button>
        </div>
      </>}
  </div>;
};
