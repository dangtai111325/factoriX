import { formatTimestamp } from '../../lib/format';
import { InlineNotice } from '../../components/common/InlineNotice';
import { Download, Play, Square, X } from 'lucide-react';
import { Checkbox } from '../../components/common/FormControls';
import React, { useEffect, useMemo, useState } from 'react';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { SearchField } from '../../components/common/SearchPicker';
import { useApp } from '../../store/AppContext';
import { adminError } from './adminApi';
import { browserTraceSession, exportBrowserTrace, startBrowserTrace, stopBrowserTrace } from '../../lib/browserTrace';

export function BrowserTracePanel() {
  const { signals } = useApp();
  const [selected, setSelected] = useState<string[]>([]);
  const [query, setQuery] = useState('');
  const [session, setSession] = useState(browserTraceSession);
  const [lastId, setLastId] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    const timer = window.setInterval(() => setSession(browserTraceSession()), 2000);
    return () => window.clearInterval(timer);
  }, []);
  const signalLabels = useMemo(() => {
    const wanted = new Set(selected);
    return new Map(signals.filter(signal => wanted.has(signal.id)).map(signal => [signal.id, signal.name]));
  }, [signals, selected]);
  const matches = signals.filter(s => [s.name, s.key || '', s.resourcePath, s.originLabel || ''].some(v => v.toLowerCase().includes(query.trim().toLowerCase())));
  async function start() {
    setBusy(true); setError('');
    try { const info = await startBrowserTrace(selected); setSession(info); setLastId(info.id); }
    catch (err) { setError(adminError(err)); } finally { setBusy(false); }
  }
  async function stop() {
    setBusy(true); setError('');
    try { if (session) setLastId(session.id); await stopBrowserTrace(); setSession(null); }
    catch (err) { setError(adminError(err)); } finally { setBusy(false); }
  }
  async function download() {
    const id = session?.id || lastId; if (!id) return;
    setBusy(true); setError('');
    try { await exportBrowserTrace(id); } catch (err) { setError(adminError(err)); } finally { setBusy(false); }
  }
  return <Card title="Browser timing capture" subtitle="Opt-in diagnostic measurement for this browser tab. Requires live tracing on the server.">
    <div className="space-y-3 text-[13px]">
      <p>Captures frame receipt and Signals catalog DOM updates for up to 32 selected signals. No signal values are collected.</p>
      {session ? <div className="space-y-2">
        <InlineNotice tone="info">Capture active · {session.signal_ids.length} signals · session <span className="font-mono text-xs [overflow-wrap:anywhere]">{session.id}</span></InlineNotice>
        <p className="text-xs text-fx-muted">Lease expires {formatTimestamp(new Date(session.expires_at_ms).toISOString())} · hard end {formatTimestamp(new Date(session.hard_end_ms).toISOString())} (local).
          Keep this tab open. Background throttling can interrupt renewal.</p>
        <Button icon={<Square size={14} aria-hidden="true" />} size="sm" variant="danger" disabled={busy} onClick={() => void stop()}>Stop capture</Button>
      </div> : <>
        <p className="text-xs text-fx-muted">Search follows the current plant selection. Select all plants to search across plants.</p>
        <SearchField label="Search trace signals" placeholder="Name, path or origin" value={query} onChange={setQuery} />
        <div role="group" aria-label="Available trace signals" className="max-h-48 overflow-auto divide-y divide-fx-border rounded-control border border-fx-border">
          {matches.slice(0, 100).map(s => <label key={s.id} className="flex items-center gap-2 px-3 py-2 text-[13px]">
            <Checkbox className="shrink-0" checked={selected.includes(s.id)} disabled={selected.length >= 32 && !selected.includes(s.id)}
              onChange={e => setSelected(old => e.target.checked ? [...old, s.id] : old.filter(id => id !== s.id))} />
            <span className="min-w-0 break-words"><strong>{s.name}</strong><span className="block text-xs text-fx-muted">{s.resourcePath} · {s.originLabel || 'Local'}</span></span></label>)}
          {!matches.length && <p className="p-3 text-xs text-fx-muted">No matching signals.</p>}
        </div>
        {matches.length > 100 && <p className="text-xs text-fx-muted">Refine the search to see more matching signals.</p>}
        <div className="space-y-2">
          <p className="text-xs text-fx-muted" aria-live="polite">Selected {selected.length} / 32</p>
          {!!selected.length && <ul aria-label="Selected trace signals" className="space-y-1">
            {selected.map(id => <li key={id} className="flex items-center justify-between gap-2 rounded-control border border-fx-border px-3 py-1.5">
              <span className="min-w-0 break-words text-[13px]">{signalLabels.get(id) || <span className="font-mono text-xs [overflow-wrap:anywhere]">{id}</span>}</span>
              <Button type="button" size="sm" variant="ghost" icon={<X size={14} aria-hidden="true" />}
                aria-label={'Remove ' + (signalLabels.get(id) || id)} onClick={() => setSelected(old => old.filter(item => item !== id))}>Remove</Button>
            </li>)}
          </ul>}
        </div>
        <Button icon={<Play size={14} aria-hidden="true" />} size="sm" disabled={!selected.length || busy} onClick={() => void start()}>Start capture</Button>
      </>}
      {(session || lastId) && <Button icon={<Download size={14} aria-hidden="true" />} size="sm" variant="outline" disabled={busy} onClick={() => void download()}>Export metadata</Button>}
      {error && <InlineNotice className="my-2">{error}</InlineNotice>}
      <p className="text-xs text-fx-muted">Open Signals in this same tab to measure rendered rows. T7 records a DOM commit, not a painted pixel.
        Export regularly during long runs to avoid ring-buffer loss.</p>
    </div>
  </Card>;
}
