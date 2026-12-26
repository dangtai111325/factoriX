import { InlineNotice } from '../../components/common/InlineNotice';
import { TextArea as TextAreaControl } from '../../components/common/FormControls';
import { Select as SelectControl } from '../../components/common/FormControls';
import React, { useEffect, useState } from 'react';
import { api, ApiError } from '../../api/client';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { SearchField } from '../../components/common/SearchPicker';
import { listAssetExports, listExternalExports, type AssetExportConsent, type ExportConsent } from './applicationsApi';

type SourceKind = 'signal' | 'asset';
type Reference = { model_id: string; field_id: string; schema_revision: number };
type Context = { peer_installation_id: string; origin_epoch: number; policy_revision: number };
type Approval = Reference & Context & { id: string; source_kind: SourceKind; source_id: string };
type Selection = Reference & Context & { source_kind: SourceKind; source_id: string; enabled: boolean; label?: string };
const base = '/api/v1/integrations/model-result-consents';
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

export function parseFieldReference(value: string): Reference {
  let data: unknown;
  try { data = JSON.parse(value); } catch { throw new Error('Paste the copied field reference JSON.'); }
  if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('Invalid field reference.');
  const row = data as Record<string, unknown>;
  if (typeof row.model_id !== 'string' || !uuid.test(row.model_id) || typeof row.field_id !== 'string' || !uuid.test(row.field_id) ||
    typeof row.schema_revision !== 'number' || !Number.isInteger(row.schema_revision) || row.schema_revision < 1) {
    throw new Error('The reference needs canonical model and field IDs and a positive schema revision.');
  }
  return { model_id: row.model_id, field_id: row.field_id, schema_revision: row.schema_revision };
}

function errorText(error: unknown) {
  if (error instanceof ApiError && error.status === 409) return 'The peer, policy or field revision changed. Refresh and review again.';
  if (error instanceof ApiError && error.status === 403) return 'This account cannot manage downstream consent.';
  return 'Could not confirm the consent change. Refresh before trying again.';
}

export function ModelResultConsent() {
  const [opened, setOpened] = useState(false);
  const [kind, setKind] = useState<SourceKind>('signal');
  const [query, setQuery] = useState('');
  const [sourcePages, setSourcePages] = useState<(string | null)[]>([null]);
  const [sourceNext, setSourceNext] = useState<string | null>(null);
  const [sources, setSources] = useState<(ExportConsent | AssetExportConsent)[]>([]);
  const [selected, setSelected] = useState<ExportConsent | AssetExportConsent | null>(null);
  const [reference, setReference] = useState('');
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [pages, setPages] = useState<(string | null)[]>([null]);
  const [next, setNext] = useState<string | null>(null);
  const [decision, setDecision] = useState<Selection | null>(null);
  const [error, setError] = useState('');
  const [sourceError, setSourceError] = useState('');
  const [notice, setNotice] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(false);
  const [sourceLoading, setSourceLoading] = useState(false);
  const cursor = pages[pages.length - 1], sourceCursor = sourcePages[sourcePages.length - 1];

  useEffect(() => {
    if (!opened) return;
    const controller = new AbortController();
    setLoading(true); setError(''); setApprovals([]); setNext(null);
    const params = new URLSearchParams({ limit: '50' });
    if (cursor) params.set('after', cursor);
    api<{ items: Approval[]; next_cursor: string | null }>(base + '?' + params, { signal: controller.signal, cache: 'no-store' })
      .then(result => { if (!controller.signal.aborted) { setApprovals(result.items); setNext(result.next_cursor); } })
      .catch(err => { if (!controller.signal.aborted) setError(errorText(err)); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [opened, cursor, refresh]);

  useEffect(() => {
    if (!opened) return;
    const controller = new AbortController();
    setSourceLoading(true); setSourceError(''); setSources([]); setSourceNext(null);
    const timer = window.setTimeout(() => {
      const request = kind === 'asset' ? listAssetExports(query, controller.signal, sourceCursor || undefined)
        : listExternalExports(query, controller.signal, sourceCursor || undefined);
      request.then(result => {
        if (!controller.signal.aborted) { setSources(result.items); setSourceNext(result.next_cursor || null); }
      }).catch(err => { if (!controller.signal.aborted) setSourceError(errorText(err)); })
        .finally(() => { if (!controller.signal.aborted) setSourceLoading(false); });
    }, 250);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [opened, kind, query, sourceCursor, refresh]);

  function review() {
    if (!selected) return;
    try {
      const ref = parseFieldReference(reference);
      const sourceId = 'asset_id' in selected ? selected.asset_id : selected.signal_id;
      setDecision({ ...ref, source_kind: kind, source_id: sourceId, enabled: true, label: selected.label,
        peer_installation_id: selected.peer_installation_id, origin_epoch: selected.origin_epoch, policy_revision: selected.policy_revision });
      setError('');
    } catch (err) { setError(err instanceof Error ? err.message : 'Invalid reference.'); }
  }
  async function apply() {
    if (!decision) return;
    try {
      const result = await api<Approval & { enabled: boolean; center_confirmed?: boolean }>(base, {
        method: 'PUT', cache: 'no-store', body: JSON.stringify({
          source_kind: decision.source_kind, source_id: decision.source_id, model_id: decision.model_id,
          field_id: decision.field_id, schema_revision: decision.schema_revision, enabled: decision.enabled,
          expected_peer_installation_id: decision.peer_installation_id, expected_origin_epoch: decision.origin_epoch,
          expected_policy_revision: decision.policy_revision,
        }),
      });
      if (result.source_id !== decision.source_id || result.model_id !== decision.model_id ||
        result.field_id !== decision.field_id || result.enabled !== decision.enabled) throw new Error('Unconfirmed change.');
      setNotice(decision.enabled ? 'Downstream aggregate consent saved.' :
        result.center_confirmed ? 'Consent withdrawn and Center acknowledged.' : 'Consent withdrawn locally. Center acknowledgement may be pending.');
      setDecision(null); setSelected(null); setReference(''); setPages([null]); setRefresh(n => n + 1);
    } catch (err) { setError(errorText(err)); }
  }

  return <Card className="p-0">
    <button type="button" aria-expanded={opened} className="w-full p-5 text-left font-bold" onClick={() => setOpened(v => !v)}>
      Downstream model aggregate consent
    </button>
    {opened && <div className="space-y-3 border-t border-fx-border p-5 text-[13px] text-fx-body">
      <p>Authorize a specific Center model field revision to expose aggregate results derived from one Edge source. Raw source sharing is a separate decision.</p>
      <SelectControl aria-label="Source type" value={kind} onChange={e => {
        setKind(e.target.value as SourceKind); setSelected(null); setQuery(''); setSourcePages([null]);
      }}><option value="signal">Signal</option><option value="asset">Asset</option></SelectControl>
      <SearchField label="Search Edge sources" placeholder="Search source or path" value={query}
        onChange={value => { setQuery(value); setSourcePages([null]); setSelected(null); }} />
      {sourceLoading && <p role="status">Loading sources…</p>}
      {sourceError && <InlineNotice>{sourceError}</InlineNotice>}
      <div className="max-h-48 overflow-auto divide-y divide-fx-border">
        {sources.map(source => {
          const id = 'asset_id' in source ? source.asset_id : source.signal_id;
          const selectedId = selected && ('asset_id' in selected ? selected.asset_id : selected.signal_id);
          return <button key={id} type="button" aria-pressed={selectedId === id}
            className="block w-full p-2 text-left hover:bg-fx-app-bg" onClick={() => { setSelected(source); setError(''); }}>
            <strong>{source.label}</strong><span className="block text-xs">{source.path}</span>
          </button>;
        })}
      </div>
      <div className="flex gap-2">
        <Button size="sm" variant="outline" disabled={sourcePages.length < 2} onClick={() => setSourcePages(old => old.slice(0, -1))}>Previous sources</Button>
        <Button size="sm" variant="outline" disabled={!sourceNext} onClick={() => { if (sourceNext) setSourcePages(old => [...old, sourceNext]); }}>Next sources</Button>
      </div>
      <label className="fx-field-label block">Center field reference JSON
        <TextAreaControl className="mt-1 w-full font-mono" rows={3} value={reference} onChange={e => setReference(e.target.value)}
          placeholder='Paste the copied model field reference' />
      </label>
      <Button size="sm" disabled={!selected || !reference.trim()} onClick={review}>Review consent</Button>
      <h3 className="font-bold">Current approvals</h3>
      {loading && <p role="status">Loading approvals…</p>}
      {!loading && !approvals.length && <p>No current approvals returned.</p>}
      <ul className="divide-y divide-fx-border">{approvals.map(item => <li key={item.id} className="flex flex-wrap items-center gap-2 py-2">
        <div className="min-w-0 flex-1 break-all">{item.source_kind} {item.source_id}<p>Model {item.model_id} · field {item.field_id} · revision {item.schema_revision}</p></div>
        <Button size="sm" variant="danger" onClick={() => { setDecision({ ...item, enabled: false }); setError(''); }}>Withdraw</Button>
      </li>)}</ul>
      <div className="flex gap-2">
        <Button size="sm" variant="outline" disabled={pages.length < 2} onClick={() => setPages(old => old.slice(0, -1))}>Previous</Button>
        <Button size="sm" variant="outline" disabled={!next} onClick={() => { if (next) setPages(old => [...old, next]); }}>Next</Button>
        <Button size="sm" variant="ghost" onClick={() => { setPages([null]); setSourcePages([null]); setRefresh(n => n + 1); }}>Refresh</Button>
      </div>
      {error && !decision && <InlineNotice>{error}</InlineNotice>}
      {notice && <p role="status" className="text-emerald-700">{notice}</p>}
    </div>}
    {decision && <ConfirmDialog isOpen title={decision.enabled ? 'Allow downstream aggregate?' : 'Withdraw downstream consent?'}
      message="Review the source, Center field and policy revision before saving." confirmLabel="Save consent" error={error || null}
      onConfirm={apply} onCancel={() => { setDecision(null); setError(''); }}>
      <p className="break-all">{decision.source_kind} · {decision.label || decision.source_id}</p>
      <p className="break-all">Model {decision.model_id} · field {decision.field_id} · revision {decision.schema_revision}</p>
      <p className="break-all">Center {decision.peer_installation_id} · epoch {decision.origin_epoch} · policy {decision.policy_revision}</p>
    </ConfirmDialog>}
  </Card>;
}
