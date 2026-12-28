import { ModelResources } from './ModelResources';
import { ModelConnections } from './ModelConnections';
import { FunctionReference } from './FunctionReference';
import { InspectAction } from '../../features/dataSources/InspectAction';
import { TableFrame } from '../../components/common/DataTable';
// Model detail, field quality, snapshot history and configured links.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Archive, AlertTriangle, ArrowLeft, ChevronDown, ChevronRight, Clock, Copy, CopyPlus, Download, Pause, Pencil, Play, Radio, RefreshCw, Send, Trash2 } from 'lucide-react';
import { Button } from '../../components/common/Button';
import { errorText, getModel, getSnapshots } from './api';
import { useCatalogSync } from '../../lib/catalogSync';
import { strictHealth } from './strictHealth';
import { serverNowMs } from '../../lib/liveStream';
import { useCatalog, useModelBody, useModelQuality } from './hooks';
import { downloadText, formatJsonText, nodeAt, nodeText, safeFileName, tryParse } from './json';
import { missingLabel, signalRef, signalTooltip } from './rules';
import { errorsByUid, flatten, fromApi } from './spec';
import type { FieldNode, FieldQualityRow, ModelDetail, ModelListItem, Snapshot } from './types';
import { isContainer } from './types';
import { RuleText } from './wizard/RuleEditor';
import { Banner, CopyButton, countLabel, JsonBlock, QualityChip, QualityDot, Skeleton, StateChip, sampleLabel, timeAgo, useNow } from './ui';

interface Props {
  modelId: string;
  /** List row, shown while the detail loads. */
  summary: ModelListItem | null;
  refreshToken: number;
  busy: boolean;
  onBack: () => void;
  onEdit?: () => void;
  onDuplicate?: (m: ModelListItem) => void;
  onDuplicateToMachines?: (m: ModelListItem) => void;
  onToggleRunning?: (m: ModelListItem) => void;
  onArchive?: (m: ModelListItem) => void;
  onDelete?: (m: ModelListItem) => void;
}

export const ModelView: React.FC<Props> = ({ modelId, summary, refreshToken, busy, onBack, onEdit, onDuplicate, onDuplicateToMachines, onToggleRunning, onArchive, onDelete }) => {
  const [detail, setDetail] = useState<ModelDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [fieldsOpen, setFieldsOpen] = useState(false);
  const [pretty, setPretty] = useState(true);
  const [snapshots, setSnapshots] = useState<Snapshot[]>([]);
  const [snapError, setSnapError] = useState<string | null>(null);
  const [openSnap, setOpenSnap] = useState<string | null>(null);
  const { index } = useCatalog();
  const now = useNow(1000);

  const requestId = useRef(0);
  const load = useCallback(async () => {
    const request = ++requestId.current;
    try {
      const updated = await getModel(modelId);
      if (request !== requestId.current) return;
      setDetail(updated);
      setError(null);
    } catch (err) {
      if (request === requestId.current) setError(errorText(err, 'Could not load the model.'));
    }
  }, [modelId]);
  useEffect(() => {
    void load();
    return () => { requestId.current += 1; };
  }, [load, refreshToken]);
  // The live body can recover independently of the editor's reference diagnostics.
  useCatalogSync(['resources', 'signals', 'data_models'], () => void load());

  const info: ModelListItem | null = detail || summary;
  const running = info?.state === 'RUNNING';
  const live = useModelBody(modelId, { enabled: Boolean(info), initial: detail?.latest?.body ?? summary?.latest_body ?? null, pollMs: Math.max(1000, info?.sample_ms || 1000) });
  const body = live.body ?? detail?.latest?.body ?? null;
  const errors = live.sampledAt ? live.errors : detail?.latest?.errors || [];
  const q = useModelQuality(modelId, { enabled: Boolean(info), initial: detail?.latest ?? null, pollMs: 5000 });
  const qualityByUid = useMemo(() => {
    const out = new Map<string, FieldQualityRow>();
    q.fields.forEach((f) => f.nodeId && out.set(f.nodeId, f));
    return out;
  }, [q.fields]);

  const loadSnapshots = useCallback(async () => {
    try {
      setSnapshots(await getSnapshots(modelId, 20));
      setSnapError(null);
    } catch (err) {
      setSnapError(errorText(err, 'Could not load recent snapshots.'));
    }
  }, [modelId]);
  useEffect(() => {
    void loadSnapshots();
    if (!running) return;
    const t = window.setInterval(() => void loadSnapshots(), Math.max(5000, info?.sample_ms || 0));
    return () => window.clearInterval(t);
  }, [loadSnapshots, running, info?.sample_ms, refreshToken]);

  // The newest pushed body joins "Recent snapshots" at once: the periodic reload alone lags a full
  // sample interval behind "Live body", so the two panes looked out of step.
  const lastMergedAt = useRef<string | null>(null);
  useEffect(() => {
    const sampledAt = live.sampledAt;
    const body = live.body;
    if (!running || live.pushes === 0 || !sampledAt || body === null) return;
    if (lastMergedAt.current === sampledAt) return;
    lastMergedAt.current = sampledAt;
    setSnapshots((prev) =>
      prev.some((s) => s.sampledAt === sampledAt)
        ? prev
        : [{ id: sampledAt, sampledAt, body, errorCount: live.errors.length }, ...prev].slice(0, 20),
    );
  }, [running, live.pushes, live.sampledAt, live.body, live.errors]);

  const root = useMemo(() => (detail ? fromApi(detail.spec) : null), [detail]);
  const parsed = useMemo(() => tryParse(body), [body]);
  // For strict models the evaluated body is authoritative. Field diagnostics
  // poll independently and may still describe the previous evaluation.
  const evaluation = detail?.spec.strict ? strictHealth(parsed, serverNowMs(), detail.spec.strict.factories.length) : null;
  const healthy = evaluation ? evaluation.valid : q.quality?.status === 'good';
  const issueMap = useMemo(() => (root ? errorsByUid(root, [...(detail?.issues || []), ...errors]) : new Map()), [root, detail, errors]);
  const rows = useMemo(() => (root ? flatten(root) : []), [root]);

  const displayBody = body ? formatJsonText(body, pretty) : null;

  if (error && !info) {
    return (
      <div className="space-y-4">
        <Button variant="ghost" size="sm" icon={<ArrowLeft className="w-3.5 h-3.5" />} onClick={onBack}>
          Data models
        </Button>
        <Banner
          tone="error"
          action={
            <div className="flex gap-2">
              <Button size="sm" variant="outline" onClick={() => void load()}>
                Retry
              </Button>
              <Button size="sm" variant="primary" onClick={onBack}>
                Back to catalog
              </Button>
            </div>
          }
        >
          {error}
        </Banner>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start gap-3">
        <Button variant="ghost" size="sm" icon={<ArrowLeft className="w-3.5 h-3.5" />} onClick={onBack}>
          Data models
        </Button>
        <div className="min-w-0 basis-full sm:flex-1">
          {info ? (
            <>
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="fx-page-title [overflow-wrap:anywhere]">{info.name}</h1>
                <StateChip state={info.state} size="md" />
                {running && (evaluation ? (
                  <span className={`rounded-md border px-2 py-1 text-xs font-semibold ${evaluation.valid
                    ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
                    : 'border-amber-200 bg-amber-50 text-amber-900'}`}>
                    {evaluation.text}
                  </span>
                ) : <QualityChip quality={q.quality} />)}
              </div>
              {info.description && <details className="my-1 text-[13px] text-[#657794] [overflow-wrap:anywhere]">
                <summary className="cursor-pointer font-semibold hover:underline">Description</summary>
                <p>{info.description}</p>
              </details>}
              <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-[12px] text-[#334568]">
                <span className="inline-flex items-center gap-1">
                  <Clock className="w-3.5 h-3.5 text-slate-400" /> every {sampleLabel(info.sample_ms)}
                </span>
                <span>{info.field_count} {info.field_count === 1 ? 'field' : 'fields'}</span>
                <span>{info.ref_count} {info.ref_count === 1 ? 'reference' : 'references'}</span>
                {info.machines.length > 0 && <ModelResources key={modelId} names={info.machines} />}
              </div>
            </>
          ) : (
            <div className="space-y-2">
              <Skeleton className="h-6 w-64" />
              <Skeleton className="h-3 w-40" />
            </div>
          )}
        </div>
        {info && (
          <div className="flex flex-wrap items-center gap-2">
            {onToggleRunning && <Button variant="outline" size="sm" icon={running ? <Pause className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />} disabled={busy} onClick={() => onToggleRunning?.(info)}>
              {running ? 'Pause' : 'Resume'}
            </Button>}
            {onDuplicate && <Button variant="outline" size="sm" icon={<Copy className="w-3.5 h-3.5" />} onClick={() => onDuplicate?.(info)}>
              Duplicate…
            </Button>}
            {onDuplicateToMachines && <Button variant="outline" size="sm" icon={<CopyPlus className="w-3.5 h-3.5" />} onClick={() => onDuplicateToMachines?.(info)}>
              Duplicate to resources…
            </Button>}
            {onArchive && !running && <Button size="sm" variant="outline" icon={<Archive size={14} />} disabled={busy}
              onClick={() => onArchive(info)}>Archive…</Button>}
            {onDelete && <Button variant="danger" size="sm" icon={<Trash2 className="w-3.5 h-3.5" />} onClick={() => onDelete(info)}>
              Delete
            </Button>}
            {onEdit && <Button variant="primary" size="sm" icon={<Pencil className="w-3.5 h-3.5" />} onClick={onEdit}>
              Edit
            </Button>}
          </div>
        )}
      </div>

      {error && info && <Banner tone="warning">{error}</Banner>}
      {!(evaluation && running) && (detail?.issues || []).some((i) => i.severity !== 'warning' || i.code === 'MISSING_REF') && (
        <Banner tone="warning">
          Some inputs are unavailable. Check the source status and sharing rules before changing the model.
        </Banner>
      )}
      {running && !evaluation && q.quality && q.quality.pausedSources.length > 0 && (
        <Banner tone="warning">
          Source connection paused: <strong>{q.quality.pausedSources.join(', ')}</strong>. Current values from these connections are unavailable.
        </Banner>
      )}
      {running && !evaluation && q.quality && !q.quality.pausedSources.length && q.quality.staleSources.length > 0 && (
        <Banner tone="warning">
          No fresh data from <strong>{q.quality.staleSources.join(', ')}</strong>. Current values from these connections are unavailable.
        </Banner>
      )}

      <div className="grid grid-cols-1 xl:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)] gap-4">
        <section aria-label="Live body" className="bg-white border border-[#CBD5E1] rounded-xl p-4 flex flex-col min-w-0 min-h-[360px]">
          <div className="flex flex-wrap items-center gap-2 mb-2">
            <h2 className="text-[14px] font-bold text-[#111B37] mr-auto inline-flex items-center gap-2">
              Live body
              {running && live.stream === 'open' && healthy && (
                <span className="inline-flex items-center gap-1 text-[12px] font-semibold text-emerald-700">
                  <span className="w-1.5 h-1.5 rounded-full bg-[#0DBA67] animate-pulse" /> live
                </span>
              )}
              {running && !healthy && (evaluation || q.quality) && (
                <span className="inline-flex items-center gap-1 text-[12px] font-semibold text-amber-800" title="Some sources are paused, stale or missing; see the Fields table.">
                  <span className="w-1.5 h-1.5 rounded-full bg-amber-400" /> {evaluation ? 'summary unavailable' : 'sampling, sources degraded'}
                </span>
              )}
            </h2>
            <div role="group" aria-label="Format" className="inline-flex rounded-md border border-[#D4DFEC] overflow-hidden text-[12px] font-semibold">
              <button type="button" aria-pressed={pretty} onClick={() => setPretty(true)} className={`px-2 h-7 ${pretty ? 'bg-[#111B37] text-white' : 'bg-white text-[#334568]'}`}>
                Pretty
              </button>
              <button type="button" aria-pressed={!pretty} onClick={() => setPretty(false)} className={`px-2 h-7 ${!pretty ? 'bg-[#111B37] text-white' : 'bg-white text-[#334568]'}`}>
                Compact
              </button>
            </div>
            <CopyButton text={displayBody} />
            <button
              type="button"
              disabled={!body}
              onClick={() => body && downloadText(`${safeFileName(info?.name || 'data-model')}.json`, formatJsonText(body, pretty))}
              className="inline-flex items-center gap-1 h-7 px-2 rounded-md text-[12px] font-semibold border border-[#D4DFEC] bg-white text-[#334568] hover:bg-[#F1F5FA] disabled:opacity-40"
            >
              <Download className="w-3 h-3" /> .json
            </button>
          </div>
          <p className="text-[12px] text-fx-muted mb-2" aria-live="polite">
            {running ? `Sampled ${timeAgo(live.sampledAt ?? info?.last_sampled_at ?? snapshots[0]?.sampledAt, now)}` : 'Paused: no new body is produced. The last body is shown.'}
            {live.error && <span className="text-red-700"> · {live.error}</span>}
          </p>
          <div className="flex-1 overflow-auto rounded-lg border border-slate-200 bg-[#FBFCFE] p-3 max-h-[60vh]">
            {live.loading && !body ? (
              <div className="space-y-2">
                {Array.from({ length: 8 }).map((_, i) => (
                  <Skeleton key={i} className={`h-3 ${i % 2 ? 'w-1/2' : 'w-2/3'}`} />
                ))}
              </div>
            ) : (
              <JsonBlock text={body} pretty={pretty} ariaLabel="Live body" placeholder={running ? 'Waiting for the first sample…' : 'No model output yet.'} />
            )}
          </div>
          {errors.length > 0 && (
            <div className="mt-2 rounded-lg border border-red-200 bg-red-50 px-2.5 py-2 space-y-1 max-h-32 overflow-y-auto">
              {errors.map((e, i) => (
                <p key={i} className="flex items-start gap-1.5 text-[12px] text-red-800">
                  <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-px" />
                  <span>
                    {e.path && <span className="font-mono font-semibold">{e.path} </span>}
                    {e.message}
                  </span>
                </p>
              ))}
            </div>
          )}
        </section>

        <section aria-label="Recent snapshots" className="bg-white border border-[#CBD5E1] rounded-xl p-4 flex flex-col min-w-0 min-h-[360px]">
          <div className="flex items-center gap-2 mb-2">
            <h2 className="text-[14px] font-bold text-[#111B37] mr-auto">Recent snapshots</h2>
            <button type="button" onClick={() => void loadSnapshots()} className="p-1 rounded text-slate-500 hover:bg-slate-100" aria-label="Reload snapshots" title="Reload">
              <RefreshCw className="w-3.5 h-3.5" />
            </button>
          </div>
          {snapError && <p className="text-[13px] text-red-700 mb-2">{snapError}</p>}
          <ul className="flex-1 overflow-y-auto divide-y divide-slate-100 border border-slate-100 rounded-lg max-h-[60vh]">
            {!snapError && snapshots.length === 0 && <li className="px-3 py-6 text-center text-[12px] text-[#657794]">{running ? 'No snapshot yet.' : 'No snapshots.'}</li>}
            {snapshots.map((s, i) => {
              const key = `${s.id}-${i}`;
              const open = openSnap === key;
              return (
                <li key={key}>
                  <button type="button" aria-expanded={open} onClick={() => setOpenSnap(open ? null : key)} className="w-full flex flex-wrap items-center gap-2 px-3 py-1.5 text-left hover:bg-[#F8FAFC]">
                    {open ? <ChevronDown className="w-3.5 h-3.5 text-slate-400" /> : <ChevronRight className="w-3.5 h-3.5 text-slate-400" />}
                    <span className="tabular-nums text-[12px] text-[#111B37]">{s.sampledAt ? new Date(s.sampledAt).toLocaleTimeString(undefined, { hour12: false }) : '—'}</span>
                    <span className="text-[12px] text-fx-muted">{timeAgo(s.sampledAt, now)}</span>
                    {s.errorCount > 0 && <span className="ml-auto text-[12px] font-semibold text-red-700">{countLabel(s.errorCount, 'error')}</span>}
                    {!open && !s.errorCount && <span className="ml-auto font-mono text-[12px] text-fx-muted truncate max-w-[55%]">{formatJsonText(s.body, false).slice(0, 80)}</span>}
                  </button>
                  {open && (
                    <div className="px-3 pb-2">
                      <div className="flex justify-end mb-1">
                        <CopyButton text={formatJsonText(s.body, true)} />
                      </div>
                      <JsonBlock text={s.body} pretty className="bg-[#FBFCFE] border border-slate-200 rounded-lg p-2 max-h-72 overflow-auto" />
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      </div>

      <section aria-label="Fields" className="overflow-hidden rounded-xl border border-fx-border bg-white">
        <div className="flex items-center">
          <h2 className="min-w-0 flex-1">
            <button type="button" aria-expanded={fieldsOpen} aria-controls="model-fields"
              onClick={() => setFieldsOpen(open => !open)}
              className="flex w-full flex-wrap items-center gap-2 px-4 py-3 text-left hover:bg-fx-surface focus-visible:outline focus-visible:-outline-offset-2 focus-visible:outline-fx-ink">
              {fieldsOpen ? <ChevronDown size={16} aria-hidden="true" /> : <ChevronRight size={16} aria-hidden="true" />}
              <span className="text-[14px] font-bold text-fx-ink">Fields</span>
              <span className="text-[12px] text-fx-muted">{info?.field_count ?? (error ? 'Unavailable' : 'Loading…')}</span>
              {issueMap.size > 0 && <span className="text-[12px] font-semibold text-amber-800">
                {issueMap.size} with issues
              </span>}
              <span className="ml-auto text-[12px] text-fx-muted">{fieldsOpen ? 'Hide' : 'Show'} mappings and rules</span>
            </button>
          </h2>
          {fieldsOpen && <div className="px-3"><FunctionReference /></div>}
        </div>
        <div id="model-fields" hidden={!fieldsOpen} className="border-t border-slate-100">
          {fieldsOpen && (
            <TableFrame label="Model fields" minWidth={720}>
                <thead className="bg-[#F8FAFC] text-[12px] uppercase tracking-wide text-fx-muted">
                  <tr>
                    <th scope="col" className="text-left font-bold px-4 py-2">Key path</th>
                    <th scope="col" className="text-left font-bold px-2 py-2">Type</th>
                    <th scope="col" className="text-left font-bold px-2 py-2">Mapping / Rule</th>
                    <th scope="col" className="text-left font-bold px-2 py-2">Current value</th>
                    <th scope="col" className="text-left font-bold px-2 py-2">Data</th>
                    <th scope="col" className="text-left font-bold px-4 py-2">Error</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {!root &&
                    Array.from({ length: 5 }).map((_, i) => (
                      <tr key={i}>
                        <td colSpan={6} className="px-4 py-2">
                          <Skeleton className="h-3 w-full" />
                        </td>
                      </tr>
                    ))}
                  {rows.map((r) => {
                    const n = r.node;
                    const errs = issueMap.get(n.uid) || [];
                    const container = isContainer(n);
                    const f = container ? null : (n as FieldNode);
                    const currentRef = f && f.mode === 'mapping' && f.signalId && !f.missing ? signalRef(index, f.signalId) : null;
                    const ref = f && f.mode === 'mapping' ? currentRef || (f.missing && f.refDisplay ? `Missing: ${missingLabel(f.refDisplay)}` : f.refDisplay) : '';
                    const value = container ? '' : nodeText(nodeAt(parsed, r.segments));
                    const fieldPath = r.segments.map(segment=>String(segment).replace(/~/g,'~0').replace(/\//g,'~1')).join('/');
                    const fq = container ? undefined : qualityByUid.get(n.uid);
                    return (
                      <tr key={n.uid} className={errs.length ? 'bg-red-50/40' : ''}>
                        <td className="px-4 py-1.5 font-mono text-[#111B37] whitespace-nowrap" style={{ paddingLeft: 16 + r.depth * 14 }}>
                          {r.path || '(root)'}
                        </td>
                        <td className="px-2 py-1.5 text-[#657794]">{container ? n.type : f!.valueType}</td>
                        <td className="px-2 py-1.5 max-w-[420px]">
                          {container ? (
                            <span className="text-fx-muted">{countLabel(n.children.length, 'item')}</span>
                          ) : f!.mode === 'mapping' ? (
                            <span
                              className={`font-mono text-[12px] ${f!.missing ? 'text-red-700' : 'text-[#1D4ED8]'}`}
                              title={f!.missing ? f!.missingReason || 'The mapped data point was deleted or disabled.' : f!.signalId && index.sigById.has(f!.signalId) ? signalTooltip(index, f!.signalId) : f!.refTooltip}
                            >
                              {ref || '—'}
                            </span>
                          ) : (
                            <RuleText text={f!.exprText} index={index} />
                          )}
                        </td>
                        <td className="px-2 py-1.5 tabular-nums text-[13px] text-[#334568] max-w-[260px] truncate" title={value}>
                          {value || (container ? '' : '—')}
                        </td>
                        <td className="px-2 py-1.5">{!container && <InspectAction modelId={modelId} path={fieldPath} revision={detail?.version}/>} {fq && running ? <QualityDot quality={fq.quality} reason={fq.reason} /> : null}</td>
                        <td className="px-4 py-1.5 text-[12px] text-red-700">{errs.map((e: { message: string }) => e.message).join(' · ')}</td>
                      </tr>
                    );
                  })}
                </tbody>
            </TableFrame>
          )}
        </div>
      </section>

      {detail && <ModelConnections modelId={modelId} revision={detail.version} />}
    </div>
  );
};
