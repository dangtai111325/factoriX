import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../../api/client';
import { InlineNotice } from '../../components/common/InlineNotice';
import type { Source } from '../../features/dataSources/api';
import { listOutputs, type Output } from '../../features/integrations/outputsApi';
import { useIntegrationManagement } from '../../features/integrations/useIntegrationManagement';
import { errorText } from './api';

export function ModelConnections({ modelId, revision }: {modelId: string; revision: number}) {
  const access = useIntegrationManagement();
  const manageOutputs = access.capabilities.includes('outputs.manage');
  const [expanded, setExpanded] = useState(false);
  const [result, setResult] = useState<{ fields: Source[]; outputs: Output[] } | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    setResult(null); setError('');
    if (!expanded) return;
    const ctrl = new AbortController();
    async function read() {
      const params = new URLSearchParams({ kind:'model_field', model_id:modelId, limit:'100' });
      const fields: Source[] = [];
      do {
        const page = await api<{ items: Source[]; next_cursor: string | null }>('/api/v1/data-sources?' + params, {signal:ctrl.signal});
        if (page.items.some(s => s.model_id !== modelId || s.revision !== revision)) throw new Error('The model changed. Reload the view.');
        fields.push(...page.items);
        if (!page.next_cursor) break;
        if (page.next_cursor === params.get('cursor')) throw new Error('The source catalog changed. Reload the view.');
        params.set('cursor',page.next_cursor);
      } while (!ctrl.signal.aborted);
      const pointIds = new Set(fields.map(f => f.point_id));
      const outputs = manageOutputs && fields.length ? (await listOutputs(ctrl.signal)).items.filter(o =>
        o.point_ids.some(id => pointIds.has(id))) : [];
      if (!ctrl.signal.aborted) setResult({fields,outputs});
    }
    void read().catch(reason => { if (!ctrl.signal.aborted) setError(errorText(reason, 'Could not load model links.')); });
    return () => ctrl.abort();
  }, [expanded, modelId, revision, manageOutputs]);

  return <details className="rounded-xl border border-[#CBD5E1] bg-white p-4 text-[13px]" onToggle={e => setExpanded(e.currentTarget.open)}>
    <summary className="cursor-pointer font-semibold text-fx-body">Outputs and dependencies</summary>
    {expanded && <div className="mt-3 space-y-3">
      {error ? <InlineNotice>{error}</InlineNotice> : !result ? <p role="status">Loading model links…</p> : <>
        <section aria-label="Field dependencies"><h3 className="mb-1 text-xs font-semibold">Field dependencies</h3>
          {result.fields.length ? <ul className="space-y-1">{result.fields.map(f => <li key={f.point_id}>
            <Link className="text-fx-primary underline" to={'/factory/graph?pointId='+encodeURIComponent(f.point_id)}>{f.field_path || f.label}</Link>
          </li>)}</ul> : <p>No visible fields.</p>}
        </section>
        {manageOutputs && <section aria-label="Outputs"><h3 className="mb-1 text-xs font-semibold">Outputs</h3>
          {result.outputs.length ? <ul>{result.outputs.map(o => <li key={o.id}>{o.name} · {o.kind === 'mqtt' ? 'MQTT' : 'Webhook'} · {o.state}</li>)}</ul>
            : <p>No configured output uses a visible field of this model.</p>}
          <Link className="text-fx-primary underline" to="/integrations/outputs">Manage outputs</Link>
        </section>}
      </>}
    </div>}
  </details>;
}
