import React, { useEffect, useState } from 'react';
import { Copy, Network } from 'lucide-react';
import { Link } from 'react-router-dom';
import { api } from '../../api/client';
import { Button } from '../../components/common/Button';
import { DataTable } from '../../components/common/DataTable';
import { StatusBadge } from '../../components/common/StatusBadge';
import { modelLatestExample } from '../../features/integrations/explorerExamples';
import { InlineNotice } from '../../components/common/InlineNotice';
import type { Source } from '../../features/dataSources/api';
import { listOutputs, type Output } from '../../features/integrations/outputsApi';
import { useIntegrationManagement } from '../../features/integrations/useIntegrationManagement';
import { errorText } from './api';

export function ModelConnections({ modelId, revision }: {modelId: string; revision: number}) {
  const access = useIntegrationManagement();
  const manageOutputs = access.capabilities.includes('outputs.manage');
  const [copyStatus, setCopyStatus] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [expanded, setExpanded] = useState(false);
  const [result, setResult] = useState<{ fields: Source[]; outputs: Output[] } | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    setResult(null); setError(''); setCopyStatus('');
    if (!expanded) return;
    const ctrl = new AbortController();
    async function read() {
      const params = new URLSearchParams({ kind: 'model_field', model_id: modelId, limit: '100' });
      const fields: Source[] = [];
      const cursors = new Set<string>();
      do {
        const page = await api<{ items: Source[]; next_cursor: string | null }>('/api/v1/data-sources?' + params, {signal:ctrl.signal});
        if (page.items.some(s => s.model_id !== modelId || s.revision !== revision)) throw new Error('The model changed. Reload the view.');
        fields.push(...page.items);
        if (!page.next_cursor) break;
        if (cursors.has(page.next_cursor)) throw new Error('The source catalog changed. Reload the view.');
        cursors.add(page.next_cursor);
        params.set('cursor', page.next_cursor);
      } while (!ctrl.signal.aborted);
      const pointIds = new Set(fields.map(f => f.point_id));
      const outputs = manageOutputs && fields.length ? (await listOutputs(ctrl.signal)).items.filter(o =>
        o.point_ids.some(id => pointIds.has(id))) : [];
      if (!ctrl.signal.aborted) setResult({ fields, outputs });
    }
    void read().catch(reason => { if (!ctrl.signal.aborted) setError(errorText(reason, 'Could not load model links.')); });
    return () => ctrl.abort();
  }, [expanded, modelId, revision, manageOutputs, refresh]);

  async function copyRequest() {
    try {
      await navigator.clipboard.writeText(modelLatestExample(modelId, window.location.origin));
      setCopyStatus('Copied. Set FACTORIX_API_KEY to a key with read access to this model.');
    } catch {
      setCopyStatus('Clipboard unavailable. Use API Explorer to review the request.');
    }
  }

  const outputs = result?.outputs.filter(o => o.state !== 'REVOKED') ?? [];
  const revoked = (result?.outputs.length ?? 0) - outputs.length;

  return <details className="fx-card p-4 text-[13px] text-fx-body" onToggle={e => setExpanded(e.currentTarget.open)}>
    <summary className="cursor-pointer font-semibold text-fx-ink">Outputs and dependencies</summary>
    {expanded && <div className="mt-3 space-y-4">
      {error ? <div className="flex flex-wrap items-center gap-2">
        <InlineNotice>{error}</InlineNotice>
        <Button size="sm" variant="outline" onClick={() => setRefresh(n => n + 1)}>Retry</Button>
      </div> : !result ? <p role="status">Loading model links…</p> : <>
        <section aria-label="Field dependencies">
          <h3 className="mb-2 font-semibold text-fx-ink">Field dependencies</h3>
          {result.fields.length ? <ul className="max-h-60 divide-y divide-fx-border overflow-auto">
            {result.fields.map(field => <li key={field.point_id} className="py-2">
              <Link className="inline-flex items-center gap-2 font-semibold text-fx-primary hover:underline"
                to={'/factory/graph?pointId=' + encodeURIComponent(field.point_id)}>
                <Network size={14} className="shrink-0" aria-hidden="true" />
                <span className="break-all">{field.field_path || field.label}</span>
              </Link>
            </li>)}
          </ul> : <p>No visible fields.</p>}
        </section>
        {access.error && <InlineNotice>Output permissions could not be loaded.
          <Button size="sm" variant="ghost" onClick={access.retry}>Retry</Button>
        </InlineNotice>}
        {manageOutputs && <section aria-label="Outputs" className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="mr-auto font-semibold text-fx-ink">Outputs</h3>
            <Button size="sm" variant="outline" icon={<Copy size={14} />} onClick={() => void copyRequest()}>Copy cURL</Button>
            <Link className="font-semibold text-fx-primary hover:underline" to="/integrations/outputs">Manage outputs</Link>
          </div>
          {copyStatus && <p role="status" className="text-[12px] text-fx-muted">{copyStatus}</p>}
          {outputs.length ? <DataTable label="Model outputs" rows={outputs} rowKey={o => o.id} minWidth={580}
            columns={[
              { key: 'name', label: 'Output', render: o => <span className="break-words font-semibold">{o.name}</span> },
              { key: 'kind', label: 'Transport', render: o => o.kind === 'mqtt' ? 'MQTT · QoS ' + (o.qos ?? 1) : 'HTTPS webhook' },
              { key: 'state', label: 'State', render: o => <StatusBadge status={o.state} /> },
            ]} /> : <p>No current output uses a visible field of this model.</p>}
          {revoked > 0 && <p className="text-[12px] text-fx-muted">
            {revoked} revoked {revoked === 1 ? 'output is' : 'outputs are'} listed in Manage outputs.
          </p>}
        </section>}
      </>}
    </div>}
  </details>;
}
