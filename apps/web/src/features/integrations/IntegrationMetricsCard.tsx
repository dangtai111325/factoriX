import { useEffect, useState } from 'react';
import { api } from '../../api/client';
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
      <label className="text-sm">Window
        <select className="fx-input ml-2" value={minutes} onChange={e => setMinutes(Number(e.target.value))}>
          <option value={15}>15 minutes</option>
          <option value={60}>1 hour</option>
          <option value={1440}>24 hours</option>
        </select>
      </label>
      <Button variant="outline" size="sm" onClick={() => setRefresh(n => n + 1)}>Refresh traffic</Button>
    </div>
    {error && <p role="alert" className="mt-2 text-red-700">Traffic measurements are unavailable. Refresh to retry.</p>}
    {!summary && !error && <p role="status" className="mt-2">Loading traffic…</p>}
    {summary && <>
      <p className="mt-2 text-xs">{summary.window_start} – {summary.generated_at}</p>
      <p className="mt-2 text-sm">Open WSS connections on this API process · {summary.local_open_sockets ?? 'Unknown'}</p>
      {summary.unrecorded_local > 0 && <p role="alert" className="text-red-700">Some samples were lost on this process.</p>}
      {queue && queue.oldest_pending_at && <p className="mt-2 text-sm">
        Selected output · {queue.pending} pending · Oldest queued at {queue.oldest_pending_at}
      </p>}
      {!summary.channels.length ? <p className="mt-2">No observations in this window.</p> :
        <div className="mt-3 overflow-x-auto">
          <table className="w-full text-left text-[13px]">
            <thead><tr className="border-b">
              <th>Traffic</th><th>Observed minutes</th><th>Success</th><th>Failed</th><th>Bytes</th><th>P95</th>
            </tr></thead>
            <tbody>{summary.channels.map(row => <tr key={row.channel + row.category + row.anonymous} className="border-b">
              <td className="py-2">{title[row.channel]} · {row.category}{row.anonymous && ' · Unauthenticated'}</td>
              <td>{row.observed_minutes} / {summary.window_minutes}</td>
              <td>{row.succeeded}</td><td>{row.failed}</td><td>{row.bytes_sent.toLocaleString()}</td>
              <td>{row.p95_upper_ms == null ? 'Unknown' : '≤ ' + row.p95_upper_ms + ' ms'}</td>
            </tr>)}</tbody>
          </table>
        </div>}
      <p className="mt-2 text-xs">Minutes without observations have unknown coverage. WebSocket frame timing measures sends. Output timing measures individual delivery attempts.</p>
    </>}
  </Card>;
}
