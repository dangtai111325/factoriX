import { formatTimestamp } from '../../lib/format';
import { InlineNotice } from '../../components/common/InlineNotice';
import { Download, Play, Square } from 'lucide-react';
import { Checkbox } from '../../components/common/FormControls';
import React, { useEffect, useState } from 'react';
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
        <InlineNotice tone="info">Capture active · {session.signal_ids.length} signals · session {session.id}</InlineNotice>
        <p className="text-xs text-fx-muted">Lease expires {formatTimestamp(new Date(session.expires_at_ms).toISOString())} · hard end {formatTimestamp(new Date(session.hard_end_ms).toISOString())} (local).
          Keep this tab open. Background throttling can interrupt renewal.</p>
        <Button icon={<Square size={14} aria-hidden="true" />} size="sm" variant="danger" disabled={busy} onClick={() => void stop()}>Stop capture</Button>
      </div> : <>
        <SearchField label="Search trace signals" placeholder="Name, path or origin" value={query} onChange={setQuery} />
        <div className="max-h-48 overflow-auto divide-y divide-fx-border rounded-control border border-fx-border">
          {matches.slice(0, 100).map(s => <label key={s.id} className="text-xs flex items-center gap-2 px-3 py-2">
            <Checkbox checked={selected.includes(s.id)} disabled={selected.length >= 32 && !selected.includes(s.id)}
              onChange={e => setSelected(old => e.target.checked ? [...old, s.id] : old.filter(id => id !== s.id))} />
            <span className="min-w-0 break-words"><strong>{s.name}</strong><span className="block text-xs text-fx-muted">{s.resourcePath} · {s.originLabel || 'Local'}</span></span></label>)}
          {!matches.length && <p>No matching signals.</p>}
        </div>
        {matches.length > 100 && <p className="text-xs text-fx-muted">Refine the search to see more matching signals.</p>}
        <p className="text-xs">Selected {selected.length} / 32</p>
        <Button icon={<Play size={14} aria-hidden="true" />} size="sm" disabled={!selected.length || busy} onClick={() => void start()}>Start capture</Button>
      </>}
      {(session || lastId) && <Button icon={<Download size={14} aria-hidden="true" />} size="sm" variant="outline" disabled={busy} onClick={() => void download()}>Export metadata</Button>}
      {error && <InlineNotice className="my-2">{error}</InlineNotice>}
      <p className="text-xs text-fx-muted">Open Signals in this same tab to measure rendered rows. T7 records a DOM commit, not a painted pixel.
        Export regularly during long runs to avoid ring-buffer loss.</p>
    </div>
  </Card>;
}
