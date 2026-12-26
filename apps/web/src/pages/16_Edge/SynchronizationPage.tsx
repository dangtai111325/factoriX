import { useReplicationAccess } from './useReplicationAccess';
import { backfillIntent, backfillQuery, canCancelBackfill, cancelResult, currentPreview, pinOrigin, queueOrigin, readSyncTab, type BackfillIntent, type SyncTab } from './syncRequests';
import { centerLink } from './centerLink';
import { useBackgroundRefresh, useStatusRefresh } from './useStatusRefresh';
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { CheckCircle2, Loader2, Pause, Play, RefreshCw, RotateCcw, Save, ShieldAlert, Zap } from 'lucide-react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { Badge } from '../../components/common/Badge';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { useInstallation } from '../../features/installation';
import {
  cancelBackfillJob,
  createBackfillJob,
  getEdgePolicy,
  getSyncProgress,
  getSyncStatus,
  listBackfillJobs,
  listGaps,
  listQuarantine,
  pauseEdgeSync,
  previewBackfillCoverage,
  pushCatalogNow,
  resumeEdgeSync,
  retryQuarantineItem,
  runSyncNow,
  saveEdgePolicy,
  type BackfillCoveragePreview,
  type BackfillJobItem,
  type EdgeSyncPolicyResponse,
  type PolicyMode,
  type QuarantineItem,
  type ReplicationGapItem,
  type SyncPolicyRule,
  type SyncProgressResponse,
  type SyncStatusResponse,
} from '../../features/edge';
import { translateApiError } from '../../utils/apiErrors';
import { notifyCatalogChanged } from '../../lib/catalogSync';

import { PolicyOverrides } from './PolicyOverrides';
import { sourceMatches } from './syncCatalog';
import { backfillSelector, listBackfillSources, sourceKey, sourceKinds, sourceLabels, type BackfillMode, type SourceOption, type SourceScope } from './backfillSources';

function localDateTime(time: number) {
  const date = new Date(time);
  return new Date(time - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

const SYNC_TABS: Array<{ id: SyncTab; label: string }> = [
  { id: 'policies', label: 'Policies' },
  { id: 'progress', label: 'Progress' },
  { id: 'backfill', label: 'Backfill' },
  { id: 'health', label: 'Sync Health' },
];

function isSyncTab(value: string | null): value is SyncTab {
  return value === 'policies' || value === 'progress' || value === 'backfill' || value === 'health';
}

export const SynchronizationPage: React.FC = () => {
  const { manageFleet, manageSync } = useReplicationAccess();
  const navigate = useNavigate();
  const { profile } = useInstallation();
  const [searchParams, setSearchParams] = useSearchParams();
  const requestedTab = (searchParams.get('tab') || '').toLowerCase();
  const tab: SyncTab = isSyncTab(requestedTab) ? requestedTab : 'policies';
  const [status, setStatus] = useState<SyncStatusResponse | null>(null);
  const connection = centerLink(status ?? {});
  const [progress, setProgress] = useState<SyncProgressResponse | null>(null);
  const [backfillReady, setBackfillReady] = useState(false);
  const [backfills, setBackfills] = useState<BackfillJobItem[]>([]);
  const [selectedEdgeId, setSelectedEdgeId] = useState<string>('');
  const [policy, setPolicy] = useState<EdgeSyncPolicyResponse | null>(null);
  const [draftMode, setDraftMode] = useState<PolicyMode>('LATEST');
  const [draftRules, setDraftRules] = useState<SyncPolicyRule[]>([]);
  const selectedFleet = useRef('');
  const loadGeneration = useRef(0);
  const policyEdge = status?.edges?.find((edge) => edge.id === selectedEdgeId);
  const correctOrigin = policy && policyEdge && policy.origin_installation_id === policyEdge.origin_installation_id;
  const [bfOriginChoice, setBfOriginChoice] = useState<string | null>(null);
  const pendingIntent = useRef<BackfillIntent | null>(null);
  const submitting = useRef(false);
  const policyDirty = useRef(false);
  const [bfHistoryMode, setBfHistoryMode] = useState<BackfillMode>('signal_operational');
  const [bfFromDate, setBfFromDate] = useState(() => localDateTime(Date.now() - 24 * 3600_000));
  const [bfToDate, setBfToDate] = useState(() => localDateTime(Date.now()));
  const [bfScope, setBfScope] = useState<SourceScope | ''>('');
  const [bfSelected, setBfSelected] = useState<SourceOption[]>([]);
  const [bfSearch, setBfSearch] = useState('');
  const [bfCatalog, setBfCatalog] = useState<{ key: string; options: SourceOption[]; error?: string } | null>(null);
  const [bfCatalogRevision, reloadBfCatalog] = useState(0);
  const [preview, setBfPreview] = useState<{ key: string; value: BackfillCoveragePreview } | null>(null);
  const previewRequest = useRef<AbortController | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [mutating, setBusy] = useState(false);
  const busy = mutating || previewing;

  const readTab = useCallback(async () => {
    const { summary, queues, jobs } = await readSyncTab(tab, getSyncStatus, getSyncProgress, listBackfillJobs);
    return {
      summary,
      apply() {
        setStatus(summary);
        setBfOriginChoice((prev) => pinOrigin(prev, summary.edges));
        if (queues) setProgress(queues);
        if (jobs) {
          setBackfills(jobs.items || []);
          setBackfillReady(true);
        }
      },
    };
  }, [tab]);

  const load = useCallback(async () => {
    const generation = ++loadGeneration.current;
    setBackfillReady(false);
    setLoading(true);
    setError(null);
    try {
      const { summary: s, apply } = await readTab();
      if (generation !== loadGeneration.current) return;
      apply();
      if (tab !== 'policies' || policyDirty.current) return;
      const edge = s.edges?.find((e) => e.id === selectedFleet.current) ?? s.edges?.[0];
      selectedFleet.current = edge?.id || '';
      setSelectedEdgeId(selectedFleet.current);
      setPolicy(null);
      if (edge) {
        const current = await getEdgePolicy(edge.id);
        if (generation !== loadGeneration.current) return;
        if (current.origin_installation_id !== edge.origin_installation_id) throw new Error('Policy and selected Edge do not match.');
        setDraftMode(current.default_mode);
        setDraftRules(current.rules || []);
        setPolicy(current);
      }
    } catch (err) {
      if (generation === loadGeneration.current) {
        setError(err instanceof Error ? translateApiError(err) : 'Failed to load synchronization status.');
      }
    } finally {
      if (generation === loadGeneration.current) setLoading(false);
    }
  }, [readTab, tab]);

  useEffect(() => {
    void load();
    return () => { loadGeneration.current++; };
  }, [load]);

  // Poll only the visible pane. Never reinitialise forms from background responses.
  const readProgress = useCallback(async () => (await readTab()).apply, [readTab]);
  const progressStatus = useBackgroundRefresh(
    !loading && !busy && (tab === 'progress' || tab === 'backfill'), readProgress,
  );

  const handleEdgeSelect = (edgeId: string) => {
    policyDirty.current = false;
    selectedFleet.current = edgeId;
    setSelectedEdgeId(edgeId);
    setPolicy(null);
    setNotice(null);
    void load();
  };

  const handleSavePolicy = async () => {
    if (!selectedEdgeId || !policy || !correctOrigin || loading || busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const saved = await saveEdgePolicy(selectedEdgeId, {
        expected_revision: policy.revision,
        default_mode: draftMode,
        rules: draftRules,
      });
      policyDirty.current = false;
      setPolicy(saved);
      setDraftMode(saved.default_mode);
      setDraftRules(saved.rules || []);
      setNotice(`Saved policy revision R${saved.revision} (desired -> Edge sync).`);
      notifyCatalogChanged('edge');
      await load();
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Could not save policy.');
    } finally {
      setBusy(false);
    }
  };

  const handleEdgePauseToggle = async () => {
    if (!status) return;
    setBusy(true);
    try {
      const updated = status.local_paused ? await resumeEdgeSync() : await pauseEdgeSync();
      setStatus(updated);
      setNotice(updated.local_paused ? 'Local pause enabled.' : 'Local pause cleared.');
      notifyCatalogChanged('edge');
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Could not update pause state.');
    } finally {
      setBusy(false);
    }
  };

  const handlePushCatalog = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await pushCatalogNow();
      setNotice(`Catalog snapshot applied on Center (revision ${String(res.applied_revision ?? 'latest')}).`);
      notifyCatalogChanged('edge');
      await load();
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Catalog sync failed.');
    } finally {
      setBusy(false);
    }
  };

  const handleRunSyncNow = async () => {
    setBusy(true);
    setError(null);
    try {
      await runSyncNow();
      setNotice('Triggered immediate replication cycle.');
      await load();
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Sync run failed.');
    } finally {
      setBusy(false);
    }
  };

  const isCenter = (profile?.role || status?.role) === 'CENTER';
  const bfEdge = status?.edges?.find((ed) => ed.origin_installation_id === bfOriginChoice);
  const bfOriginId = isCenter ? bfEdge?.origin_installation_id || '' : '';
  const bfCatalogKey = JSON.stringify([isCenter, bfOriginId, bfEdge?.id, bfHistoryMode, bfScope, bfCatalogRevision]);
  const sourceCatalog = bfCatalog?.key === bfCatalogKey ? bfCatalog : null;
  const bfOptions = sourceCatalog?.options ?? [];
  const selectedKeys = new Set(bfSelected.map(sourceKey));
  const options = bfOptions.filter((option) =>
    selectedKeys.has(sourceKey(option)) || sourceMatches(option, bfSearch),
  );
  const selector = bfScope ? backfillSelector(bfScope, bfSelected) : null;
  const availableKeys = new Set(bfOptions.map(sourceKey));
  const missingSelection = sourceCatalog && !sourceCatalog.error && bfSelected.some((s) => !availableKeys.has(sourceKey(s)));
  const canSubmitBackfill = manageSync && backfillReady && !loading && (!isCenter || !!bfOriginId) && selector !== null &&
    (bfScope === 'all' || (!!sourceCatalog && !sourceCatalog.error && !missingSelection));

  const query = canSubmitBackfill && status && selector
    ? backfillQuery(status.installation_id, bfOriginId, bfHistoryMode, bfFromDate, bfToDate, selector)
    : null;
  const bfPreview = currentPreview(preview, query?.key ?? null);

  const clearPreview = useCallback(() => {
    if (previewRequest.current) {
      previewRequest.current.abort();
      previewRequest.current = null;
      setPreviewing(false);
    }
    setBfPreview(null);
  }, []);

  useEffect(() => {
    if (tab !== 'backfill') clearPreview();
    return () => previewRequest.current?.abort();
  }, [tab, clearPreview]);

  useEffect(() => {
    if (bfOriginChoice !== '') return;
    // A removed peer must not silently inherit a previous All sources request.
    clearPreview();
    setBfScope('');
    setBfSelected([]);
    setBfSearch('');
  }, [bfOriginChoice, clearPreview]);

  const selectTab = (next: SyncTab) => {
    clearPreview();
    setNotice(null);
    setSearchParams(next === 'policies' ? {} : { tab: next }, { replace: true });
  };

  const resetBackfillSources = () => {
    setBfCatalog(null);
    setBfSelected([]);
    setBfSearch('');
    clearPreview();
  };

  useEffect(() => {
    if (tab !== 'backfill' || !bfScope || bfScope === 'all' || (isCenter && !bfOriginId)) return;
    let current = true;
    setBfCatalog(null);
    void listBackfillSources(bfScope, isCenter ? bfEdge?.id : undefined, bfOriginId).then(
      (options) => { if (current) setBfCatalog({ key: bfCatalogKey, options }); },
      (err: unknown) => {
        if (current) setBfCatalog({ key: bfCatalogKey, options: [], error: err instanceof Error ? translateApiError(err) : 'Could not load sources.' });
      },
    );
    return () => { current = false; };
  }, [tab, isCenter, bfEdge?.id, bfOriginId, bfCatalogKey, bfScope]);

  const handlePreviewBackfill = async () => {
    if (!canSubmitBackfill || busy || previewRequest.current) return;
    clearPreview();
    if (!query) return setError('Enter a From time earlier than the To time.');
    const request = new AbortController();
    previewRequest.current = request;
    setNotice(null);
    setPreviewing(true);
    setError(null);
    try {
      const res = await previewBackfillCoverage(query.payload, request.signal);
      if (!request.signal.aborted) setBfPreview({ key: query.key, value: res });
    } catch (err) {
      if (!request.signal.aborted) setError(err instanceof Error ? translateApiError(err) : 'Could not preview backfill coverage.');
    } finally {
      if (previewRequest.current === request) {
        previewRequest.current = null;
        setPreviewing(false);
      }
    }
  };

  const handleCreateBackfill = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canSubmitBackfill || busy || submitting.current) return;
    if (!query) return setError('Enter a From time earlier than the To time.');
    submitting.current = true;
    setNotice(null);
    clearPreview();
    setBusy(true);
    setError(null);
    try {
      const intent = backfillIntent(pendingIntent.current, query.key);
      pendingIntent.current = intent;
      const job = await createBackfillJob({ ...query.payload, client_request_id: intent.clientRequestId });
      pendingIntent.current = null;
      setNotice(`${bfHistoryMode} backfill job${isCenter ? ' for ' + queueOrigin(status, bfOriginId) : ''}: ${job.status}.`);
      notifyCatalogChanged('edge');
      await load();
    } catch (err) {
      // A transport error can arrive after commit. Retain the intent for an unchanged retry.
      setError(err instanceof Error ? translateApiError(err) : 'Could not create backfill job.');
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  };

  const handleCancelBackfill = async (jobId: string) => {
    if (!backfillReady || loading || busy || submitting.current) return;
    submitting.current = true;
    setBusy(true);
    setNotice(null);
    setError(null);
    try {
      const job = await cancelBackfillJob(jobId);
      if (job.id !== jobId) throw new Error('The returned job does not match the cancellation request.');
      setNotice(cancelResult(job.status));
      notifyCatalogChanged('edge');
      await load();
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Could not cancel backfill job.');
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5 pb-10 animate-in fade-in duration-200">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="fx-page-title">Synchronization</h1>
        </div>
        <div className="flex items-center gap-2">
          {manageSync && (
            <Button variant="primary" size="sm" icon={<Zap className="w-3.5 h-3.5" />} onClick={() => void handleRunSyncNow()} disabled={busy}>
              Run Sync Now
            </Button>
          )}
          <Button variant="secondary" icon={<RefreshCw className="w-4 h-4" />} onClick={() => { clearPreview(); reloadBfCatalog((revision) => revision + 1); void load(); }} disabled={loading || busy}>
            Refresh
          </Button>
        </div>
      </div>

      {notice && <div role="status" className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-[13px] text-emerald-800">{notice}</div>}
      {error && <div role="alert" className="rounded-xl border border-red-200 bg-red-50 px-4 py-2.5 text-[13px] text-red-700">{error}</div>}

      <div className="flex flex-wrap gap-2 border-b border-[#E3EAF3]" role="tablist" aria-label="Synchronization">
        {SYNC_TABS.map(({ id, label }) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={tab === id}
            disabled={busy}
            onClick={() => selectTab(id)}
            className={`px-4 py-2 text-[13px] font-semibold border-b-2 transition ${
              tab === id ? 'border-[#0B2545] text-[#0B2545]' : 'border-transparent text-[#657794] hover:text-[#111B37]'
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      {progressStatus}
      {loading && (!status || (tab === 'progress' && !progress)) && tab !== 'health' ? (
        <Card className="p-8 flex items-center justify-center gap-2 text-[13px] text-[#657794]">
          <Loader2 className="w-4 h-4 animate-spin" /> Loading synchronization summary…
        </Card>
      ) : tab !== 'health' && (!status || (tab === 'progress' && !progress)) ? (
        <Button variant="secondary" onClick={() => void load()}>Retry</Button>
      ) : tab === 'policies' ? (
        !isCenter ? (
          !status?.paired ? (
            <Card className="p-6 space-y-3">
              <h2 className="text-[16px] font-bold text-[#111B37]">Edge Not Paired</h2>
              <p className="text-[13px] text-[#657794]">
                Local collection and storage run independently. Pair with a Center on Center Connection to start replication.
              </p>
              <Button variant="primary" onClick={() => navigate('/edge/connection')}>Open Center Connection</Button>
            </Card>
          ) : (
            <Card className="p-6 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="min-w-0 [overflow-wrap:anywhere]">
                  <div className="flex items-center gap-2 flex-wrap">
                    <h2 className="text-[16px] font-bold text-[#111B37]">Target: {status.center?.label}</h2>
                    <Badge variant={connection.variant}>{connection.label}</Badge>
                    {status.local_paused && <Badge variant="warning">Local Paused</Badge>}
                    {status.center_paused && <Badge variant="warning">Center Paused</Badge>}
                    {status.security_suspended && <Badge variant="error">Security Suspended</Badge>}
                  </div>
                  <p className="text-[12px] text-[#657794] font-mono mt-0.5">{status.center?.endpoint}</p>
                </div>
                {manageSync && (
                  <div className="flex flex-wrap gap-2">
                    <Button variant="primary" size="sm" onClick={() => void handlePushCatalog()} disabled={busy || status.effective_paused || status.paused}>
                      Push Catalog Snapshot
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      aria-label={status.local_paused ? 'Resume' : 'Pause'}
                      icon={status.local_paused ? <Play className="w-3.5 h-3.5" /> : <Pause className="w-3.5 h-3.5" />}
                      onClick={() => void handleEdgePauseToggle()}
                      disabled={busy}
                    >
                      {status.local_paused ? 'Resume' : 'Pause'}
                    </Button>
                  </div>
                )}
              </div>
              <div className="grid grid-cols-2 sm:grid-cols-3 gap-3 pt-3 border-t border-[#E3EAF3] text-[12px]">
                <div><span className="text-[#657794]">Scope mode:</span> <strong>{status.export_scope?.mode || 'ALL'}</strong></div>
                <div><span className="text-[#657794]">Denied resources:</span> <strong>{status.export_scope?.denied_resource_ids.length ?? 0}</strong></div>
                <div><span className="text-[#657794]">Denied signals:</span> <strong>{status.export_scope?.denied_signal_ids.length ?? 0}</strong></div>
              </div>
            </Card>
          )
        ) : (
          <div className="space-y-5">
            <Card className="p-5 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <h2 className="text-[15px] font-bold text-[#111B37]">Edge Replication Policy</h2>
                  <p className="text-[12px] text-[#657794]">Select an Edge installation to configure default sync mode and per-source overrides.</p>
                </div>
                <select
                  aria-label="Select Edge installation"
                  disabled={busy}
                  value={selectedEdgeId}
                  onChange={(e) => void handleEdgeSelect(e.target.value)}
                  className="max-w-full min-w-0 px-3 py-1.5 rounded-lg border border-[#CBD5E1] text-[13px] bg-white text-[#111B37]"
                >
                  {(status?.edges || []).map((e) => (
                    <option key={e.id} value={e.id}>{queueOrigin(status, e.origin_installation_id)} ({e.link_status})</option>
                  ))}
                </select>
              </div>

              {policy && correctOrigin ? (
                <div className="space-y-4 pt-2 border-t border-[#E3EAF3]">
                  <div className="flex flex-wrap items-center gap-4 text-[12px] text-[#657794]">
                    <span>Desired revision: <strong className="text-[#111B37]">R{policy.desired_revision}</strong></span>
                    <span>Applied revision: <strong className="text-[#111B37]">R{policy.applied_revision}</strong></span>
                    <Badge variant={policy.applied_revision >= policy.desired_revision ? 'good' : 'warning'}>{policy.status}</Badge>
                  </div>

                  <div className="flex flex-wrap items-end gap-3">
                    <div>
                      <label className="block text-[12px] font-bold uppercase text-fx-muted mb-1">Default Mode</label>
                      <select
                        aria-label="Default policy mode"
                        disabled={!manageFleet || busy || loading}
                        value={draftMode}
                        onChange={(e) => { policyDirty.current = true; setDraftMode(e.target.value as PolicyMode); }}
                        className="max-w-full min-w-0 px-3 py-1.5 rounded-lg border border-[#CBD5E1] text-[13px] bg-white text-[#111B37]"
                      >
                        <option value="LOCAL_ONLY">LOCAL_ONLY</option>
                        <option value="LATEST">LATEST</option>
                        <option value="FULL_HISTORY">FULL_HISTORY</option>
                      </select>
                    </div>
                    {manageFleet && (
                      <Button variant="primary" size="sm" icon={<Save className="w-3.5 h-3.5" />} onClick={() => void handleSavePolicy()} disabled={busy || loading || (draftMode === policy.default_mode && JSON.stringify(draftRules) === JSON.stringify(policy.rules || []))}>
                        Save Policy
                      </Button>
                    )}
                  </div>

                  <PolicyOverrides readOnly={!manageFleet} key={selectedEdgeId} fleetId={selectedEdgeId} origin={policy.origin_installation_id}
                    rules={draftRules} setRules={(rules) => { policyDirty.current = true; setDraftRules(rules); }} busy={busy || loading} />
                </div>
              ) : loading ? (
                <div role="status">Loading policy…</div>
              ) : selectedEdgeId ? (
                <div role="status">Policy unavailable. Refresh to retry.</div>
              ) : (
                <div className="text-[13px] text-fx-muted">No paired Edge nodes available yet.</div>
              )}
            </Card>

            <Card className="overflow-hidden">
              <div className="px-5 py-3.5 border-b border-[#E3EAF3] flex items-center justify-between">
                <h2 className="text-[15px] font-bold text-[#111B37]">Fleet Synchronization Status</h2>
                <span className="text-[12px] text-[#657794]">{status?.summary?.total ?? 0} Edges</span>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-[13px]">
                  <thead className="bg-[#F8FAFC] border-b border-[#E3EAF3] text-[12px] font-bold uppercase tracking-wide text-fx-muted">
                    <tr>
                      <th className="px-4 py-2.5">Edge</th>
                      <th className="px-4 py-2.5">Link</th>
                      <th className="px-4 py-2.5">Sync State</th>
                      <th className="px-4 py-2.5">Catalog Revision</th>
                      <th className="px-4 py-2.5">Policy Rev</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#EEF2F7]">
                    {(status?.edges || []).map((e) => (
                      <tr key={e.id} onClick={() => navigate(`/edge/instances/${encodeURIComponent(e.id)}`)} className="hover:bg-[#F8FAFC] cursor-pointer">
                        <td className="px-4 py-2.5 font-semibold text-[#111B37]">{e.label}</td>
                        <td className="px-4 py-2.5"><Badge variant={e.link_status === 'ONLINE' ? 'good' : 'error'}>{e.link_status}</Badge></td>
                        <td className="px-4 py-2.5">{e.sync_state}</td>
                        <td className="px-4 py-2.5 font-mono">R{e.catalog_revision}</td>
                        <td className="px-4 py-2.5 font-mono">{e.applied_policy_revision}/{e.desired_policy_revision}</td>
                      </tr>
                    ))}
                    {(status?.edges?.length ?? 0) === 0 && (
                      <tr><td colSpan={5} className="px-4 py-6 text-center text-fx-muted">No paired Edge nodes yet.</td></tr>
                    )}
                  </tbody>
                </table>
              </div>
            </Card>
          </div>
        )
      ) : tab === 'progress' ? (
        <div className="space-y-4">
          <Card className="p-5 space-y-3">
            <h2 className="text-[15px] font-bold text-[#111B37]">Stream Queues ({progress?.role || '—'})</h2>
            {(progress?.stream_counts || []).length === 0 ? (
              <div className="text-[13px] text-fx-muted">No replication outbox/inbox items recorded yet.</div>
            ) : (
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                {(progress?.stream_counts || []).map((c) => (
                  <div key={`${c.origin_installation_id ?? "local"}:${c.stream_kind}:${c.state}`} className="p-3 rounded-lg border border-[#E3EAF3] bg-[#F8FAFC] text-[12px]">
                    {progress?.role === 'CENTER' && (
                      <div className="mb-1 break-all text-[#657794]" title={c.origin_installation_id}>
                        {queueOrigin(status, c.origin_installation_id)}
                      </div>
                    )}
                    <div className="font-mono font-bold text-[#111B37]">{c.stream_kind}</div>
                    <div className="flex items-center justify-between mt-1">
                      <Badge variant={c.state === 'APPLIED' || c.state === 'ACKED' ? 'good' : c.state === 'QUARANTINED' ? 'error' : 'info'}>{c.state}</Badge>
                      <span className="font-mono font-bold">{c.cnt}</span>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </Card>
          <Card className="overflow-hidden">
            <div className="px-5 py-3.5 border-b border-[#E3EAF3]">
              <h2 className="text-[15px] font-bold text-[#111B37]">Contiguous Replication Checkpoints</h2>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-[12px]">
                <thead className="bg-[#F8FAFC] border-b border-[#E3EAF3] text-[12px] font-bold uppercase text-fx-muted">
                  <tr>
                    <th className="px-4 py-2.5">Stream Kind</th>
                    <th className="px-4 py-2.5">Peer</th>
                    <th className="px-4 py-2.5">Received Seq</th>
                    <th className="px-4 py-2.5">Applied Seq</th>
                    <th className="px-4 py-2.5">Next Send Seq</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#EEF2F7]">
                  {(progress?.checkpoints || []).map((ck, idx) => (
                    <tr key={`${ck.stream_generation}:${idx}`}>
                      <td className="px-4 py-2.5 font-mono font-semibold">{ck.stream_kind}</td>
                      <td className="px-4 py-2.5 font-mono">{ck.peer_installation_id}</td>
                      <td className="px-4 py-2.5 font-mono">{ck.contiguous_received}</td>
                      <td className="px-4 py-2.5 font-mono">{ck.contiguous_applied}</td>
                      <td className="px-4 py-2.5 font-mono">{ck.next_send_seq}</td>
                    </tr>
                  ))}
                  {(progress?.checkpoints?.length ?? 0) === 0 && (
                    <tr><td colSpan={5} className="px-4 py-6 text-center text-fx-muted">No active stream checkpoints yet.</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          </Card>
        </div>
      ) : tab === 'backfill' ? (
        <div className="space-y-4">
          {manageSync && (
            <Card className="p-5 space-y-4">
              <h2 className="text-[15px] font-bold text-[#111B37]">New Backfill Job</h2>
              <form onSubmit={(e) => void handleCreateBackfill(e)} className="space-y-3">
                <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                  {isCenter && (
                    <div>
                      <label htmlFor="bf-origin" className="block text-[12px] font-semibold text-[#465772] mb-1">Origin Edge</label>
                      <select id="bf-origin" value={bfOriginId} onChange={(e) => { setNotice(null); resetBackfillSources(); setBfScope(''); setBfOriginChoice(e.target.value); }} className="fx-input w-full" disabled={busy || !status?.edges?.length}>
                        {!bfEdge && <option value="">{status?.edges?.length ? 'Choose an available Edge' : 'No paired Edge'}</option>}
                        {(status?.edges || []).map((ed) => (
                          <option key={ed.origin_installation_id} value={ed.origin_installation_id}>{queueOrigin(status, ed.origin_installation_id)}</option>
                        ))}
                      </select>
                    </div>
                  )}
                  <div>
                    <label htmlFor="bf-mode" className="block text-[12px] font-semibold text-[#465772] mb-1">History representation</label>
                    <select
                      id="bf-mode"
                      value={bfHistoryMode}
                      onChange={(e) => { resetBackfillSources(); setBfScope(''); setBfHistoryMode(e.target.value as BackfillMode); }}
                      className="fx-input w-full"
                      disabled={busy}
                    >
                      <option value="signal_operational">Signal operational history</option>
                      <option value="signal_recorded">Signal managed history</option>
                      <option value="model_snapshot">Data Model snapshots</option>
                      <option value="model_recorded">Recorded Model Fields</option>
                    </select>
                  </div>
                  <div>
                    <label htmlFor="bf-scope" className="block text-[12px] font-semibold text-[#465772] mb-1">Source scope</label>
                    <select id="bf-scope" value={bfScope} className="fx-input w-full" disabled={busy || (isCenter && !bfOriginId)}
                      onChange={(e) => { resetBackfillSources(); setBfScope(e.target.value as SourceScope); }}>
                      <option value="" disabled>Choose source scope</option>
                      {(['all', ...sourceKinds[bfHistoryMode]] as const).map((scope) => (
                        <option key={scope} value={scope}>{sourceLabels[scope]}</option>
                      ))}
                    </select>
                  </div>
                </div>

                {bfScope && bfScope !== 'all' && (!isCenter || bfOriginId) && (
                  <fieldset className="min-w-0 space-y-2 rounded-lg border border-[#E3EAF3] p-3" disabled={busy}>
                    <legend className="px-1 text-[13px] font-semibold text-[#111B37]">Select {sourceLabels[bfScope].toLowerCase()}</legend>
                    <p className="text-[12px] text-[#465772]">
                      {bfScope === 'resource' ? 'A resource includes only its directly attached signals.' :
                        bfScope === 'field' && isCenter ? 'The Edge catalog lists model fields. Only fields with a managed recording binding can be replayed.' :
                        'Choose one or more sources.'}
                    </p>
                    {missingSelection && (
                      <div className="flex flex-wrap items-center gap-2 text-[12px]">
                        <p role="alert">Selected sources are no longer available. Clear the selection and choose again.</p>
                        <Button type="button" variant="secondary" size="sm" onClick={() => { clearPreview(); setBfSelected([]); }}>Clear selection</Button>
                      </div>
                    )}
                    {!sourceCatalog ? <p role="status" className="text-[12px]">Loading sources…</p> : sourceCatalog.error ? (
                      <div className="flex flex-wrap items-center gap-2 text-[12px]">
                        <p role="alert">{sourceCatalog.error}</p>
                        <Button type="button" variant="secondary" size="sm" onClick={() => reloadBfCatalog((revision) => revision + 1)}>Retry</Button>
                      </div>
                    ) : !bfOptions.length ? <p role="status" className="text-[12px]">No sources found in this catalog.</p> : (
                      <>
                        <div className="flex flex-wrap items-end justify-between gap-2">
                          <div className="min-w-0 flex-1">
                            <label htmlFor="bf-search" className="block text-[12px] font-semibold text-[#465772] mb-1">Search sources</label>
                            <input id="bf-search" type="search" className="fx-input w-full" value={bfSearch}
                              onChange={(e) => setBfSearch(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') e.preventDefault(); }} />
                          </div>
                          <span role="status" className="text-[12px] text-[#465772]">{bfSelected.length} selected</span>
                        </div>
                        {options.length ? (
                          <ul className="max-h-48 overflow-auto" aria-label="Available sources">
                            {options.map((option) => {
                              const key = sourceKey(option);
                              return (
                                <li key={key}>
                                  <label className="flex min-h-10 cursor-pointer items-center gap-2 rounded-md px-2 text-[13px] text-[#111B37] hover:bg-[#F8FAFC] focus-within:ring-2 focus-within:ring-inset focus-within:ring-[#0B2545]">
                                    <input type="checkbox" checked={selectedKeys.has(key)} onChange={(e) => {
                                      const checked = e.target.checked;
                                      clearPreview();
                                      setBfSelected((selected) => checked ? [...selected, option] : selected.filter((item) => sourceKey(item) !== key));
                                    }} />
                                    <span className="min-w-0 break-words">{option.label}</span>
                                  </label>
                                </li>
                              );
                            })}
                          </ul>
                        ) : <p role="status" className="text-[12px]">No sources match your search.</p>}
                      </>
                    )}
                  </fieldset>
                )}

                <div className="grid grid-cols-1 md:grid-cols-3 gap-3 items-end">
                  <div>
                    <label htmlFor="bf-from" className="block text-[12px] font-semibold text-[#465772] mb-1">From (local time)</label>
                    <input
                      id="bf-from"
                      type="datetime-local"
                      required
                      disabled={busy}
                      value={bfFromDate}
                      onChange={(e) => { clearPreview(); setBfFromDate(e.target.value); }}
                      className="w-full px-3 py-1.5 border border-[#CBD5E1] rounded-lg text-[12px]"
                    />
                  </div>
                  <div>
                    <label htmlFor="bf-to" className="block text-[12px] font-semibold text-[#465772] mb-1">To (local time)</label>
                    <input
                      id="bf-to"
                      type="datetime-local"
                      required
                      disabled={busy}
                      value={bfToDate}
                      onChange={(e) => { clearPreview(); setBfToDate(e.target.value); }}
                      className="w-full px-3 py-1.5 border border-[#CBD5E1] rounded-lg text-[12px]"
                    />
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {previewing ? (
                      <Button type="button" variant="secondary" size="sm" onClick={clearPreview}>Cancel preview</Button>
                    ) : (
                      <Button type="button" variant="secondary" size="sm" onClick={() => void handlePreviewBackfill()} disabled={busy || !canSubmitBackfill}>
                        Preview
                      </Button>
                    )}
                    <Button type="submit" variant="primary" size="sm" disabled={busy || !canSubmitBackfill}>
                      Start Backfill
                    </Button>
                  </div>
                </div>
              </form>

              {bfPreview && (
                <div className="rounded-xl border border-[#CBD5E1] bg-[#F8FAFC] p-3.5 text-[12px] grid grid-cols-2 md:grid-cols-4 gap-3" role="status">
                  {bfScope !== 'all' && <p className="col-span-full text-[#465772]">Preview shows confirmed replication evidence for the selected sources and time window. Unknown means no scoped evidence is available; it is not zero or confirmation of complete coverage.</p>}
                  <div>
                    <div className="text-[12px] font-bold uppercase text-fx-muted">Local Retained Range</div>
                    <div className="font-mono text-[#111B37]">
                      {bfPreview.local_retained_range.from ? new Date(bfPreview.local_retained_range.from).toLocaleString() : '—'}
                      {' → '}
                      {bfPreview.local_retained_range.to ? new Date(bfPreview.local_retained_range.to).toLocaleString() : '—'}
                    </div>
                  </div>
                  <div>
                    <div className="text-[12px] font-bold uppercase text-fx-muted">Already Replicated Range</div>
                    <div className="font-mono text-[#111B37]">
                      {bfPreview.already_replicated_range.from ? new Date(bfPreview.already_replicated_range.from).toLocaleString() : '—'}
                      {' → '}
                      {bfPreview.already_replicated_range.to ? new Date(bfPreview.already_replicated_range.to).toLocaleString() : '—'}
                    </div>
                  </div>
                  <div>
                    <div className="text-[12px] font-bold uppercase text-fx-muted">Estimated Missing Records</div>
                    <div className="font-mono font-bold text-[#0B2545]">{bfPreview.estimated_missing_records ?? 'Unknown'}</div>
                  </div>
                  <div>
                    <div className="text-[12px] font-bold uppercase text-fx-muted">Policy Exclusions</div>
                    <div className="font-mono font-bold text-[#111B37]">{bfPreview.policy_exclusions ?? 'Unknown'}</div>
                  </div>
                </div>
              )}
            </Card>
          )}

          <Card className="overflow-hidden">
            <div className="px-5 py-3.5 border-b border-[#E3EAF3]">
              <h2 className="text-[15px] font-bold text-[#111B37]">Backfill Jobs</h2>
              <p className="mt-1 text-xs text-slate-600">Produced counts rows queued by the Edge. Scanned counts source rows examined. Verify stored rows in Historian.</p>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-[12px]">
                <thead className="bg-[#F8FAFC] border-b border-[#E3EAF3] text-[12px] font-bold uppercase text-fx-muted">
                  <tr>
                    <th className="px-4 py-2.5">Origin Edge</th>
                    <th className="px-4 py-2.5">Mode</th>
                    <th className="px-4 py-2.5">Window</th>
                    <th className="px-4 py-2.5">Status</th>
                    <th className="px-4 py-2.5">Produced / Scanned</th>
                    <th className="px-4 py-2.5 text-right">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#EEF2F7]">
                  {backfills.map((j) => (
                    <tr key={j.id}>
                      <td className="px-4 py-2.5">
                        {status?.edges?.find((edge) => edge.origin_installation_id === j.origin_installation_id)?.label
                          || (!isCenter ? profile?.display_name : null) || 'Unavailable'}
                        <span className="block font-mono text-xs text-slate-500" title={j.origin_installation_id}>
                          {j.origin_installation_id.slice(0, 8)}
                        </span>
                      </td>
                      <td className="px-4 py-2.5 font-mono">{j.history_mode}</td>
                      <td className="px-4 py-2.5">{new Date(j.from_ts).toLocaleString()} {'->'} {new Date(j.to_ts).toLocaleString()}</td>
                      <td className="px-4 py-2.5"><Badge variant={j.status === 'COMPLETE' ? 'good' : j.status === 'FAILED' ? 'error' : 'info'}>{j.status}</Badge></td>
                      <td className="px-4 py-2.5 font-mono">{j.produced_count} / {j.known_count ?? '—'}</td>
                      <td className="px-4 py-2.5 text-right">
                        {manageSync && canCancelBackfill(j.status) ? (
                          <Button variant="secondary" size="sm" onClick={() => void handleCancelBackfill(j.id)} disabled={busy || loading || !backfillReady}>Cancel</Button>
                        ) : '—'}
                      </td>
                    </tr>
                  ))}
                  {backfillReady && backfills.length === 0 && (
                    <tr><td colSpan={6} className="px-4 py-6 text-center text-fx-muted">No backfill jobs created yet.</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          </Card>
        </div>
      ) : (
        <ReplicationHealthPanel />
      )}
    </div>
  );
};

type HealthState = {
  status: SyncStatusResponse | null;
  gaps: ReplicationGapItem[];
  quarantine: QuarantineItem[];
};

const EMPTY_HEALTH: HealthState = { status: null, gaps: [], quarantine: [] };

const ReplicationHealthPanel: React.FC = () => {
  const { manageSync } = useReplicationAccess();
  const [health, setHealth] = useState<HealthState>(EMPTY_HEALTH);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const read = useCallback(async () => {
    const [st, gp, qt] = await Promise.all([getSyncStatus(), listGaps(), listQuarantine()]);
    return () => setHealth({ status: st, gaps: gp.items || [], quarantine: qt.items || [] });
  }, []);
  const { load, loading, refreshStatus } = useStatusRefresh(read, !!busyId);

  const handleRetryQuarantine = async (itemId: string) => {
    setBusyId(itemId);
    setError(null);
    setNotice(null);
    try {
      await retryQuarantineItem(itemId);
      setNotice('Re-queued quarantined item for delivery.');
      notifyCatalogChanged('edge');
      await load();
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Could not retry quarantined item.');
    } finally {
      setBusyId(null);
    }
  };

  const { status, gaps, quarantine } = health;
  const incidents = (status?.edges || []).filter(
    (e) => e.link_status !== 'ONLINE' || e.enrollment_state === 'REVOKED' || e.mount_status === 'SCOPE_CONFLICT',
  );
  const link = status?.role === 'EDGE' ? centerLink(status) : null;
  const replicationLabel = link?.label ?? (status
    ? `${status.summary?.online ?? 0} / ${status.summary?.total ?? 0} online`
    : 'Unknown');

  return (
    <div className="space-y-4">
      {notice && <div role="status" className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-[13px] text-emerald-800">{notice}</div>}
      {refreshStatus}
      {error && <div role="alert" className="rounded-xl border border-red-200 bg-red-50 px-4 py-2.5 text-[13px] text-red-700">{error}</div>}

      <Card className="p-4 flex flex-wrap items-center justify-between gap-3 text-[13px]">
        <div className="flex items-center gap-3">
          <span className="text-[12px] font-bold uppercase text-fx-muted">Replication status</span>
          <span className="font-bold text-[#111B37]">{replicationLabel}</span>
        </div>
        <Button variant="secondary" size="sm" icon={<RefreshCw className="w-4 h-4" />} onClick={() => void load()} disabled={loading}>
          {loading ? 'Refreshing…' : 'Refresh'}
        </Button>
      </Card>

      <Card className="p-5 space-y-3">
        <h2 className="text-[15px] font-bold text-[#111B37]">Active Link &amp; Security Findings</h2>
        {!status ? (
          <p>{loading ? 'Checking link status…' : 'Link status unavailable.'}</p>
        ) : link?.message ? (
          <div role="status" className="flex items-center gap-2 text-amber-800 py-3">
            <ShieldAlert className="w-4 h-4 shrink-0" />
            <span>{link.message}</span>
          </div>
        ) : incidents.length === 0 ? (
          <div className="flex items-center gap-2 text-[13px] text-emerald-700 py-3">
            <CheckCircle2 className="w-4 h-4 shrink-0" />
            <span>No active link or trust issues detected.</span>
          </div>
        ) : (
          <div className="divide-y divide-[#EEF2F7]">
            {incidents.map((e) => (
              <div key={e.id} className="py-3 flex flex-wrap items-center justify-between gap-2 text-[13px]">
                <div className="flex items-center gap-2">
                  <ShieldAlert className="w-4 h-4 text-amber-600 shrink-0" />
                  <div>
                    <div className="font-semibold text-[#111B37]">{e.label}</div>
                    <div className="text-[12px] text-[#657794] font-mono">{e.peer_endpoint}</div>
                  </div>
                </div>
                <div className="flex flex-wrap gap-2">
                  <Badge variant="error">{e.link_status}</Badge>
                  {e.mount_status === 'SCOPE_CONFLICT' && <Badge variant="warning">SCOPE_CONFLICT</Badge>}
                </div>
              </div>
            ))}
          </div>
        )}
      </Card>

      <Card className="overflow-hidden">
        <div className="px-5 py-3.5 border-b border-[#E3EAF3] flex items-center justify-between">
          <h2 className="text-[15px] font-bold text-[#111B37]">Replication Gaps</h2>
          <span className="text-[12px] text-[#657794]">{gaps.length} recorded</span>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-[12px]">
            <thead className="bg-[#F8FAFC] border-b border-[#E3EAF3] text-[12px] font-bold uppercase text-fx-muted">
              <tr>
                <th className="px-4 py-2.5">Stream</th>
                <th className="px-4 py-2.5">Origin</th>
                <th className="px-4 py-2.5">Window / Seq</th>
                <th className="px-4 py-2.5">Reason</th>
                <th className="px-4 py-2.5">Resolution</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#EEF2F7]">
              {gaps.map((g) => (
                <tr key={g.id}>
                  <td className="px-4 py-2.5 font-mono">{g.stream_kind}</td>
                  <td className="px-4 py-2.5 font-mono">{g.origin_installation_id}</td>
                  <td className="px-4 py-2.5 font-mono">
                    {g.from_ts ? `${new Date(g.from_ts).toLocaleString()} - ${g.to_ts ? new Date(g.to_ts).toLocaleString() : 'now'}` : `${g.from_seq ?? '?'}..${g.to_seq ?? '?'}`}
                  </td>
                  <td className="px-4 py-2.5">{g.reason}</td>
                  <td className="px-4 py-2.5"><Badge variant={g.resolution === 'RECOVERED' ? 'good' : 'warning'}>{g.resolution}</Badge></td>
                </tr>
              ))}
              {gaps.length === 0 && (
                <tr><td colSpan={5} className="px-4 py-6 text-center text-fx-muted">No replication gaps recorded.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </Card>

      <Card className="overflow-hidden">
        <div className="px-5 py-3.5 border-b border-[#E3EAF3] flex items-center justify-between">
          <h2 className="text-[15px] font-bold text-[#111B37]">Replication quarantine</h2>
          <span className="text-[12px] text-[#657794]">{quarantine.length} quarantined</span>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-[12px]">
            <thead className="bg-[#F8FAFC] border-b border-[#E3EAF3] text-[12px] font-bold uppercase text-fx-muted">
              <tr>
                <th className="px-4 py-2.5">Stream</th>
                <th className="px-4 py-2.5">Seq</th>
                <th className="px-4 py-2.5">Event Key</th>
                <th className="px-4 py-2.5">Error</th>
                <th className="px-4 py-2.5 text-right">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#EEF2F7]">
              {quarantine.map((q) => (
                <tr key={q.id}>
                  <td className="px-4 py-2.5 font-mono">{q.stream_kind}</td>
                  <td className="px-4 py-2.5 font-mono">{q.seq}</td>
                  <td className="px-4 py-2.5 font-mono truncate max-w-[200px]">{q.event_key}</td>
                  <td className="px-4 py-2.5 text-red-700">{q.error_code || 'QUARANTINED'}{q.error_message ? `: ${q.error_message}` : ''}</td>
                  <td className="px-4 py-2.5 text-right">
                    {manageSync && (
                      <Button variant="secondary" size="sm" icon={<RotateCcw className="w-3.5 h-3.5" />} onClick={() => void handleRetryQuarantine(q.id)} disabled={busyId === q.id}>
                        Retry
                      </Button>
                    )}
                  </td>
                </tr>
              ))}
              {quarantine.length === 0 && (
                <tr><td colSpan={5} className="px-4 py-6 text-center text-fx-muted">Replication quarantine is empty.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
};
