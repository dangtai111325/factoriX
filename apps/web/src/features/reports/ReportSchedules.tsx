import { Checkbox as CheckboxControl, Radio as RadioControl, TextInput as InputControl, Select as SelectControl } from '../../components/common/FormControls';
import { frequencyLabels, issueLabel } from './reportLabels';
import { InlineNotice } from '../../components/common/InlineNotice';
import { Plus } from 'lucide-react';
import React, { useState } from 'react';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { SearchField } from '../../components/common/SearchPicker';
import { useApp } from '../../store/AppContext';
import { previewSchedule, previewShift, reportError, reportUrl, saveSchedule, saveShift } from './reportApi';
import { displayUtc } from './reportModel';
import { PageControls, RangeText, useReportPage } from './reportUi';
import type { ReportInfo, ReportSchedule, ReportTemplate, ScheduleDraft, SchedulePreview, Shift, ShiftDraft, ShiftPreview } from './reportTypes';

const weekdays = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
function ScheduleEditor({ existing, info, onSave, onCancel }: {
  existing?: ReportSchedule; info: ReportInfo; onSave: () => void; onCancel: () => void;
}) {
  const [draft, setDraft] = useState<ScheduleDraft>(() => existing ? {
    name: existing.name, template_id: existing.template_id, frequency: existing.frequency, timezone: existing.timezone,
    local_time: existing.local_time, weekdays: existing.weekdays, month_day: existing.month_day, shift_id: existing.shift_id,
    grace_minutes: existing.grace_minutes, missed_policy: existing.missed_policy, enabled: existing.enabled,
  } : { name: '', template_id: '', frequency: 'daily', timezone: 'UTC', local_time: '00:00', weekdays: [],
    month_day: 1, shift_id: null, grace_minutes: 5, missed_policy: 'skip', enabled: false });
  const [query, setQuery] = useState('');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const templates = useReportPage<ReportTemplate>(reportUrl('/templates', { q: query.trim(), limit: '50', cursor: cursors[cursors.length - 1] }));
  const shifts = useReportPage<Shift>('/shifts?limit=50');
  const [preview, setPreview] = useState<SchedulePreview | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  function patch(p: Partial<ScheduleDraft>) { setDraft(old => ({ ...old, ...p })); setPreview(null); setError(''); }
  function validate() {
    if (!draft.name.trim() || !draft.template_id) return 'Choose a template and enter a schedule name.';
    if (draft.frequency === 'weekly' && !draft.weekdays.length) return 'Choose at least one weekday.';
    if (draft.frequency === 'monthly' && (!draft.month_day || draft.month_day < 1 || draft.month_day > 31)) return 'Enter a valid day of month.';
    if (draft.frequency === 'shift' && !draft.shift_id) return 'Choose a production shift.';
    if (!Number.isInteger(draft.grace_minutes) || draft.grace_minutes < 0) return 'Enter a nonnegative grace period.';
    return '';
  }
  async function submit(previewOnly: boolean) {
    const issue = validate(); if (issue) { setError(issue); return; }
    setBusy(true); setError('');
    try { if (previewOnly) setPreview(await previewSchedule(draft)); else { await saveSchedule(draft, existing); onSave(); } }
    catch (err) { setError(reportError(err)); } finally { setBusy(false); }
  }
  return <Card title={existing ? 'Edit schedule' : 'New schedule'}><div className="space-y-3 text-[13px]">
    <div className="grid gap-3 sm:grid-cols-2">
      <label className="fx-field-label">Name<InputControl className="mt-1" value={draft.name} onChange={e => patch({ name: e.target.value })} /></label>
      <label className="fx-field-label">Timezone (IANA)<InputControl className="mt-1" value={draft.timezone} onChange={e => patch({ timezone: e.target.value })} /></label>
      <label className="fx-field-label">Frequency<SelectControl className="mt-1" value={draft.frequency} onChange={e => patch({ frequency: e.target.value as ScheduleDraft['frequency'] })}>
        {(Object.keys(frequencyLabels) as ScheduleDraft['frequency'][]).map(f => <option key={f} value={f}>{frequencyLabels[f]}</option>)}</SelectControl></label>
      {draft.frequency !== 'manual' && draft.frequency !== 'shift' && <label className="fx-field-label">Local time<InputControl type="time" className="mt-1" value={draft.local_time} onChange={e => patch({ local_time: e.target.value })} /></label>}
      {draft.frequency === 'monthly' && <label className="fx-field-label">Day of month<InputControl type="number" min={1} max={31} className="mt-1" value={draft.month_day ?? ''} onChange={e => patch({ month_day: e.target.value ? Number(e.target.value) : null })} /></label>}
      {draft.frequency === 'shift' && <label className="fx-field-label">Shift<SelectControl className="mt-1" value={draft.shift_id || ''} onChange={e => patch({ shift_id: e.target.value || null })}>
        <option value="">Choose shift</option>{draft.shift_id && !shifts.page?.items.some(s => s.id === draft.shift_id) && <option value={draft.shift_id}>{draft.shift_id}</option>}
        {shifts.page?.items.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</SelectControl></label>}
      <label className="fx-field-label">Grace (minutes)<InputControl type="number" min={0} className="mt-1" value={draft.grace_minutes} onChange={e => patch({ grace_minutes: Number(e.target.value) })} /></label>
      <label className="fx-field-label">Missed run policy<SelectControl className="mt-1" value={draft.missed_policy} onChange={e => patch({ missed_policy: e.target.value as ScheduleDraft['missed_policy'] })}>
        <option value="skip">Skip</option><option value="catch_up_one">Catch up once</option></SelectControl></label>
    </div>
    {draft.frequency === 'weekly' && <fieldset className="flex flex-wrap gap-3"><legend>Weekdays</legend>{weekdays.map((day, i) =>
      <label key={day}><CheckboxControl checked={draft.weekdays.includes(i + 1)} onChange={e => patch({ weekdays: e.target.checked ? [...draft.weekdays, i + 1].sort() : draft.weekdays.filter(d => d !== i + 1) })} /> {day}</label>)}</fieldset>}
    <fieldset className="space-y-2"><legend className="font-semibold">Report template</legend>
      <SearchField label="Search templates" placeholder="Template name" value={query} onChange={q => { setQuery(q); setCursors([null]); }} />
      {templates.error && <InlineNotice>{templates.error}</InlineNotice>}
      <div className="max-h-40 overflow-auto">{templates.page?.items.map(t => <label key={t.id} className="block text-xs py-1">
        <RadioControl name="schedule-template" checked={draft.template_id === t.id} onChange={() => patch({ template_id: t.id })} /> {t.name} · r{t.revision}</label>)}</div>
      {draft.template_id && <p className="break-all text-xs text-fx-muted">Selected · {draft.template_id}</p>}
      <PageControls cursors={cursors} next={templates.page?.next_cursor} setCursors={setCursors} />
    </fieldset>
    <label><CheckboxControl checked={draft.enabled} disabled={draft.frequency === 'manual'} onChange={e => patch({ enabled: e.target.checked })} /> Enabled</label>
    {error && <InlineNotice>{error}</InlineNotice>}
    {preview && <div className="rounded border border-fx-border p-2"><strong>Next runs</strong>
      {preview.next.map(n => <p key={n.scheduled_at}>{displayUtc(n.scheduled_at)} · <RangeText range={n.range} /></p>)}
      {preview.issues.map((issue, i) => <p key={i}>{issueLabel(issue)}</p>)}</div>}
    <div className="flex flex-wrap gap-2"><Button variant="outline" disabled={busy} onClick={() => void submit(true)}>Preview next runs</Button>
      <Button disabled={busy || !info.capabilities.includes('reports.schedule')} onClick={() => void submit(false)}>Save schedule</Button>
      <Button variant="ghost" onClick={onCancel}>Cancel</Button></div>
  </div></Card>;
}
function ShiftEditor({ existing, onSave, onCancel }: { existing?: Shift; onSave: () => void; onCancel: () => void }) {
  const { resources } = useApp();
  const [draft, setDraft] = useState<ShiftDraft>(() => existing ? {
    name: existing.name, factory_id: existing.factory_id, timezone: existing.timezone, periods: existing.periods,
  } : { name: '', factory_id: null, timezone: 'UTC', periods: [{ name: '', start_local: '00:00', end_local: '08:00' }] });
  const [date, setDate] = useState(new Date().toISOString().slice(0, 10));
  const [preview, setPreview] = useState<ShiftPreview | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const factories = resources.filter(r => ['site', 'plant', 'factory'].includes((r.typeKey || r.type_key || r.type).toLowerCase()));
  function patch(p: Partial<ShiftDraft>) { setDraft(old => ({ ...old, ...p })); setPreview(null); setError(''); }
  async function submit(previewOnly: boolean) {
    if (!draft.name.trim() || !draft.periods.length || draft.periods.some(p => !p.name.trim() || !p.start_local || !p.end_local)) {
      setError('Enter a name and complete each shift period.'); return;
    }
    setBusy(true); setError('');
    try { if (previewOnly) setPreview(await previewShift(draft, date)); else { await saveShift(draft, existing); onSave(); } }
    catch (err) { setError(reportError(err)); } finally { setBusy(false); }
  }
  return <Card title={existing ? 'Edit production shifts' : 'New production shifts'}><div className="space-y-3 text-[13px]">
    <div className="grid gap-3 sm:grid-cols-2"><label className="fx-field-label">Name<InputControl className="mt-1" value={draft.name} onChange={e => patch({ name: e.target.value })} /></label>
      <label className="fx-field-label">Timezone (IANA)<InputControl className="mt-1" value={draft.timezone} onChange={e => patch({ timezone: e.target.value })} /></label>
      <label className="fx-field-label">Factory<SelectControl className="mt-1" value={draft.factory_id || ''} onChange={e => patch({ factory_id: e.target.value || null })}>
        <option value="">All factories</option>{draft.factory_id && !factories.some(r => r.id === draft.factory_id) && <option value={draft.factory_id}>{draft.factory_id}</option>}
        {factories.map(r => <option key={r.id} value={r.id}>{r.name}</option>)}</SelectControl></label></div>
    {draft.periods.map((period, i) => <div key={i} className="grid gap-2 rounded border border-fx-border p-2 sm:grid-cols-4">
      {(['name', 'start_local', 'end_local'] as const).map(field => <label key={field} className="fx-field-label">{field === 'name' ? 'Name' : field === 'start_local' ? 'Start (local)' : 'End (local)'}
        <InputControl type={field === 'name' ? 'text' : 'time'} className="mt-1" value={period[field]}
          onChange={e => patch({ periods: draft.periods.map((p, n) => n === i ? { ...p, [field]: e.target.value } : p) })} /></label>)}
      <Button size="sm" variant="ghost" onClick={() => patch({ periods: draft.periods.filter((_, n) => n !== i) })}>Remove</Button>
    </div>)}
    <Button size="sm" variant="outline" onClick={() => patch({ periods: [...draft.periods, { name: '', start_local: '00:00', end_local: '08:00' }] })}>Add period</Button>
    <label className="fx-field-label block">Production date<InputControl type="date" className="mt-1" value={date} onChange={e => { setDate(e.target.value); setPreview(null); }} /></label>
    {error && <InlineNotice>{error}</InlineNotice>}
    {preview && <div><strong>Production windows</strong>{preview.windows.map((w, i) => <p key={i}>{w.name} · {w.production_date} · <RangeText range={w.range} /></p>)}
      {preview.issues.map((issue, i) => <p key={i}>{issueLabel(issue)}</p>)}</div>}
    <div className="flex flex-wrap gap-2"><Button variant="outline" disabled={busy || !date} onClick={() => void submit(true)}>Preview windows</Button>
      <Button disabled={busy} onClick={() => void submit(false)}>Save shifts</Button><Button variant="ghost" onClick={onCancel}>Cancel</Button></div>
  </div></Card>;
}
export function ReportSchedules({ info }: { info: ReportInfo }) {
  const [tab, setTab] = useState<'schedules' | 'shifts'>(() =>
    new URLSearchParams(window.location.search).get('tab') === 'shifts' ? 'shifts' : 'schedules');
  const [editing, setEditing] = useState<ReportSchedule | Shift | 'new' | null>(null);
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [refresh, setRefresh] = useState(0);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const schedules = useReportPage<ReportSchedule>(tab === 'schedules' ? reportUrl('/schedules', { limit: '50', cursor: cursors[cursors.length - 1] }) : null, refresh);
  const shifts = useReportPage<Shift>(tab === 'shifts' ? reportUrl('/shifts', { limit: '50', cursor: cursors[cursors.length - 1] }) : null, refresh);
  const done = () => { setEditing(null); setRefresh(n => n + 1); };
  async function toggle(item: ReportSchedule) {
    setBusy(true); setError('');
    try {
      const { name, template_id, frequency, timezone, local_time, weekdays, month_day, shift_id, grace_minutes, missed_policy } = item;
      await saveSchedule({ name, template_id, frequency, timezone, local_time, weekdays, month_day, shift_id, grace_minutes, missed_policy, enabled: !item.enabled }, item);
      setRefresh(n => n + 1);
    } catch (err) { setError(reportError(err)); } finally { setBusy(false); }
  }
  if (editing) {
    if (tab === 'schedules') return <ScheduleEditor existing={editing === 'new' ? undefined : editing as ReportSchedule} info={info} onSave={done} onCancel={() => setEditing(null)} />;
    return <ShiftEditor existing={editing === 'new' ? undefined : editing as Shift} onSave={done} onCancel={() => setEditing(null)} />;
  }
  const page = tab === 'schedules' ? schedules.page : shifts.page;
  const canManage = tab === 'schedules' ? info.capabilities.includes('reports.schedule') : info.capabilities.includes('reports.shifts');
  return <Card title="Schedules & shifts" subtitle="Manage report schedules and production-day boundaries.">
    <div className="space-y-3 text-[13px]">
      <div className="flex flex-wrap gap-2">
        {(['schedules', 'shifts'] as const).map(t => <Button key={t} size="sm" aria-pressed={tab === t} variant="ghost" className={tab === t ? "bg-fx-primary-tint text-fx-primary" : ""}
          onClick={() => { setTab(t); setCursors([null]); setError(''); }}>{t === 'schedules' ? 'Schedules' : 'Production shifts'}</Button>)}
        {canManage && <Button size="sm" className="ml-auto" icon={<Plus size={14} />} onClick={() => setEditing('new')}>New {tab === 'schedules' ? 'schedule' : 'shifts'}</Button>}
      </div>
      {(error || schedules.error || shifts.error) && <InlineNotice>{error || (tab === 'schedules' ? schedules.error : shifts.error)}</InlineNotice>}
      {(tab === 'schedules' ? schedules.loading : shifts.loading) && <p role="status">Loading…</p>}
      {page && !page.items.length && <p>No {tab} configured.</p>}
      {tab === 'schedules' ? schedules.page?.items.map(s => <div key={s.id} className="space-y-1 border-b border-fx-border py-2">
        <strong>{s.name}</strong> · {s.enabled ? 'Enabled' : 'Paused'} · {frequencyLabels[s.frequency]}
        <p className="text-xs text-fx-muted">{s.timezone} · Next {displayUtc(s.next_run_at)} · Last success {displayUtc(s.last_success_at)} · r{s.revision}</p>
        {s.can_edit && canManage && <div className="flex gap-2"><Button size="sm" variant="outline" onClick={() => setEditing(s)}>Edit</Button>
          {s.frequency !== 'manual' && <Button size="sm" variant="ghost" disabled={busy} onClick={() => void toggle(s)}>{s.enabled ? 'Pause' : 'Resume'}</Button>}</div>}
      </div>) : shifts.page?.items.map(s => <div key={s.id} className="space-y-1 border-b border-fx-border py-2">
        <strong>{s.name}</strong> · {s.timezone} · r{s.revision}
        <p className="text-xs text-fx-muted">{s.periods.map(p => p.name + ' ' + p.start_local + '–' + p.end_local).join(' · ')}</p>
        {s.can_edit && canManage && <Button size="sm" variant="outline" onClick={() => setEditing(s)}>Edit</Button>}
      </div>)}
      <PageControls cursors={cursors} next={page?.next_cursor} setCursors={setCursors} />
    </div>
  </Card>;
}
