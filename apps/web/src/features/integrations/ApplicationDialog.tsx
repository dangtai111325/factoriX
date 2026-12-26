import React, { useEffect, useId, useRef, useState } from 'react';
import { Copy, KeyRound } from 'lucide-react';
import { Button } from '../../components/common/Button';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { ModalPortal } from '../../components/modals/ModalPortal';
import { useDialogA11y } from '../../components/modals/useDialogA11y';
import { useSubmit } from '../../lib/useSubmit';
import { serverNowMs } from '../../lib/serverClock';
import { ApplicationScope } from './ApplicationScope';
import {
  applicationError, changeScope, createApplication, expiryUtc, issueKey, removesAccess,
  type Application, type Credential, type Scope,
} from './applicationsApi';

export type EditAction =
  | { type: 'create' }
  | { type: 'scope'; app: Application }
  | { type: 'issue'; app: Application }
  | { type: 'rotate'; app: Application; key: Credential };

const titles = {
  create: 'New application', scope: 'Edit access', issue: 'Issue key', rotate: 'Rotate key',
};

function RevealedKey({ token, close }: { token: string; close: () => void }) {
  const [copied, setCopied] = useState('');
  const field = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    field.current?.focus();
    window.addEventListener('pagehide', close);
    return () => window.removeEventListener('pagehide', close);
  }, [close]);

  async function copy() {
    try {
      await navigator.clipboard.writeText(token);
      setCopied('Key copied.');
    } catch {
      field.current?.select();
      setCopied('Copy the selected key manually.');
    }
  }

  return (
    <div className="space-y-4 p-5">
      <p className="text-[13px]">Save this key in your application’s secret store. It is shown only once.</p>
      <textarea className="fx-input !py-2 font-mono break-all" ref={field} rows={3} readOnly
        spellCheck={false} autoComplete="off" aria-label="Application key" value={token} />
      <div className="flex flex-wrap items-center gap-3">
        <Button type="button" variant="outline" icon={<Copy size={15} aria-hidden="true" />} onClick={copy}>Copy key</Button>
        <span role="status">{copied}</span>
        <Button type="button" className="ml-auto" onClick={close}>Done</Button>
      </div>
    </div>
  );
}

export function ApplicationDialog({ action, close, update }: {
  action: EditAction;
  close: () => void;
  update: (app: Application) => void;
}) {
  const app = action.type === 'create' ? undefined : action.app;
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [scope, setScope] = useState<Scope>(app?.scope || { permissions: [], grants: [] });
  const [expiry, setExpiry] = useState('');
  const [confirmedRemoval, setConfirmedRemoval] = useState(false);
  const [error, setError] = useState('');
  const [token, setToken] = useState('');
  const [discard, setDiscard] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const errorId = useId();
  const submit = useSubmit(async () => {
    setError('');
    try {
      if (action.type === 'scope') {
        update(await changeScope(action.app, scope));
        close();
        return;
      }
      const expires_at = expiryUtc(expiry, serverNowMs());
      if (!expires_at) {
        setError('Choose a future expiry in UTC.');
        return;
      }
      const result = action.type === 'create'
        ? await createApplication({ name: name.trim(), description: description.trim(), scope, expires_at })
        : await issueKey(action.app, expires_at, action.type === 'rotate' ? action.key : undefined);
      update(result.application);
      setToken(result.token);
    } catch (err) {
      setError(applicationError(err));
    }
  });

  function cancel() {
    if (submit.isRunning()) return;
    const changed = name || description || expiry || (app ? scope !== app.scope : scope.grants.length > 0);
    if (changed && !token) setDiscard(true);
    else close();
  }

  useDialogA11y(!discard, ref, cancel);

  const editScope = action.type === 'scope' || action.type === 'create';
  const removing = action.type === 'scope' && removesAccess(action.app.scope, scope);
  const invalid = (removing && !confirmedRemoval) || (action.type === 'create' && !name.trim()) ||
    (editScope && (!scope.permissions.length || !scope.grants.length)) || (action.type !== 'scope' && !expiry);
  return (
    <>
      <ModalPortal>
        <div className="fixed inset-0 z-50 bg-black/40 p-4 flex items-center justify-center">
          <div ref={ref} role="dialog" aria-modal={!discard} aria-hidden={discard || undefined} aria-labelledby={titleId} tabIndex={-1}
            className="fx-card bg-white w-full max-w-xl max-h-[calc(100dvh-2rem)] flex flex-col text-[#334568] text-[13px] shadow-2xl outline-none">
            <div className="flex items-center gap-2 px-5 py-4 border-b border-[#E3EAF3]">
              <KeyRound size={18} aria-hidden="true" />
              <h3 id={titleId} className="font-bold text-[14px] text-[#111B37] break-words min-w-0">
                {token ? 'Application key' : titles[action.type]}{app && ' · ' + app.name}
              </h3>
            </div>
            {token ? <RevealedKey token={token} close={close} /> : (
              <form className="min-h-0 flex flex-col" onSubmit={event => {
                event.preventDefault();
                if (!invalid) void submit.run();
              }}>
                <fieldset disabled={submit.pending || discard} className="p-5 space-y-4 overflow-y-auto min-h-0">
                  {action.type === 'create' && (
                    <>
                      <label className="block text-[12px] font-semibold">Name (required)
                        <input required maxLength={160} value={name} onChange={event => setName(event.target.value)}
                          className="fx-input mt-1 font-normal" autoComplete="off" />
                      </label>
                      <label className="block text-[12px] font-semibold">Description (optional)
                        <textarea maxLength={2000} value={description} onChange={event => setDescription(event.target.value)}
                          className="fx-input !py-2 mt-1 font-normal" rows={2} />
                      </label>
                    </>
                  )}
                  {editScope && <ApplicationScope scope={scope} onChange={next => { setScope(next); setConfirmedRemoval(false); }} />}
                  {action.type === 'scope' && <p>Changes apply to every key for this application.</p>}
                  {action.type === 'scope' && (!scope.grants.length || !scope.permissions.length) &&
                    <p className="text-amber-800">Access needs at least one source and permission. To remove all access, disable the application or revoke its keys.</p>}
                  {removing && <label className="flex items-start gap-2 text-[13px] text-amber-800">
                    <input type="checkbox" checked={confirmedRemoval} onChange={e => setConfirmedRemoval(e.target.checked)} />
                    I understand that removed access will stop working for every key after saving.
                  </label>}
                  {action.type === 'rotate' && (
                    <p className="text-amber-800 break-words">Rotating immediately revokes {action.key.prefix}. Update the client with the new key.</p>
                  )}
                  {action.type !== 'scope' && (
                    <label className="block text-[12px] font-semibold">Key expiry (UTC)
                      <input className="fx-input mt-1 font-normal" type="datetime-local" required value={expiry}
                        aria-invalid={error.includes('expiry') || undefined}
                        aria-describedby={error.includes('expiry') ? errorId : undefined}
                        onChange={event => { setExpiry(event.target.value); setError(''); }} />
                    </label>
                  )}
                </fieldset>
                <div className="p-4 border-t border-[#E3EAF3]">
                  {error && <p id={errorId} role="alert" className="mb-3 text-red-700">{error}</p>}
                  {editScope && (
                    <p className="mb-3 text-xs text-[#526580]" aria-live="polite">
                      {scope.grants.length} sources · {scope.permissions.length} permissions
                      {(!scope.grants.length || !scope.permissions.length) && ' · Select a source and a permission.'}
                    </p>
                  )}
                  <div className="flex justify-end gap-2">
                    <Button type="button" variant="outline" disabled={submit.pending || discard} onClick={cancel}>Cancel</Button>
                    <Button type="submit" loading={submit.pending} disabled={invalid || discard} className="!rounded-control">
                      {action.type === 'scope' ? 'Save access' : action.type === 'create' ? 'Create application' : titles[action.type]}
                    </Button>
                  </div>
                </div>
              </form>
            )}
          </div>
        </div>
      </ModalPortal>
      {discard && (
        <ConfirmDialog isOpen title="Discard changes?" message="Your unsaved edits will be lost."
          confirmLabel="Discard" cancelLabel="Keep editing" onConfirm={close} onCancel={() => setDiscard(false)} />
      )}
    </>
  );
}
