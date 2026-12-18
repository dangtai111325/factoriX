/**
 * Missing-binding diagnostics banner for dashboard view and Studio.
 *
 * Lists every unresolved binding with its origin / source ID / lifecycle and offers explicit
 * old → new replacement candidates when an active signal key or model field path still exists.
 * Selecting a candidate only changes the draft binding; it never rebinds automatically and never
 * touches the published revision until the editor publishes.
 */
import React, { useMemo } from 'react';
import { AlertTriangle, ArrowRight } from 'lucide-react';
import { sourceKey } from '../document';
import { diagnoseBindings, sourceErrorDetail, type BindingDiagnostic, type RebindCandidate } from '../diagnostics';
import { useRuntime, useRuntimeVersion } from '../runtime/RuntimeProvider';
import type { SourceItem, SourceRef } from '../types';

export interface MissingBindingsBannerProps {
  catalogItems: SourceItem[];
  /** Studio only: explicitly approve a candidate into the draft (never auto-applies). */
  onApprove?: (diagnostic: BindingDiagnostic, candidate: RebindCandidate) => void;
  /** Hide the candidate list even when available (view mode). */
  readOnly?: boolean;
  className?: string;
}

export const MissingBindingsBanner: React.FC<MissingBindingsBannerProps> = ({ catalogItems, onApprove, readOnly, className = '' }) => {
  const { store, variables } = useRuntime();
  const version = useRuntimeVersion();
  const sources = useMemo(() => {
    const doc = store.getDocument();
    if (!doc) return [] as SourceRef[];
    const seen = new Map<string, SourceRef>();
    for (const w of doc.widgets) for (const b of w.bindings) if (b.source.kind !== 'role') seen.set(sourceKey(b.source), b.source);
    for (const o of doc.objects || []) for (const b of o.bindings || []) if (b.source.kind !== 'role') seen.set(sourceKey(b.source), b.source);
    return Array.from(seen.values());
  }, [store, version]);
  const diagnostics = useMemo(() => {
    const entries = sources.map((source) => ({ source, resolved: store.getResolved(source) }));
    return diagnoseBindings(entries, catalogItems).filter((d) => d.status === 'missing' || d.status === 'error');
    // version captures resolution changes; variables are part of resolution inputs.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sources, catalogItems, version, variables]);

  if (!diagnostics.length) return null;
  return (
    <div
      role="alert"
      className={`rounded-lg border border-amber-200 bg-amber-50/90 px-3 py-2 text-[12px] text-amber-950 ${className}`}
    >
      <div className="flex items-center gap-1.5 font-semibold">
        <AlertTriangle className="w-3.5 h-3.5 shrink-0 text-amber-700" aria-hidden="true" />
        {diagnostics.length} missing data binding{diagnostics.length === 1 ? '' : 's'}
        <span className="font-normal text-amber-800/80">
          {readOnly ? '· published dashboard is unchanged' : '· apply a candidate to the draft only; published revision stays unchanged until Publish'}
        </span>
      </div>
      <ul className="mt-1.5 space-y-1.5">
        {diagnostics.slice(0, 12).map((d) => {
          const detail = sourceErrorDetail({
            code: d.code,
            message: d.message,
            source_kind: d.sourceKind,
            source_id: d.sourceId,
            origin_kind: d.originKind,
            origin_installation_id: d.originInstallationId,
            origin_label: d.originLabel,
            link_status: d.linkStatus,
            effective_mode: d.effectiveMode,
            lifecycle_status: d.lifecycleStatus,
            resource_id: d.resourceId,
          });
          return (
            <li key={d.bindingKey} className="rounded-md border border-amber-200/80 bg-white/70 px-2 py-1.5">
              <div className="font-semibold truncate" title={d.sourceLabel}>
                {d.sourceLabel}
              </div>
              <div className="text-[11px] text-amber-900">
                {d.message} <span className="opacity-70">({d.code})</span>
              </div>
              {detail.length > 0 && (
                <div className="mt-0.5 flex flex-wrap gap-x-2 gap-y-0.5 text-[10px] text-amber-900/80">
                  {detail.map((line) => (
                    <span key={line}>{line}</span>
                  ))}
                </div>
              )}
              {d.hint && <div className="mt-0.5 text-[10px] text-amber-900/80">{d.hint}</div>}
              {d.candidates.length > 0 && !readOnly && onApprove && (
                <div className="mt-1 flex flex-wrap items-center gap-1.5">
                  <span className="text-[10px] font-semibold uppercase tracking-wide text-amber-900/70">Candidates:</span>
                  {d.candidates.map((c) => (
                    <button
                      key={c.token}
                      type="button"
                      onClick={() => onApprove(d, c)}
                      className="inline-flex items-center gap-1 h-6 px-2 rounded-md border border-amber-300 bg-white text-[11px] font-semibold text-amber-950 hover:bg-amber-100"
                      title={`${c.label}${c.resourceId ? ` · resource ${c.resourceId}` : ''}${c.unit ? ` · ${c.unit}` : ''}${c.readOnly ? ' · read-only Edge mirror' : ''}`}
                    >
                      <ArrowRight className="w-3 h-3" aria-hidden="true" />
                      {c.label}
                      {c.unit ? <span className="font-normal opacity-70">({c.unit})</span> : null}
                      {c.readOnly && <span className="text-[9px] font-bold uppercase text-indigo-700">Edge</span>}
                    </button>
                  ))}
                </div>
              )}
              {d.candidates.length === 0 && !readOnly && (
                <div className="mt-0.5 text-[10px] text-amber-900/80">
                  No matching active source was found automatically. Choose a replacement source in Studio.
                </div>
              )}
            </li>
          );
        })}
        {diagnostics.length > 12 && <li className="text-[11px] text-amber-900/80">+{diagnostics.length - 12} more missing bindings</li>}
      </ul>
    </div>
  );
};
