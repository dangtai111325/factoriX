import { brokerMeasurement, capacityPercent, capacityStatus, type Capacity, type LimitState } from './healthCapacity';
import { InlineNotice } from '../../components/common/InlineNotice';
import { formatBytes, formatTimestamp } from '../../lib/format';
import { Badge } from '../../components/common/Badge';
import { DataTable } from '../../components/common/DataTable';
import { FeaturePage } from '../../components/common/FeaturePage';
import { Download, RefreshCw } from 'lucide-react';
import { Select } from '../../components/common/FormControls';
import { RemoteLoadingState } from '../../components/common/RemoteResourceState';
import { useEffect, useState } from 'react';
import { api } from '../../api/client';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { useAuth } from '../auth';
import { hasPermission } from './adminApi';

type Stamp = string | null;
type Measure = number | null;
type Cpu = { used_cores: number; limit_cores: Measure; limit_state: LimitState; pressure: string; percent: Measure };
type Connection = {
  id: string; protocol: string; state: string; last_success_at: Stamp; live_lag_ms: Measure; active_bindings: number;
};
type Peer = {
  origin_id: string; state: string; heartbeat: Stamp; pending_bytes: Measure; pressure?: string; quota?: number;
  latest_at?: Stamp; history_at?: Stamp; catalog_revision?: number; desired_revision?: number;
  applied_revision?: number; last_sync_at?: Stamp;
};
type FreshnessSample = { sampled: number; truncated: boolean; states: Record<string, number> };
type Health = {
  at: string; installation_id: string; role: string; version: Stamp; build: Stamp; protocol: number[];
  host: { cpu_percent: Measure; cpu?: Cpu | null; memory: Capacity | null; disk: Capacity | null; process_uptime_s: number };
  postgres: { state: string; bytes: Measure }; historian: { state: string; bytes: Measure };
  broker: { state: string; measurement?: string; checked_at?: Stamp; age_s?: Measure; ready: Measure; unacked: Measure; oldest_s: Measure; dead_letters: Measure };
  collector: { processes: Record<string, { state: string; last_heartbeat: Stamp; report: Stamp }>;
    pending: Measure; ingest_per_minute: Measure };
  connections: { items: Connection[]; total?: number; truncated: boolean };
  freshness: FreshnessSample;
  replica_freshness?: FreshnessSample | null;
  peers: Peer[]; peer_total?: number; alarm: { enabled: number; next_due: Stamp; state: string };
  storage: { postgres_groups: Record<string, Measure>; retention_days: Record<string, number> };
  integration: {
    local_open_sockets: number; window_minutes: number; channels: { channel: string; category: string; succeeded: number; failed: number;
      retries: number; bytes_sent: number; p95_upper_ms: Measure; observed_minutes: number; anonymous: boolean }[];
    outputs: { id: string; kind: string; state: string; pending: number; failed: number; oldest_pending_at: Stamp;
      last_success_at: Stamp }[];
  };
};

function bytes(value?: Measure) {
  if (value == null) return 'Unknown';
  return formatBytes(value);
}

function value(amount?: Measure, suffix = '') {
  return amount == null ? 'Unknown' : amount.toLocaleString() + suffix;
}

function Facts({ rows }: { rows: [string, React.ReactNode][] }) {
  return <dl className="grid gap-3 text-[13px] sm:grid-cols-2 lg:grid-cols-3">
    {rows.map(([name, data]) => <div key={name} className="min-w-0 border-l-2 border-fx-border pl-3 [overflow-wrap:anywhere]">
      <dt className="text-xs text-fx-muted">{name}</dt>
      <dd className="mt-0.5 font-medium tabular-nums">{data ?? 'Unknown'}</dd>
    </div>)}
  </dl>;
}

function CapacityRow({ title, data }: { title: string; data: Capacity | null }) {
  const { limit, percent: pct, label } = capacityStatus(data);
  const warning = pct != null && (data?.pressure === 'CRITICAL' || data?.pressure === 'WARNING');
  return <div className="space-y-1">
    <p className="flex items-center justify-between gap-3 text-[13px]">
      <strong>{title}</strong><span className={warning ? 'font-semibold text-red-700' : ''}>
        {label}{pct != null && ' · ' + capacityPercent(pct)}
      </span>
    </p>
    {pct != null && <div role="progressbar" aria-label={title + ' in use'} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.min(100, pct)} aria-valuetext={capacityPercent(pct)} className="h-1.5 overflow-hidden rounded-full bg-fx-bg-soft"><div className={warning ? 'h-full bg-amber-500' : 'h-full bg-emerald-500'} style={{ width: Math.min(100, pct) + '%' }} /></div>}
    <p className="text-xs text-fx-muted">{bytes(data?.used)} used
      {limit != null && ' · ' + bytes(limit) + ' capacity'}
      {data?.free != null && ' · ' + bytes(data.free) + ' free (' + data.free.toLocaleString() + ' bytes)'}</p>
    {data?.free != null && <p className="text-xs text-fx-muted">
      Used ÷ capacity · warning ≥80% · critical ≥95%. Reserved disk space can reduce available bytes.
    </p>}
  </div>;
}

function CpuRow({ cpu, legacyPercent }: { cpu?: Cpu | null; legacyPercent: Measure }) {
  const label = cpu?.limit_state === 'UNLIMITED' ? 'No cgroup limit set'
    : cpu?.limit_state === 'UNKNOWN' ? 'Limit unknown'
    : cpu?.pressure ?? 'Pressure unknown';
  return <div className="space-y-1">
    <p className="flex items-center justify-between gap-3 text-[13px]">
      <strong>CPU</strong><span>{label}{cpu?.percent != null && ' · ' + value(cpu.percent, '%')}</span>
    </p>
    <p className="text-xs text-fx-muted">{cpu
      ? value(cpu.used_cores, ' cores used') + (cpu.limit_cores == null ? '' : ' · ' + value(cpu.limit_cores, ' cores limit'))
      : legacyPercent == null ? 'Usage unknown' : value(legacyPercent, '%')}</p>
  </div>;
}

function Diagnostics({ minutes, health }: { minutes: number; health: Health }) {
  const [ready, setReady] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  async function download() {
    setBusy(true); setError(false);
    try {
      const bundle = await api<unknown>('/api/v1/system/diagnostics', {
        method: 'POST', cache: 'no-store', body: JSON.stringify({ minutes }),
      });
      const url = URL.createObjectURL(new Blob([JSON.stringify(bundle, null, 2)], { type: 'application/json' }));
      const link = document.createElement('a');
      link.href = url; link.download = 'factorix-diagnostics.json'; link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      setReady(false);
    } catch { setError(true); }
    finally { setBusy(false); }
  }
  return <Card title="Diagnostics">
    {!ready && <Button icon={<Download size={14} aria-hidden="true" />} variant="outline" onClick={() => setReady(true)}>Review diagnostic export</Button>}
    {ready && <div className="space-y-3 text-[13px]">
      <p>Installation identity, resource usage, service states, storage sizes, queue counts and integration totals for the last {minutes} minutes.</p>
      <p>Current sample · {health.connections.items.length} of {value(health.connections.total ?? null)} local connections,
        {' '}{health.peers.length} of {value(health.peer_total ?? null)} linked peers,
        {' '}{Math.min(200, health.integration.outputs.length)} of {health.integration.outputs.length} outputs.
        The file records actual counts at download time and flags partial lists.</p>
      <p>Excludes raw values, connection addresses, credentials, logs and user notes. Downloads are audited.</p>
      <div className="flex gap-2">
        <Button disabled={busy} onClick={() => void download()}>{busy ? 'Preparing…' : 'Download JSON'}</Button>
        <Button disabled={busy} variant="outline" onClick={() => setReady(false)}>Cancel</Button>
      </div>
    </div>}
    {error && <InlineNotice className="my-2">Diagnostic export failed. Refresh and try again.</InlineNotice>}
  </Card>;
}

function HealthContent() {
  const [health, setHealth] = useState<Health | null>(null);
  const [minutes, setMinutes] = useState(60);
  const [refresh, setRefresh] = useState(0);
  const [error, setError] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    setError(false); setHealth(null);
    api<Health>('/api/v1/system/health?minutes=' + minutes, { signal: controller.signal, cache: 'no-store' })
      .then(result => { if (!controller.signal.aborted) setHealth(result); })
      .catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [minutes, refresh]);
  return <FeaturePage title="System Health" subtitle="Health and storage for this installation." action={
    <div className="flex flex-wrap items-end gap-2">
      <label className="fx-field-label">Traffic window
        <Select controlSize="compact" value={minutes} className="mt-1" onChange={e => setMinutes(Number(e.target.value))}>
          <option value={15}>15 min</option><option value={60}>1 hour</option><option value={1440}>24 hours</option>
        </Select>
      </label>
      <Button size="sm" variant="outline" icon={<RefreshCw size={14} />} onClick={() => setRefresh(n => n + 1)}>Refresh</Button>
    </div>
  }>
    {error && <InlineNotice className="my-2">Health data unavailable. Refresh to retry.</InlineNotice>}
    {!health && !error && <RemoteLoadingState subject="health measurements" className="!py-5" />}
    {health && <>
      <Card title="Installation" subtitle={'Measured ' + formatTimestamp(health.at) + ' (local)'}>
        <Facts rows={[['Role', health.role], ['Installation ID', health.installation_id && <span className="font-mono text-xs">{health.installation_id}</span>], ['Version', health.version],
          ['Build', health.build], ['Peer protocol', health.protocol.join('–')],
          ['Process uptime', value(health.host.process_uptime_s, ' s')]]} />
      </Card>
      <Card title="Resource use" subtitle="Cgroup measurements and data filesystem. Warning at 80%, critical at 95%.">
        <div className="grid gap-4 sm:grid-cols-3">
          <CpuRow cpu={health.host.cpu} legacyPercent={health.host.cpu_percent} />
          <CapacityRow title="Memory" data={health.host.memory} />
          <CapacityRow title="Data disk" data={health.host.disk} />
        </div>
      </Card>
      <Card title="Services">
        <Facts rows={[['PostgreSQL', health.postgres.state], ['TDengine', health.historian.state],
          ['RabbitMQ', health.broker.state + ' · ' + brokerMeasurement(health.broker.measurement)],
          ['Broker probe · AMQP / Management', health.broker.checked_at
            ? formatTimestamp(health.broker.checked_at) + ' · ' + value(health.broker.age_s, ' s old')
            : brokerMeasurement(health.broker.measurement)],
          ['Ready messages', value(health.broker.ready)],
          ['Unacknowledged', value(health.broker.unacked)], ['Dead letters', value(health.broker.dead_letters)],
          ['Oldest queued', health.broker.ready === 0 ? 'No queued messages' : value(health.broker.oldest_s, ' s')], ['Collector backlog', value(health.collector.pending)],
          ['Ingest per minute', value(health.collector.ingest_per_minute)], ['Enabled alarm rules', health.alarm.enabled], ['Alarm evaluator', health.alarm.state],
          ['Next evaluation due', formatTimestamp(health.alarm.next_due)]]} />
        {Object.entries(health.collector.processes).map(([role, item]) =>
          <p key={role} className="mt-2 text-[13px]">{role} · {item.state} · {item.report ?? 'Heartbeat'} · {formatTimestamp(item.last_heartbeat)}</p>)}
      </Card>
      <Card title="Storage" subtitle="Physical sizes include indexes and allocated space. PostgreSQL groups cover the installation.">
        <Facts rows={[['PostgreSQL total', bytes(health.postgres.bytes)], ['Historian total', bytes(health.historian.bytes)],
          ...Object.entries(health.storage.postgres_groups).map(([name, size]): [string, string] => [
            name, bytes(size) + ' · ' + (health.storage.retention_days[name] ? health.storage.retention_days[name] + ' days' : 'Retention unknown'),
          ])]} />
      </Card>
      <Card title="Signal freshness" subtitle={health.freshness.sampled + ' local signals measured' + (health.freshness.truncated ? ' · limited sample' : '')}>
        <Facts rows={Object.entries(health.freshness.states)} />
      </Card>
      {health.role === 'CENTER' && health.replica_freshness && (
        <Card title="Edge signal freshness" subtitle={health.replica_freshness.sampled + ' shared signals measured' + (health.replica_freshness.truncated ? ' · limited sample' : '')}>
          <Facts rows={Object.entries(health.replica_freshness.states)} />
        </Card>
      )}
      <Card title="Connections">
        {health.connections.truncated && <p role="status">Showing {health.connections.items.length} of {value(health.connections.total ?? null)} connections.</p>}
        {!health.connections.items.length && <p>No local connections.</p>}
        {!!health.connections.items.length && <DataTable label="Local connections" minWidth={520} rows={health.connections.items} rowKey={row => row.id} columns={[
          { key: 'connection', label: 'Connection', render: row => <><strong>{row.protocol}</strong><p className="max-w-60 break-all text-xs text-fx-muted">{row.id}</p></> },
          { key: 'state', label: 'State', render: row => <Badge>{row.state}</Badge> },
          { key: 'bindings', label: 'Bindings', className: 'text-right tabular-nums', render: row => row.active_bindings },
          { key: 'last', label: 'Last success (local)', render: row => formatTimestamp(row.last_success_at) },
          { key: 'lag', label: 'Live lag', className: 'text-right tabular-nums', render: row => value(row.live_lag_ms, ' ms') },
        ]} />}
      </Card>
      <Card title="Peer synchronization" subtitle="Heartbeat, live replication and history have independent timestamps.">
        {health.peer_total != null && health.peer_total > health.peers.length &&
          <p role="status">Showing {health.peers.length} of {health.peer_total} linked peers.</p>}
        {!health.peers.length && <p>No linked peers.</p>}
        {health.peers.map(peer => <div key={peer.origin_id} className="space-y-2 border-b py-2 text-[13px]">
          <p className="break-words"><strong>{peer.state}</strong> · <span className="font-mono text-xs [overflow-wrap:anywhere]">{peer.origin_id}</span></p>
          <Facts rows={[['Heartbeat', formatTimestamp(peer.heartbeat)], ['Backlog', bytes(peer.pending_bytes)],
            ...(peer.quota ? [['Quota', bytes(peer.quota) + ' · ' + peer.pressure] as [string, string]] : []),
            ...(health.role === 'CENTER' ? [
              ['Live checkpoint', formatTimestamp(peer.latest_at)], ['History checkpoint', formatTimestamp(peer.history_at)],
              ['Catalog revision', peer.catalog_revision ?? null], ['Policy revision', value(peer.applied_revision) + ' / ' + value(peer.desired_revision)],
            ] as [string, string | number | null][] : [])]} />
        </div>)}
      </Card>
      <Card title="Integration traffic" subtitle="P95 is a histogram upper bound. Minutes without observations have unknown coverage.">
        <p className="text-[13px]">Open WSS connections on this API process · {value(health.integration.local_open_sockets)}</p>
        {!health.integration.channels.length && <p>No traffic observations.</p>}
        {!!health.integration.channels.length && <DataTable label="Integration traffic" minWidth={580} rows={health.integration.channels} rowKey={row => row.channel + row.category + row.anonymous} columns={[
          { key: 'channel', label: 'Channel', render: row => <><strong>{row.channel.toUpperCase()}</strong><p className="text-xs text-fx-muted">{row.category}{row.anonymous && ' · Unauthenticated'}</p></> },
          { key: 'ok', label: 'Successful', className: 'text-right tabular-nums', render: row => row.succeeded },
          { key: 'failed', label: 'Failed', className: 'text-right tabular-nums', render: row => row.failed },
          { key: 'retry', label: 'Retries', className: 'text-right tabular-nums', render: row => row.retries },
          { key: 'bytes', label: 'Sent', className: 'text-right tabular-nums', render: row => bytes(row.bytes_sent) },
          { key: 'latency', label: 'P95', className: 'text-right tabular-nums', render: row => row.p95_upper_ms == null ? 'Unknown' : '≤ ' + row.p95_upper_ms + ' ms' },
          { key: 'coverage', label: 'Observed', className: 'text-right tabular-nums', render: row => row.observed_minutes + '/' + minutes + ' min' },
        ]} />}
        {health.integration.outputs.map(item => <p key={item.id} className="break-all py-2 text-[13px]">
          <strong>{item.kind} · {item.state}</strong> · <span className="font-mono text-xs [overflow-wrap:anywhere]">{item.id}</span> · {item.pending} pending · {item.failed} failed
          {item.oldest_pending_at && ' · Oldest queued ' + formatTimestamp(item.oldest_pending_at)}
        </p>)}
      </Card>
      <Diagnostics minutes={minutes} health={health} />
    </>}
  </FeaturePage>;
}

export function SystemHealthPage() {
  const { state } = useAuth();
  return state.status === 'authenticated' && hasPermission(state.user, 'admin.system')
    ? <HealthContent /> : <FeaturePage title="System Health"><Card><InlineNotice className="my-2">System administration permission is required.</InlineNotice></Card></FeaturePage>;
}
