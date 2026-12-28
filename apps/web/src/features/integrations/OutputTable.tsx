import { formatTimestamp } from '../../lib/format';
import { Select as SelectControl } from '../../components/common/FormControls';
import { useState } from 'react';
import { Activity, ChevronDown, Copy, KeyRound, Pause, Play, Send, ShieldOff } from 'lucide-react';
import { Link } from 'react-router-dom';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { OutputPayloadPreview } from './OutputPayloadPreview';
import { DataTable, TablePagination } from '../../components/common/DataTable';
import { StatusBadge } from '../../components/common/StatusBadge';
import { SearchField } from '../../components/common/SearchPicker';
import { liveDeliveryLabel, type Output } from './outputsApi';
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
    BROKER_REJECTED: 'Broker rejected the connection',
    INVALID_CONFIGURATION: 'Invalid destination configuration', OUTPUT_TOPIC_CONFLICT: 'MQTT input topic conflict',
    OUTPUT_QUOTA: 'Snapshot queue at capacity', OUTPUT_TOO_LARGE: 'Message exceeded 128 KiB',
    PUBACK_TIMEOUT: 'Broker did not acknowledge the message', DNS_UNAVAILABLE: 'Destination could not be resolved',
    HTTP_RETRY: 'Receiver requested a retry', HTTP_REJECTED: 'Receiver rejected the message',
    TLS_REJECTED: 'Certificate verification failed', TRANSPORT_UNAVAILABLE: 'Connection interrupted',
    ENDPOINT_DENIED: 'Destination is outside the allowed network', STATE_CHANGED: 'Output state changed',
    SUPERSEDED: 'Replaced by a newer sample', OUTPUT_SCOPE_CHANGED: 'Source access changed',
  };
  return messages[reason] || reason.replace(/_/g, ' ').toLowerCase();
}

export function troubleshooting(reason: string | null): string | null {
  switch (reason) {
    case 'BROKER_REJECTED': return 'Review the MQTT credentials, client ID and broker access policy.';
    case 'HTTP_REJECTED': return 'Check the HTTP status in Delivery details. For 401 or 403, verify receiver permissions and signing key.';
    case 'TLS_REJECTED': return 'Check the certificate name, expiry and trust chain at the destination.';
    case 'ENDPOINT_DENIED': return 'Ask the administrator to check the allowed host, port and DNS addresses.';
    case 'DNS_UNAVAILABLE': return 'Check name resolution from the sending installation.';
    case 'INVALID_CONFIGURATION': return 'Verify the output settings and saved credentials.';
    case 'OUTPUT_TOPIC_CONFLICT': return 'Choose an output topic outside all active MQTT input subscriptions.';
    case 'OUTPUT_QUOTA': return 'Review retained failures. New snapshots wait for capacity while existing messages can still be replayed if eligible.';
    case 'OUTPUT_TOO_LARGE': return 'Reduce the number of selected points per output.';
    default: return null;
  }
}

function sourceSummary(output: Output) {
  const { scope, point_ids: points } = output;
  if ('rule_ids' in scope) return scope.rule_ids.length + (scope.rule_ids.length === 1 ? ' rule' : ' rules');
  if ('report_ids' in scope) return scope.report_ids.length + (scope.report_ids.length === 1 ? ' report' : ' reports');
  return points.length + (points.length === 1 ? ' point' : ' points') + ' · ' + output.interval_ms / 1000 + ' s';
}

export function OutputTable({ items, select }: { items: Output[]; select: (action: Action) => void }) {
  const [query, setQuery] = useState('');
  const [state, setState] = useState('CURRENT');
  const [page, setPage] = useState(0);
  const [selected, setSelected] = useState('');
  const revoked = items.filter(item => item.state === 'REVOKED').length;
  const current = items.length - revoked;
  const onlyRevoked = state === 'CURRENT' && !current && revoked > 0 && !query.trim();
  const matches = items.filter(item => (!state || (state === 'CURRENT' ? item.state !== 'REVOKED' : state === item.state)) &&
    (item.name + ' ' + item.endpoint).toLowerCase().includes(query.trim().toLowerCase()));
  const count = Math.ceil(matches.length / 20);
  const index = Math.min(page, Math.max(0, count - 1));
  const rows = matches.slice(index * 20, index * 20 + 20);
  const output = rows.find(item => item.id === selected);
  const hint = troubleshooting(output?.last_error ?? null);
  const configurationIssue = ['BROKER_REJECTED', 'HTTP_REJECTED', 'TLS_REJECTED',
    'ENDPOINT_DENIED', 'INVALID_CONFIGURATION', 'OUTPUT_TOPIC_CONFLICT'].includes(output?.last_error ?? '');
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
        <option value="CURRENT">Current outputs</option>
        <option value="">All states</option>
        <option value="ACTIVE">Active</option><option value="PAUSED">Paused</option>
        <option value="DRAFT">Draft</option><option value="REVOKED">Revoked ({revoked})</option>
      </SelectControl>
      <span className="ml-auto text-[12px] text-fx-muted" aria-live="polite">
        {onlyRevoked ? revoked + ' revoked' : state === 'CURRENT'
          ? matches.length + ' of ' + current + ' current' + (revoked ? ' · ' + revoked + ' revoked' : '')
          : matches.length + ' of ' + items.length + ' outputs'}
      </span>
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
      { key: 'delivery', label: 'Live delivery · 7 days', render: item => {
        const result = liveDeliveryLabel(item);
        return <>
          {result.state === 'UNKNOWN' ? <span className="text-fx-muted">{result.label}</span>
            : <StatusBadge status={result.state} label={result.label} />}
          {!!item.live_pending && <span className="block text-[12px]">{item.live_pending} live pending</span>}
          {!!item.failed && <Link className="block text-xs font-semibold text-fx-primary underline underline-offset-2"
            aria-label={'Failed deliveries for ' + item.name}
            to={'/integrations/deliveries?output=' + encodeURIComponent(item.id) + '&status=FAILED'}>
            {item.failed} failed across all types
          </Link>}
        </>;
      } },
      { key: 'last', label: 'Last live success · 7 days', render: item =>
        item.last_live_success_at ? displayTime(item.last_live_success_at) : <span className="text-fx-muted">—</span> },
      { key: 'actions', label: 'Actions', className: 'text-right', render: item => <Button size="sm" variant="outline"
        aria-label={'Details for ' + item.name} aria-expanded={selected === item.id}
        onClick={() => setSelected(selected === item.id ? '' : item.id)}>Details</Button> },
    ]} /> : <div className="space-y-2 py-8 text-center text-[13px] text-fx-muted">
      {onlyRevoked ? <>
        <h3 className="text-base font-semibold text-fx-ink">No current outputs</h3>
        <p>All previous outputs were revoked. Choose New output to create a draft and preview its payload.</p>
        <Button type="button" variant="outline" size="sm" onClick={() => { setState('REVOKED'); changePage(0); }}>
          View revoked outputs
        </Button>
      </> : <>
        <p>No outputs match these filters.</p>
        <Button type="button" variant="outline" size="sm" onClick={() => {
          setQuery(''); setState(''); changePage(0);
        }}>Clear filters and show all states</Button>
      </>}
    </div>}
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
        {output.next_read_at && <div><dt className="text-[12px] text-fx-muted">Next sample check at last refresh</dt>
          <dd>{displayTime(output.next_read_at)}</dd></div>}
        {output.deadband != null && <div><dt className="text-[12px] text-fx-muted">Deadband</dt>
          <dd>Absolute change &gt; {output.deadband}</dd></div>}
        {output.topic && <div><dt className="text-[12px] text-fx-muted">Topic</dt><dd className="break-all">{output.topic}</dd></div>}
      </dl>
      <p className="text-xs text-fx-muted">
        Live results exclude tests and replays. {output.live_failed ?? '—'} live failures over the last 7 days.
        {output.last_live_failure_at && ' Most recent failure ' + displayTime(output.last_live_failure_at) + '.'}
        {' '}Transport acceptance does not confirm processing by the receiving application.
      </p>
      {output.last_error && <div className="space-y-1 text-[13px]">
        <p className="text-red-700">Latest error across all types · {deliveryReason(output.last_error)}</p>
        {hint && <p>{hint}</p>}
        {output.next_read_at && configurationIssue && <p className="text-xs text-fx-muted">
          Configuration failures can delay new samples for five minutes. After correcting the issue, use Send test to check the destination and end this delay.
        </p>}
      </div>}
      {output.state !== 'REVOKED' && <OutputPayloadPreview kind={output.kind} trigger={output.trigger} qos={output.qos} />}
      {output.state !== 'REVOKED' && <div className="flex flex-wrap gap-2">
        {output.state === 'ACTIVE'
          ? <Button size="sm" variant="outline" icon={<Pause size={14} />}
            onClick={() => select({ kind: 'state', output, state: 'PAUSED' })}>Pause</Button>
          : <Button size="sm" variant="outline" icon={<Play size={14} />}
            onClick={() => select({ kind: 'state', output, state: 'ACTIVE' })}>Activate</Button>}
        <Button size="sm" variant="outline" icon={<Send size={14} />} onClick={() => select({ kind: 'test', output })}>Send test</Button>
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
