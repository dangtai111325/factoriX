import { formatTimestamp } from '../../lib/format';
import { Select as SelectControl } from '../../components/common/FormControls';
import { useState } from 'react';
import { Activity, ChevronDown, Copy, KeyRound, Pause, Play, Send, ShieldOff } from 'lucide-react';
import { Link } from 'react-router-dom';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { DataTable, TablePagination } from '../../components/common/DataTable';
import { StatusBadge } from '../../components/common/StatusBadge';
import { SearchField } from '../../components/common/SearchPicker';
import type { Output } from './outputsApi';
import type { Action } from './OutputsPage';

export const triggerNames = {
  periodic: 'On a schedule', change: 'When values change', alarm: 'Alarm events', report: 'Report events',
};

export function displayTime(value: string | null) {
  return value ? formatTimestamp(value) : 'Never';
}

export function deliveryReason(reason: string) {
  const messages: Record<string, string> = {
    BEST_EFFORT: 'Best effort · no acknowledgement',
    BROKER_UNAVAILABLE: 'Broker unavailable', BROKER_TIMEOUT: 'Broker took too long to respond',
    PUBACK_TIMEOUT: 'Broker did not acknowledge the message', DNS_UNAVAILABLE: 'Destination could not be resolved',
    HTTP_RETRY: 'Receiver requested a retry', HTTP_REJECTED: 'Receiver rejected the message',
    TLS_REJECTED: 'Certificate verification failed', TRANSPORT_UNAVAILABLE: 'Connection interrupted',
    ENDPOINT_DENIED: 'Destination is outside the allowed network', STATE_CHANGED: 'Output state changed',
    SUPERSEDED: 'Replaced by a newer sample', OUTPUT_SCOPE_CHANGED: 'Source access changed',
  };
  return messages[reason] || reason.replace(/_/g, ' ').toLowerCase();
}

function sourceSummary(output: Output) {
  const { scope, point_ids: points } = output;
  if ('rule_ids' in scope) return scope.rule_ids.length + (scope.rule_ids.length === 1 ? ' rule' : ' rules');
  if ('report_ids' in scope) return scope.report_ids.length + (scope.report_ids.length === 1 ? ' report' : ' reports');
  return points.length + (points.length === 1 ? ' point' : ' points') + ' · ' + output.interval_ms / 1000 + ' s';
}

export function OutputTable({ items, select }: { items: Output[]; select: (action: Action) => void }) {
  const [query, setQuery] = useState('');
  const [state, setState] = useState('');
  const [page, setPage] = useState(0);
  const [selected, setSelected] = useState('');
  const matches = items.filter(item => (!state || state === item.state) &&
    (item.name + ' ' + item.endpoint).toLowerCase().includes(query.trim().toLowerCase()));
  const count = Math.ceil(matches.length / 20);
  const index = Math.min(page, Math.max(0, count - 1));
  const rows = matches.slice(index * 20, index * 20 + 20);
  const output = rows.find(item => item.id === selected);
  function changePage(next: number) {
    setPage(next);
    setSelected('');
  }
  return <Card>
    <div className="mb-4 flex flex-wrap items-center gap-3">
      <div className="min-w-0 flex-1 sm:max-w-sm">
        <SearchField label="Search outputs" placeholder="Search name or destination" value={query}
          onChange={value => { setQuery(value); changePage(0); }} />
      </div>
      <SelectControl className="max-w-44" aria-label="Output state" value={state}
        onChange={e => { setState(e.target.value); changePage(0); }}>
        <option value="">All states</option>
        <option value="ACTIVE">Active</option><option value="PAUSED">Paused</option>
        <option value="DRAFT">Draft</option><option value="REVOKED">Revoked</option>
      </SelectControl>
      <span className="ml-auto text-[12px] text-fx-muted" aria-live="polite">{matches.length} of {items.length} outputs</span>
    </div>
    {rows.length ? <DataTable label="Outputs" minWidth={780} rowKey={item => item.id} rows={rows} columns={[
      { key: 'name', label: 'Output', render: item => <button type="button" aria-expanded={selected === item.id}
        className="flex items-center gap-2 text-left font-semibold text-fx-ink hover:text-fx-primary"
        onClick={() => setSelected(selected === item.id ? '' : item.id)}>
        <ChevronDown size={15} className={selected === item.id ? 'shrink-0 rotate-180' : 'shrink-0'} />
        <span className="max-w-64 break-words">{item.name}
          <span className="block text-[12px] font-normal text-fx-muted">{item.kind === 'mqtt' ? 'MQTT · QoS ' + (item.qos ?? 1) : 'HTTPS webhook'}</span>
        </span>
      </button> },
      { key: 'state', label: 'State', render: item => <StatusBadge status={item.state}
        label={item.state === 'REVOKED' ? 'Revoked' : undefined} /> },
      { key: 'trigger', label: 'Trigger', render: item => <>{triggerNames[item.trigger]}
        <span className="block text-[12px] text-fx-muted">{sourceSummary(item)}</span></> },
      { key: 'delivery', label: 'Delivery', render: item => <>
        {item.failed || item.last_error ? <StatusBadge status="FAILED" label={item.failed ? item.failed + ' failed' : 'Last attempt failed'} />
          : item.pending ? <StatusBadge status="QUEUED" label={item.pending + ' pending'} />
          : item.last_success_at ? <StatusBadge status="GOOD" label={item.qos === 0 ? 'Best effort' : item.kind === 'mqtt' ? 'Acknowledged' : 'Accepted'} />
          : <span className="text-fx-muted">No deliveries</span>}
        {item.pending > 0 && (item.failed > 0 || item.last_error) && <span className="block text-[12px]">{item.pending} pending</span>}
      </> },
      { key: 'last', label: 'Last success', render: item => displayTime(item.last_success_at) },
      { key: 'actions', label: 'Actions', className: 'text-right', render: item => <Button size="sm" variant="outline"
        aria-label={'Details for ' + item.name} aria-expanded={selected === item.id}
        onClick={() => setSelected(selected === item.id ? '' : item.id)}>Details</Button> },
    ]} /> : <p className="py-8 text-center text-fx-muted">No outputs match these filters.</p>}
    {count > 1 && <TablePagination count={count} page={index} onPage={changePage} />}
    {output && <section className="mt-3 space-y-3 rounded-control border border-fx-border bg-slate-50 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="break-words font-semibold text-fx-ink">{output.name}</h3>
        <Link className="inline-flex items-center gap-1.5 font-semibold text-fx-primary hover:underline"
          to={'/integrations/deliveries?output=' + encodeURIComponent(output.id)}>
          <Activity size={15} />View deliveries
        </Link>
      </div>
      <dl className="grid gap-3 sm:grid-cols-2">
        <div><dt className="text-[12px] text-fx-muted">Destination</dt><dd className="break-all">{output.endpoint}</dd></div>
        {output.deadband != null && <div><dt className="text-[12px] text-fx-muted">Deadband</dt>
          <dd>Absolute change &gt; {output.deadband}</dd></div>}
        {output.topic && <div><dt className="text-[12px] text-fx-muted">Topic</dt><dd className="break-all">{output.topic}</dd></div>}
      </dl>
      {output.last_error && <p className="text-red-700">{deliveryReason(output.last_error)}</p>}
      {output.state !== 'REVOKED' && <div className="flex flex-wrap gap-2">
        {output.state === 'ACTIVE'
          ? <Button size="sm" variant="outline" icon={<Pause size={14} />}
            onClick={() => select({ kind: 'state', output, state: 'PAUSED' })}>Pause</Button>
          : <Button size="sm" variant="outline" icon={<Play size={14} />}
            onClick={() => select({ kind: 'state', output, state: 'ACTIVE' })}>Activate</Button>}
        <Button size="sm" variant="outline" icon={<Send size={14} />} onClick={() => select({ kind: 'test', output })}>Test</Button>
        <Button size="sm" variant="outline" icon={<Copy size={14} />} onClick={() => select({ kind: 'duplicate', output })}>Duplicate</Button>
        {output.kind === 'webhook' && (output.state === 'PAUSED' || output.state === 'DRAFT') &&
          <Button size="sm" variant="outline" icon={<KeyRound size={14} />}
            onClick={() => select({ kind: 'rotate', output })}>Rotate secret</Button>}
        <Button size="sm" variant="danger" icon={<ShieldOff size={14} />}
          onClick={() => select({ kind: 'state', output, state: 'REVOKED' })}>Revoke</Button>
      </div>}
    </section>}
  </Card>;
}
