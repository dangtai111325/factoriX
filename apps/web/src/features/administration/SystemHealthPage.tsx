import { useEffect, useState } from 'react';
import { api } from '../../api/client';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { useAuth } from '../auth';
import { hasPermission } from './adminApi';

type Stamp = string | null;
type Measure = number | null;
type Capacity = { used: number; limit?: number | null; total?: number; free?: number; pressure: string };
type Connection = {
  id: string; protocol: string; state: string; last_success_at: Stamp; live_lag_ms: Measure; active_bindings: number;
};
type Peer = {
  origin_id: string; state: string; heartbeat: Stamp; pending_bytes: Measure; pressure?: string; quota?: number;
  latest_at?: Stamp; history_at?: Stamp; catalog_revision?: number; desired_revision?: number;
  applied_revision?: number; last_sync_at?: Stamp;
};
type Health = {
  at: string; installation_id: string; role: string; version: Stamp; build: Stamp; protocol: number[];
  host: { cpu_percent: Measure; memory: Capacity | null; disk: Capacity | null; process_uptime_s: number };
  postgres: { state: string; bytes: Measure }; historian: { state: string; bytes: Measure };
  broker: { state: string; ready: Measure; unacked: Measure; oldest_s: Measure; dead_letters: Measure };
  collector: { processes: Record<string, { state: string; last_heartbeat: Stamp; report: Stamp }>;
    pending: Measure; ingest_per_minute: Measure };
  connections: { items: Connection[]; truncated: boolean };
  freshness: { sampled: number; truncated: boolean; states: Record<string, number> };
  peers: Peer[]; alarm: { enabled: number; next_due: Stamp; state: string };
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
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  let index = 0;
  while (value >= 1024 && index < units.length - 1) { value /= 1024; index += 1; }
  return value.toLocaleString(undefined, { maximumFractionDigits: 1 }) + ' ' + units[index];
}

function value(amount?: Measure, suffix = '') {
  return amount == null ? 'Unknown' : amount.toLocaleString() + suffix;
}

function Facts({ rows }: { rows: [string, string | number | null][] }) {
  return <dl className="grid gap-3 text-[13px] sm:grid-cols-2 lg:grid-cols-3">
    {rows.map(([name, data]) => <div key={name} className="min-w-0 break-words">
      <dt className="text-xs text-fx-muted">{name}</dt>
      <dd className="font-medium">{data ?? 'Unknown'}</dd>
    </div>)}
  </dl>;
}

function CapacityRow({ title, data }: { title: string; data: Capacity | null }) {
  const limit = data?.limit ?? data?.total;
  const pct = data && limit ? Math.round(data.used * 100 / limit) : null;
  const warning = data?.pressure === 'CRITICAL' || data?.pressure === 'WARNING';
  return <div className="space-y-1">
    <p className="flex items-center justify-between gap-3 text-[13px]">
      <strong>{title}</strong><span className={warning ? 'font-semibold text-red-700' : ''}>
        {data?.pressure ?? 'UNKNOWN'} · {value(pct, '%')}
      </span>
    </p>
    {pct != null && <progress className="h-2 w-full" aria-label={title + ' in use'} value={pct} max={100} />}
    <p className="text-xs text-fx-muted">{bytes(data?.used)} used · {bytes(limit)} capacity
      {data?.free != null && ' · ' + bytes(data.free) + ' free'}</p>
  </div>;
}

function Diagnostics({ minutes }: { minutes: number }) {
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
    {!ready && <Button variant="outline" onClick={() => setReady(true)}>Review diagnostic export</Button>}
    {ready && <div className="space-y-3 text-[13px]">
      <p>Installation identity, resource usage, service states, storage sizes, queue counts and integration totals for the last {minutes} minutes.</p>
      <p>Excludes raw values, connection addresses, credentials, logs and user notes. Downloads are audited.</p>
      <div className="flex gap-2">
        <Button disabled={busy} onClick={() => void download()}>{busy ? 'Preparing…' : 'Download JSON'}</Button>
        <Button disabled={busy} variant="outline" onClick={() => setReady(false)}>Cancel</Button>
      </div>
    </div>}
    {error && <p className="text-red-700" role="alert">Diagnostic export failed. Refresh and try again.</p>}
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
  return <section className="space-y-4">
    <header className="flex flex-wrap items-center justify-between gap-3">
      <h2 className="text-lg font-semibold">Health and storage</h2>
      <div className="flex items-center gap-2">
        <label className="text-sm">Traffic window
          <select value={minutes} className="fx-input ml-2" onChange={e => setMinutes(Number(e.target.value))}>
            <option value={15}>15 min</option><option value={60}>1 hour</option><option value={1440}>24 hours</option>
          </select>
        </label>
        <Button variant="outline" onClick={() => setRefresh(n => n + 1)}>Refresh</Button>
      </div>
    </header>
    {error && <p role="alert" className="text-red-700">Health data unavailable. Refresh to retry.</p>}
    {!health && !error && <p role="status">Loading health measurements…</p>}
    {health && <>
      <Card title="Installation" subtitle={'Measured ' + health.at}>
        <Facts rows={[['Role', health.role], ['Installation ID', health.installation_id], ['Version', health.version],
          ['Build', health.build], ['Peer protocol', health.protocol.join('–')],
          ['Process uptime', value(health.host.process_uptime_s, ' s')]]} />
      </Card>
      <Card title="Resource use" subtitle="Cgroup measurements and data filesystem. Warning at 80%, critical at 95%.">
        <div className="grid gap-4 sm:grid-cols-3">
          <div><strong className="text-[13px]">CPU</strong><p className="text-xl">{value(health.host.cpu_percent, '%')}</p></div>
          <CapacityRow title="Memory" data={health.host.memory} />
          <CapacityRow title="Data disk" data={health.host.disk} />
        </div>
      </Card>
      <Card title="Services">
        <Facts rows={[['PostgreSQL', health.postgres.state], ['TDengine', health.historian.state],
          ['RabbitMQ', health.broker.state], ['Ready messages', value(health.broker.ready)],
          ['Unacknowledged', value(health.broker.unacked)], ['Dead letters', value(health.broker.dead_letters)],
          ['Oldest queued', value(health.broker.oldest_s, ' s')], ['Collector backlog', value(health.collector.pending)],
          ['Ingest per minute', value(health.collector.ingest_per_minute)], ['Enabled alarm rules', health.alarm.enabled], ['Alarm evaluator', health.alarm.state],
          ['Next evaluation due', health.alarm.next_due]]} />
        {Object.entries(health.collector.processes).map(([role, item]) =>
          <p key={role} className="mt-2 text-[13px]">{role} · {item.state} · {item.report ?? 'Heartbeat'} · {item.last_heartbeat ?? 'Unknown'}</p>)}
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
      <Card title="Connections">
        {health.connections.truncated && <p role="status">Showing the first 200 connections.</p>}
        {!health.connections.items.length && <p>No local connections.</p>}
        {health.connections.items.map(row => <div key={row.id} className="border-b py-2 text-[13px]">
          <p><strong>{row.protocol} · {row.state}</strong> · {row.active_bindings} active bindings</p>
          <p className="break-all text-xs">{row.id} · Last success {row.last_success_at ?? 'Unknown'} · Live lag {value(row.live_lag_ms, ' ms')}</p>
        </div>)}
      </Card>
      <Card title="Peer synchronization" subtitle="Heartbeat, live replication and history have independent timestamps.">
        {!health.peers.length && <p>No linked peers.</p>}
        {health.peers.map(peer => <div key={peer.origin_id} className="space-y-2 border-b py-2 text-[13px]">
          <p className="break-all"><strong>{peer.state}</strong> · {peer.origin_id}</p>
          <Facts rows={[['Heartbeat', peer.heartbeat], ['Backlog', bytes(peer.pending_bytes)],
            ...(peer.quota ? [['Quota', bytes(peer.quota) + ' · ' + peer.pressure] as [string, string]] : []),
            ...(health.role === 'CENTER' ? [
              ['Live checkpoint', peer.latest_at ?? null], ['History checkpoint', peer.history_at ?? null],
              ['Catalog revision', peer.catalog_revision ?? null], ['Policy revision', value(peer.applied_revision) + ' / ' + value(peer.desired_revision)],
            ] as [string, string | number | null][] : [])]} />
        </div>)}
      </Card>
      <Card title="Integration traffic" subtitle="P95 is a histogram upper bound. Minutes without observations have unknown coverage.">
        <p className="text-[13px]">Open WSS connections on this API process · {value(health.integration.local_open_sockets)}</p>
        {!health.integration.channels.length && <p>No traffic observations.</p>}
        {health.integration.channels.map(row => <p key={row.channel + row.category + row.anonymous} className="border-b py-2 text-[13px]">
          <strong>{row.channel.toUpperCase()} · {row.category}{row.anonymous && ' · Unauthenticated'}</strong> · {row.succeeded} successful · {row.failed} failed · {row.retries} retries · {bytes(row.bytes_sent)} · P95 {row.p95_upper_ms == null ? 'Unknown' : '≤ ' + row.p95_upper_ms + ' ms'} · {row.observed_minutes}/{minutes} min
        </p>)}
        {health.integration.outputs.map(item => <p key={item.id} className="break-all py-2 text-[13px]">
          <strong>{item.kind} · {item.state}</strong> · {item.id} · {item.pending} pending · {item.failed} failed
          {item.oldest_pending_at && ' · Oldest queued ' + item.oldest_pending_at}
        </p>)}
      </Card>
      <Diagnostics minutes={minutes} />
    </>}
  </section>;
}

export function SystemHealthPage() {
  const { state } = useAuth();
  return state.status === 'authenticated' && hasPermission(state.user, 'admin.system')
    ? <HealthContent /> : <Card title="Health and storage"><p>Access denied.</p></Card>;
}
