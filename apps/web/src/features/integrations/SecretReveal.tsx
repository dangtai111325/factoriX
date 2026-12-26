import { TextArea as TextAreaControl } from '../../components/common/FormControls';
import { useId, useRef, useState } from 'react';
import { Check, Copy, KeyRound } from 'lucide-react';
import { Button } from '../../components/common/Button';
import { InlineNotice } from '../../components/common/InlineNotice';
import { ModalPortal } from '../../components/modals/ModalPortal';
import { useDialogA11y } from '../../components/modals/useDialogA11y';
import type { RevealedSecret } from './secretSession';

export function SecretReveal({ secret, close }: { secret: RevealedSecret; close: () => void }) {
  const dialog = useRef<HTMLDivElement>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  const titleId = useId();
  const warningId = useId();
  const [status, setStatus] = useState('');
  const [copying, setCopying] = useState(false);
  const label = secret.kind === 'key' ? 'Application key' : 'Webhook secret';
  useDialogA11y(true, dialog, close);

  async function copy() {
    setCopying(true);
    try {
      await navigator.clipboard.writeText(secret.value);
      setStatus('Copied to clipboard.');
    } catch {
      field.current?.select();
      setStatus('Copy the selected text manually.');
    } finally {
      setCopying(false);
    }
  }

  return <ModalPortal>
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
      <div ref={dialog} role="dialog" aria-modal="true" aria-labelledby={titleId} aria-describedby={warningId}
        tabIndex={-1} className="fx-card max-h-[calc(100dvh-2rem)] w-full max-w-lg overflow-auto bg-white text-[13px] text-fx-body shadow-xl outline-none">
        <div className="flex items-center gap-2 border-b border-fx-border px-5 py-4">
          <KeyRound size={17} aria-hidden="true" />
          <h2 id={titleId} className="text-[14px] font-bold text-fx-ink">{label}</h2>
        </div>
        <div className="space-y-4 p-5">
          <div id={warningId}>
            <InlineNotice tone="warning">Save this {secret.kind === 'key' ? 'key' : 'secret'} securely. It is shown only once and will be cleared when you close this dialog.</InlineNotice>
          </div>
          <TextAreaControl ref={field} readOnly rows={3} autoComplete="off" spellCheck={false} autoCorrect="off"
            aria-label={label} value={secret.value} className="w-full break-all font-mono" />
          <div className="flex flex-wrap items-center gap-3">
            <Button type="button" variant="outline" icon={<Copy size={15} aria-hidden="true" />} loading={copying} onClick={copy}>
              {secret.kind === 'key' ? 'Copy key' : 'Copy secret'}
            </Button>
            <span role="status" className="text-[12px]">{status}</span>
            <Button type="button" className="ml-auto" icon={<Check size={15} aria-hidden="true" />} onClick={close}>Done</Button>
          </div>
        </div>
      </div>
    </div>
  </ModalPortal>;
}
