import { useEffect, useState } from 'react';
import { api } from '../../api/client';
import { RefreshCw } from 'lucide-react';
import { DataTable } from '../../components/common/DataTable';
import { InlineNotice } from '../../components/common/InlineNotice';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';

type Channel = {
  channel: 'api' | 'wss' | 'mqtt' | 'webhook';
  category: string;
  anonymous: boolean;
  succeeded: number;
  failed: number;
  retries: number;
  bytes_sent: number;
  observed_minutes: number;
  p95_upper_ms: number | null;
};
type MetricSummary = {
  generated_at: string;
  window_start: string;
  window_minutes: number;
  retention_days: number;
  channels: Channel[];
  outputs: { id: string; pending: number; oldest_pending_at: string | null }[];
  unrecorded_local: number;
  local_open_sockets: number;
};

const title = { api: 'REST', wss: 'WSS', mqtt: 'MQTT', webhook: 'HTTPS webhook' };

export function IntegrationMetricsCard({ outputId }: { outputId: string }) {
  const [minutes, setMinutes] = useState(60);
  const [summary, setSummary] = useState<MetricSummary | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [error, setError] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    setError(false);
    setSummary(null);
    api<MetricSummary>('/api/v1/integrations/metrics?minutes=' + minutes, {
      signal: controller.signal, cache: 'no-store',
    }).then(result => {
      if (!controller.signal.aborted) setSummary(result);
    }).catch(() => {
      if (!controller.signal.aborted) setError(true);
    });
    return () => controller.abort();
  }, [minutes, refresh]);
  const queue = summary?.outputs.find(item => item.id === outputId);
  return <Card title="Integration traffic" subtitle="Local measurements. P95 is an approximate upper bound from latency buckets.">
    <div className="flex flex-wrap items-center gap-3">
      <label className="text-[12px] font-semibold">Window
        <select className="fx-input ml-2" value={minutes} onChange={e => setMinutes(Number(e.target.value))}>
          <option value={15}>15 minutes</option>
          <option value={60}>1 hour</option>
          <option value={1440}>24 hours</option>
        </select>
      </label>
      <Button variant="outline" size="sm" icon={<RefreshCw size={14} />} onClick={() => setRefresh(n => n + 1)}>Refresh traffic</Button>
    </div>
    {error && <InlineNotice className="mt-2">Traffic measurements are unavailable. Refresh to retry.</InlineNotice>}
    {!summary && !error && <p role="status" className="mt-2">Loading traffic…</p>}
    {summary && <>
      <p className="mt-2 text-xs">{new Date(summary.window_start).toLocaleString()} – {new Date(summary.generated_at).toLocaleString()}</p>
      <p className="mt-2">Open WSS connections on this API process · {summary.local_open_sockets ?? 'Unknown'}</p>
      {summary.unrecorded_local > 0 && <p role="alert" className="text-red-700">Some samples were lost on this process.</p>}
      {queue && queue.oldest_pending_at && <p className="mt-2">
        Selected output · {queue.pending} pending · Oldest queued at {new Date(queue.oldest_pending_at).toLocaleString()}
      </p>}
      {!summary.channels.length ? <p className="mt-2">No observations in this window.</p> :
        <div className="mt-3">
          <DataTable label="Integration traffic" minWidth={660} rows={summary.channels}
            rowKey={row => row.channel + row.category + row.anonymous} columns={[
              { key: 'channel', label: 'Traffic', render: row => <>{title[row.channel]} · {row.category.replace(/_/g, ' ')}
                {row.anonymous && ' · Unauthenticated'}</> },
              { key: 'minutes', label: 'Observed minutes', render: row => row.observed_minutes + ' / ' + summary.window_minutes },
              { key: 'success', label: 'Success', render: row => row.succeeded },
              { key: 'failed', label: 'Failed', render: row => row.failed ? <span className="font-semibold text-red-700">{row.failed}</span> : 0 },
              { key: 'retry', label: 'Retries', render: row => row.retries },
              { key: 'bytes', label: 'Bytes', render: row => row.bytes_sent.toLocaleString() },
              { key: 'p95', label: 'P95', render: row => row.p95_upper_ms == null ? 'Unknown' : '≤ ' + row.p95_upper_ms + ' ms' },
            ]} />
        </div>}
      <p className="mt-2 text-xs">Minutes without observations have unknown coverage. WebSocket frame timing measures sends. Output timing measures individual delivery attempts.</p>
    </>}
  </Card>;
}
