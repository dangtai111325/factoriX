import { Checkbox as CheckboxControl } from '../../components/common/FormControls';
import { InlineNotice } from '../../components/common/InlineNotice';
import { formatTimestamp as time } from '../../lib/format';
import { DataTable } from '../../components/common/DataTable';
import { FeaturePage } from '../../components/common/FeaturePage';
import { History as HistoryIcon, Check, ChevronLeft, ChevronRight, Copy, FilterX, Pencil, Plus, RefreshCw, Search, X } from 'lucide-react';
import { TextInput, Select } from '../../components/common/FormControls';
import { RemoteLoadingState } from '../../components/common/RemoteResourceState';
import React, { useEffect, useState } from 'react';
import { SourceInspector } from '../dataSources/SourceInspector';
import { Link, useSearchParams } from 'react-router-dom';
import { ApiError } from '../../api/client';
import { Badge, type BadgeVariant } from '../../components/common/Badge';
import { Button, buttonClassName } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { SearchField } from '../../components/common/SearchPicker';
import { serverNowMs } from '../../lib/serverClock';
import { alarmGet, alarmUrl, alarmWrite, useAlarmAccess, type Incident, type Page, type Rule, type Severity, type Transition } from './alarmApi';
import { alarmSourceLabels, alarmStateLabel, conditionLabels, qualityLabel, severityLabels, transitionLabel } from './alarmLabels';
import { RuleEditor } from './RuleEditor';
import { ActorLabel, AlarmClockGuide, IncidentTrend, TransitionTimes, TrendLink } from './IncidentEvidence';
import { ruleInitial, rulePayload } from './ruleModel';

const severities = Object.keys(severityLabels) as Severity[];
const severityStyle: Record<Severity, BadgeVariant> = { INFO: 'info', LOW: 'neutral', MEDIUM: 'warning', HIGH: 'error', CRITICAL: 'error' };

function errorText(err: unknown) {
  if (err instanceof ApiError && err.status === 409) return 'The alarm changed. Refresh and review the latest revision.';
  if (err instanceof ApiError && err.status === 403) return 'Your account cannot perform this action.';
  return 'Could not confirm the request. Refresh before trying again.';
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
  if (count === 1 && !next) return null;
  return <div className="mt-3 flex flex-wrap items-center justify-end gap-2 border-t border-fx-border pt-3 text-xs text-fx-muted">
    <Button icon={<ChevronLeft size={14} aria-hidden="true" />} size="sm" variant="outline" disabled={count < 2} onClick={onPrevious}>Previous</Button>
    <span>Page {count}</span><Button icon={<ChevronRight size={14} aria-hidden="true" />} size="sm" variant="outline" disabled={!next} onClick={onNext}>Next</Button>
  </div>;
}

type FilterOption = { id: string; label: string };
function AlarmFilter({ kind, value, origin, factory, onChange }: {
  kind: 'origin' | 'factory' | 'asset'; value: string; origin?: string; factory?: string; onChange: (id: string) => void;
}) {
  const [query, setQuery] = useState('');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [selected, setSelected] = useState<FilterOption | null>(null);
  const path = alarmUrl('/filter-options', { kind, origin_id: origin, factory_id: factory, q: query.trim(),
    cursor: cursors[cursors.length - 1], limit: '50' });
  const { page, loading, error } = usePage<FilterOption>(path, 0);
  const label = kind === 'origin' ? 'Edge / origin' : kind === 'factory' ? 'Factory' : 'Asset';
  const options = page?.items || [];
  return <div className="min-w-0 space-y-1">
    <label className="fx-field-label">{label}
      <Select className="mt-1" aria-label={label} value={value} onChange={e => {
        const id = e.target.value;
        setSelected(options.find(x => x.id === id) || null); onChange(id);
      }}>
        <option value="">All {kind === 'origin' ? 'origins' : kind === 'factory' ? 'factories' : 'assets'}</option>
        {value && !options.some(x => x.id === value) && <option value={value}>{selected?.id === value ? selected.label : value}</option>}
        {options.map(x => <option key={x.id} value={x.id}>{x.label}</option>)}
      </Select>
    </label>
    <TextInput aria-label={'Search ' + label} placeholder={'Find ' + label.toLowerCase()} value={query}
      onChange={e => { setQuery(e.target.value); setCursors([null]); }} />
    <div className="flex flex-wrap gap-2 text-xs">
      {cursors.length > 1 && <Button type="button" size="sm" variant="ghost" onClick={() => setCursors(c => c.slice(0,-1))}>Previous options</Button>}
      {page?.next_cursor && <Button type="button" size="sm" variant="ghost" onClick={() => setCursors(c => [...c,page.next_cursor])}>More options</Button>}
      {loading && <span className="text-fx-muted">Loading</span>}
      {!loading && !error && query.trim() && page && !options.length && (
        <span role="status" className="text-fx-muted">No matching options.</span>
      )}
    </div>
    {error && <InlineNotice>{error}</InlineNotice>}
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
  return <Card title="Incident details" action={<Button icon={<X size={14} aria-hidden="true" />} size="sm" variant="outline" onClick={onClose}>Close</Button>}>
    {error && !confirm && <InlineNotice className="my-2">{error}</InlineNotice>}
    {!item && !error && <RemoteLoadingState subject="incident" className="!py-5" />}
    {item && <div className="space-y-3 text-[13px] text-fx-body">
      <h3 className="font-bold">{item.rule_name}</h3>
      <div className="flex flex-wrap gap-2"><Badge variant={severityStyle[item.severity]}>{severityLabels[item.severity]}</Badge>
        <Badge>{alarmStateLabel(item.state)}</Badge>{item.link_state && <Badge variant="info">{alarmStateLabel(item.link_state)}</Badge>}</div>
      <dl className="grid gap-2 sm:grid-cols-2">
        {[
          ['Asset', item.asset_label || '—'], ['Source', item.source_label], ['Origin', item.origin_label || item.origin_id],
          ['Incident', item.id], ['Source ID', item.source_id],
          ['Rule revision', item.rule_revision], ['Condition', conditionLabels[item.condition]], ['Value / quality', JSON.stringify(item.value) + ' · ' + qualityLabel(item.quality)],
          ['Activated', time(item.activated_at)], ['Cleared', time(item.cleared_at)], ['Acknowledged', time(item.acked_at) + ' · ' + (item.ack_by_label || item.ack_by || '—')],
        ].map(([label, value]) => <div key={label} className="break-all"><dt className="text-xs text-fx-muted">{label}</dt><dd>{value}</dd></div>)}
      </dl>
      <div className="flex flex-wrap items-center gap-3">
        {item.asset_id && <Link className="text-fx-primary underline" to={'/factory/graph?resourceId=' + encodeURIComponent(item.asset_id)}>
          Open asset{item.asset_label ? ' · ' + item.asset_label : ''}</Link>}
        <TrendLink item={item} />
      </div>
      <IncidentTrend item={item} />
      {item.serving_point_id && (item.source_kind === 'signal' || item.source_kind === 'model_field') &&
        <Button icon={<Search size={14} aria-hidden="true" />} size="sm" variant="outline" onClick={() => setInspectId(item.serving_point_id)}>Inspect data</Button>}
      {inspectId && <SourceInspector pointId={inspectId} onClose={() => setInspectId(null)} />}
      {item.ack_note && <p>ACK note · {item.ack_note}</p>}
      {item.can_ack && <div className="space-y-2">
        <label className="fx-field-label block">Acknowledgement note
          <TextInput className="mt-1" maxLength={500} value={note} onChange={e => setNote(e.target.value)} />
        </label>
        <Button icon={<Check size={14} aria-hidden="true" />} size="sm" onClick={() => setConfirm(true)}>Acknowledge</Button>
      </div>}
      {!item.can_ack && <p className="text-xs text-fx-muted">ACK is unavailable for this incident or account.</p>}
      <h4 className="font-bold">Transition timeline</h4>
      <AlarmClockGuide />
      {history.error && <InlineNotice className="my-2">{history.error}</InlineNotice>}
      {history.loading && <RemoteLoadingState subject="timeline" className="!py-5" />}
      {!history.loading && !history.error && history.page && !history.page.items.length && (
        <p role="status" className="py-4 text-center text-fx-muted">No transitions available for this incident.</p>
      )}
      <ol className="divide-y divide-fx-border">{history.page?.items.map(row => <li key={row.id} className="py-2">
        <strong>{transitionLabel(row.transition)}</strong> · <ActorLabel row={row} /> · sequence {row.sequence}
        <TransitionTimes row={row} />
        {row.note && <p>{row.note}</p>}
      </li>)}</ol>
      {history.page?.next_cursor && <Link className="text-blue-700 underline" to={'/alarms/history?incident_id=' + encodeURIComponent(id)}>Open full history</Link>}
    </div>}
    {confirm && <ConfirmDialog isOpen title="Acknowledge incident?" message="ACK records your identity and note. The incident remains active until its clear condition is met."
      confirmLabel="Acknowledge" error={error || null} onConfirm={ack} onCancel={() => { setConfirm(false); setError(''); }} />}
  </Card>;
}

function Incidents() {
  const [params] = useSearchParams();
  const initial = params.get('state') === 'needs_action' ? 'needs_action' : 'active';
  const [state, setState] = useState<'active' | 'needs_action' | 'all'>(initial);
  const [showAllLevels, setShowAllLevels] = useState(false);
  const [severity, setSeverity] = useState('');
  const [origin, setOrigin] = useState('');
  const [factory, setFactory] = useState('');
  const [asset, setAsset] = useState('');
  const [cause, setCause] = useState('');
  const [query, setQuery] = useState('');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [selected, setSelected] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [now, setNow] = useState(serverNowMs);
  const requestedState = params.get('state');
  useEffect(() => {
    setState(requestedState === 'needs_action' ? 'needs_action' : 'active');
    setCursors([null]);
    setShowAllLevels(false);
  }, [requestedState]);
  const cursor = cursors[cursors.length - 1];
  const path = alarmUrl('/incidents', { state, severity, origin_id: origin, factory_id: factory,
    asset_id: asset, cause_id: cause, q: query.trim(), limit: '50', cursor, show_all_levels: showAllLevels ? 'true' : undefined });
  const { page, loading, error } = usePage<Incident>(path, refresh);
  useEffect(() => { const timer = window.setInterval(() => setNow(serverNowMs()), 30000); return () => window.clearInterval(timer); }, []);
  const resetPage = () => setCursors([null]);
  const groups = new Map<string, Incident[]>();
  for (const item of page?.items || []) {
    const key = item.cause_id && item.severity !== 'CRITICAL' ? 'cause:' + item.origin_id + ':' + item.cause_id : 'incident:' + item.id;
    groups.set(key, [...(groups.get(key) || []), item]);
  }
  function row(item: Incident) {
    return <li key={item.id} className="grid min-w-0 gap-2 border-b border-fx-border px-3 py-2.5 text-[13px] sm:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_minmax(0,1.4fr)]">
      <div className="min-w-0">
        <button type="button" className="break-words text-left font-bold text-blue-700 hover:underline" onClick={() => setSelected(item.id)}>{item.rule_name}</button>
        <p className="break-words text-xs text-fx-muted">{item.asset_label && item.asset_label + ' / '}{item.source_label} · {conditionLabels[item.condition]} · {JSON.stringify(item.value)} · {qualityLabel(item.quality)}</p>
        <p className="mt-1 text-xs text-fx-muted">{item.origin_label || 'Unknown origin'} · {item.link_state ? alarmStateLabel(item.link_state) : 'Unknown link state'}</p>
      </div>
      <div><div className="flex flex-wrap gap-1"><Badge variant={severityStyle[item.severity]}>{severityLabels[item.severity]}</Badge><Badge>{alarmStateLabel(item.state)}</Badge></div>
        <p className="mt-1 text-xs text-fx-muted">{item.acked_at ? 'Acknowledged' + (item.ack_by_label ? ' · ' + item.ack_by_label : '') : 'Unacknowledged'}</p>
      </div>
      <div className="tabular-nums"><time dateTime={item.activated_at}>{time(item.activated_at)}</time>
        <p className="text-xs text-fx-muted">{item.cleared_at ? 'Duration ' + age(item.activated_at, new Date(item.cleared_at).getTime()) : age(item.activated_at, now) + ' elapsed'}</p></div>
    </li>;
  }
  return <div className="space-y-4">
    {selected && <IncidentDetail key={selected} id={selected} onClose={() => setSelected('')} onChanged={() => setRefresh(n => n + 1)} />}
    <Card title="Active Alarms" subtitle="Active incidents and cleared incidents that still need acknowledgement."
      action={<Link to="/alarms/history" className={buttonClassName('outline', 'sm')}>
        <HistoryIcon size={14} aria-hidden="true" />Alarm History
      </Link>}>
      <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
        <label className="fx-field-label">State<Select className="mt-1" value={state} onChange={e => { setState(e.target.value as typeof state); resetPage(); }}>
          <option value="active">Active</option><option value="needs_action">Needs action</option><option value="all">All</option>
        </Select></label>
        <label className="fx-field-label">Severity<Select className="mt-1" value={severity} onChange={e => { setSeverity(e.target.value); resetPage(); }}>
          <option value="">All severities</option>{severities.map(s => <option key={s} value={s}>{severityLabels[s]}</option>)}
        </Select></label>
        <AlarmFilter kind="origin" value={origin} onChange={id => { setOrigin(id); setFactory(''); setAsset(''); setCause(''); resetPage(); }} />
        <AlarmFilter key={'factory-' + origin} kind="factory" value={factory} origin={origin}
          onChange={id => { setFactory(id); setAsset(''); resetPage(); }} />
        <AlarmFilter key={'asset-' + origin + '-' + factory} kind="asset" value={asset} origin={origin} factory={factory}
          onChange={id => { setAsset(id); resetPage(); }} />
        <div><span className="text-xs font-semibold">Search</span><SearchField label="Search alarms" placeholder="Rule or source" value={query}
          onChange={value => { setQuery(value); resetPage(); }} /></div>
      </div>
      {cause && <div className="my-2 flex items-center gap-2 text-xs">Shared cause filter active
        <Button size="sm" variant="outline" onClick={() => { setCause(''); resetPage(); }}>Clear cause</Button>
      </div>}
      {state === 'active' && <label className="my-2 flex items-center gap-2 text-xs text-fx-muted">
        <CheckboxControl checked={showAllLevels} onChange={e => { setShowAllLevels(e.target.checked); resetPage(); }} />
        Show all severity levels, including levels grouped under the highest
      </label>}
      <div className="my-2 flex flex-wrap gap-2">
        <Button icon={<RefreshCw size={14} aria-hidden="true" />} size="sm" variant="outline" onClick={() => setRefresh(n => n + 1)}>Refresh</Button>
        <Button icon={<FilterX size={14} aria-hidden="true" />} size="sm" variant="outline" onClick={() => { setState('active'); setSeverity(''); setOrigin(''); setFactory(''); setAsset(''); setQuery(''); setCause(''); setShowAllLevels(false); resetPage(); }}>Clear filters</Button>
      </div>
      {loading && <RemoteLoadingState subject="alarms" className="!py-5" />}{error && <InlineNotice className="my-2">{error}</InlineNotice>}
      {!loading && !error && page && !page.items.length && <p role="status" className="py-6 text-center text-fx-muted">
        {cursor ? 'No more incidents on this page.' : severity || origin || factory || asset || cause || query.trim()
          ? 'No incidents match these filters.' : state === 'active' ? 'No active incidents.'
          : state === 'needs_action' ? 'No incidents need action.' : 'No incidents recorded yet.'}
      </p>}
      {!!page?.items.length && <div>
        <div aria-hidden="true" className="hidden gap-2 border-y border-fx-border bg-[#F8FAFC] px-3 py-2 text-xs font-bold uppercase tracking-wide text-fx-muted sm:grid sm:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_minmax(0,1.4fr)]">
          <span>Rule / source</span><span>Severity / state</span><span>Activated (local)</span>
        </div>
        {Array.from(groups.entries()).map(([key, items]) =>
        items[0].cause_id && items[0].severity !== 'CRITICAL' && items[0].group_size > 1 ? <details key={key} className="py-2">
          <summary className="cursor-pointer font-semibold">{items[0].cause_label || 'Shared cause'} · {items[0].group_size || items.length} incidents · {items.length} on this page</summary>
          <ul className="divide-y divide-fx-border pl-3">{items.map(row)}</ul>
          {!cause && <Button size="sm" variant="outline" onClick={() => {
            setCause(items[0].cause_id!); setOrigin(items[0].origin_id); setFactory(''); setAsset('');
            setSeverity(''); setQuery(''); setShowAllLevels(true); resetPage();
          }}>Show all incidents in group</Button>}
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
    {selected && <IncidentDetail key={selected} id={selected} onClose={() => setSelected('')} onChanged={() => setRefresh(n => n + 1)} />}
    <Card title="Alarm history" subtitle="Open a rule to inspect its incident. Trends use the original activation time.">
      <div className="mb-3"><AlarmClockGuide /></div>
      <div className="mb-3 flex flex-wrap items-end gap-2"><label className="fx-field-label min-w-0 max-w-md flex-1 basis-48">Incident ID (optional)<TextInput className="mt-1" value={incident}
        onChange={e => { setIncident(e.target.value); setCursors([null]); }} /></label>
        {incident && <Button size="sm" variant="outline" onClick={() => { setIncident(''); setCursors([null]); }}>All incidents</Button>}
        <Button icon={<RefreshCw size={14} aria-hidden="true" />} size="sm" variant="outline" onClick={() => setRefresh(n => n + 1)}>Refresh</Button>
      </div>
      {loading && <RemoteLoadingState subject="history" className="!py-5" />}{error && <InlineNotice className="my-2">{error}</InlineNotice>}
      {!loading && !error && page && !page.items.length && <p role="status" className="py-6 text-center text-fx-muted">
        {cursor ? 'No more transitions on this page.' : incident.trim()
          ? 'No transitions match this incident filter.' : 'No alarm transitions recorded yet.'}
      </p>}
      {!!page?.items.length && <DataTable label="Alarm history" minWidth={720} rows={page.items} rowKey={row => row.id} columns={[
        { key: 'transition', label: 'Transition', render: row => <><Badge>{transitionLabel(row.transition)}</Badge><p className="mt-1 break-words text-xs text-fx-muted">{row.note}</p></> },
        { key: 'times', label: 'Local times', render: row => <TransitionTimes row={row} /> },
        { key: 'actor', label: 'Actor / origin', render: row => <div className="max-w-56 break-words"><ActorLabel row={row} />
          <p title={row.origin_id} className="text-xs text-fx-muted">{row.origin_label || row.origin_id}</p></div> },
        { key: 'sequence', label: 'Sequence', className: 'text-right tabular-nums', render: row => row.sequence },
        { key: 'incident', label: 'Rule / source', render: row => <div className="max-w-60 break-words">
          <button type="button" title={row.incident_id} className="text-left font-semibold text-blue-700 hover:underline"
            onClick={() => setSelected(row.incident_id)}>{row.rule_name || row.incident_id}</button>
          <p className="text-xs text-fx-muted">{[row.asset_label, row.source_label].filter(Boolean).join(' / ')}</p>
          <div className="mt-1 flex flex-wrap gap-2 text-xs">
            <TrendLink item={row} />
            {incident !== row.incident_id && <button type="button" className="text-fx-primary underline"
              onClick={() => { setIncident(row.incident_id); setCursors([null]); }}>Only this incident</button>}
          </div>
        </div> },
      ]} />}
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
    action={canManage && <Button icon={<Plus size={14} aria-hidden="true" />} size="sm" onClick={() => setEditing('new')}>New rule</Button>}>
    <div className="mb-3 flex flex-wrap items-center gap-2">
      <div className="min-w-0 max-w-sm flex-1 basis-48">
        <SearchField label="Search alarm rules" placeholder="Search rules" value={query} onChange={value => { setQuery(value); setCursors([null]); }} />
      </div>
      <Button icon={<RefreshCw size={14} aria-hidden="true" />} size="sm" variant="outline" onClick={reload}>Refresh</Button>
    </div>
    {loading && <RemoteLoadingState subject="rules" className="!py-5" />}{error && <InlineNotice className="my-2">{error}</InlineNotice>}
    {!loading && !error && page && !page.items.length && <p role="status" className="py-6 text-center text-fx-muted">
      {cursor ? 'No more rules on this page.' : query.trim() ? 'No rules match this search.'
        : canManage ? 'No alarm rules yet. Choose New rule to monitor a source.' : 'No alarm rules are available.'}
    </p>}
    {!!page?.items.length && <DataTable label="Alarm rules" minWidth={560} rows={page.items} rowKey={rule => rule.id} columns={[
      { key: 'name', label: 'Rule / source', render: rule => <div className="max-w-xs break-all"><strong>{rule.name}</strong><p className="text-xs text-fx-muted">{alarmSourceLabels[rule.source_kind]} · {rule.source_id}</p></div> },
      { key: 'condition', label: 'Condition', render: rule => <>{conditionLabels[rule.condition]}<p className="text-xs text-fx-muted">Revision {rule.revision}</p></> },
      { key: 'severity', label: 'Severity', render: rule => <Badge variant={severityStyle[rule.severity]}>{severityLabels[rule.severity]}</Badge> },
      { key: 'state', label: 'State', render: rule => <Badge>{rule.read_only ? 'Mirrored' : rule.enabled ? 'Enabled' : 'Disabled'}</Badge> },
      ...(canManage ? [{ key: 'actions', label: 'Actions', render: (rule: Rule) => !rule.read_only && <div className="flex flex-wrap gap-1">
        <Button size="sm" variant="outline" icon={<Pencil size={14} />} onClick={() => setEditing(rule)}>Edit</Button>
        <Button size="sm" variant="outline" icon={<Copy size={14} />} onClick={() => { setError(''); setDuplicate(rule); }}>Duplicate</Button>
      </div> }] : []),
    ]} />}
    <Pages count={cursors.length} next={page?.next_cursor || null} onPrevious={() => setCursors(old => old.slice(0, -1))}
      onNext={() => { if (page?.next_cursor) setCursors(old => [...old, page.next_cursor!]); }} />
    {duplicate && <ConfirmDialog isOpen title="Duplicate rule?" message="A new disabled local rule will be created."
      confirmLabel="Duplicate" error={errorTextValue || null} onConfirm={copy} onCancel={() => setDuplicate(null)} />}
  </Card>;
}

export function AlarmPage({ view }: { view: 'active' | 'history' | 'rules' }) {
  const access = useAlarmAccess();
  return <FeaturePage title="Alarms & Events" action={view === 'history' && (
    <Link to="/alarms/active" className={buttonClassName('outline', 'sm')}>
      <ChevronLeft size={14} aria-hidden="true" />Back to Active Alarms
    </Link>
  )}>
    {access.loading ? <RemoteLoadingState subject="alarm permissions" /> :
      !access.capabilities.includes('alarms.read') ? <Card><InlineNotice className="my-2">Alarm access is unavailable for this account.</InlineNotice></Card> :
      view === 'active' ? <Incidents /> : view === 'history' ? <History /> : <Rules canManage={access.capabilities.includes('alarms.manage')} />}
  </FeaturePage>;
}

export function ActiveAlarmsPage() { return <AlarmPage view="active" />; }
export function AlarmHistoryPage() { return <AlarmPage view="history" />; }
export function AlarmRulesPage() { return <AlarmPage view="rules" />; }
