import React, { useEffect, useState } from 'react';
import { SourceInspector } from '../dataSources/SourceInspector';
import { Link, useSearchParams } from 'react-router-dom';
import { ApiError } from '../../api/client';
import { Badge, type BadgeVariant } from '../../components/common/Badge';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { SearchField } from '../../components/common/SearchPicker';
import { serverNowMs } from '../../lib/serverClock';
import { alarmGet, alarmUrl, alarmWrite, useAlarmAccess, type Incident, type Page, type Rule, type Severity, type Transition } from './alarmApi';
import { RuleEditor } from './RuleEditor';
import { ruleInitial, rulePayload } from './ruleModel';

const severities: Severity[] = ['INFO', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL'];
const severityStyle: Record<Severity, BadgeVariant> = { INFO: 'info', LOW: 'neutral', MEDIUM: 'warning', HIGH: 'error', CRITICAL: 'error' };
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

function errorText(err: unknown) {
  if (err instanceof ApiError && err.status === 409) return 'The alarm changed. Refresh and review the latest revision.';
  if (err instanceof ApiError && err.status === 403) return 'Your account cannot perform this action.';
  return 'Could not confirm the request. Refresh before trying again.';
}
function time(value: string | null) {
  if (!value || !Number.isFinite(Date.parse(value))) return '—';
  return new Date(value).toISOString().replace('T', ' ').replace(/\.\d{3}Z$/, ' UTC');
}
function age(value: string, now: number) {
  const ms = now - Date.parse(value);
  if (!Number.isFinite(ms) || ms < 0) return 'Unknown';
  const seconds = Math.floor(ms / 1000);
  return seconds < 60 ? seconds + 's' : seconds < 3600 ? Math.floor(seconds / 60) + 'm' : Math.floor(seconds / 3600) + 'h ' + Math.floor(seconds % 3600 / 60) + 'm';
}
function usePage<T>(path: string, refresh: number) {
  const [result, setResult] = useState<{ path: string; data: Page<T> } | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setError('');
    const timer = window.setTimeout(() => {
      alarmGet<Page<T>>(path, controller.signal).then(data => {
        if (!controller.signal.aborted) setResult({ path, data });
      }).catch(err => { if (!controller.signal.aborted) setError(errorText(err)); })
        .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    }, 150);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [path, refresh]);
  return { page: result?.path === path ? result.data : null, error, loading };
}
function Pages({ count, next, onPrevious, onNext }: { count: number; next: string | null; onPrevious: () => void; onNext: () => void }) {
  return <div className="flex items-center gap-2 text-xs text-fx-muted">
    <Button size="sm" variant="outline" disabled={count < 2} onClick={onPrevious}>Previous</Button>
    <span>Page {count}</span><Button size="sm" variant="outline" disabled={!next} onClick={onNext}>Next</Button>
  </div>;
}

function IncidentDetail({ id, onClose, onChanged }: { id: string; onClose: () => void; onChanged: () => void }) {
  const [item, setItem] = useState<Incident | null>(null);
  const [inspectId, setInspectId] = useState<string | null>(null);
  const [note, setNote] = useState('');
  const [confirm, setConfirm] = useState(false);
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const history = usePage<Transition>(alarmUrl('/history', { incident_id: id, limit: '100' }), refresh);
  useEffect(() => {
    const controller = new AbortController();
    setItem(null); setError('');
    alarmGet<Incident>('/incidents/' + encodeURIComponent(id), controller.signal)
      .then(data => { if (!controller.signal.aborted) setItem(data); })
      .catch(err => { if (!controller.signal.aborted) setError(errorText(err)); });
    return () => controller.abort();
  }, [id, refresh]);
  async function ack() {
    if (!item?.can_ack) return;
    try {
      await alarmWrite('/incidents/' + encodeURIComponent(id) + '/ack', { note: note.trim(), expected_revision: item.revision });
      setConfirm(false); setRefresh(n => n + 1); onChanged();
    } catch (err) { setError(errorText(err)); }
  }
  return <Card title="Incident details" action={<Button size="sm" variant="ghost" onClick={onClose}>Close</Button>}>
    {error && !confirm && <p role="alert">{error}</p>}
    {!item && !error && <p role="status">Loading incident…</p>}
    {item && <div className="space-y-3 text-[13px] text-fx-body">
      <h3 className="font-bold">{item.rule_name}</h3>
      <div className="flex flex-wrap gap-2"><Badge variant={severityStyle[item.severity]}>{item.severity}</Badge>
        <Badge>{item.state}</Badge>{item.link_state && <Badge variant="info">{item.link_state}</Badge>}</div>
      <dl className="grid gap-2 sm:grid-cols-2">
        {[
          ['Source', item.source_label + ' · ' + item.source_id], ['Origin', item.origin_id], ['Incident', item.id],
          ['Rule revision', item.rule_revision], ['Condition', item.condition], ['Value / quality', JSON.stringify(item.value) + ' · ' + item.quality],
          ['Activated', time(item.activated_at)], ['Cleared', time(item.cleared_at)], ['Acknowledged', time(item.acked_at) + ' · ' + (item.ack_by || '—')],
        ].map(([label, value]) => <div key={label} className="break-all"><dt className="text-xs text-fx-muted">{label}</dt><dd>{value}</dd></div>)}
      </dl>
      {(item.source_kind === 'signal' || item.source_kind === 'model_field') &&
        <Button size="sm" variant="outline" onClick={() => setInspectId(item.source_id)}>Inspect data</Button>}
      {inspectId && <SourceInspector pointId={inspectId} onClose={() => setInspectId(null)} />}
      {item.ack_note && <p>ACK note · {item.ack_note}</p>}
      {item.can_ack && <div className="space-y-2">
        <label className="block">Acknowledgement note
          <input className="fx-input mt-1" maxLength={500} value={note} onChange={e => setNote(e.target.value)} />
        </label>
        <Button size="sm" onClick={() => setConfirm(true)}>Acknowledge</Button>
      </div>}
      {!item.can_ack && <p className="text-xs text-fx-muted">ACK is unavailable for this incident or account.</p>}
      <h4 className="font-bold">Transition timeline</h4>
      {history.error && <p role="alert">{history.error}</p>}
      {history.loading && <p role="status">Loading timeline…</p>}
      <ol className="divide-y divide-fx-border">{history.page?.items.map(row => <li key={row.id} className="py-2">
        <strong>{row.transition}</strong> · {time(row.occurred_at)}
        <p className="text-xs text-fx-muted">Received {time(row.received_at)} · {row.actor || 'System'} · sequence {row.sequence}</p>
        {row.note && <p>{row.note}</p>}
      </li>)}</ol>
      {history.page?.next_cursor && <Link className="text-[#1D63BD] underline" to={'/alarms/history?incident_id=' + encodeURIComponent(id)}>Open full history</Link>}
    </div>}
    {confirm && <ConfirmDialog isOpen title="Acknowledge incident?" message="ACK records your identity and note. The incident remains active until its clear condition is met."
      confirmLabel="Acknowledge" error={error || null} onConfirm={ack} onCancel={() => { setConfirm(false); setError(''); }} />}
  </Card>;
}

function Incidents() {
  const [params] = useSearchParams();
  const initial = params.get('state') === 'needs_action' ? 'needs_action' : 'active';
  const [state, setState] = useState<'active' | 'needs_action' | 'all'>(initial);
  const [severity, setSeverity] = useState('');
  const [origin, setOrigin] = useState('');
  const [query, setQuery] = useState('');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [selected, setSelected] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [now, setNow] = useState(serverNowMs);
  const cursor = cursors[cursors.length - 1];
  const validOrigin = !origin.trim() || uuid.test(origin.trim());
  const path = alarmUrl('/incidents', { state, severity, origin_id: validOrigin ? origin.trim() : '', q: query.trim(), limit: '50', cursor });
  const { page, loading, error } = usePage<Incident>(path, refresh);
  useEffect(() => { const timer = window.setInterval(() => setNow(serverNowMs()), 30000); return () => window.clearInterval(timer); }, []);
  const resetPage = () => setCursors([null]);
  const groups = new Map<string, Incident[]>();
  for (const item of page?.items || []) {
    const key = item.cause_id && item.severity !== 'CRITICAL' ? 'cause:' + item.cause_id : 'incident:' + item.id;
    groups.set(key, [...(groups.get(key) || []), item]);
  }
  function row(item: Incident) {
    return <li key={item.id} className="space-y-1 py-3 text-[13px]">
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className="font-bold text-[#1D63BD] hover:underline" onClick={() => setSelected(item.id)}>{item.rule_name}</button>
        <Badge variant={severityStyle[item.severity]}>{item.severity}</Badge><Badge>{item.state}</Badge>
      </div>
      <p className="break-all">{item.source_label} · {item.origin_id}</p>
      <p className="text-xs text-fx-muted">Activated {time(item.activated_at)} · {age(item.activated_at, now)} · {item.condition} · {JSON.stringify(item.value)} · {item.quality}</p>
      <p className="text-xs text-fx-muted">Owner {item.origin_id} · {item.link_state || 'Unknown link state'} · {item.acked_at ? 'Acknowledged' : 'Unacknowledged'}</p>
    </li>;
  }
  return <div className="space-y-4">
    {selected && <IncidentDetail id={selected} onClose={() => setSelected('')} onChanged={() => setRefresh(n => n + 1)} />}
    <Card title="Alarms" subtitle="Active incidents and cleared incidents that still need acknowledgement.">
      <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
        <label className="text-xs font-semibold">State<select className="fx-input mt-1" value={state} onChange={e => { setState(e.target.value as typeof state); resetPage(); }}>
          <option value="active">Active</option><option value="needs_action">Needs action</option><option value="all">All</option>
        </select></label>
        <label className="text-xs font-semibold">Severity<select className="fx-input mt-1" value={severity} onChange={e => { setSeverity(e.target.value); resetPage(); }}>
          <option value="">All severities</option>{severities.map(s => <option key={s}>{s}</option>)}
        </select></label>
        <label className="text-xs font-semibold">Origin ID<input className="fx-input mt-1" value={origin} placeholder="All origins" onChange={e => { setOrigin(e.target.value); resetPage(); }} /></label>
        <div><span className="text-xs font-semibold">Search</span><SearchField label="Search alarms" placeholder="Rule or source" value={query}
          onChange={value => { setQuery(value); resetPage(); }} /></div>
      </div>
      {!validOrigin && <p role="alert" className="text-xs text-red-700">Enter a canonical origin UUID.</p>}
      <div className="my-2 flex flex-wrap gap-2">
        <Button size="sm" variant="outline" onClick={() => setRefresh(n => n + 1)}>Refresh</Button>
        <Button size="sm" variant="ghost" onClick={() => { setState('active'); setSeverity(''); setOrigin(''); setQuery(''); resetPage(); }}>Clear filters</Button>
      </div>
      {loading && <p role="status">Loading alarms…</p>}{error && <p role="alert" className="text-red-700">{error}</p>}
      {page && !page.items.length && <p>No incidents match these filters.</p>}
      {page && <div className="divide-y divide-fx-border">{Array.from(groups.entries()).map(([key, items]) =>
        items.length > 1 ? <details key={key} className="py-2">
          <summary className="cursor-pointer font-semibold">{items[0].cause_label || 'Shared cause'} · {items[0].group_size || items.length} incidents · {items.length} on this page</summary>
          <ul className="divide-y divide-fx-border pl-3">{items.map(row)}</ul>
        </details> : <ul key={key}>{items.map(row)}</ul>)}</div>}
      <Pages count={cursors.length} next={page?.next_cursor || null} onPrevious={() => setCursors(old => old.slice(0, -1))}
        onNext={() => { if (page?.next_cursor) setCursors(old => [...old, page.next_cursor!]); }} />
    </Card>
  </div>;
}

function History() {
  const [params] = useSearchParams();
  const [incident, setIncident] = useState(params.get('incident_id') || '');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [refresh, setRefresh] = useState(0);
  const [selected, setSelected] = useState('');
  const cursor = cursors[cursors.length - 1];
  const { page, loading, error } = usePage<Transition>(alarmUrl('/history', { incident_id: incident.trim(), limit: '50', cursor }), refresh);
  return <div className="space-y-4">
    {selected && <IncidentDetail id={selected} onClose={() => setSelected('')} onChanged={() => setRefresh(n => n + 1)} />}
    <Card title="Alarm history" subtitle="Incident transitions retain their original and received times.">
      <label className="block text-xs font-semibold">Incident ID (optional)<input className="fx-input mt-1" value={incident}
        onChange={e => { setIncident(e.target.value); setCursors([null]); }} /></label>
      <Button className="my-2" size="sm" variant="outline" onClick={() => setRefresh(n => n + 1)}>Refresh</Button>
      {loading && <p role="status">Loading history…</p>}{error && <p role="alert">{error}</p>}
      {page && !page.items.length && <p>No transitions returned.</p>}
      <ul className="divide-y divide-fx-border">{page?.items.map(row => <li key={row.id} className="py-3 text-[13px]">
        <strong>{row.transition}</strong> · {time(row.occurred_at)}
        <p className="text-xs text-fx-muted">Received {time(row.received_at)} · {row.actor || 'System'} · {row.origin_id} · sequence {row.sequence}</p>
        {row.note && <p>{row.note}</p>}
        <button type="button" className="text-[#1D63BD] underline" onClick={() => setSelected(row.incident_id)}>Incident {row.incident_id}</button>
      </li>)}</ul>
      <Pages count={cursors.length} next={page?.next_cursor || null} onPrevious={() => setCursors(old => old.slice(0, -1))}
        onNext={() => { if (page?.next_cursor) setCursors(old => [...old, page.next_cursor!]); }} />
    </Card>
  </div>;
}

function Rules({ canManage }: { canManage: boolean }) {
  const [query, setQuery] = useState('');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [refresh, setRefresh] = useState(0);
  const [editing, setEditing] = useState<Rule | 'new' | null>(null);
  const [duplicate, setDuplicate] = useState<Rule | null>(null);
  const [errorTextValue, setError] = useState('');
  const cursor = cursors[cursors.length - 1];
  const { page, loading, error } = usePage<Rule>(alarmUrl('/rules', { q: query.trim(), limit: '50', cursor }), refresh);
  function reload() { setRefresh(n => n + 1); }
  async function copy() {
    if (!duplicate) return;
    try { await alarmWrite('/rules/' + encodeURIComponent(duplicate.id) + '/duplicate', { expected_revision: duplicate.revision });
      setDuplicate(null); reload(); setError('');
    } catch (err) { setError(errorText(err)); }
  }
  if (editing) return <RuleEditor key={editing === 'new' ? 'new' : editing.id} rule={editing === 'new' ? undefined : editing}
    onCancel={() => setEditing(null)} onSaved={() => { setEditing(null); reload(); }} />;
  return <Card title="Alarm rules" subtitle="Rules are editable only at their owner installation."
    action={canManage && <Button size="sm" onClick={() => setEditing('new')}>New rule</Button>}>
    <SearchField label="Search alarm rules" placeholder="Search rules" value={query} onChange={value => { setQuery(value); setCursors([null]); }} />
    <Button className="my-2" size="sm" variant="outline" onClick={reload}>Refresh</Button>
    {loading && <p role="status">Loading rules…</p>}{error && <p role="alert">{error}</p>}
    {page && !page.items.length && <p>No rules match this search.</p>}
    <ul className="divide-y divide-fx-border">{page?.items.map(rule => <li key={rule.id} className="flex flex-wrap items-center gap-2 py-3 text-[13px]">
      <div className="min-w-0 flex-1 break-all"><strong>{rule.name}</strong>
        <p className="text-xs text-fx-muted">{rule.source_kind} · {rule.source_id} · {rule.condition} · revision {rule.revision}</p>
      </div>
      <Badge variant={severityStyle[rule.severity]}>{rule.severity}</Badge>
      <Badge>{rule.read_only ? 'Mirrored' : rule.enabled ? 'Enabled' : 'Disabled'}</Badge>
      {canManage && !rule.read_only && <>
        <Button size="sm" variant="outline" onClick={() => setEditing(rule)}>Edit</Button>
        <Button size="sm" variant="outline" onClick={() => { setError(''); setDuplicate(rule); }}>Duplicate</Button>
      </>}
    </li>)}</ul>
    <Pages count={cursors.length} next={page?.next_cursor || null} onPrevious={() => setCursors(old => old.slice(0, -1))}
      onNext={() => { if (page?.next_cursor) setCursors(old => [...old, page.next_cursor!]); }} />
    {duplicate && <ConfirmDialog isOpen title="Duplicate rule?" message="A new disabled local rule will be created."
      confirmLabel="Duplicate" error={errorTextValue || null} onConfirm={copy} onCancel={() => setDuplicate(null)} />}
  </Card>;
}

export function AlarmPage({ view }: { view: 'active' | 'history' | 'rules' }) {
  const access = useAlarmAccess();
  if (access.loading) return <p role="status">Checking alarm access…</p>;
  if (!access.capabilities.includes('alarms.read')) return <p role="alert">Alarm access is unavailable for this account.</p>;
  return <section className="space-y-4">
    <header><h1 className="text-[22px] font-bold text-fx-ink">Alarms &amp; Events</h1></header>
    <nav className="flex flex-wrap gap-4 border-b border-fx-border" aria-label="Alarms">
      {(['active', 'history', 'rules'] as const).map(tab => <Link key={tab} to={'/alarms/' + tab}
        aria-current={view === tab ? 'page' : undefined} className={'border-b-2 pb-2 text-[13px] font-semibold ' +
          (view === tab ? 'border-[#D9141D] text-[#A61119]' : 'border-transparent text-fx-muted')}>
        {tab === 'active' ? 'Active Alarms' : tab === 'history' ? 'Alarm History' : 'Alarm Rules'}
      </Link>)}
    </nav>
    {view === 'active' ? <Incidents /> : view === 'history' ? <History /> : <Rules canManage={access.capabilities.includes('alarms.manage')} />}
  </section>;
}

export function ActiveAlarmsPage() { return <AlarmPage view="active" />; }
export function AlarmHistoryPage() { return <AlarmPage view="history" />; }
export function AlarmRulesPage() { return <AlarmPage view="rules" />; }
