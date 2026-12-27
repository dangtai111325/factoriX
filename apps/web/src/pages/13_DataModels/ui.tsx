// Small presentational pieces shared by the Data Model screens (light theme).
import React, { useEffect, useId, useMemo, useRef, useState } from 'react';
import { AlertTriangle, Check, Copy, Info, X } from 'lucide-react';
import { createPortal } from 'react-dom';
import { placeMenu } from '../../components/common/controlGeometry';
import { ModalPortal } from '../../components/modals/ModalPortal';
import { useDialogA11y } from '../../components/modals/useDialogA11y';
import { formatJsonText, jsonTokens } from './json';
import type { FieldQuality, ModelState, QualitySummary } from './types';

export const StateChip: React.FC<{ state: ModelState | 'NEW'; size?: 'sm' | 'md' }> = ({ state, size = 'sm' }) => {
  const map = {
    RUNNING: { label: 'Running', cls: 'bg-emerald-50 text-emerald-800 border-emerald-200', dot: 'bg-[#0DBA67] animate-pulse' },
    PAUSED: { label: 'Paused', cls: 'bg-slate-100 text-slate-700 border-slate-200', dot: 'bg-slate-400' },
    NEW: { label: 'Not saved', cls: 'bg-amber-50 text-amber-800 border-amber-200', dot: 'bg-amber-400' },
  }[state];
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full font-semibold border whitespace-nowrap ${map.cls} ${
        size === 'sm' ? 'px-2 py-0.5 text-[11px]' : 'px-2.5 py-1 text-[12px]'
      }`}
    >
      <span className={`w-1.5 h-1.5 rounded-full ${map.dot}`} aria-hidden="true" />
      {map.label}
    </span>
  );
};

// ------------------------------------------------------------------ data quality (R4-DM-08)

export const QUALITY_TEXT: Record<FieldQuality, string> = {
  good: 'Good',
  uncertain: 'Uncertain',
  stale: 'Stale',
  paused: 'Paused',
  no_data: 'No data',
  disabled: 'Disabled',
  bad: 'Bad',
  missing: 'Missing',
};

const QUALITY_CLS: Record<FieldQuality, { chip: string; dot: string }> = {
  good: { chip: 'bg-emerald-50 text-emerald-800 border-emerald-200', dot: 'bg-[#0DBA67]' },
  uncertain: { chip: 'bg-amber-50 text-amber-900 border-amber-200', dot: 'bg-amber-400' },
  stale: { chip: 'bg-amber-50 text-amber-900 border-amber-200', dot: 'bg-amber-400' },
  paused: { chip: 'bg-slate-100 text-slate-700 border-slate-300', dot: 'bg-slate-400' },
  no_data: { chip: 'bg-slate-100 text-slate-700 border-slate-300', dot: 'bg-slate-300' },
  disabled: { chip: 'bg-slate-100 text-slate-700 border-slate-300', dot: 'bg-slate-400' },
  bad: { chip: 'bg-red-50 text-red-800 border-red-200', dot: 'bg-red-500' },
  missing: { chip: 'bg-red-50 text-red-800 border-red-200', dot: 'bg-red-500' },
};

/** Small marker of a field's source quality (shown only when it is not good). */
export const QualityDot: React.FC<{ quality: FieldQuality; reason?: string | null }> = ({ quality, reason }) => (
  <span
    className={`inline-flex items-center gap-1 shrink-0 px-1 rounded border text-[9px] font-bold uppercase ${QUALITY_CLS[quality].chip}`}
    title={reason || QUALITY_TEXT[quality]}
  >
    <span className={`w-1.5 h-1.5 rounded-full ${QUALITY_CLS[quality].dot}`} aria-hidden="true" />
    {QUALITY_TEXT[quality]}
  </span>
);

/** English labels for counted items in the Data Model screens. */
export function countLabel(count: number, singular: string, plural = singular + 's'): string {
  return `${count} ${count === 1 ? singular : plural}`;
}

/** Model-level data chip: "Live data", "1 source paused", "3 fields stale"… */
export function qualityHeadline(q: QualitySummary | null | undefined): { tone: FieldQuality; text: string } | null {
  if (!q) return null;
  if (q.status === 'good') return { tone: 'good', text: 'All sources live' };
  const n = q.affectedFields;
  const fields = countLabel(n, 'field');
  if (q.pausedSources.length) {
    // R1-19: count only the fields fed by paused sources. List other problems separately.
    const paused = q.counts.paused ?? n;
    const other = Math.max(0, n - paused);
    const pausedText = `${countLabel(q.pausedSources.length, 'source')} paused · ${countLabel(paused, 'field')} paused`;
    return { tone: 'paused', text: other ? `${pausedText} · ${countLabel(other, 'other field')} affected` : pausedText };
  }
  if (q.status === 'missing') return { tone: 'missing', text: `${countLabel(q.counts.missing || n, 'field')} with missing data points` };
  if (q.staleSources.length || q.status === 'stale') return { tone: 'stale', text: `${fields} stale (no fresh value)` };
  return { tone: q.status, text: `${fields}: ${QUALITY_TEXT[q.status].toLowerCase()}` };
}

export const QualityChip: React.FC<{ quality: QualitySummary | null | undefined }> = ({ quality }) => {
  const head = qualityHeadline(quality);
  if (!head) return null;
  const details = quality
    ? [
        quality.pausedSources.length ? `Paused: ${quality.pausedSources.join(', ')}` : '',
        quality.staleSources.length ? `Stale: ${quality.staleSources.join(', ')}` : '',
        Object.entries(quality.counts)
          .map(([k, v]) => `${QUALITY_TEXT[k as FieldQuality]}: ${v}`)
          .join(' · '),
      ]
        .filter(Boolean)
        .join('\n')
    : '';
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[12px] font-semibold whitespace-nowrap ${QUALITY_CLS[head.tone].chip}`} title={details} role="status">
      <span className={`w-1.5 h-1.5 rounded-full ${QUALITY_CLS[head.tone].dot}`} aria-hidden="true" />
      {head.text}
    </span>
  );
};

export function sampleLabel(ms: number): string {
  if (!Number.isFinite(ms) || ms <= 0) return '—';
  if (ms < 1000) return `${ms} ms`;
  if (ms < 60000) return `${+(ms / 1000).toFixed(ms % 1000 ? 1 : 0)} s`;
  if (ms < 3600000) return `${+(ms / 60000).toFixed(ms % 60000 ? 1 : 0)} min`;
  return `${+(ms / 3600000).toFixed(1)} h`;
}

export function timeAgo(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return 'never';
  const t = Date.parse(iso);
  if (!Number.isFinite(t)) return iso;
  const s = Math.round((now - t) / 1000);
  if (s < 0) return 'just now';
  if (s < 5) return 'just now';
  if (s < 60) return `${s} s ago`;
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(t).toLocaleString();
}

/** Re-render every `ms` (relative time labels). */
export function useNow(ms = 1000): number {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now()), ms);
    return () => window.clearInterval(t);
  }, [ms]);
  return now;
}

export const CopyButton: React.FC<{ text: string | null | undefined; label?: string; className?: string }> = ({ text, label = 'Copy', className = '' }) => {
  const [state, setState] = useState<'idle' | 'ok' | 'err'>('idle');
  useEffect(() => {
    if (state === 'idle') return;
    const t = setTimeout(() => setState('idle'), 1800);
    return () => clearTimeout(t);
  }, [state]);
  return (
    <button
      type="button"
      disabled={!text}
      onClick={() => {
        if (!text) return;
        if (!navigator.clipboard?.writeText) { setState('err'); return; }
        navigator.clipboard
          .writeText(text)
          .then(() => setState('ok'))
          .catch(() => setState('err'));
      }}
      className={`inline-flex items-center gap-1 h-7 px-2 rounded-md text-[11px] font-semibold border border-[#D4DFEC] bg-white text-[#334568] hover:bg-[#F1F5FA] disabled:opacity-40 ${className}`}
    >
      {state === 'ok' ? <Check className="w-3 h-3 text-emerald-600" /> : <Copy className="w-3 h-3" />}
      {state === 'ok' ? 'Copied' : state === 'err' ? 'Copy blocked' : label}
    </button>
  );
};

export const Banner: React.FC<{ tone: 'error' | 'warning' | 'success' | 'info'; children: React.ReactNode; onClose?: () => void; action?: React.ReactNode }> = ({
  tone,
  children,
  onClose,
  action,
}) => {
  const cls = {
    error: 'bg-red-50 border-red-200 text-red-800',
    warning: 'bg-amber-50 border-amber-200 text-amber-900',
    success: 'bg-emerald-50 border-emerald-200 text-emerald-800',
    info: 'bg-blue-50 border-blue-200 text-blue-800',
  }[tone];
  return (
    <div className={`flex items-start gap-2 p-3 border rounded-lg text-[12px] ${cls}`} role={tone === 'error' ? 'alert' : 'status'}>
      {tone === 'error' || tone === 'warning' ? <AlertTriangle className="w-4 h-4 flex-shrink-0 mt-px" /> : <Info className="w-4 h-4 flex-shrink-0 mt-px" />}
      <div className="flex-1 min-w-0">{children}</div>
      {action}
      {onClose && (
        <button type="button" onClick={onClose} className="p-0.5 rounded hover:bg-black/5" aria-label="Dismiss">
          <X className="w-3.5 h-3.5" />
        </button>
      )}
    </div>
  );
};

export const Skeleton: React.FC<{ className?: string }> = ({ className = '' }) => (
  <div className={`animate-pulse rounded bg-slate-200/70 ${className}`} aria-hidden="true" />
);

/** Accessible dialog (role=dialog, focus trap, Escape, focus return). */
export const Dialog: React.FC<{
  open: boolean;
  title: React.ReactNode;
  subtitle?: React.ReactNode;
  onClose: () => void;
  children: React.ReactNode;
  footer?: React.ReactNode;
  width?: 'sm' | 'md' | 'lg' | 'xl';
  /** Block closing (e.g. while a request runs). */
  busy?: boolean;
  /** False while an inner popup (autocomplete) owns the Escape key. */
  escapeCloses?: boolean;
}> = ({ open, title, subtitle, onClose, children, footer, width = 'md', busy = false, escapeCloses = true }) => {
  const ref = useRef<HTMLDivElement>(null);
  const titleId = useId();
  useDialogA11y(
    open,
    ref,
    () => {
      if (!busy) onClose();
    },
    { closeOnEscape: escapeCloses },
  );
  if (!open) return null;
  const w = { sm: 'max-w-md', md: 'max-w-xl', lg: 'max-w-3xl', xl: 'max-w-5xl' }[width];
  return (
    <ModalPortal>
      <div
        className="fixed inset-0 z-50 bg-black/40 flex items-center justify-center p-4"
        onMouseDown={(e) => {
          if (e.target === e.currentTarget && !busy) onClose();
        }}
      >
        <div
          ref={ref}
          role="dialog"
          aria-modal="true"
          aria-labelledby={titleId}
          tabIndex={-1}
          className={`w-full ${w} max-h-[90vh] flex flex-col bg-white rounded-xl border border-slate-300 shadow-2xl outline-none`}
        >
          <div className="flex items-start justify-between gap-3 px-5 py-4 border-b border-slate-200">
            <div className="min-w-0">
              <h3 id={titleId} className="text-[15px] font-bold text-[#111B37]">
                {title}
              </h3>
              {subtitle && <div className="text-[12px] text-[#657794] mt-0.5">{subtitle}</div>}
            </div>
            <button type="button" onClick={onClose} disabled={busy} className="p-1 rounded text-slate-500 hover:bg-slate-100 disabled:opacity-40" aria-label="Close">
              <X className="w-4 h-4" />
            </button>
          </div>
          <div className="flex-1 overflow-y-auto px-5 py-4 min-h-0">{children}</div>
          {footer && <div className="px-5 py-3 border-t border-slate-200 flex flex-wrap items-center justify-end gap-2">{footer}</div>}
        </div>
      </div>
    </ModalPortal>
  );
};

const JSON_CLS: Record<string, string> = {
  key: 'text-[#1D4ED8]',
  string: 'text-[#047857]',
  number: 'text-[#B45309]',
  literal: 'text-[#7C3AED]',
  punct: 'text-slate-500',
  space: '',
};

/** Highlighted ordered JSON (exact text), pretty or compact. */
export const JsonBlock: React.FC<{
  text: string | null;
  pretty?: boolean;
  maxLines?: number;
  className?: string;
  placeholder?: React.ReactNode;
  ariaLabel?: string;
}> = ({ text, pretty = true, maxLines, className = '', placeholder, ariaLabel }) => {
  const formatted = useMemo(() => {
    if (!text) return '';
    const f = formatJsonText(text, pretty);
    if (!maxLines) return f;
    const lines = f.split('\n');
    return lines.length > maxLines ? `${lines.slice(0, maxLines).join('\n')}\n  …` : f;
  }, [text, pretty, maxLines]);
  const tokens = useMemo(() => jsonTokens(formatted), [formatted]);
  if (!text) return <div className={`font-mono text-[11px] text-slate-400 ${className}`}>{placeholder ?? 'No body yet.'}</div>;
  return (
    <pre aria-label={ariaLabel} className={`font-mono text-[11px] leading-[1.55] whitespace-pre-wrap break-all ${className}`}>
      {tokens.map((t, i) => (
        <span key={i} className={JSON_CLS[t.kind]}>
          {t.text}
        </span>
      ))}
    </pre>
  );
};

export const fieldCls =
  'w-full h-9 px-3 border border-[#D4DFEC] rounded-lg text-[13px] bg-white text-[#111B37] focus:outline-none focus:border-blue-500 focus:ring-2 focus:ring-blue-100';
export const labelCls = 'block text-[12px] font-semibold text-[#334568] mb-1';

export interface IconMenuItem {
  key: string;
  label: string;
  icon?: React.ReactNode;
  onSelect: () => void;
  disabled?: boolean;
  hint?: string;
  danger?: boolean;
  /** Draw a separator above this item. */
  separator?: boolean;
}

/** A floating menu is attached to the portal, outside the trigger's DOM subtree. */
export function focusMenuItem(menu: HTMLDivElement, key: 'ArrowUp' | 'ArrowDown') {
  const nodes = Array.from(menu.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not([disabled])'));
  if (!nodes.length) return;
  const index = nodes.indexOf(menu.ownerDocument.activeElement as HTMLButtonElement);
  const next = key === 'ArrowDown' ? (index + 1) % nodes.length : index <= 0 ? nodes.length - 1 : index - 1;
  nodes[next].focus();
}

/** Icon-only "⋮" menu. Keyboard: Enter/Space opens, arrows move, Escape closes and refocuses the button. */
export const IconMenu: React.FC<{ label: string; icon: React.ReactNode; items: IconMenuItem[]; className?: string; align?: 'left' | 'right'; floating?: boolean }> = ({
  label,
  icon,
  items,
  className = '',
  align = 'right',
  floating = false,
}) => {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const menuId = useId();
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onPointer = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node) && !menuRef.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        event.preventDefault();
        setOpen(false);
        buttonRef.current?.focus();
      }
    };
    document.addEventListener('mousedown', onPointer);
    document.addEventListener('keydown', onKey, true);
    // A fixed-height widget clips its descendants. Only callers in such a
    // surface opt into rendering the menu outside the cell.
    const place = () => {
      const anchor = buttonRef.current?.getBoundingClientRect();
      const menu = menuRef.current;
      if (!anchor || !menu) return;
      const { left, upwards, maxHeight } = placeMenu(anchor, menu.offsetWidth, document.documentElement.clientWidth, window.innerHeight, align);
      Object.assign(menu.style, {
        left: anchor.left + left + 'px',
        top: upwards ? 'auto' : anchor.bottom + 6 + 'px',
        bottom: upwards ? window.innerHeight - anchor.top + 6 + 'px' : 'auto',
        maxHeight: maxHeight + 'px',
        visibility: 'visible',
      });
    };
    if (floating) {
      place();
      window.addEventListener('resize', place);
      window.addEventListener('scroll', place, true);
    }
    menuRef.current?.querySelector<HTMLButtonElement>('[role="menuitem"]:not([disabled])')?.focus({ preventScroll: floating });
    return () => {
      if (floating) {
        window.removeEventListener('resize', place);
        window.removeEventListener('scroll', place, true);
      }
      document.removeEventListener('mousedown', onPointer);
      document.removeEventListener('keydown', onKey, true);
    };
  }, [open, align, floating]);

  const moveFocus = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp' && event.key !== 'Tab') return;
    if (event.key === 'Tab') {
      if (floating) buttonRef.current?.focus({ preventScroll: true });
      setOpen(false);
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    focusMenuItem(event.currentTarget, event.key);
  };

  const mountMenu = (content: React.ReactElement) => floating
    ? createPortal(content, document.fullscreenElement || document.body)
    : content;

  return (
    <div className={`relative ${className}`} ref={rootRef} onClick={(e) => e.stopPropagation()} onKeyDown={(e) => open && e.stopPropagation()}>
      <button
        ref={buttonRef}
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        aria-label={label}
        title={label}
        onClick={() => setOpen((v) => !v)}
        className="inline-flex items-center justify-center w-7 h-7 rounded-md text-[#657794] hover:bg-[#F1F5FA] hover:text-[#111B37] focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
      >
        {icon}
      </button>
      {open && mountMenu(
        <div
          ref={menuRef}
          id={menuId}
          role="menu"
          aria-label={label}
          onKeyDown={moveFocus}
          className={`${floating
            ? 'fixed invisible w-[min(92vw,220px)] overflow-auto z-[65]'
            : `absolute ${align === 'right' ? 'right-0' : 'left-0'} top-full mt-1 min-w-[210px] z-40`
          } rounded-xl bg-white border border-[#D4DFEC] shadow-xl py-1.5`}
        >
          {items.map((item) => (
            <React.Fragment key={item.key}>
              {item.separator && <div className="my-1 border-t border-slate-100" role="separator" />}
              <button
                type="button"
                role="menuitem"
                disabled={item.disabled}
                title={item.hint}
                onClick={() => {
                  setOpen(false);
                  // The menu item unmounts. Give the next dialog a stable focus return target.
                  buttonRef.current?.focus({ preventScroll: true });
                  item.onSelect();
                }}
                className={`w-full text-left px-3 py-1.5 flex items-center gap-2.5 text-[12px] outline-none disabled:opacity-45 disabled:cursor-not-allowed focus-visible:bg-[#F1F5FA] ${
                  item.danger ? 'text-[#DB2028] hover:bg-[#FFF5F5]' : 'text-[#334568] hover:bg-[#F8FAFC]'
                }`}
              >
                {item.icon && (
                  <span className="w-4 h-4 flex items-center justify-center shrink-0" aria-hidden="true">
                    {item.icon}
                  </span>
                )}
                <span>{item.label}</span>
              </button>
            </React.Fragment>
          ))}
        </div>
      )}
    </div>
  );
};
