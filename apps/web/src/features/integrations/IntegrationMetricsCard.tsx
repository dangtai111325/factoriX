import { formatTimestamp } from '../../lib/format';
import { Select as SelectControl } from '../../components/common/FormControls';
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
type DeliveryActivity = {
  channel: 'mqtt' | 'webhook';
  unique_events: number;
  deliveries: number;
  attempts: number;
  retries: number;
  succeeded: number;
  best_effort: number;
  failed: number;
  cancelled: number;
  in_flight: number;
  timed_attempts: number;
  p95_upper_ms: number | null;
};
type MetricSummary = {
  window_end: string;
  delivery_activity: DeliveryActivity[];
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
      <label className="fx-field-label flex items-center gap-2">Window
        <SelectControl controlSize="compact" className="!w-auto" value={minutes} onChange={e => setMinutes(Number(e.target.value))}>
          <option value={15}>15 minutes</option>
          <option value={60}>1 hour</option>
          <option value={1440}>24 hours</option>
        </SelectControl>
      </label>
      <Button variant="outline" size="sm" icon={<RefreshCw size={14} />} onClick={() => setRefresh(n => n + 1)}>Refresh traffic</Button>
    </div>
    {error && <InlineNotice className="mt-2">Traffic measurements are unavailable. Refresh to retry.</InlineNotice>}
    {!summary && !error && <p role="status" className="mt-2">Loading traffic…</p>}
    {summary && <>
      <p className="mt-2 text-xs">{formatTimestamp(summary.window_start)} – {formatTimestamp(summary.window_end ?? summary.generated_at)}</p>
      <p className="mt-2">Open WSS connections on this API process · {summary.local_open_sockets ?? 'Unknown'}</p>
      {summary.unrecorded_local > 0 && <InlineNotice>Some samples were lost on this process.</InlineNotice>}
      {queue && queue.oldest_pending_at && <p className="mt-2">
        Selected output · {queue.pending} pending · Oldest queued at {formatTimestamp(queue.oldest_pending_at)}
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
      {summary.delivery_activity?.length > 0 && <section className="mt-4 space-y-2">
        <h3 className="text-[13px] font-semibold text-fx-ink">Delivery attempts</h3>
        <p className="text-[12px] text-fx-muted">
          Counts include all outputs on this installation. Each event ID counts once per transport.
          Attempts are grouped by start time, including retries for older deliveries.
        </p>
        <DataTable label="Delivery attempts by transport" minWidth={1100} rows={summary.delivery_activity}
          rowKey={row => row.channel} columns={[
            { key: 'transport', label: 'Transport', render: row => title[row.channel] },
            { key: 'events', label: 'Unique events', render: row => row.unique_events },
            { key: 'deliveries', label: 'Deliveries', render: row => row.deliveries },
            { key: 'attempts', label: 'Attempts', render: row => row.attempts },
            { key: 'retries', label: 'Retries', render: row => row.retries },
            { key: 'ok', label: 'Acknowledged', render: row => row.succeeded },
            { key: 'best', label: 'Best effort', render: row => row.best_effort },
            { key: 'failed', label: 'Failed', render: row => row.failed },
            { key: 'cancelled', label: 'Cancelled', render: row => row.cancelled },
            { key: 'inflight', label: 'Sending', render: row => row.in_flight },
            { key: 'time', label: 'Timed', render: row => row.timed_attempts },
            { key: 'p95', label: 'P95', render: row => row.p95_upper_ms != null ? '≤ ' + row.p95_upper_ms + ' ms'
              : row.timed_attempts ? 'Above range' : 'Unknown' },
          ]} />
      </section>}
      <p className="mt-2 text-xs">Minutes without observations have unknown coverage. WebSocket frame timing measures sends. Output timing measures individual delivery attempts.</p>
    </>}
  </Card>;
}
