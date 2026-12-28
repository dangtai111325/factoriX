import React, { useEffect, useState } from 'react';
import { api } from '../../api/client';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { TextInput, Select } from '../../components/common/FormControls';
import { InlineNotice } from '../../components/common/InlineNotice';
import { useApp } from '../../store/AppContext';
import { useInstallation } from '../installation';
import { previewShift, reportError, saveShift } from './reportApi';
import { issueLabel } from './reportLabels';
import { nextAvailablePeriod, productionDate, shiftProblems, suggestedSiteZone, validZone, type SiteZone } from './shiftPeriods';
import { ProductionWindow } from './ProductionWindow';
import type { Shift, ShiftDraft, ShiftPreview } from './reportTypes';

function useSiteZones() {
  const [sites, update] = useState<SiteZone[] | null>(null);
  useEffect(() => {
    const request = new AbortController();
    const timer = window.setTimeout(() => { request.abort(); update([]); }, 8000);
    api<{ items: SiteZone[] }>('/api/v1/sites', { signal: request.signal })
      .then(response => { if (!request.signal.aborted) update(response.items || []); })
      .catch(() => { if (!request.signal.aborted) update([]); })
      .finally(() => window.clearTimeout(timer));
    return () => { request.abort(); window.clearTimeout(timer); };
  }, []);
  return sites;
}

export function ShiftEditor({ existing, onSave, onCancel }: { existing?: Shift; onSave: () => void; onCancel: () => void }) {
  const { resources } = useApp();
  const { profile } = useInstallation();
  const sites = useSiteZones();
  const factories = resources.filter(r => !r.mirrored && !r.readOnly && !r.read_only
    && ['site', 'plant', 'factory'].includes((r.typeKey || r.type_key || r.type).toLowerCase()));
  const [draft, setDraft] = useState<ShiftDraft>(() => existing ? {
    name: existing.name, factory_id: existing.factory_id, timezone: existing.timezone, periods: existing.periods,
  } : { name: '', factory_id: null, timezone: '', periods: [{ name: '', start_local: '00:00', end_local: '08:00' }] });
  const [timeEdited, setTimeEdited] = useState(!!existing);
  const [selectedDate, selectDate] = useState<string | null>(null);
  const [now, setNow] = useState(() => new Date().toISOString());
  const [preview, setPreview] = useState<ShiftPreview | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [validated, setValidated] = useState(false);
  const factory = factories.find(f => f.id === draft.factory_id);
  const siteId = factory?.siteId || factory?.site_id || factory?.attributes?.siteId;
  const recommended = suggestedSiteZone(sites || [], siteId, !draft.factory_id && profile?.role === 'EDGE');
  const fallback = validZone(profile?.timezone) ? profile.timezone : Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  const automatic = recommended || fallback;
  const zone = timeEdited ? draft.timezone : automatic;
  const waiting = !timeEdited && !sites;
  const valid = validZone(zone);
  const date = productionDate(now, zone, selectedDate);
  const problems = shiftProblems(draft.periods);
  const next = nextAvailablePeriod(draft.periods);

  function patch(p: Partial<ShiftDraft>) {
    setDraft(old => ({ ...old, ...p }));
    setPreview(null);
    setError('');
  }

  async function submit(previewOnly: boolean) {
    if (busy || waiting) return;
    setValidated(true);
    if (!draft.name.trim()) { setError('Enter a name for this shift plan.'); return; }
    if (!valid) { setError('Choose a valid IANA timezone, for example Asia/Ho_Chi_Minh.'); return; }
    if (problems.length || !draft.periods.length) { setError('Correct the highlighted periods before continuing.'); return; }
    const value = { ...draft, timezone: zone };
    setBusy(true);
    setError('');
    try {
      if (previewOnly) setPreview(await previewShift(value, date));
      else { await saveShift(value, existing); onSave(); }
    } catch (err) {
      setError(reportError(err));
    } finally { setBusy(false); }
  }

  return <Card title={existing ? 'Edit production shifts' : 'New production shifts'}>
    <fieldset className="min-w-0 space-y-3 text-[13px]" disabled={busy}>
      <p className="text-fx-muted">A plan repeats daily. Each period belongs to the date it starts, even if it ends the next day.</p>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="fx-field-label">Shift plan name
          <TextInput className="mt-1" placeholder="e.g. Shift operators" maxLength={160} value={draft.name}
            onChange={e => patch({ name: e.target.value })} />
        </label>
        <label className="fx-field-label">Factory
          <Select className="mt-1" value={draft.factory_id || ''} onChange={e => patch({ factory_id: e.target.value || null })}>
            <option value="">All factories</option>
            {draft.factory_id && !factory && <option value={draft.factory_id}>Factory unavailable · {draft.factory_id}</option>}
            {factories.map(r => <option key={r.id} value={r.id}>{r.name} · {r.code}</option>)}
          </Select>
        </label>
        <label className="fx-field-label">Timezone (IANA)
          <TextInput className="mt-1" value={zone} placeholder="Asia/Ho_Chi_Minh" aria-invalid={!valid}
            onChange={e => { setTimeEdited(true); patch({ timezone: e.target.value }); }} />
        </label>
        <label className="fx-field-label">Production date for preview
          <TextInput type="date" className="mt-1" value={date} onChange={e => { selectDate(e.target.value); patch({}); }} />
        </label>
      </div>
      <div className="space-y-1 text-xs text-fx-muted">
        <p>{waiting ? 'Checking the site timezone…' : timeEdited ? 'Using the saved or entered timezone.'
          : recommended ? 'Using the site timezone.' : 'Site timezone unavailable or mixed. Check the suggested timezone before saving.'}
          {' '}{selectedDate !== null ? 'Changing timezone keeps your selected date.' : 'The preview date follows today in this timezone.'}</p>
        {!valid && <InlineNotice>Enter a valid timezone, for example Asia/Ho_Chi_Minh.</InlineNotice>}
        {timeEdited && recommended && recommended !== zone && <Button size="sm" variant="outline"
          onClick={() => { setTimeEdited(false); patch({}); }}>Use site time · {recommended}</Button>}
        {selectedDate !== null && <Button size="sm" variant="ghost" onClick={() => {
          setNow(new Date().toISOString()); selectDate(null); patch({});
        }}>Use today</Button>}
      </div>
      {draft.periods.map((period, i) => {
        const issues = problems.filter(p => p.row === i && (validated || p.field === 'times' || period.name.trim()));
        const overnight = period.start_local && period.end_local && period.end_local < period.start_local;
        const hint = 'period-issues-' + i;
        return <fieldset key={i} className={'space-y-1 rounded-lg border p-3 ' + (issues.length ? 'border-red-400' : 'border-fx-border')}>
          <legend className="px-1 font-semibold">Period {i + 1}</legend>
          <div className="grid items-end gap-2 sm:grid-cols-4">
            {(['name', 'start_local', 'end_local'] as const).map(field => {
              const invalid = issues.some(p => p.field === (field === 'name' ? 'name' : 'times'));
              return <label key={field} className="fx-field-label">
                {field === 'name' ? 'Period name' : field === 'start_local' ? 'Start (local)' : 'End (local)'}
                <TextInput type={field === 'name' ? 'text' : 'time'} className="mt-1" value={period[field]}
                  maxLength={field === 'name' ? 160 : undefined} placeholder={field === 'name' ? 'e.g. Night' : undefined}
                  aria-invalid={invalid} aria-describedby={invalid ? hint : undefined}
                  onChange={e => patch({ periods: draft.periods.map((p, n) => n === i ? { ...p, [field]: e.target.value } : p) })} />
              </label>;
            })}
            <Button size="sm" variant="ghost" disabled={draft.periods.length <= 1} aria-label={'Remove period ' + (i + 1)}
              onClick={() => patch({ periods: draft.periods.filter((_, n) => n !== i) })}>Remove</Button>
          </div>
          {overnight && <p className="text-xs text-fx-muted">Ends the next day at {period.end_local}.</p>}
          {issues.length > 0 && <ul id={hint} className="text-xs text-red-700">
            {issues.map(p => <li key={p.message}>{p.message}</li>)}
          </ul>}
        </fieldset>;
      })}
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="outline" disabled={!next}
          onClick={() => next && patch({ periods: [...draft.periods, next] })}>Add period</Button>
        <span className="text-xs text-fx-muted">{next ? 'Next available · ' + next.start_local + '–' + next.end_local
          : draft.periods.length >= 24 ? 'The limit is 24 periods.'
          : problems.some(p => p.field === 'times') ? 'Check the period boundaries.' : 'All 24 hours are covered.'}</span>
      </div>
      {error && <InlineNotice>{error}</InlineNotice>}
      {preview && <section aria-label="Production windows" className="space-y-2">
        <h3 className="font-semibold">Production windows · {zone}</h3>
        {preview.windows.map((w, i) => <ProductionWindow key={i} name={w.name} range={w.range} />)}
        {preview.issues.map((issue, i) => <p key={i}>{issueLabel(issue)}</p>)}
      </section>}
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" disabled={busy || waiting || !date} onClick={() => void submit(true)}>Preview windows</Button>
        <Button disabled={busy || waiting} onClick={() => void submit(false)}>Save shifts</Button>
        <Button variant="ghost" disabled={busy} onClick={onCancel}>Cancel</Button>
      </div>
    </fieldset>
  </Card>;
}
