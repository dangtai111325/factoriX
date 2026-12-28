import { displayTimeZone } from '../../lib/displayFormat';
import { InlineNotice } from '../../components/common/InlineNotice';
import { FeaturePage } from '../../components/common/FeaturePage';
import { FilterX, ListFilter } from 'lucide-react';
import { TextInput, Select, DateTimePicker } from '../../components/common/FormControls';
import { RemoteLoadingState } from '../../components/common/RemoteResourceState';
import React, { useEffect, useState } from 'react';
import { FilterBar } from '../../components/common/SelectionControls';
import { Badge } from '../../components/common/Badge';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { useAuth } from '../auth';
import { adminError, adminGet, auditPath, hasPermission, type AuditPage } from './adminApi';
import { PageControls } from '../reports/reportUi';
import { formatTimestamp } from '../../lib/format';
import { DataTable } from '../../components/common/DataTable';

const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export function AuditPageView() {
  const { state } = useAuth();
  const allowed = state.status === 'authenticated' && hasPermission(state.user, 'audit.read');
  const names = state.status === 'authenticated' && state.user.role === 'ADMINISTRATOR';
  const [draft, setDraft] = useState({ q: '', actor_id: '', entity_type: '', event_type: '', outcome: '', severity: '', from_time: '', to_time: '' });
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
  if (!allowed) return <FeaturePage title="Audit Log"><Card><InlineNotice className="my-2">Audit read permission is required.</InlineNotice></Card></FeaturePage>;
  return <FeaturePage title="Audit Log" subtitle="Search recorded administrative and operational events. Details contain a restricted summary.">
    <Card><form className="space-y-3 text-[13px]" onSubmit={e => { e.preventDefault(); apply(); }}>
      <label className="fx-field-label block">Search events
        <TextInput className="mt-1 w-full" maxLength={120} type="search" value={draft.q}
          onChange={e => setDraft({ ...draft, q: e.target.value })}
          placeholder={names ? 'Account, object name, action or UUID' : 'Object type, action or UUID'} />
      </label>
      {names && <p className="text-xs text-fx-muted">Names reflect current accounts, assets, signals, connections and outputs.
        Use the original UUID to trace renamed or deleted records.</p>}
      <details>
        <summary className="mb-2 cursor-pointer font-semibold">Exact filters, outcome and time range</summary>
      <FilterBar>
        {(['actor_id', 'entity_type', 'event_type'] as const).map(k => <label key={k} className="fx-field-label">{({ actor_id: 'Actor UUID', entity_type: 'Object type', event_type: 'Action code' })[k]}
          <TextInput className="mt-1" value={draft[k]} onChange={e => setDraft({ ...draft, [k]: e.target.value })} /></label>)}
        {(['outcome', 'severity'] as const).map(k => <label key={k} className="fx-field-label">{k === 'outcome' ? 'Outcome' : 'Severity'}
          <Select className="mt-1" value={draft[k]} onChange={e => setDraft({ ...draft, [k]: e.target.value })}>
            <option value="">All</option>{(k === 'outcome' ? ['SUCCESS', 'FAILED', 'UNKNOWN'] : ['INFO', 'WARN', 'ERROR']).map(v => <option key={v}>{v}</option>)}</Select></label>)}
        {(['from_time', 'to_time'] as const).map(k => <label key={k} className="fx-field-label">{k === 'from_time' ? 'From (UTC)' : 'To, exclusive (UTC)'}
          <DateTimePicker className="mt-1" value={draft[k]} onChange={e => setDraft({ ...draft, [k]: e.target.value })} /></label>)}
      </FilterBar>
      </details>
      <div className="flex gap-2"><Button icon={<ListFilter size={14} aria-hidden="true" />} size="sm" type="submit">Apply filters</Button>
        <Button icon={<FilterX size={14} aria-hidden="true" />} size="sm" type="button" variant="outline" onClick={() => { setDraft({ q: '', actor_id: '', entity_type: '', event_type: '', outcome: '', severity: '', from_time: '', to_time: '' }); setFilters({}); setCursors([null]); setError(''); }}>Clear</Button></div>
      </form><div className="mt-3 space-y-3 text-[13px]">
      {(error || loadError) && <InlineNotice className="my-2">{error || loadError}</InlineNotice>}{!page && !loadError && <RemoteLoadingState subject="audit events" className="!py-5" />}
      {page && !page.items.length && <p className="py-6 text-center text-fx-muted">No events match these filters.</p>}
      {!!page?.items.length && <DataTable label="Audit events" rows={page.items} minWidth={600} rowKey={row => row.id} columns={[
        { key: 'action', label: 'Action', render: row => <div className="max-w-64 break-words">
          <strong>{row.event_type.replace(/_/g, ' ')}</strong>
          <div className="text-xs text-fx-muted">{row.object_label || row.entity_type || '—'}</div>
        </div> },
        { key: 'actor', label: 'Actor', render: row => <span className="block max-w-48 break-words">
          {row.actor_label || (row.actor_id ? row.actor_id.slice(0, 8) + '…' : 'System')}
        </span> },
        { key: 'when', label: 'Time (' + displayTimeZone() + ')', render: row => <time dateTime={row.occurred_at} className="tabular-nums">{formatTimestamp(row.occurred_at)}</time> },
        { key: 'outcome', label: 'Outcome', render: row => <Badge variant={row.outcome === 'FAILED' ? 'error' : row.outcome === 'SUCCESS' ? 'good' : 'neutral'}>{row.outcome}</Badge> },
        { key: 'severity', label: 'Severity', render: row => row.severity },
        { key: 'detail', label: 'Event details', render: row => <details className="min-w-24 max-w-xs">
          <summary className="cursor-pointer text-xs font-semibold text-fx-body">Inspect event</summary>
          <dl className="mt-2 space-y-2 break-all text-xs">
            {[
              ['Event ID', row.id], ['Action code', row.event_type],
              ['Actor', row.actor_id || 'System'], ['Object', [row.entity_type, row.entity_id].filter(Boolean).join(' / ') || '—'],
              ['Before', row.before_json ? JSON.stringify(row.before_json) : 'No permitted summary'],
              ['After', row.after_json ? JSON.stringify(row.after_json) : 'No permitted summary'],
            ].map(([label, value]) => <div key={label}><dt className="text-fx-muted">{label}</dt><dd>{value}</dd></div>)}
          </dl>
        </details> },
      ]} />}
      <PageControls cursors={cursors} next={page?.next_cursor} setCursors={setCursors} />
    </div>
  </Card></FeaturePage>;
}
