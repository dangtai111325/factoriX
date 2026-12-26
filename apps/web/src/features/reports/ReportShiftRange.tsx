import { TextInput as InputControl, Select as SelectControl } from '../../components/common/FormControls';
import { issueLabel } from './reportLabels';
import { InlineNotice } from '../../components/common/InlineNotice';
import React, { useEffect, useState } from 'react';
import { Button } from '../../components/common/Button';
import { SearchField } from '../../components/common/SearchPicker';
import { previewShift, reportGet, reportError, reportUrl } from './reportApi';
import { PageControls, RangeText, useReportPage } from './reportUi';
import type { Page, Shift, ShiftDraft, ShiftPreview, TimeRange } from './reportTypes';

function shiftDraft(s: Shift): ShiftDraft {
  return { name: s.name, factory_id: s.factory_id, timezone: s.timezone, periods: s.periods };
}

export function ShiftPicker({ value, onChange }: { value: string | null; onChange: (id: string | null) => void }) {
  const [query, setQuery] = useState('');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const { page, loading, error } = useReportPage<Shift>(reportUrl('/shifts', { q: query.trim(), limit: '50', cursor: cursors[cursors.length - 1] }));
  return <fieldset className="space-y-2"><legend className="text-sm font-semibold">Production shift</legend>
    <SearchField label="Search shifts" placeholder="Shift name" value={query} onChange={q => { setQuery(q); setCursors([null]); }} />
    <label className="fx-field-label block">Saved shift definition
      <SelectControl className="mt-1" value={value || ''} onChange={e => onChange(e.target.value || null)}>
        <option value="">No shift</option>
        {value && !page?.items.some(s => s.id === value) && <option value={value}>Selected shift · {value}</option>}
        {page?.items.map(s => <option key={s.id} value={s.id}>{s.name} · {s.timezone}</option>)}
      </SelectControl>
    </label>
    {loading && <p role="status">Loading shifts…</p>}{error && <InlineNotice>{error}</InlineNotice>}
    <PageControls cursors={cursors} next={page?.next_cursor} setCursors={setCursors} />
  </fieldset>;
}

async function findShift(id: string, signal: AbortSignal): Promise<Shift> {
  let cursor: string | null = null;
  const seen = new Set<string>();
  do {
    const page: Page<Shift> = await reportGet<Page<Shift>>(reportUrl('/shifts', { limit: '100', cursor }), signal);
    const found = page.items.find(s => s.id === id);
    if (found) return found;
    cursor = page.next_cursor;
    if (cursor && seen.has(cursor)) break;
    if (cursor) seen.add(cursor);
  } while (cursor && !signal.aborted);
  throw new Error('The selected shift is unavailable. Select it again.');
}

export function ShiftRangeInputs({ shiftId, onRange }: { shiftId: string; onRange: (range: TimeRange | null) => void }) {
  const [shift, setShift] = useState<Shift | null>(null);
  const [date, setDate] = useState(new Date().toISOString().slice(0, 10));
  const [preview, setPreview] = useState<ShiftPreview | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const version = React.useRef(0);
  const callback = React.useRef(onRange); callback.current = onRange;
  useEffect(() => {
    const controller = new AbortController();
    version.current++; setShift(null); setPreview(null); setSelected(null); setError(''); setBusy(false); callback.current(null);
    findShift(shiftId, controller.signal).then(s => {
      if (controller.signal.aborted) return;
      setShift(s);
      const parts = new Intl.DateTimeFormat('en', { timeZone: s.timezone, year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(new Date());
      const part = (type: string) => parts.find(p => p.type === type)?.value || '';
      setDate(part('year') + '-' + part('month') + '-' + part('day'));
    })
      .catch(e => { if (!controller.signal.aborted) setError(e.message || 'Could not load the shift.'); });
    return () => { controller.abort(); version.current++; };
  }, [shiftId]);
  async function load() {
    if (!shift || !date) return;
    const request = ++version.current;
    setBusy(true); setError(''); setPreview(null); setSelected(null); callback.current(null);
    try {
      const result = await previewShift(shiftDraft(shift), date);
      if (request === version.current) setPreview(result);
    } catch (e) { if (request === version.current) setError(reportError(e)); }
    finally { if (request === version.current) setBusy(false); }
  }
  return <fieldset className="space-y-2"><legend className="text-sm font-semibold">Production date and shift window</legend>
    {shift && <p className="text-xs text-fx-muted">{shift.name} · {shift.timezone}. Production date is the date the shift starts.</p>}
    <label className="fx-field-label block">Production date<InputControl type="date" className="mt-1" value={date} onChange={e => {
      version.current++; setBusy(false); setDate(e.target.value); setPreview(null); setSelected(null); callback.current(null);
    }} /></label>
    <Button size="sm" variant="outline" disabled={!shift || !date || busy} onClick={() => void load()}>Show shift windows</Button>
    {error && <InlineNotice>{error}</InlineNotice>}
    {preview?.issues.map((issue, i) => <InlineNotice tone="warning" key={i}>{issueLabel(issue)}</InlineNotice>)}
    {preview?.windows.map((window, i) => <button type="button" key={i} className="block w-full rounded-control border border-fx-border p-2 text-left text-xs hover:bg-fx-bg-soft aria-pressed:border-fx-primary aria-pressed:bg-fx-primary-tint aria-pressed:text-fx-ink"
      aria-pressed={selected === window.range.from} onClick={() => { setSelected(window.range.from); callback.current(window.range); }}>{window.name} · {window.production_date} · <RangeText range={window.range} /> · {selected === window.range.from ? 'Selected' : 'Select'}</button>)}
  </fieldset>;
}
