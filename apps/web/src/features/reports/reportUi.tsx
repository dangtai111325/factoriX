import { TextInput as InputControl } from '../../components/common/FormControls';
import { InlineNotice } from '../../components/common/InlineNotice';
import React, { useEffect, useState } from 'react';
import { Button } from '../../components/common/Button';
import { reportError, reportGet } from './reportApi';
import { displayUtc, initialRange, utcRange } from './reportModel';
import type { Page, TimeRange } from './reportTypes';

export function useReportPage<T>(path: string | null, refresh = 0) {
  const [result, setResult] = useState<{ path: string; data: Page<T> } | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    setLoading(true); setError('');
    const timer = window.setTimeout(() => {
      reportGet<Page<T>>(path, controller.signal).then(data => {
        if (!controller.signal.aborted) setResult({ path, data });
      }).catch(err => { if (!controller.signal.aborted) setError(reportError(err)); })
        .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    }, 150);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [path, refresh]);
  return { page: result?.path === path ? result.data : null, error, loading };
}
export function PageControls({ cursors, next, setCursors }: {
  cursors: (string | null)[]; next: string | null | undefined; setCursors: React.Dispatch<React.SetStateAction<(string | null)[]>>;
}) {
  if (cursors.length === 1 && !next) return null;
  return <nav aria-label="Report pages" className="flex flex-wrap items-center justify-end gap-3 py-2 text-[13px] text-fx-muted">
    <Button size="sm" variant="outline" disabled={cursors.length <= 1} onClick={() => setCursors(old => old.slice(0, -1))}>Previous</Button>
    <span aria-live="polite">Page {cursors.length}</span>
    <Button size="sm" variant="outline" disabled={!next} onClick={() => { if (next) setCursors(old => [...old, next]); }}>Next</Button>
  </nav>;
}
export function RangeInputs({ maxDays, onRange, label = 'UTC range' }: {
  maxDays: number; onRange: (range: TimeRange | null) => void; label?: string;
}) {
  const [initial] = useState(initialRange);
  const [from, setFrom] = useState(initial.from);
  const [to, setTo] = useState(initial.to);
  const [error, setError] = useState('');
  const callback = React.useRef(onRange); callback.current = onRange;
  useEffect(() => {
    try { callback.current(utcRange(from, to, 'UTC', maxDays)); setError(''); }
    catch (err) { callback.current(null); setError(err instanceof Error ? err.message : 'Invalid range.'); }
  }, [from, to, maxDays]);
  return <fieldset className="space-y-2">
    <legend className="font-semibold text-sm">{label}</legend>
    <div className="grid gap-2 sm:grid-cols-2">
      <label className="fx-field-label">From (UTC)<InputControl type="datetime-local" className="mt-1" value={from} onChange={e => setFrom(e.target.value)} /></label>
      <label className="fx-field-label">To, exclusive (UTC)<InputControl type="datetime-local" className="mt-1" value={to} onChange={e => setTo(e.target.value)} /></label>
    </div>{error && <InlineNotice>{error}</InlineNotice>}
  </fieldset>;
}
export function RangeText({ range }: { range: TimeRange }) {
  return <span className="tabular-nums">
    <span className="inline-block">{displayUtc(range.from)}</span> – <span className="inline-block">{displayUtc(range.to)}</span>
  </span>;
}
