import { InlineNotice } from '../../components/common/InlineNotice';
import { Checkbox as CheckboxControl } from '../../components/common/FormControls';
import React, { useEffect, useState } from 'react';
import { ChevronDown } from 'lucide-react';
import { api, ApiError } from '../../api/client';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { SearchField } from '../../components/common/SearchPicker';

type Publication = {
  model_id: string; name: string; field_id: string; point_id: string; field_path: string;
  data_type: string; unit: string | null; schema_revision: number; enabled: boolean; allow_aggregate_only: boolean;
};
type Decision = { item: Publication; enabled: boolean; aggregate: boolean };

function publicationError(error: unknown) {
  if (error instanceof ApiError && error.status === 409) return 'The field revision changed. Refresh and review the current field.';
  if (error instanceof ApiError && error.status === 403) return 'This account cannot change publication.';
  return 'Could not confirm publication. Refresh before retrying.';
}

export function ModelPublications() {
  const [opened, setOpened] = useState(false);
  const [query, setQuery] = useState('');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [next, setNext] = useState<string | null>(null);
  const [items, setItems] = useState<Publication[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [decision, setDecision] = useState<Decision | null>(null);
  const [refresh, setRefresh] = useState(0);
  const cursor = cursors[cursors.length - 1];

  useEffect(() => {
    if (!opened) return;
    const controller = new AbortController();
    setLoading(true); setError(''); setItems([]); setNext(null);
    const timer = window.setTimeout(() => {
      const params = new URLSearchParams({ q: query.trim(), limit: '50' });
      if (cursor) params.set('cursor', cursor);
      api<{ items: Publication[]; next_cursor?: string | null }>('/api/v1/integrations/model-publications?' + params,
        { signal: controller.signal, cache: 'no-store' }).then(result => {
        if (!controller.signal.aborted) { setItems(result.items); setNext(result.next_cursor || null); }
      }).catch(err => {
        if (controller.signal.aborted) return;
        if (err instanceof ApiError && err.status === 409 && cursor) setCursors([null]);
        else setError(publicationError(err));
      }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    }, 250);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [opened, query, cursor, refresh]);

  async function apply() {
    if (!decision) return;
    const { item, enabled, aggregate } = decision;
    setError('');
    try {
      const result = await api<Publication>('/api/v1/integrations/model-publications/' +
        encodeURIComponent(item.model_id) + '/' + encodeURIComponent(item.field_id), {
        method: 'PUT', cache: 'no-store',
        body: JSON.stringify({ enabled, allow_aggregate_only: aggregate, expected_revision: item.schema_revision }),
      });
      if (result.model_id !== item.model_id || result.field_id !== item.field_id ||
        result.schema_revision !== item.schema_revision || result.enabled !== enabled || result.allow_aggregate_only !== aggregate) {
        throw new Error('Publication changed.');
      }
      setNotice(enabled ? 'Field publication updated for the reviewed revision.' : 'Field publication withdrawn.');
      setDecision(null); setRefresh(n => n + 1);
    } catch (err) { setError(publicationError(err)); }
  }

  return <Card className="p-0">
    <button type="button" aria-expanded={opened} className="flex w-full items-center gap-3 p-5 text-left"
      onClick={() => setOpened(value => !value)}>
      <ChevronDown size={16} className={opened ? 'rotate-180' : ''} />
      <span><strong className="block text-[14px]">Model field publication</strong>
        <span className="text-xs text-fx-muted">Review the exact local schema revision before publishing.</span></span>
    </button>
    {opened && <div className="space-y-3 border-t border-fx-border p-5 text-[13px] text-fx-body">
      <p>Publication makes a field eligible for application grants. Sharing a replica through a Center requires separate owner consent.</p>
      <SearchField label="Search model fields for publication" placeholder="Search model or field" value={query}
        onChange={value => { setQuery(value); setCursors([null]); setNotice(''); }} />
      {loading && <p role="status">Loading fields…</p>}
      {error && <InlineNotice>{error}</InlineNotice>}
      {notice && <p role="status" className="text-emerald-700">{notice}</p>}
      {!loading && !error && !items.length && <p>No eligible fields match this search.</p>}
      <ul className="divide-y divide-fx-border">
        {items.map(item => <li key={item.model_id + ':' + item.field_id} className="flex flex-wrap items-center gap-2 py-2">
          <div className="min-w-0 flex-1 break-words">
            <strong>{item.name} · {item.field_path}</strong>
            <p className="text-xs text-fx-muted">{item.data_type} · {item.unit || 'No unit'} · revision {item.schema_revision}</p>
            <p className="break-all text-xs text-fx-muted">Point {item.point_id}</p>
            <p className="text-xs">{item.enabled ? (item.allow_aggregate_only ? 'Published for aggregates only' : 'Published') : 'Unpublished'}</p>
          </div>
          <Button size="sm" variant="outline" onClick={() => setDecision({ item, enabled: !item.enabled, aggregate: item.allow_aggregate_only })}>
            {item.enabled ? 'Withdraw' : 'Publish'}
          </Button>
          {item.enabled && <Button size="sm" variant="ghost" onClick={() => {
            const reference = JSON.stringify({ model_id: item.model_id, field_id: item.field_id, schema_revision: item.schema_revision });
            void navigator.clipboard.writeText(reference).then(() => setNotice('Field reference copied.'))
              .catch(() => setNotice('Could not copy the reference. Model ' + item.model_id + ' · field ' + item.field_id + ' · revision ' + item.schema_revision));
          }}>Copy field reference</Button>}
          {item.enabled && <Button size="sm" variant="ghost" onClick={() => setDecision({
            item, enabled: true, aggregate: !item.allow_aggregate_only,
          })}>Change access</Button>}
        </li>)}
      </ul>
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="outline" disabled={cursors.length < 2} onClick={() => setCursors(old => old.slice(0, -1))}>Previous</Button>
        <span>Page {cursors.length}</span>
        <Button size="sm" variant="outline" disabled={!next} onClick={() => { if (next) setCursors(old => [...old, next]); }}>Next</Button>
        <Button size="sm" variant="ghost" onClick={() => setRefresh(n => n + 1)}>Refresh</Button>
      </div>
    </div>}
    {decision && <ConfirmDialog isOpen title={decision.enabled ? 'Publish field revision?' : 'Withdraw field publication?'}
      message="This changes eligibility for application access to the exact field revision below."
      confirmLabel="Save publication" confirmDisabled={!!error} error={error || null} onConfirm={apply} onCancel={() => setDecision(null)}>
      <p>{decision.item.name} · {decision.item.field_path} · revision {decision.item.schema_revision}</p>
      {decision.enabled && <label className="mt-3 flex gap-2">
        <CheckboxControl checked={decision.aggregate} onChange={e => setDecision({ ...decision, aggregate: e.target.checked })} />
        Allow aggregate access only
      </label>}
    </ConfirmDialog>}
  </Card>;
}
