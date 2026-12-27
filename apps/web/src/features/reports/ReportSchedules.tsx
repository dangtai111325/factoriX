import { Checkbox as CheckboxControl, Radio as RadioControl, TextInput as InputControl, Select as SelectControl } from '../../components/common/FormControls';
import { frequencyLabels, issueLabel } from './reportLabels';
import { InlineNotice } from '../../components/common/InlineNotice';
import { Plus } from 'lucide-react';
import React, { useState } from 'react';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { SearchField } from '../../components/common/SearchPicker';
import { useInstallation } from '../installation';
import { ShiftEditor } from './ShiftEditor';
import { ProductionWindow } from './ProductionWindow';
import { localStamp, validZone } from './shiftPeriods';
import { previewSchedule, reportError, reportUrl, saveSchedule } from './reportApi';
import { displayUtc } from './reportModel';
import { PageControls, useReportPage } from './reportUi';
import type { ReportInfo, ReportSchedule, ReportTemplate, ScheduleDraft, SchedulePreview, Shift } from './reportTypes';

const weekdays = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
function ScheduleEditor({ existing, info, onSave, onCancel }: {
  existing?: ReportSchedule; info: ReportInfo; onSave: () => void; onCancel: () => void;
}) {
  const { profile } = useInstallation();
  const [draft, setDraft] = useState<ScheduleDraft>(() => existing ? {
    name: existing.name, template_id: existing.template_id, frequency: existing.frequency, timezone: existing.timezone,
    local_time: existing.local_time, weekdays: existing.weekdays, month_day: existing.month_day, shift_id: existing.shift_id,
    grace_minutes: existing.grace_minutes, missed_policy: existing.missed_policy, enabled: existing.enabled,
  } : { name: '', template_id: '', frequency: 'daily', timezone: validZone(profile?.timezone) ? profile.timezone : Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC', local_time: '00:00', weekdays: [],
    month_day: 1, shift_id: null, grace_minutes: 5, missed_policy: 'skip', enabled: false });
  const [query, setQuery] = useState('');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const templates = useReportPage<ReportTemplate>(reportUrl('/templates', { q: query.trim(), limit: '50', cursor: cursors[cursors.length - 1] }));
  const [shiftCursors, listShifts] = useState<(string | null)[]>([null]);
  const [selection, selectShift] = useState<Shift | null>(null);
  const shifts = useReportPage<Shift>(draft.frequency === 'shift'
    ? reportUrl('/shifts', { limit: '50', cursor: shiftCursors[shiftCursors.length - 1] }) : null);
  const activeShift = shifts.page?.items.find(s => s.id === draft.shift_id)
    ?? (selection?.id === draft.shift_id ? selection : null);
  const [preview, setPreview] = useState<SchedulePreview | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  function patch(p: Partial<ScheduleDraft>) { setDraft(old => ({ ...old, ...p })); setPreview(null); setError(''); }
  function validate() {
    if (!draft.name.trim() || !draft.template_id) return 'Choose a template and enter a schedule name.';
    if (!validZone(draft.timezone)) return 'Enter a valid timezone, for example Asia/Ho_Chi_Minh.';
    if (!draft.local_time) return 'Enter a local time for the report.';
    if (draft.frequency === 'weekly' && !draft.weekdays.length) return 'Choose at least one weekday.';
    if (draft.frequency === 'monthly' && (!draft.month_day || draft.month_day < 1 || draft.month_day > 31)) return 'Enter a valid day of month.';
    if (draft.frequency === 'shift' && !draft.shift_id) return 'Choose a production shift.';
    if (draft.frequency === 'shift' && activeShift && activeShift.timezone !== draft.timezone)
      return 'Use the selected shift timezone · ' + activeShift.timezone;
    if (!Number.isInteger(draft.grace_minutes) || draft.grace_minutes < 0 || draft.grace_minutes > 1440)
      return 'Enter a grace period between 0 and 1,440 minutes.';
    return '';
  }
  async function submit(previewOnly: boolean) {
    const issue = validate(); if (issue) { setError(issue); return; }
    setBusy(true); setError('');
    try { if (previewOnly) setPreview(await previewSchedule(draft)); else { await saveSchedule(draft, existing); onSave(); } }
    catch (err) { setError(reportError(err)); } finally { setBusy(false); }
  }
  return <Card title={existing ? 'Edit schedule' : 'New schedule'}><fieldset className="min-w-0 space-y-3 text-[13px]" disabled={busy}>
    <div className="grid gap-3 sm:grid-cols-2">
      <label className="fx-field-label">Schedule name<InputControl className="mt-1" maxLength={160} placeholder="e.g. Daily operations report" value={draft.name} onChange={e => patch({ name: e.target.value })} /></label>
      <label className="fx-field-label">Timezone (IANA)<InputControl className="mt-1" value={draft.timezone} onChange={e => patch({ timezone: e.target.value })} /></label>
      <label className="fx-field-label">Frequency<SelectControl className="mt-1" value={draft.frequency} onChange={e => {
        const frequency = e.target.value as ScheduleDraft['frequency'];
        patch({ frequency, enabled: frequency === 'manual' ? false : draft.enabled,
          local_time: draft.local_time || '00:00', shift_id: frequency === 'shift' ? draft.shift_id : null });
      }}>
        {(Object.keys(frequencyLabels) as ScheduleDraft['frequency'][]).map(f => <option key={f} value={f}>{frequencyLabels[f]}</option>)}</SelectControl></label>
      {draft.frequency !== 'manual' && draft.frequency !== 'shift' && <label className="fx-field-label">Local time<InputControl type="time" className="mt-1" value={draft.local_time} onChange={e => patch({ local_time: e.target.value })} /></label>}
      {draft.frequency === 'monthly' && <label className="fx-field-label">Day of month<InputControl type="number" min={1} max={31} className="mt-1" value={draft.month_day ?? ''} onChange={e => patch({ month_day: e.target.value ? Number(e.target.value) : null })} /></label>}
      {draft.frequency === 'shift' && <div>
        <label className="fx-field-label">Shift plan<SelectControl className="mt-1" value={draft.shift_id || ''} onChange={e => {
          const selected = shifts.page?.items.find(s => s.id === e.target.value);
          selectShift(selected || null);
          patch({ shift_id: selected?.id || null, timezone: selected?.timezone || draft.timezone });
        }}>
          <option value="">Choose a shift plan</option>
          {draft.shift_id && !shifts.page?.items.some(s => s.id === draft.shift_id) &&
            <option value={draft.shift_id}>{activeShift?.name || 'Selected plan · ' + draft.shift_id}</option>}
          {shifts.page?.items.map(s => <option key={s.id} value={s.id}>{s.name} · {s.timezone}</option>)}
        </SelectControl></label>
        <p className="text-xs text-fx-muted">Selecting a plan also sets the schedule timezone. The report runs after each period ends plus the grace time.</p>
        {shifts.loading && <p role="status">Loading shift plans…</p>}
        {shifts.error && <InlineNotice>{shifts.error}</InlineNotice>}
        {shifts.page && !shifts.page.items.length && <p>Create a plan under Production shifts first.</p>}
        <PageControls cursors={shiftCursors} next={shifts.page?.next_cursor} setCursors={listShifts} />
      </div>}
      <label className="fx-field-label">Grace (minutes)<InputControl type="number" min={0} max={1440} className="mt-1" value={draft.grace_minutes} onChange={e => patch({ grace_minutes: Number(e.target.value) })} /></label>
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
      {!preview.next.length && <p>{draft.frequency === 'manual' ? 'Manual reports only run when requested.' : 'No runs scheduled.'}</p>}
      {preview.next.map(n => <ProductionWindow key={n.scheduled_at} range={n.range}
        name={'Run ' + localStamp(n.scheduled_at, draft.timezone) + ' · ' + displayUtc(n.scheduled_at)} />)}
      {preview.issues.map((issue, i) => <p key={i}>{issueLabel(issue)}</p>)}</div>}
    <div className="flex flex-wrap gap-2"><Button variant="outline" disabled={busy} onClick={() => void submit(true)}>Preview next runs</Button>
      <Button disabled={busy || !info.capabilities.includes('reports.schedule')} onClick={() => void submit(false)}>Save schedule</Button>
      <Button variant="ghost" onClick={onCancel}>Cancel</Button></div>
  </fieldset></Card>;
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
  const { page, loading, error: loadError } = tab === 'schedules' ? schedules : shifts;
  const canManage = tab === 'schedules' ? info.capabilities.includes('reports.schedule') : info.capabilities.includes('reports.shifts');
  return <Card title="Schedules & shifts" subtitle="Manage report schedules and production-day boundaries.">
    <div className="space-y-3 text-[13px]">
      <div className="flex flex-wrap gap-2">
        {(['schedules', 'shifts'] as const).map(t => <Button key={t} size="sm" aria-pressed={tab === t} variant="ghost" className={tab === t ? "bg-fx-primary-tint text-fx-primary" : ""}
          onClick={() => { setTab(t); setCursors([null]); setError(''); }}>{t === 'schedules' ? 'Schedules' : 'Production shifts'}</Button>)}
        {canManage && <Button size="sm" className="ml-auto" icon={<Plus size={14} />} onClick={() => setEditing('new')}>New {tab === 'schedules' ? 'schedule' : 'shifts'}</Button>}
      </div>
      {(error || loadError) && <InlineNotice>{error || loadError}</InlineNotice>}
      {loading && <p role="status">Loading…</p>}
      {!loading && !loadError && page && !page.items.length && <p role="status" className="py-6 text-center text-fx-muted">
        {cursors.length > 1 ? 'No more results on this page.' : tab === 'schedules'
          ? 'No report schedules configured.' : 'No production shifts configured.'}
      </p>}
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
