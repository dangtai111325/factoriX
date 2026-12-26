import React, { useEffect, useRef, useState } from 'react';
import { Copy, Plus, RefreshCw } from 'lucide-react';
import { ApiError } from '../../api/client';
import { useSearchParams } from 'react-router-dom';
import { RemoteEmptyState, RemoteLoadingState } from '../../components/common/RemoteResourceState';
import { StatusBadge } from '../../components/common/StatusBadge';
import { OutputTable } from './OutputTable';
import { DeliveryTable } from './DeliveryTable';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { ModalPortal } from '../../components/modals/ModalPortal';
import { useDialogA11y } from '../../components/modals/useDialogA11y';
import { useConnectivity } from '../../lib/connectivity';
import { useAuth } from '../auth';
import { canAccessIntegrations } from './navigation';
import { OutputForm } from './OutputForm';
import { IntegrationMetricsCard } from './IntegrationMetricsCard';
import {
  duplicateOutput, listOutputs, outputDeliveries, outputState, replayDelivery, testOutput,
  type CreatedOutput, type Delivery, type Output, type OutputTrigger,
} from './outputsApi';

export type Action = { kind: 'state'; output: Output; state: Output['state'] }
  | { kind: 'test'; output: Output } | { kind: 'duplicate'; output: Output }
  | { kind: 'replay'; output: Output; delivery: Delivery };

function operationError(error: unknown) {
  if (error instanceof ApiError && error.status === 422) return 'Check the destination and permissions for the selected sources.';
  if (error instanceof ApiError && error.status === 409) return 'The output changed. Refresh before trying again.';
  if (error instanceof ApiError && error.status === 403) return 'This account cannot perform this operation.';
  return 'Could not confirm the operation. Refresh before trying again.';
}

function SecretReveal({ secret, close }: { secret: string; close: () => void }) {
  const ref = useRef<HTMLDivElement>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  const [status, setStatus] = useState('');
  useDialogA11y(true, ref, close);
  useEffect(() => {
    field.current?.focus();
    window.addEventListener('pagehide', close);
    return () => window.removeEventListener('pagehide', close);
  }, [close]);
  async function copy() {
    try { await navigator.clipboard.writeText(secret); setStatus('Secret copied.'); }
    catch { field.current?.select(); setStatus('Copy the selected secret manually.'); }
  }
  return <ModalPortal><div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
    <div role="dialog" aria-modal="true" aria-label="Webhook secret" ref={ref} tabIndex={-1}
      className="w-full max-w-lg space-y-3 rounded-xl bg-white p-5">
      <h2 className="font-bold">Save webhook secret</h2>
      <p className="text-[13px]">This secret is shown once. Store it securely before closing.</p>
      <textarea ref={field} aria-label="Webhook secret" readOnly rows={3} spellCheck={false} value={secret} className="fx-input w-full font-mono" />
      <div className="flex gap-2">
        <Button variant="outline" icon={<Copy size={15} />} onClick={() => void copy()}>Copy secret</Button>
        <Button onClick={close}>Done</Button>
      </div>
      {status && <p role="status" className="text-xs">{status}</p>}
    </div>
  </div></ModalPortal>;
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
    action.kind === 'duplicate' ? 'Duplicate output?' : 'Replay delivery?';
  const message = action.kind === 'state' ? action.output.name + '. ' + (action.state === 'REVOKED'
      ? 'This permanently stops delivery and discards pending payloads.'
      : action.output.trigger === 'alarm' || action.output.trigger === 'report'
        ? action.state === 'PAUSED' ? 'Pending events stay queued until they expire.' : 'Unexpired events may be sent to the destination.'
        : action.state === 'PAUSED' ? 'Pending deliveries will be cancelled.' : 'A new snapshot may be sent to the destination.')
    : action.kind === 'test' ? 'A synthetic test will be sent to the configured destination.'
    : action.kind === 'duplicate' ? 'Create a new draft. MQTT credentials are not copied.'
    : 'Send this delivery again to the configured destination.';
  async function apply() {
    setError('');
    try {
      if (action.kind === 'state') { await outputState(action.output, action.state); onDone(); }
      else if (action.kind === 'test') { await testOutput(action.output.id); onDone(); }
      else if (action.kind === 'duplicate') onDone(await duplicateOutput(action.output.id));
      else { await replayDelivery(action.output.id, action.delivery.id); onDone(); }
    } catch (err) { setError(operationError(err)); }
  }
  return <ConfirmDialog isOpen title={title} message={message} confirmLabel="Confirm" variant={action.kind === 'state' && action.state === 'REVOKED' ? 'danger' : 'primary'} error={error}
    onCancel={onCancel} onConfirm={apply} />;
}

function OutputsContent() {
  const { items, triggers, loading, error, reload } = useOutputs();
  const { lost } = useConnectivity();
  const [creating, setCreating] = useState(false);
  const [action, setAction] = useState<Action | null>(null);
  const [secret, setSecret] = useState('');
  const [notice, setNotice] = useState('');
  function created(result: CreatedOutput) {
    setCreating(false); setAction(null); reload();
    setNotice('Output draft created.');
    if (result.webhook_secret) setSecret(result.webhook_secret);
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
        <Button icon={<Plus size={16} />} disabled={lost || creating || loading || !!error} onClick={() => { setCreating(true); setNotice(''); }}>New output</Button>
      </div>
    </header>
    {creating && <OutputForm triggers={triggers} onCreated={created} onCancel={() => setCreating(false)} />}
    {lost && <p role="alert">Connection lost. Refresh before changing outputs.</p>}
    {error && <p role="alert" className="text-red-700">{error}</p>}
    {notice && <p role="status" className="text-emerald-700">{notice}</p>}
    {loading && <Card><RemoteLoadingState subject="outputs" /></Card>}
    {!loading && !lost && !error && (items.length ? <OutputTable items={items} select={setAction} />
      : <Card><RemoteEmptyState title="No outputs configured" description="Create a draft to review its destination and sources before activation." /></Card>)}
    {action && <ActionConfirmation action={action} onCancel={() => setAction(null)} onDone={done} />}
    {secret && <SecretReveal secret={secret} close={() => setSecret('')} />}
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
        <label className="block w-full max-w-md text-[12px] font-semibold">Output
          <select className="fx-input mt-1 w-full" value={id} disabled={outputs.loading || !!outputs.error}
            onChange={e => { setParams(e.target.value ? { output: e.target.value } : {}); setCursors([null]); }}>
            <option value="">Select output</option>
            {outputs.items.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        </label>
        {selected && <div className="flex flex-wrap items-center gap-2 pb-1">
          <StatusBadge status={selected.state} label={selected.state === 'REVOKED' ? 'Revoked' : undefined} />
          <span>{selected.pending} pending · {selected.failed} failed</span>
        </div>}
      </div>
      {(error || outputs.error) && <p role="alert" className="text-red-700">{error || outputs.error}</p>}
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
    ? <>{children}</> : <p role="alert">Administrator access is required.</p>;
}
export function OutputsPage() { return <Authorized><OutputsContent /></Authorized>; }
export function DeliveryMonitorPage() { return <Authorized><DeliveryContent /></Authorized>; }
