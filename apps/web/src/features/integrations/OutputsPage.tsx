import { InlineNotice } from '../../components/common/InlineNotice';
import { Select as SelectControl } from '../../components/common/FormControls';
import React, { useEffect, useState } from 'react';
import { Plus, RefreshCw } from 'lucide-react';
import { ApiError } from '../../api/client';
import { useOutletContext, useSearchParams } from 'react-router-dom';
import { RemoteEmptyState, RemoteLoadingState } from '../../components/common/RemoteResourceState';
import { StatusBadge } from '../../components/common/StatusBadge';
import { OutputTable } from './OutputTable';
import { DeliveryTable } from './DeliveryTable';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import type { IntegrationContext } from './secretSession';
import { useConnectivity } from '../../lib/connectivity';
import { useAuth } from '../auth';
import { canAccessIntegrations } from './navigation';
import { canonicalId } from './sourceActionLinks';
import { OutputForm } from './OutputForm';
import { IntegrationMetricsCard } from './IntegrationMetricsCard';
import {
  resolveOutputPoint, type OutputSource, duplicateOutput, listOutputs, outputDeliveries, outputState, replayDelivery, rotateWebhookSecret, testOutput,
  type CreatedOutput, type Delivery, type Output, type OutputTrigger,
} from './outputsApi';

export type Action = { kind: 'state'; output: Output; state: Output['state'] }
  | { kind: 'test'; output: Output } | { kind: 'duplicate'; output: Output } | { kind: 'rotate'; output: Output }
  | { kind: 'replay'; output: Output; delivery: Delivery };

function operationError(error: unknown) {
  if (error instanceof ApiError && error.status === 422) return 'Check the destination and permissions for the selected sources.';
  if (error instanceof ApiError && error.status === 409) return 'The output changed. Refresh before trying again.';
  if (error instanceof ApiError && error.status === 403) return 'This account cannot perform this operation.';
  return 'Could not confirm the operation. Refresh before trying again.';
}

function useOutputs() {
  const [items, setItems] = useState<Output[]>([]);
  const [triggers, setTriggers] = useState<OutputTrigger[]>(['periodic', 'change']);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setError('');
    listOutputs(controller.signal).then(data => { if (!controller.signal.aborted) {
      setItems(data.items); setTriggers(data.triggers || ['periodic', 'change']);
    } })
      .catch(err => { if (!controller.signal.aborted) setError(operationError(err)); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [refresh]);
  return { items, triggers, loading, error, reload: () => setRefresh(n => n + 1) };
}

function ActionConfirmation({ action, onCancel, onDone }: {
  action: Action; onCancel: () => void; onDone: (created?: CreatedOutput) => void;
}) {
  const [error, setError] = useState('');
  const title = action.kind === 'state' ? (action.state === 'ACTIVE' ? 'Activate' : action.state === 'PAUSED' ? 'Pause' : 'Revoke') + ' output?' : action.kind === 'test' ? 'Send synthetic test?' :
    action.kind === 'duplicate' ? 'Duplicate output?' : action.kind === 'rotate' ? 'Rotate webhook secret?' : 'Replay delivery?';
  const message = action.kind === 'state' ? action.output.name + '. ' + (action.state === 'REVOKED'
      ? 'This permanently stops delivery and discards pending payloads.'
      : action.output.trigger === 'alarm' || action.output.trigger === 'report'
        ? action.state === 'PAUSED' ? 'Pending events stay queued until they expire.' : 'Unexpired events may be sent to the destination.'
        : action.state === 'PAUSED' ? 'Pending deliveries will be cancelled.' : 'A new snapshot may be sent to the destination.')
    : action.kind === 'test' ? 'A synthetic test will be sent to the configured destination.'
    : action.kind === 'duplicate' ? 'Create a new draft. MQTT credentials are not copied.'
    : action.kind === 'rotate' ? action.output.name + '. The previous secret stops working immediately. Copy the new secret once and update the receiver before activating. Queued events will use the new secret.'
    : 'Send this delivery again to the configured destination.';
  async function apply() {
    setError('');
    try {
      if (action.kind === 'state') { await outputState(action.output, action.state); onDone(); }
      else if (action.kind === 'test') { await testOutput(action.output.id); onDone(); }
      else if (action.kind === 'duplicate') onDone(await duplicateOutput(action.output.id));
      else if (action.kind === 'rotate') onDone(await rotateWebhookSecret(action.output));
      else { await replayDelivery(action.output.id, action.delivery.id); onDone(); }
    } catch (err) {
      setError(action.kind === 'rotate' && err instanceof ApiError && err.status === 409
        ? 'Refresh and check that the output is paused or a draft. Wait for tests and active sends to finish.'
        : operationError(err));
    }
  }
  return <ConfirmDialog isOpen title={title} message={message} confirmLabel={action.kind === 'rotate' ? 'Rotate secret' : 'Confirm'}
    variant={action.kind === 'rotate' || (action.kind === 'state' && action.state === 'REVOKED') ? 'danger' : 'primary'} error={error}
    onCancel={onCancel} onConfirm={apply} />;
}

function LinkedOutputForm({ query, triggers, onCreated, onCancel }: {
  query: URLSearchParams; triggers: OutputTrigger[]; onCreated: (result: CreatedOutput) => void; onCancel: () => void;
}) {
  const [source, setSource] = useState<OutputSource | null>(null);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const kind = query.get('kind');
  const pointId = query.get('pointId')?.toLowerCase();
  const ambiguous = query.getAll('kind').length !== 1 || query.getAll('pointId').length !== 1;
  useEffect(() => {
    if (ambiguous || !pointId || !canonicalId(pointId) || (kind !== 'signal' && kind !== 'model_field')) {
      setError('This source link is incomplete. Return to the source and open it again.');
      return;
    }
    const controller = new AbortController();
    setError('');
    resolveOutputPoint({ kind, pointId }, controller.signal).then(item => {
      if (controller.signal.aborted) return;
      if (item) setSource(item);
      else setError('This source is unavailable for output. Check its publication and sharing settings.');
    }).catch(() => {
      if (!controller.signal.aborted) setError('Could not verify this source. Check your connection and retry.');
    });
    return () => controller.abort();
  }, [pointId, kind, attempt, ambiguous]);
  if (source) return <OutputForm initialSource={source} triggers={triggers} onCreated={onCreated} onCancel={onCancel} />;
  return <Card title="Create output">
    {error ? <InlineNotice>{error}</InlineNotice> : <RemoteLoadingState subject="source" />}
    <div className="mt-3 flex gap-2">
      {error && <Button size="sm" variant="outline" onClick={() => setAttempt(n => n + 1)}>Retry</Button>}
      <Button size="sm" variant="ghost" onClick={onCancel}>Cancel</Button>
    </div>
  </Card>;
}

function OutputsContent() {
  const { items, triggers, loading, error, reload } = useOutputs();
  const { lost } = useConnectivity();
  const [query, setQuery] = useSearchParams();
  const linked = query.has('pointId') || query.has('kind');
  const [creating, setCreating] = useState(false);
  function closeForm() {
    setCreating(false);
    if (linked) {
      const next = new URLSearchParams(query);
      next.delete('pointId');
      next.delete('kind');
      setQuery(next, { replace: true });
    }
  }
  const [action, setAction] = useState<Action | null>(null);
  const { reveal } = useOutletContext<IntegrationContext>();
  const [notice, setNotice] = useState('');
  function created(result: CreatedOutput) {
    if (result.webhook_secret) reveal({ kind: 'webhook', value: result.webhook_secret });
    if (!action) closeForm();
    setAction(null); reload();
    setNotice(action?.kind === 'rotate'
      ? 'Webhook secret rotated. Update the receiver before activating this output.'
      : 'Output draft created.');
  }
  function done(result?: CreatedOutput) {
    if (result) return created(result);
    setAction(null);
    reload();
    setNotice(action?.kind === 'test' ? 'Test queued. Check the outcome in Delivery Monitor.' : 'Output state updated.');
  }
  return <section className="space-y-4">
    <header className="flex flex-wrap items-center justify-between gap-2">
      <span className="text-fx-muted">Send selected data and events to MQTT or HTTPS destinations.</span>
      <div className="flex gap-2">
        <Button variant="outline" icon={<RefreshCw size={15} />} disabled={loading || lost} onClick={reload}>Refresh</Button>
        <Button icon={<Plus size={16} />} disabled={lost || linked || creating || loading || !!error} onClick={() => { setCreating(true); setNotice(''); }}>New output</Button>
      </div>
    </header>
    {linked ? <LinkedOutputForm key={query.toString()} query={query} triggers={triggers} onCreated={created} onCancel={closeForm} />
      : creating && <OutputForm triggers={triggers} onCreated={created} onCancel={closeForm} />}
    {lost && <InlineNotice>Connection lost. Refresh before changing outputs.</InlineNotice>}
    {error && <InlineNotice>{error}</InlineNotice>}
    {notice && <p role="status" className="text-emerald-700">{notice}</p>}
    {loading && <Card><RemoteLoadingState subject="outputs" /></Card>}
    {!loading && !lost && !error && (items.length ? <OutputTable items={items} select={setAction} />
      : <Card><RemoteEmptyState title="No outputs configured" description="Create a draft to review its destination and sources before activation." /></Card>)}
    {action && <ActionConfirmation action={action} onCancel={() => setAction(null)} onDone={done} />}
  </section>;
}

function DeliveryContent() {
  const outputs = useOutputs();
  const { lost } = useConnectivity();
  const [params, setParams] = useSearchParams();
  const id = params.get('output') || '';
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [page, setPage] = useState<{ items: Delivery[]; next_cursor: string | null } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [action, setAction] = useState<Action | null>(null);
  const cursor = cursors[cursors.length - 1];
  const selected = outputs.items.find(item => item.id === id);
  const [pageOutput, setPageOutput] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    setPage(null); setError(''); setPageOutput(id);
    if (!selected || outputs.loading || outputs.error) { setLoading(false); return () => controller.abort(); }
    setLoading(true);
    outputDeliveries(id, controller.signal, cursor || undefined)
      .then(data => { if (!controller.signal.aborted) setPage(data); })
      .catch(err => {
        if (controller.signal.aborted) return;
        if (err instanceof ApiError && err.status === 409 && cursor) setCursors([null]);
        else setError(operationError(err));
      }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [id, cursor, refresh, selected, outputs.loading, outputs.error]);
  return <section className="space-y-4">
    <Card title="Deliveries" action={<Button size="sm" variant="outline" icon={<RefreshCw size={14} />}
      disabled={lost || loading || outputs.loading} onClick={() => {
        outputs.reload(); setCursors([null]); setRefresh(n => n + 1);
      }}>Refresh</Button>}>
      <div className="mb-4 flex flex-wrap items-end gap-3">
        <label className="fx-field-label block w-full max-w-md">Output
          <SelectControl className="mt-1 w-full" value={id} disabled={outputs.loading || !!outputs.error}
            onChange={e => { setParams(e.target.value ? { output: e.target.value } : {}); setCursors([null]); }}>
            <option value="">Select output</option>
            {outputs.items.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
          </SelectControl>
        </label>
        {selected && <div className="flex flex-wrap items-center gap-2 pb-1">
          <StatusBadge status={selected.state} label={selected.state === 'REVOKED' ? 'Revoked' : undefined} />
          <span>{selected.pending} pending · {selected.failed} failed</span>
        </div>}
      </div>
      {(error || outputs.error) && <InlineNotice>{error || outputs.error}</InlineNotice>}
      {(loading || outputs.loading) && <RemoteLoadingState subject="deliveries" />}
      {!outputs.loading && !outputs.error && !selected && <p className="py-5 text-fx-muted">
        {id ? 'This output is unavailable. Select another output.' : outputs.items.length
          ? 'Select an output to see its delivery history.' : 'Create an output to start tracking deliveries.'}
      </p>}
      {selected && page && pageOutput === id && !outputs.loading && !outputs.error && <>
        <DeliveryTable rows={page.items} output={selected} replay={delivery => setAction({ kind: 'replay', output: selected, delivery })} />
        {(cursors.length > 1 || page.next_cursor) && <nav aria-label="Delivery pages" className="flex items-center justify-end gap-3 py-2">
          <Button size="sm" variant="outline" disabled={cursors.length < 2} onClick={() => setCursors(old => old.slice(0, -1))}>Previous</Button>
          <span aria-live="polite">Page {cursors.length}</span>
          <Button size="sm" variant="outline" disabled={!page.next_cursor} onClick={() => {
            if (page.next_cursor) setCursors(old => [...old, page.next_cursor]);
          }}>Next</Button>
        </nav>}
      </>}
    </Card>
    <IntegrationMetricsCard outputId={selected?.id || ''} />
    {action && <ActionConfirmation action={action} onCancel={() => setAction(null)} onDone={() => {
      setAction(null); outputs.reload(); setRefresh(n => n + 1);
    }} />}
  </section>;
}

function Authorized({ children }: { children: React.ReactNode }) {
  const { state } = useAuth();
  return state.status === 'authenticated' && canAccessIntegrations(state.user.role)
    ? <>{children}</> : <InlineNotice>Administrator access is required.</InlineNotice>;
}
export function OutputsPage() { return <Authorized><OutputsContent /></Authorized>; }
export function DeliveryMonitorPage() { return <Authorized><DeliveryContent /></Authorized>; }
