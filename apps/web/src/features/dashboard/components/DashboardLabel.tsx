import React, { useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Button } from '../../../components/common/Button';

interface Props {
  label: string;
  heading: string;
  children: React.ReactNode;
  className?: string;
  style?: React.CSSProperties;
  details?: string[];
  tooltip?: string;
}

/** A fixed grid cell cannot grow to fit full labels. Use the top layer so a label
 * can be opened from a clipped cell, kiosk or full-screen widget with one tap. */
export function DashboardLabel({ label, heading, children, className = '', style, details, tooltip }: Props) {
  const [open, setOpen] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const id = useId();

  useEffect(() => {
    if (!open || !dialog.current) return;
    const el = dialog.current;
    el.showModal();
    const button = trigger.current;
    return () => {
      el.close();
      // The portal can already be detached when React runs effect cleanup.
      if (button?.isConnected && document.activeElement === document.body) button.focus({ preventScroll: true });
    };
  }, [open]);

  return (
    <>
      <button ref={trigger} type="button" aria-description={tooltip} className={`dash-no-drag cursor-pointer hover:underline focus-visible:underline ${className}`}
        style={style} aria-haspopup="dialog" aria-label={`${heading} · ${label}`} title={tooltip || label} onClick={() => setOpen(true)}>
        {children}
      </button>
      {open && createPortal(
        <dialog ref={dialog} aria-modal="true" aria-labelledby={id}
          className="fixed m-auto max-h-[85dvh] w-[min(92vw,28rem)] overflow-auto rounded-xl border border-fx-border bg-white text-fx-ink shadow-xl backdrop:bg-slate-900/30"
          onCancel={(e) => { e.preventDefault(); setOpen(false); }}
          onClick={(e) => { if (e.target === e.currentTarget) setOpen(false); }}>
          <div>
            <header className="sticky top-0 flex items-center justify-between gap-3 border-b border-fx-border bg-white px-4 py-2">
              <h2 id={id} className="text-sm font-semibold">{heading}</h2>
              <Button type="button" size="sm" variant="secondary" onClick={() => setOpen(false)}>Close</Button>
            </header>
            <div className="space-y-3 p-4 [overflow-wrap:anywhere] whitespace-pre-wrap">
              <p className="font-semibold">{label}</p>
              {details?.map((text, i) => <p key={i} className="text-sm text-fx-body">{text}</p>)}
            </div>
          </div>
        </dialog>, document.body,
      )}
    </>
  );
}
