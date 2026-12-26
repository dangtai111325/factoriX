import React, { useEffect, useRef, useState } from 'react';
import { Copy } from 'lucide-react';
import { ApiError } from '../../api/client';
import { Badge } from '../../components/common/Badge';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { ModalPortal } from '../../components/modals/ModalPortal';
import { useDialogA11y } from '../../components/modals/useDialogA11y';
import { serverNowMs } from '../../lib/serverClock';
import { useConnectivity } from '../../lib/connectivity';
import { useAuth } from '../auth';
import { canAccessIntegrations } from './navigation';
import { OutputForm } from './OutputForm';
import { IntegrationMetricsCard } from './IntegrationMetricsCard';
import {
  duplicateOutput, listOutputs, outputDeliveries, outputState, replayDelivery, testOutput,
  type CreatedOutput, type Delivery, type Output, type OutputTrigger,
} from './outputsApi';

type Action = { kind: 'state'; output: Output; state: Output['state'] }
  | { kind: 'test'; output: Output } | { kind: 'duplicate'; output: Output }
  | { kind: 'replay'; output: Output; delivery: Delivery };

function operationError(error: unknown) {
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
  const title = action.kind === 'state' ? 'Change output state?' : action.kind === 'test' ? 'Send synthetic test?' :
    action.kind === 'duplicate' ? 'Duplicate output?' : 'Replay delivery?';
  const message = action.kind === 'state' ? 'Set ' + action.output.name + ' to ' + action.state + '.' +
      (action.state === 'PAUSED' || action.state === 'REVOKED' ? ' Queued deliveries will be cancelled and pending payloads discarded.' : ' A new snapshot may be sent to the destination.')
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
  return <ConfirmDialog isOpen title={title} message={message} confirmLabel="Confirm" error={error}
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
    setAction(null); reload();
    if (result) created(result);
    else setNotice('Operation accepted. Refresh delivery status in Delivery Monitor.');
  }
  return <section className="space-y-4">
    <header className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="text-[18px] font-bold text-[#111B37]">Outputs</h2>
      <div className="flex gap-2">
        <Button variant="outline" disabled={loading || lost} onClick={reload}>Refresh</Button>
        <Button disabled={lost || creating} onClick={() => { setCreating(true); setNotice(''); }}>New output</Button>
      </div>
    </header>
    {creating && <OutputForm triggers={triggers} onCreated={created} onCancel={() => setCreating(false)} />}
    {lost && <p role="alert">Connection lost. Refresh before changing outputs.</p>}
    {error && <p role="alert" className="text-red-700">{error}</p>}
    {notice && <p role="status" className="text-emerald-700">{notice}</p>}
    {loading && <p role="status">Loading outputs…</p>}
    {!loading && !error && !items.length && <Card><p>No outputs configured.</p></Card>}
    {items.map(output => <Card key={output.id} title={output.name} subtitle={output.kind + ' · ' + output.endpoint}>
      <div className="space-y-2 text-[13px] text-[#334568]">
        <Badge variant={output.state === 'ACTIVE' ? 'good' : 'neutral'}>{output.state}</Badge>
        <p>{output.trigger} · {'rule_ids' in output.scope ? output.scope.rule_ids.length + (output.scope.rule_ids.length === 1 ? ' rule' : ' rules') :
          'report_ids' in output.scope ? output.scope.report_ids.length + (output.scope.report_ids.length === 1 ? ' report' : ' reports') :
          output.point_ids.length + (output.point_ids.length === 1 ? ' point · ' : ' points · ') + output.interval_ms + ' ms'} · revision {output.revision}</p>
        {output.topic && <p className="break-all">Topic · {output.topic}</p>}
        <p>Pending {output.pending} · Failed {output.failed} · Last success {output.last_success_at || 'Never'}</p>
        {output.last_error && <p className="text-red-700">Last error · {output.last_error}</p>}
        <div className="flex flex-wrap gap-2">
          {output.state !== 'REVOKED' && <>
            {output.state !== 'ACTIVE' && <Button size="sm" variant="outline" disabled={lost}
              onClick={() => setAction({ kind: 'state', output, state: 'ACTIVE' })}>Activate</Button>}
            {output.state === 'ACTIVE' && <Button size="sm" variant="outline" disabled={lost}
              onClick={() => setAction({ kind: 'state', output, state: 'PAUSED' })}>Pause</Button>}
            <Button size="sm" variant="outline" disabled={lost} onClick={() => setAction({ kind: 'test', output })}>Test</Button>
            <Button size="sm" variant="outline" disabled={lost} onClick={() => setAction({ kind: 'duplicate', output })}>Duplicate</Button>
            <Button size="sm" variant="danger" disabled={lost} onClick={() => setAction({ kind: 'state', output, state: 'REVOKED' })}>Revoke</Button>
          </>}
        </div>
      </div>
    </Card>)}
    {action && <ActionConfirmation action={action} onCancel={() => setAction(null)} onDone={done} />}
    {secret && <SecretReveal secret={secret} close={() => setSecret('')} />}
  </section>;
}

function DeliveryContent() {
  const outputs = useOutputs();
  const { lost } = useConnectivity();
  const [id, setId] = useState('');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [page, setPage] = useState<{ items: Delivery[]; next_cursor: string | null } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [action, setAction] = useState<Action | null>(null);
  const cursor = cursors[cursors.length - 1];
  const selected = outputs.items.find(item => item.id === id);
  useEffect(() => {
    const controller = new AbortController();
    setPage(null); setError('');
    if (!id) { setLoading(false); return () => controller.abort(); }
    setLoading(true);
    outputDeliveries(id, controller.signal, cursor || undefined)
      .then(data => { if (!controller.signal.aborted) setPage(data); })
      .catch(err => {
        if (controller.signal.aborted) return;
        if (err instanceof ApiError && err.status === 409 && cursor) setCursors([null]);
        else setError(operationError(err));
      }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [id, cursor, refresh]);
  return <section className="space-y-4">
    <h2 className="text-[18px] font-bold">Delivery Monitor</h2>
    <IntegrationMetricsCard outputId={id} />
    <Card title="Deliveries" subtitle="Review delivery attempts for an output.">
      <label className="block text-[13px] font-semibold">Output
        <select className="fx-input mt-1 w-full" value={id} onChange={e => { setId(e.target.value); setCursors([null]); }}>
          <option value="">Select output</option>
          {outputs.items.map(item => <option key={item.id} value={item.id}>{item.name} · {item.state}</option>)}
        </select>
      </label>
      <Button className="mt-2" size="sm" variant="outline" disabled={loading || outputs.loading} onClick={() => {
        outputs.reload(); setRefresh(n => n + 1);
      }}>Refresh</Button>
      {(error || outputs.error) && <p role="alert" className="text-red-700">{error || outputs.error}</p>}
      {(loading || outputs.loading) && <p role="status">Loading deliveries…</p>}
      {page && <>
        {!page.items.length && <p>No deliveries returned.</p>}
        <ul className="divide-y divide-[#E3EAF3]">{page.items.map(delivery => <li key={delivery.id} className="space-y-1 py-3 text-[13px]">
          <p><strong>{delivery.status}</strong> · {delivery.created_at} · {delivery.attempts} {delivery.attempts === 1 ? 'attempt' : 'attempts'}</p>
          <p className="break-all text-xs">Event {delivery.event_id} · {delivery.test ? 'Test' : 'Live'} {delivery.replay ? '· Replay' : ''}</p>
          {delivery.last_error && <p className="text-red-700">{delivery.last_error}</p>}
          {delivery.next_attempt_at && <p>Next attempt {delivery.next_attempt_at}</p>}
          <details className="py-1">
            <summary className="cursor-pointer font-medium">Delivery details</summary>
            <p className="break-all text-xs">Delivery {delivery.id} · Revision {delivery.revision}</p>
            <p className="text-xs">Replay deadline {delivery.expires_at}</p>
            {delivery.attempt_history?.length > 0 && <ol className="space-y-2 py-2">
              {delivery.attempt_history.map(attempt => <li key={attempt.id} className="border-l-2 border-slate-200 pl-3">
                <p>{attempt.started_at} · {attempt.status}
                  {attempt.http_status && ' · HTTP ' + attempt.http_status}
                  {attempt.finished_at && ' · ' + Math.max(0, Date.parse(attempt.finished_at) - Date.parse(attempt.started_at)) + ' ms'}
                  {' · '}{attempt.payload_bytes} bytes</p>
                <p className="break-all text-xs">Attempt {attempt.id}{attempt.reason && ' · ' + attempt.reason}</p>
              </li>)}
            </ol>}
            {selected?.kind === 'mqtt' && delivery.status === 'SUCCESS' && <p>Broker acknowledged the publish.</p>}
          </details>
          {selected && delivery.status === 'FAILED' && !delivery.test && delivery.attempts < 20 &&
            Date.parse(delivery.expires_at) > serverNowMs() &&
            <Button size="sm" variant="outline" disabled={lost || selected.state !== 'ACTIVE'}
            onClick={() => setAction({ kind: 'replay', output: selected, delivery })}>Replay</Button>}
        </li>)}</ul>
        <div className="flex items-center gap-2">
          <Button size="sm" variant="outline" disabled={cursors.length < 2} onClick={() => setCursors(old => old.slice(0, -1))}>Previous</Button>
          <span>Page {cursors.length}</span>
          <Button size="sm" variant="outline" disabled={!page.next_cursor} onClick={() => {
            if (page.next_cursor) setCursors(old => [...old, page.next_cursor]);
          }}>Next</Button>
        </div>
      </>}
    </Card>
    {action && <ActionConfirmation action={action} onCancel={() => setAction(null)} onDone={() => {
      setAction(null); setRefresh(n => n + 1);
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
