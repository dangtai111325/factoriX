import { InlineNotice } from '../../components/common/InlineNotice';
import { TextInput as InputControl } from '../../components/common/FormControls';
import React, { useState } from 'react';
import { ApiError } from '../../api/client';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { preview } from './explorerApi';

type Metric = 'health' | 'statistics' | 'storage';
export function MonitoringPanel({ applicationId, metrics, onDenied }: {
  applicationId: string; metrics: Metric[]; onDenied: () => void;
}) {
  const [origin, setOrigin] = useState('');
  const [pending, setPending] = useState<Metric | null>(null);
  const [result, setResult] = useState<{ metric: Metric; data: unknown } | null>(null);
  const [error, setError] = useState('');
  async function read(metric: Metric) {
    const id = origin.trim();
    if (id && !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(id)) {
      setError('Enter a canonical origin UUID or leave it empty.'); return;
    }
    setPending(metric); setError(''); setResult(null);
    const controller = new AbortController();
    try {
      const data = await preview<unknown>(applicationId, {
        method: 'GET', path: '/system/' + metric, query: id ? { origin_id: id } : {},
      }, controller.signal);
      setResult({ metric, data });
    } catch (err) {
      if (err instanceof ApiError && [401, 403].includes(err.status)) onDenied();
      else setError(err instanceof Error ? err.message : 'Could not read monitoring data.');
    } finally { setPending(null); }
  }
  return <Card title="Monitoring" subtitle="Read measurements for signals authorized by this application.">
    <label className="fx-field-label block max-w-lg">Origin ID (optional)
      <InputControl className="mt-1 w-full" value={origin} maxLength={36} placeholder="All authorized origins"
        onChange={e => { setOrigin(e.target.value); setResult(null); setError(''); }} disabled={!!pending} />
    </label>
    <div className="mt-3 flex flex-wrap gap-2">
      {metrics.map(metric => <Button key={metric} size="sm" variant="outline" disabled={!!pending}
        onClick={() => void read(metric)}>Read {metric}</Button>)}
    </div>
    {pending && <p role="status">Reading {pending}…</p>}
    {error && <InlineNotice>{error}</InlineNotice>}
    {result && <div className="mt-3 rounded-control bg-fx-app-bg p-3">
      <h3 className="text-[13px] font-semibold">{result.metric} · authorized signals</h3>
      <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-all text-xs">{JSON.stringify(result.data, null, 2)}</pre>
    </div>}
  </Card>;
}
