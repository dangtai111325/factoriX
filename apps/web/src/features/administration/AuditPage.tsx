import { TextInput, Select, DateTimePicker, Checkbox } from '../../components/common/FormControls';
import React, { useEffect, useState } from 'react';
import { FilterBar } from '../../components/common/SelectionControls';
import { Badge } from '../../components/common/Badge';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { useAuth } from '../auth';
import { adminError, adminGet, auditPath, hasPermission, type AuditPage } from './adminApi';
import { PageControls } from '../reports/reportUi';
import { displayUtc } from '../reports/reportModel';

const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export function AuditPageView() {
  const { state } = useAuth();
  const allowed = state.status === 'authenticated' && hasPermission(state.user, 'audit.read');
  const [draft, setDraft] = useState({ actor_id: '', entity_type: '', event_type: '', outcome: '', severity: '', from_time: '', to_time: '' });
  const [filters, setFilters] = useState<Record<string, string>>({});
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [error, setError] = useState('');
  const path = allowed ? auditPath(filters, cursors[cursors.length - 1]) : null;
  const [loaded, setLoaded] = useState<{ path: string; data: AuditPage } | null>(null);
  const [loadError, setLoadError] = useState('');
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController(); setLoadError('');
    adminGet<AuditPage>(path, controller.signal).then(data => {
      if (!controller.signal.aborted) setLoaded({ path, data });
    }).catch(err => { if (!controller.signal.aborted) setLoadError(adminError(err)); });
    return () => controller.abort();
  }, [path]);
  const page = loaded?.path === path ? loaded.data : null;
  function apply() {
    if (draft.actor_id && !uuid.test(draft.actor_id.trim())) { setError('Enter a valid actor UUID.'); return; }
    const next: Record<string, string> = { ...draft };
    for (const key of ['from_time', 'to_time'] as const) {
      if (draft[key]) {
        const ms = Date.parse(draft[key] + 'Z');
        if (!Number.isFinite(ms)) { setError('Enter a valid UTC time.'); return; }
        next[key] = new Date(ms).toISOString();
      }
    }
    if (next.from_time && next.to_time && Date.parse(next.from_time) >= Date.parse(next.to_time)) { setError('End must follow start.'); return; }
    setError(''); setFilters(next); setCursors([null]);
  }
  if (!allowed) return <Card title="Audit Log"><p>Access denied.</p></Card>;
  return <Card title="Audit Log" subtitle="Search recorded administrative and operational events. Details contain a restricted summary.">
    <div className="space-y-3 text-[13px]">
      <FilterBar>
        {(['actor_id', 'entity_type', 'event_type'] as const).map(k => <label key={k} className="text-xs">{({ actor_id: 'Actor UUID', entity_type: 'Object type', event_type: 'Action code' })[k]}
          <TextInput className="mt-1" value={draft[k]} onChange={e => setDraft({ ...draft, [k]: e.target.value })} /></label>)}
        {(['outcome', 'severity'] as const).map(k => <label key={k} className="text-xs">{k === 'outcome' ? 'Outcome' : 'Severity'}
          <Select className="mt-1" value={draft[k]} onChange={e => setDraft({ ...draft, [k]: e.target.value })}>
            <option value="">All</option>{(k === 'outcome' ? ['SUCCESS', 'FAILED', 'UNKNOWN'] : ['INFO', 'WARN', 'ERROR']).map(v => <option key={v}>{v}</option>)}</Select></label>)}
        {(['from_time', 'to_time'] as const).map(k => <label key={k} className="text-xs">{k === 'from_time' ? 'From (UTC)' : 'To, exclusive (UTC)'}
          <DateTimePicker className="mt-1" value={draft[k]} onChange={e => setDraft({ ...draft, [k]: e.target.value })} /></label>)}
      </FilterBar>
      <div className="flex gap-2"><Button size="sm" onClick={apply}>Apply filters</Button>
        <Button size="sm" variant="outline" onClick={() => { setDraft({ actor_id: '', entity_type: '', event_type: '', outcome: '', severity: '', from_time: '', to_time: '' }); setFilters({}); setCursors([null]); setError(''); }}>Clear</Button></div>
      {(error || loadError) && <p role="alert">{error || loadError}</p>}{!page && !loadError && <p role="status">Loading audit events…</p>}
      {page && !page.items.length && <p>No events match.</p>}
      <div className="divide-y divide-fx-border">{page?.items.map(row => <details key={row.id} className="py-2">
        <summary className="cursor-pointer"><strong>{row.event_type}</strong> · {displayUtc(row.occurred_at)} <Badge variant={row.outcome === 'FAILED' ? 'error' : 'neutral'}>{row.outcome}</Badge></summary>
        <div className="mt-2 break-all space-y-1 text-xs"><p>Actor · {row.actor_id || 'System'}</p>
          <p>Object · {row.entity_type || '—'} / {row.entity_id || '—'}</p><p>Severity · {row.severity}</p>
          <p>Before · {row.before_json ? JSON.stringify(row.before_json) : 'No permitted summary'}</p>
          <p>After · {row.after_json ? JSON.stringify(row.after_json) : 'No permitted summary'}</p></div>
      </details>)}</div>
      <PageControls cursors={cursors} next={page?.next_cursor} setCursors={setCursors} />
    </div>
  </Card>;
}
