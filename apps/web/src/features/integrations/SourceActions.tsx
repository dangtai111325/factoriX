import { useEffect, useRef, useState } from 'react';
import { Code2, Copy, Send, X } from 'lucide-react';
import { Link } from 'react-router-dom';
import { api } from '../../api/client';
import { Button, buttonClassName } from '../../components/common/Button';
import { InlineNotice } from '../../components/common/InlineNotice';
import { ModalPortal } from '../../components/modals/ModalPortal';
import { useDialogA11y } from '../../components/modals/useDialogA11y';
import { checkBindings, type Evidence, type Source } from '../dataSources/api';
import { canonicalId, modelApiExample, outputSourceLink, sourceApiExample } from './sourceActionLinks';

type Model = { id: string; label: string; origin: string };
type Props = {
  source?: Source;
  signalId?: string;
  model?: Model;
  canViewApi: boolean;
  canCreateOutput: boolean;
};

function ExampleDialog({ title, origin, example, onClose }: {
  title: string; origin: string; example: string; onClose: () => void;
}) {
  const ref = useRef<HTMLElement>(null);
  useDialogA11y(true, ref, onClose);
  const [status, setStatus] = useState('');
  async function copy() {
    try {
      if (!navigator.clipboard) throw new Error('Clipboard unavailable');
      await navigator.clipboard.writeText(example);
      setStatus('cURL copied.');
    } catch {
      setStatus('Clipboard unavailable. Select and copy the command below.');
    }
  }
  return <ModalPortal>
    <div className="fixed inset-0 z-50 bg-black/30" onClick={onClose} />
    <section ref={ref} role="dialog" aria-modal="true" aria-label="View API"
      className="fixed left-1/2 top-1/2 z-50 max-h-[90vh] w-[min(95vw,42rem)] -translate-x-1/2 -translate-y-1/2 overflow-auto rounded-card border border-fx-border bg-white p-5 text-[13px] text-fx-body shadow-xl">
      <header className="mb-3 flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-[16px] font-semibold text-fx-ink">View API</h2>
          <p className="break-words font-semibold">{title}</p>
          {origin && <p className="break-words text-[12px] text-fx-muted">Origin · {origin}</p>}
        </div>
        <Button variant="ghost" size="sm" icon={<X size={15} />} onClick={onClose}>Close</Button>
      </header>
      <p className="mb-3">Set <code>FACTORIX_API_KEY</code> in your client environment to an application key with read access to this source. The key and its grants are managed in Applications. New output opens a draft for review. Its Test action sends a synthetic payload.</p>
      <pre tabIndex={0} className="overflow-x-auto whitespace-pre-wrap break-all rounded-lg border border-fx-border bg-fx-surface p-3 text-[12px]"><code>{example}</code></pre>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button size="sm" icon={<Copy size={14} />} onClick={() => void copy()}>Copy cURL</Button>
        {status && <span role="status" className="text-[12px] text-fx-muted">{status}</span>}
      </div>
    </section>
  </ModalPortal>;
}

/** Actions use the serving point ID, never the origin's source ID or a field path. */
export function SourceActions({ source, signalId, model, canViewApi, canCreateOutput }: Props) {
  const [resolved, setResolved] = useState<{ id: string; source?: Source; error?: string }>();
  const [dialog, setDialog] = useState<{ key: string; title: string; origin: string; example: string }>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!signalId || !canonicalId(signalId) || (!canViewApi && !canCreateOutput)) return;
    const ctrl = new AbortController();
    api<Evidence>('/api/v1/data-sources/' + encodeURIComponent(signalId) + '/inspect', { signal: ctrl.signal })
      .then(e => {
        if (!ctrl.signal.aborted) {
          if (e.source.kind !== 'signal' || e.source.point_id !== signalId) throw new Error('Source identity changed.');
          setResolved({ id: signalId, source: e.source });
        }
      }).catch(() => {
        if (!ctrl.signal.aborted) setResolved({ id: signalId, error: 'Could not verify this signal. Reopen the inspector to retry.' });
      });
    return () => ctrl.abort();
  }, [signalId, canViewApi, canCreateOutput]);

  const current = source || (resolved?.id === signalId ? resolved?.source : undefined);
  const key = model ? 'model:' + model.id : current ? 'point:' + current.point_id : '';
  const link = !model && current && canCreateOutput ? outputSourceLink(current) : null;
  async function viewApi() {
    setError(''); setBusy(true);
    try {
      if (model) {
        setDialog({ key, title: model.label, origin: model.origin, example: modelApiExample(model.id, window.location.origin) });
      } else if (current) {
        const [fresh] = await checkBindings([current]);
        if (!fresh.capabilities.latest) throw new Error('Latest values are unavailable for this source.');
        setDialog({ key, title: fresh.label, origin: fresh.origin_label, example: sourceApiExample(fresh.point_id, window.location.origin) });
      }
    } catch {
      setError('Could not verify this source. Reload its details and try again.');
    } finally { setBusy(false); }
  }
  if (!canViewApi && !canCreateOutput) return null;
  if (signalId && resolved?.id === signalId && resolved.error) return <InlineNotice>{resolved.error}</InlineNotice>;
  if (!model && !current) return null;
  return <div className="flex flex-wrap items-center gap-2">
    {canViewApi && (model || current?.capabilities.latest) && <Button size="sm" variant="outline"
      icon={<Code2 size={14} />} disabled={busy} onClick={() => void viewApi()}>View API</Button>}
    {link && <Link className={buttonClassName('outline', 'sm')} to={link}>
      <Send size={14} aria-hidden="true" /> New output
    </Link>}
    {error && <InlineNotice>{error}</InlineNotice>}
    {dialog?.key === key && <ExampleDialog title={dialog.title} origin={dialog.origin} example={dialog.example} onClose={() => setDialog(undefined)} />}
  </div>;
}
