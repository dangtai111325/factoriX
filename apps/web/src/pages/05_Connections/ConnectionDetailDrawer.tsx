import React, { useCallback, useEffect, useId, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { X, Play, Pause, PlusCircle, Activity, Edit2, Trash2, Loader2, AlertCircle } from 'lucide-react';
import { collectorSiteLabel } from './collectorName';
import { AcquisitionJob, ConnectionItem, SignalItem, ResourceNode } from '../../types';
import { StatusBadge } from '../../components/common/StatusBadge';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { CommissionResult } from '../../lib/commissioning';
import { formatTimestamp, formatCurrentSignalValue, timeAgo } from '../../lib/format';
import { ConnectionStatusCell } from './connectionStatus';
import { JobFields } from './JobFields';
import { TestResultPanel } from './TestResultPanel';
import { PROTOCOL_LABEL } from '../../lib/protocols';
import { api, ApiError } from '../../api/client';
import { translateApiError } from '../../utils/apiErrors';

interface ConnectionDetailDrawerProps {
  connection: ConnectionItem;
  signals: SignalItem[];
  lastRead?: string;
  resources: ResourceNode[];
  edgeName?: string;
  testing?: boolean;
  testResult?: CommissionResult | null;
  onClose: () => void;
  onTest: (id: string) => void;
  onPauseResume: (conn: ConnectionItem) => void;
  /** True while a pause / resume request runs. */
  pauseBusy?: boolean;
  canConfigure: boolean;
  canOperate: boolean;
  onEdit: (conn: ConnectionItem) => void;
  /** Called after a Job action so the connections list can refresh. */
  onJobsChanged?: () => void;
}

type JobAction = 'pause' | 'resume' | 'delete';

export const ConnectionDetailDrawer: React.FC<ConnectionDetailDrawerProps> = ({
  connection,
  signals: connSignals,
  lastRead,
  resources,
  edgeName,
  testing,
  testResult,
  onClose,
  onTest,
  onPauseResume,
  pauseBusy = false,
  canConfigure,
  canOperate,
  onEdit,
  onJobsChanged,
}) => {
  const navigate = useNavigate();
  const titleId = useId();
  const [activeTab, setActiveTab] = useState<'overview' | 'signals' | 'addresses' | 'jobs'>('overview');
  const [jobs, setJobs] = useState<AcquisitionJob[]>([]);
  const [jobsLoading, setJobsLoading] = useState(true);
  const [jobsError, setJobsError] = useState<string | null>(null);
  const [jobNotice, setJobNotice] = useState<string | null>(null);
  const [jobPending, setJobPending] = useState<Record<string, JobAction>>({});
  const [deletingJob, setDeletingJob] = useState<AcquisitionJob | null>(null);
  const [deleteJobError, setDeleteJobError] = useState<string | null>(null);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !deletingJob) onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose, deletingJob]);

  const loadJobs = useCallback(async () => {
    const result = await api<{ items?: AcquisitionJob[] }>(`/api/v1/connections/${encodeURIComponent(connection.id)}/jobs`);
    setJobs(Array.isArray(result.items) ? result.items : []);
  }, [connection.id]);

  useEffect(() => {
    if (connection.readOnly) {
      setJobs([]);
      setJobsLoading(false);
      setJobsError(null);
      setJobNotice(null);
      return;
    }
    let cancelled = false;
    setJobsLoading(true);
    setJobsError(null);
    setJobNotice(null);
    api<{ items?: AcquisitionJob[] }>(`/api/v1/connections/${encodeURIComponent(connection.id)}/jobs`)
      .then((result) => {
        if (!cancelled) setJobs(Array.isArray(result.items) ? result.items : []);
      })
      .catch((error) => {
        if (!cancelled) setJobsError(`Could not load Jobs: ${translateApiError(error)}`);
      })
      .finally(() => {
        if (!cancelled) setJobsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [connection.id, connection.version, connection.readOnly]);

  const refreshJobs = async () => {
    try {
      await loadJobs();
    } catch (error) {
      setJobsError(`Could not reload Jobs: ${translateApiError(error)}`);
    }
  };

  const toggleJob = async (target: AcquisitionJob) => {
    const action: JobAction = target.enabled ? 'pause' : 'resume';
    setJobPending((prev) => ({ ...prev, [target.id]: action }));
    setJobsError(null);
    setJobNotice(null);
    try {
      const updated = await api<{ id?: string; version?: number }>(`/api/v1/jobs/${encodeURIComponent(target.id)}`, {
        method: 'PATCH',
        body: JSON.stringify({ version: target.version, enabled: !target.enabled }),
      });
      setJobs((prev) =>
        prev.map((job) =>
          job.id === target.id
            ? { ...job, enabled: !target.enabled, version: typeof updated?.version === 'number' ? updated.version : job.version + 1 }
            : job,
        ),
      );
      setJobNotice(
        action === 'pause'
          ? `Paused Job "${target.name}". Only this Job stops collecting; other Jobs keep running.`
          : `Resumed Job "${target.name}". It collects again on its next schedule.`,
      );
      onJobsChanged?.();
    } catch (error) {
      if (error instanceof ApiError && error.code === 'VERSION_CONFLICT') {
        setJobsError(`Could not ${action} Job "${target.name}": it changed elsewhere. The list was reloaded; try again.`);
      } else {
        setJobsError(`Could not ${action} Job "${target.name}": ${translateApiError(error)}`);
      }
      await refreshJobs();
    } finally {
      setJobPending((prev) => {
        const next = { ...prev };
        delete next[target.id];
        return next;
      });
    }
  };

  const handleDeleteJob = async () => {
    const target = deletingJob;
    if (!target) return;
    setJobPending((prev) => ({ ...prev, [target.id]: 'delete' }));
    setDeleteJobError(null);
    setJobsError(null);
    setJobNotice(null);
    try {
      await api(`/api/v1/jobs/${encodeURIComponent(target.id)}`, { method: 'DELETE' });
      setJobs((prev) => prev.filter((job) => job.id !== target.id));
      setDeletingJob(null);
      setJobNotice(`Deleted Job "${target.name}".`);
      onJobsChanged?.();
    } catch (error) {
      if (error instanceof ApiError && error.code === 'JOB_HAS_FIELDS') {
        const count = Number(target.field_count || 0);
        setDeleteJobError(
          `This Job still owns ${count} Field${count === 1 ? '' : 's'}. Remove its Fields before deleting the Job.`,
        );
      } else if (error instanceof ApiError && error.code === 'VERSION_CONFLICT') {
        setDeleteJobError('This Job changed elsewhere. Close this dialog and try again.');
        await refreshJobs();
      } else {
        setDeleteJobError(translateApiError(error));
      }
    } finally {
      setJobPending((prev) => {
        const next = { ...prev };
        delete next[target.id];
        return next;
      });
    }
  };

  const signalsByResource = new Map<string, SignalItem[]>();
  connSignals.forEach((sig) => {
    const list = signalsByResource.get(sig.resourceId) || [];
    list.push(sig);
    signalsByResource.set(sig.resourceId, list);
  });
  const resourceMap = new Map(resources.map((r) => [r.id, r]));
  const addresses = Array.from(new Set(connSignals.map((s) => s.bindingAddress).filter((a): a is string => Boolean(a)))).sort();
  const paused = connection.lifecycleStatus === 'PAUSED';
  const readOnly = Boolean(connection.readOnly);
  const enabledJobs = jobs.filter((job) => job.enabled).length;

  return (
    <>
      <aside
        role="dialog"
        aria-modal="false"
        aria-labelledby={titleId}
        style={{ top: 'var(--fx-topbar-height)' }}
        className="fixed bottom-0 right-0 w-full sm:w-[520px] max-w-full box-border overflow-x-hidden bg-white border-l border-[#E2E8F0] shadow-2xl z-20 flex flex-col animate-in slide-in-from-right duration-200"
      >
        <div className="p-4 border-b border-[#E2E8F0] bg-[#F8FAFC] flex items-start justify-between gap-2">
          <div className="min-w-0">
            <div className="flex items-center gap-2 mb-1">
              <span className="text-[10px] px-2 py-0.5 rounded bg-[#EFF6FF] text-[#134074] font-bold whitespace-nowrap">{PROTOCOL_LABEL[connection.protocol]}</span>
              <span className="text-[11px] font-mono text-[#64748B] truncate" title={connection.endpoint}>{connection.endpoint}</span>
            </div>
            <h2 id={titleId} className="text-lg font-bold text-[#0B2545] truncate">{connection.name}</h2>
            {readOnly && (
              <div className="flex flex-wrap items-center gap-1.5 mt-1 text-[10px]">
                <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-600 font-semibold">Read-only Edge mirror</span>
                {connection.originLabel && (
                  <span
                    className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-600 font-semibold"
                    title={connection.originInstallationId ? `Origin installation ${connection.originInstallationId}` : undefined}
                  >
                    Edge: {connection.originLabel}
                  </span>
                )}
                {connection.linkStatus && (
                  <span
                    className={`px-1.5 py-0.5 rounded font-semibold ${
                      connection.linkStatus === 'ONLINE'
                        ? 'bg-emerald-50 text-emerald-700'
                        : connection.linkStatus === 'OFFLINE'
                          ? 'bg-slate-100 text-slate-600'
                          : 'bg-amber-50 text-amber-700'
                    }`}
                  >
                    {connection.linkStatus}
                  </span>
                )}
              </div>
            )}
          </div>
          <button type="button" onClick={onClose} aria-label="Close details" className="p-1.5 rounded-lg text-[#64748B] hover:text-[#0B2545] hover:bg-[#E2E8F0] transition-colors shrink-0">
            <X className="w-5 h-5" />
          </button>
        </div>

        <div role="toolbar" aria-label="Connection actions" className="px-4 py-3 border-b border-[#E2E8F0] bg-[#F1F5F9] flex flex-wrap gap-2 [&>button]:flex-1 [&>button]:min-w-[96px] [&>button]:whitespace-nowrap">
          {readOnly ? (
            <>
              <span className="flex-1 min-w-[140px] text-[11px] text-[#64748B] self-center">
                Mutations are disabled. Collection and configuration are managed on the origin Edge installation.
              </span>
              {connection.mirrored && connection.edgeId && (
                <button
                  type="button"
                  onClick={() => navigate(`/edge/instances/${encodeURIComponent(connection.edgeId || '')}`)}
                  className="py-1.5 px-2 rounded-lg bg-white border border-[#CBD5E1] hover:border-[#134074] text-xs font-semibold text-[#134074] flex items-center justify-center gap-1.5 shadow-sm"
                >
                  <span>Open Origin Edge</span>
                </button>
              )}
            </>
          ) : (
            <>
              {canOperate && <>
              <button type="button" disabled={testing} onClick={() => onTest(connection.id)} className="py-1.5 px-2 rounded-lg bg-white border border-[#CBD5E1] hover:border-[#134074] text-xs font-semibold text-[#134074] flex items-center justify-center gap-1.5 shadow-sm disabled:opacity-50">
                <Activity className="w-3.5 h-3.5" />
                <span>{testing ? 'Testing…' : 'Test'}</span>
              </button>
              </>}
              {canConfigure && <>
              <button type="button" onClick={() => onEdit(connection)} className="py-1.5 px-2 rounded-lg bg-white border border-[#CBD5E1] hover:border-[#134074] text-xs font-semibold text-[#0B2545] flex items-center justify-center gap-1.5 shadow-sm">
                <Edit2 className="w-3.5 h-3.5" />
                <span>Edit</span>
              </button>
              </>}
              {canOperate && <>
              <button type="button" disabled={pauseBusy} onClick={() => onPauseResume(connection)} className="py-1.5 px-2 rounded-lg bg-white border border-[#CBD5E1] hover:border-[#134074] text-xs font-semibold text-[#0B2545] flex items-center justify-center gap-1.5 shadow-sm disabled:opacity-50">
                {paused ? <Play className="w-3.5 h-3.5" /> : <Pause className="w-3.5 h-3.5" />}
                <span>{pauseBusy ? (paused ? 'Resuming…' : 'Pausing…') : paused ? 'Resume' : 'Pause…'}</span>
              </button>
              </>}
              {canConfigure && <>
              <button type="button" onClick={() => navigate(`/collector/add-data?connectionId=${encodeURIComponent(connection.id)}`)} className="py-1.5 px-2 rounded-lg bg-[#EF1B24] hover:bg-[#D9141D] active:bg-[#C7111A] text-xs font-semibold text-white flex items-center justify-center gap-1.5 shadow-sm">
                <PlusCircle className="w-3.5 h-3.5" />
                <span>Add data</span>
              </button>
              </>}
            </>
          )}
        </div>

        <div role="tablist" className="flex border-b border-[#E2E8F0] px-4 bg-white text-xs font-semibold overflow-x-auto">
          {([
            { key: 'overview', label: 'Overview' },
            { key: 'signals', label: `Signals (${connSignals.length})` },
            { key: 'addresses', label: `Addresses (${addresses.length})` },
            { key: 'jobs', label: jobsLoading && jobs.length === 0 ? 'Jobs (…)' : `Jobs (${jobs.length})` },
          ] as const).map((tab) => (
            <button
              key={tab.key}
              type="button"
              role="tab"
              aria-selected={activeTab === tab.key}
              onClick={() => setActiveTab(tab.key)}
              className={`py-3 px-3 border-b-2 transition-all whitespace-nowrap ${activeTab === tab.key ? 'border-[#134074] text-[#0B2545] font-bold' : 'border-transparent text-[#64748B] hover:text-[#0B2545]'}`}
            >
              {tab.label}
            </button>
          ))}
        </div>

        <div className="flex-1 overflow-y-auto p-4 space-y-4">
          {(testing || testResult) && (
            <TestResultPanel running={testing} result={testResult || null} successLabel="The collector reached the endpoint" />
          )}

          {activeTab === 'overview' && (
            <div className="space-y-4">
              <div className="grid grid-cols-2 gap-3">
                <div className="p-3 rounded-xl border border-[#E2E8F0] bg-[#F8FAFC]">
                  <div className="text-[10px] font-bold uppercase text-[#64748B] mb-1">Status</div>
                  <ConnectionStatusCell conn={connection} />
                </div>
                <div className="p-3 rounded-xl border border-[#E2E8F0] bg-[#F8FAFC]">
                  <div className="text-[10px] font-bold uppercase text-[#64748B]">Samples (last 60 s)</div>
                  <div className="text-sm font-bold text-[#0B2545] mt-1 font-mono">{connection.messagesPerMin ?? 0}</div>
                </div>
              </div>
              <dl className="p-3 rounded-xl border border-[#E2E8F0] bg-white text-xs divide-y divide-[#F1F5F9]">
                {[
                  ['Endpoint', <span className="font-mono break-all">{connection.endpoint}</span>],
                  ['Collected by', readOnly ? `Edge collector · ${connection.originLabel || edgeName}` : `Built-in collector · ${collectorSiteLabel(edgeName)}`],
                  ...(readOnly
                    ? [
                        ['Origin installation', <span title={connection.originInstallationId || undefined}>{connection.originLabel || edgeName || '—'}</span>],
                        ['Link status', connection.linkStatus || '—'],
                        ['Origin Edge', connection.edgeId && connection.mirrored ? <button type="button" onClick={() => navigate(`/edge/instances/${encodeURIComponent(connection.edgeId || '')}`)} className="text-blue-600 font-semibold hover:underline">Open Origin Edge</button> : edgeName || '—'],
                      ]
                    : []),
                  ['Jobs', connection.readOnly ? 'Managed on Edge' : jobsLoading && jobs.length === 0 ? 'Loading…' : `${jobs.length} (${enabledJobs} enabled)`],
                  ['Lifecycle', connection.lifecycleStatus || '—'],
                  ['Health (server)', connection.effectiveHealth || connection.health || '—'],
                  ['Last signal read', lastRead ? `${formatTimestamp(lastRead)} (${timeAgo(lastRead)})` : '—'],
                  ['Last reported success', connection.lastSuccessAt ? `${formatTimestamp(connection.lastSuccessAt)} (${timeAgo(connection.lastSuccessAt)})` : '—'],
                  ['Last error', <span className={connection.lastError ? 'text-red-600 break-words' : ''}>{connection.lastError || '—'}</span>],
                ].map(([label, value]) => (
                  <div key={String(label)} className="flex items-start justify-between gap-3 py-1.5">
                    <dt className="text-[#64748B] shrink-0">{label}</dt>
                    <dd className="font-medium text-[#0B2545] text-right min-w-0">{value}</dd>
                  </div>
                ))}
              </dl>
            </div>
          )}

          {activeTab === 'signals' && (
            <div className="space-y-4">
              {connSignals.length === 0 ? (
                <div className="p-8 text-center border-2 border-dashed border-[#CBD5E1] rounded-xl text-xs text-[#94A3B8]">
                  {readOnly
                    ? 'No signals are attributed to this mirrored connection yet. Signal-to-connection catalog links appear after the Edge pushes an updated catalog snapshot/delta.'
                    : 'No signals bound to this connection yet. Click "Add data" above to collect signals.'}
                </div>
              ) : (
                Array.from(signalsByResource.entries()).map(([resId, sigList]) => {
                  const res = resourceMap.get(resId);
                  return (
                    <div key={resId} className="border border-[#E2E8F0] rounded-xl overflow-hidden shadow-sm">
                      <div className="bg-[#F8FAFC] px-3 py-2 border-b border-[#E2E8F0] flex items-center justify-between">
                        <div className="flex items-center gap-1.5 min-w-0">
                          <span className="text-[10px] font-mono uppercase px-1.5 py-0.5 rounded bg-[#E2E8F0] text-[#475569] font-bold">{res?.type || 'resource'}</span>
                          <span className="text-xs font-bold text-[#0B2545] truncate">{res?.name || resId}</span>
                        </div>
                        <span className="text-[11px] font-semibold text-[#64748B]">{sigList.length} signals</span>
                      </div>
                      <div className="p-2 divide-y divide-[#F1F5F9]">
                        {sigList.map((s) => (
                          <div key={s.id} className="py-2 px-1 flex items-center justify-between gap-2 text-xs">
                            <div className="min-w-0">
                              <div className="font-bold font-mono text-[#0B2545] truncate">{s.key}</div>
                              <div className="text-[10px] font-mono text-[#64748B] truncate" title={s.bindingAddress}>{s.bindingAddress || '—'}</div>
                            </div>
                            <div className="text-right shrink-0">
                              <div className="font-mono font-black text-[#0B2545]">
                                {formatCurrentSignalValue(s.value, s.quality)}
                                {s.unit && formatCurrentSignalValue(s.value, s.quality) !== '—' ? (
                                  <span className="font-normal text-[10px] text-[#64748B] ml-1">{s.unit}</span>
                                ) : null}
                              </div>
                              <StatusBadge status={s.quality || 'NO_DATA'} />
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          )}

          {activeTab === 'addresses' && (
            <div className="space-y-2">
              {addresses.length === 0 ? (
                <div className="p-8 text-center border-2 border-dashed border-[#CBD5E1] rounded-xl text-xs text-[#94A3B8]">No addresses configured yet.</div>
              ) : (
                addresses.map((address) => (
                  <div key={address} className="p-2.5 rounded-lg border border-[#E2E8F0] bg-[#F8FAFC] font-mono text-xs text-[#0B2545] break-all">
                    {address}
                  </div>
                ))
              )}
            </div>
          )}

          {activeTab === 'jobs' && (
            <div className="space-y-3">
              {paused && (
                <div role="status" className="p-2.5 rounded-lg bg-amber-50 border border-amber-200 text-[11px] text-amber-900">
                  The connection is paused. Resume the connection before its enabled Jobs can collect again.
                </div>
              )}
              {readOnly && (
                <div role="status" className="p-2.5 rounded-lg bg-[#F8FAFC] border border-[#E2E8F0] text-[11px] text-[#64748B]">
                  This connection is mirrored from an Edge installation; its Jobs are managed there and are read-only here.
                </div>
              )}
              {jobsError && (
                <div role="alert" className="p-2.5 rounded-lg bg-red-50 border border-red-200 text-[11px] text-red-700 flex items-start gap-2">
                  <AlertCircle className="w-3.5 h-3.5 mt-0.5 shrink-0" aria-hidden="true" />
                  <span className="break-words flex-1">{jobsError}</span>
                  <button type="button" aria-label="Dismiss Job error" onClick={() => setJobsError(null)} className="text-red-500 hover:text-red-700 shrink-0">
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
              )}
              {jobNotice && (
                <div role="status" className="p-2.5 rounded-lg bg-[#EFF6FF] border border-[#BFDBFE] text-[11px] text-[#134074] flex items-start gap-2">
                  <span className="flex-1">{jobNotice}</span>
                  <button type="button" aria-label="Dismiss Job notice" onClick={() => setJobNotice(null)} className="text-[#134074]/70 hover:text-[#134074] shrink-0">
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
              )}
              {!readOnly && jobs.length > 0 && (
                <p className="text-[11px] text-slate-600">
                  A field may remain configured after its binding ends. Binding counts describe configuration. Check Last read and signal quality to verify live acquisition.
                </p>
              )}
              {jobsLoading && jobs.length === 0 ? (
                <div role="status" className="p-6 text-center border-2 border-dashed border-[#CBD5E1] rounded-xl text-xs text-[#64748B] flex items-center justify-center gap-2">
                  <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                  <span>Loading Jobs…</span>
                </div>
              ) : jobs.length === 0 ? (
                !readOnly && (
                  <div className="p-8 text-center border-2 border-dashed border-[#CBD5E1] rounded-xl text-xs text-[#94A3B8]">
                    No Jobs on this connection yet.{canConfigure ? ' Add a Job in Add Data to choose its source and schedule.' : ''}
                  </div>
                )
              ) : (
                jobs.map((job) => {
                  const jobBusy = jobPending[job.id];
                  const modeLabel = job.mode === 'SUBSCRIBE' ? 'Subscription' : 'Polling';
                  const hasSqlSource = job.source_config_json?.kind === 'sql_query';
                  return (
                    <div key={job.id} className="p-3 rounded-xl border border-[#E2E8F0] bg-white space-y-2 shadow-sm">
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <div className="text-xs font-bold text-[#0B2545] break-words">{job.name}</div>
                          <div className="text-[10px] font-mono text-[#64748B] mt-0.5">
                            {modeLabel} · {job.interval_ms != null ? `${job.interval_ms} ms` : 'no interval'} · timeout {job.timeout_ms} ms
                          </div>
                        </div>
                        <span
                          className={`shrink-0 text-[10px] font-bold px-2 py-0.5 rounded ${
                            job.enabled ? 'bg-emerald-50 text-emerald-700' : 'bg-slate-100 text-[#475569]'
                          }`}
                        >
                          {job.enabled ? 'Enabled' : 'Paused'}
                        </span>
                      </div>
                      <JobFields job={job} connectionId={connection.id} />
                      {hasSqlSource && <p className="text-[11px] text-slate-600">SQL Snapshot query configured</p>}
                      {canConfigure && <div className="flex flex-wrap items-center gap-2 pt-0.5">
                        <button
                          type="button"
                          disabled={Boolean(jobBusy) || readOnly}
                          onClick={() => void toggleJob(job)}
                          aria-label={`${job.enabled ? 'Pause' : 'Resume'} Job ${job.name}`}
                          className="py-1.5 px-2 rounded-lg bg-white border border-[#CBD5E1] hover:border-[#134074] text-[11px] font-semibold text-[#0B2545] flex items-center gap-1.5 shadow-sm disabled:opacity-50"
                        >
                          {jobBusy === 'pause' || jobBusy === 'resume' ? (
                            <Loader2 className="w-3 h-3 animate-spin" aria-hidden="true" />
                          ) : job.enabled ? (
                            <Pause className="w-3 h-3" />
                          ) : (
                            <Play className="w-3 h-3" />
                          )}
                          <span>
                            {jobBusy === 'pause'
                              ? 'Pausing…'
                              : jobBusy === 'resume'
                                ? 'Resuming…'
                                : job.enabled
                                  ? 'Pause Job'
                                  : 'Resume Job'}
                          </span>
                        </button>
                        <button
                          type="button"
                          disabled={Boolean(jobBusy) || readOnly}
                          onClick={() => {
                            setJobsError(null);
                            setJobNotice(null);
                            setDeleteJobError(null);
                            setDeletingJob(job);
                          }}
                          aria-label={`Delete Job ${job.name}`}
                          className="py-1.5 px-2 rounded-lg bg-white border border-[#CBD5E1] hover:border-red-300 text-[11px] font-semibold text-red-600 flex items-center gap-1.5 shadow-sm disabled:opacity-50"
                        >
                          {jobBusy === 'delete' ? <Loader2 className="w-3 h-3 animate-spin" aria-hidden="true" /> : <Trash2 className="w-3 h-3" />}
                          <span>{jobBusy === 'delete' ? 'Deleting…' : 'Delete Job'}</span>
                        </button>
                      </div>}
                    </div>
                  );
                })
              )}
            </div>
          )}
        </div>
      </aside>

      <ConfirmDialog
        isOpen={canConfigure && Boolean(deletingJob)}
        title={`Delete Job "${deletingJob?.name || ''}"?`}
        message="The Job is removed from this connection. A Job that still owns Fields cannot be deleted: remove its Fields first."
        confirmText="Delete Job"
        busyLabel="Deleting…"
        cancelText="Cancel"
        variant="danger"
        error={deleteJobError}
        onConfirm={handleDeleteJob}
        onCancel={() => {
          setDeletingJob(null);
          setDeleteJobError(null);
        }}
      />
    </>
  );
};
