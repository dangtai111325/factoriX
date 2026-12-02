import React, { useCallback, useEffect, useState } from 'react';
import { Loader2, Pause, Play, Plus, RefreshCw, Save, Trash2, Zap } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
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
  pauseEdgeSync,
  previewBackfillCoverage,
  pushCatalogNow,
  resumeEdgeSync,
  runSyncNow,
  saveEdgePolicy,
  type BackfillCoveragePreview,
  type BackfillJobItem,
  type EdgeSyncPolicyResponse,
  type PolicyMode,
  type SyncPolicyRule,
  type SyncProgressResponse,
  type SyncStatusResponse,
} from '../../features/edge';
import { translateApiError } from '../../utils/apiErrors';

type SyncTab = 'policies' | 'progress' | 'backfill';

export const SynchronizationPage: React.FC = () => {
  const navigate = useNavigate();
  const { profile } = useInstallation();
  const [tab, setTab] = useState<SyncTab>('policies');
  const [status, setStatus] = useState<SyncStatusResponse | null>(null);
  const [progress, setProgress] = useState<SyncProgressResponse | null>(null);
  const [backfills, setBackfills] = useState<BackfillJobItem[]>([]);
  const [selectedEdgeId, setSelectedEdgeId] = useState<string>('');
  const [policy, setPolicy] = useState<EdgeSyncPolicyResponse | null>(null);
  const [draftMode, setDraftMode] = useState<PolicyMode>('LATEST');
  const [draftRules, setDraftRules] = useState<SyncPolicyRule[]>([]);
  const [ruleKind, setRuleKind] = useState<'resource' | 'signal' | 'model'>('signal');
  const [ruleId, setRuleId] = useState('');
  const [ruleMode, setRuleMode] = useState<PolicyMode>('FULL_HISTORY');
  const [bfHours, setBfHours] = useState('24');
  const [bfOriginId, setBfOriginId] = useState('');
  const [bfHistoryMode, setBfHistoryMode] = useState<'signal_operational' | 'signal_recorded' | 'model_snapshot' | 'model_recorded'>('signal_operational');
  const [bfFromDate, setBfFromDate] = useState(() => new Date(Date.now() - 24 * 3600_000).toISOString().slice(0, 16));
  const [bfToDate, setBfToDate] = useState(() => new Date().toISOString().slice(0, 16));
  const [bfSourceFilter, setBfSourceFilter] = useState('');
  const [bfPreview, setBfPreview] = useState<BackfillCoveragePreview | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const loadPolicy = useCallback(async (edgeId: string) => {
    if (!edgeId) return;
    try {
      const p = await getEdgePolicy(edgeId);
      setPolicy(p);
      setDraftMode(p.default_mode);
      setDraftRules(p.rules || []);
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Failed to load Edge policy.');
    }
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [s, prog, bf] = await Promise.all([
        getSyncStatus(),
        getSyncProgress(),
        listBackfillJobs(),
      ]);
      setStatus(s);
      setProgress(prog);
      setBackfills(bf.items || []);
      const edges = s.edges || [];
      const firstId = selectedEdgeId && edges.some((e) => e.id === selectedEdgeId) ? selectedEdgeId : edges[0]?.id || '';
      if (firstId) {
        setSelectedEdgeId(firstId);
        if (!bfOriginId) {
          const match = edges.find((e) => e.id === firstId);
          if (match) setBfOriginId(match.origin_installation_id);
        }
        await loadPolicy(firstId);
      }
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Failed to load synchronization status.');
    } finally {
      setLoading(false);
    }
  }, [selectedEdgeId, bfOriginId, loadPolicy]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleEdgeSelect = async (edgeId: string) => {
    setSelectedEdgeId(edgeId);
    setError(null);
    await loadPolicy(edgeId);
  };

  const handleSavePolicy = async () => {
    if (!selectedEdgeId || !policy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const saved = await saveEdgePolicy(selectedEdgeId, {
        expected_revision: policy.revision,
        default_mode: draftMode,
        rules: draftRules,
      });
      setPolicy(saved);
      setDraftMode(saved.default_mode);
      setDraftRules(saved.rules || []);
      setNotice(`Saved policy revision R${saved.revision} (desired -> Edge sync).`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Could not save policy.');
    } finally {
      setBusy(false);
    }
  };

  const handleAddRule = () => {
    const id = ruleId.trim();
    if (!id) return;
    setDraftRules((prev) => [
      ...prev.filter((r) => !(r.selector_kind === ruleKind && r.selector_id === id)),
      { selector_kind: ruleKind, selector_id: id, mode: ruleMode },
    ]);
    setRuleId('');
  };

  const handleEdgePauseToggle = async () => {
    if (!status) return;
    setBusy(true);
    try {
      const updated = status.paused ? await resumeEdgeSync() : await pauseEdgeSync();
      setStatus(updated);
      setNotice(updated.paused ? 'Sync delivery paused.' : 'Sync delivery resumed.');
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

  const handlePreviewBackfill = async () => {
    setBusy(true);
    setError(null);
    try {
      const fromTs = new Date(bfFromDate);
      const toTs = new Date(bfToDate);
      const selector: Record<string, unknown> = {};
      if (bfSourceFilter.trim()) {
        if (bfHistoryMode.startsWith('model_')) {
          selector.model_ids = bfSourceFilter.split(',').map((s) => s.trim()).filter(Boolean);
        } else {
          selector.signal_ids = bfSourceFilter.split(',').map((s) => s.trim()).filter(Boolean);
        }
      }
      const res = await previewBackfillCoverage({
        origin_installation_id: bfOriginId || undefined,
        history_mode: bfHistoryMode,
        from_ts: fromTs.toISOString(),
        to_ts: toTs.toISOString(),
        selector,
      });
      setBfPreview(res);
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Could not preview backfill coverage.');
    } finally {
      setBusy(false);
    }
  };

  const handleCreateBackfill = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const fromTs = bfFromDate ? new Date(bfFromDate) : new Date(Date.now() - Math.max(1, Number(bfHours) || 24) * 3600_000);
      const toTs = bfToDate ? new Date(bfToDate) : new Date();
      const selector: Record<string, unknown> = {};
      if (bfSourceFilter.trim()) {
        if (bfHistoryMode.startsWith('model_')) {
          selector.model_ids = bfSourceFilter.split(',').map((s) => s.trim()).filter(Boolean);
        } else {
          selector.signal_ids = bfSourceFilter.split(',').map((s) => s.trim()).filter(Boolean);
        }
      }
      await createBackfillJob({
        origin_installation_id: bfOriginId || undefined,
        history_mode: bfHistoryMode,
        from_ts: fromTs.toISOString(),
        to_ts: toTs.toISOString(),
        selector,
      });
      setNotice(`Created ${bfHistoryMode} backfill job.`);
      setBfPreview(null);
      await load();
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Could not create backfill job.');
    } finally {
      setBusy(false);
    }
  };

  const handleCancelBackfill = async (jobId: string) => {
    setBusy(true);
    try {
      await cancelBackfillJob(jobId);
      setNotice('Backfill job canceled.');
      await load();
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Could not cancel backfill job.');
    } finally {
      setBusy(false);
    }
  };

  const isCenter = (profile?.role || status?.role) === 'CENTER';

  return (
    <div className="space-y-5 pb-10 animate-in fade-in duration-200">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="fx-page-title">Synchronization</h1>
          <p className="fx-page-subtitle">
            {isCenter
              ? 'Fleet replication policies, checkpoints, and historical backfill jobs.'
              : 'Local Edge replication scope, catalog synchronization, and delivery checkpoints.'}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="primary" size="sm" icon={<Zap className="w-3.5 h-3.5" />} onClick={() => void handleRunSyncNow()} disabled={busy}>
            Run Sync Now
          </Button>
          <Button variant="secondary" icon={<RefreshCw className="w-4 h-4" />} onClick={() => void load()} disabled={loading}>
            Refresh
          </Button>
        </div>
      </div>

      {notice && <div role="status" className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-[13px] text-emerald-800">{notice}</div>}
      {error && <div role="alert" className="rounded-xl border border-red-200 bg-red-50 px-4 py-2.5 text-[13px] text-red-700">{error}</div>}

      <div className="flex gap-2 border-b border-[#E3EAF3]">
        {(['policies', 'progress', 'backfill'] as const).map((t) => (
          <button
            key={t}
            type="button"
            onClick={() => setTab(t)}
            className={`px-4 py-2 text-[13px] font-semibold capitalize border-b-2 transition ${
              tab === t ? 'border-[#0B2545] text-[#0B2545]' : 'border-transparent text-[#657794] hover:text-[#111B37]'
            }`}
          >
            {t}
          </button>
        ))}
      </div>

      {loading && !status ? (
        <Card className="p-8 flex items-center justify-center gap-2 text-[13px] text-[#657794]">
          <Loader2 className="w-4 h-4 animate-spin" /> Loading synchronization summary…
        </Card>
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
                <div>
                  <div className="flex items-center gap-2 flex-wrap">
                    <h2 className="text-[16px] font-bold text-[#111B37]">Target: {status.center?.label}</h2>
                    <Badge variant={status.effective_paused || status.paused ? 'warning' : 'good'}>
                      {status.effective_paused || status.paused ? 'Effective Paused' : 'Active'}
                    </Badge>
                    {status.local_paused && <Badge variant="warning">Local Paused</Badge>}
                    {status.center_paused && <Badge variant="warning">Center Paused</Badge>}
                  </div>
                  <p className="text-[12px] text-[#657794] font-mono mt-0.5">{status.center?.endpoint}</p>
                </div>
                <div className="flex gap-2">
                  <Button variant="primary" size="sm" onClick={() => void handlePushCatalog()} disabled={busy || status.paused}>
                    Push Catalog Snapshot
                  </Button>
                  <Button
                    variant="secondary"
                    size="sm"
                    icon={status.paused ? <Play className="w-3.5 h-3.5" /> : <Pause className="w-3.5 h-3.5" />}
                    onClick={() => void handleEdgePauseToggle()}
                    disabled={busy}
                  >
                    {status.paused ? 'Resume' : 'Pause'}
                  </Button>
                </div>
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
                  value={selectedEdgeId}
                  onChange={(e) => void handleEdgeSelect(e.target.value)}
                  className="px-3 py-1.5 rounded-lg border border-[#CBD5E1] text-[13px] bg-white text-[#111B37]"
                >
                  {(status?.edges || []).map((e) => (
                    <option key={e.id} value={e.id}>{e.label} ({e.link_status})</option>
                  ))}
                </select>
              </div>

              {policy ? (
                <div className="space-y-4 pt-2 border-t border-[#E3EAF3]">
                  <div className="flex flex-wrap items-center gap-4 text-[12px] text-[#657794]">
                    <span>Desired revision: <strong className="text-[#111B37]">R{policy.desired_revision}</strong></span>
                    <span>Applied revision: <strong className="text-[#111B37]">R{policy.applied_revision}</strong></span>
                    <Badge variant={policy.applied_revision >= policy.desired_revision ? 'good' : 'warning'}>{policy.status}</Badge>
                  </div>

                  <div className="flex flex-wrap items-end gap-3">
                    <div>
                      <label className="block text-[11px] font-bold uppercase text-[#657794] mb-1">Default Mode</label>
                      <select
                        aria-label="Default policy mode"
                        value={draftMode}
                        onChange={(e) => setDraftMode(e.target.value as PolicyMode)}
                        className="px-3 py-1.5 rounded-lg border border-[#CBD5E1] text-[13px] bg-white text-[#111B37]"
                      >
                        <option value="LOCAL_ONLY">LOCAL_ONLY</option>
                        <option value="LATEST">LATEST</option>
                        <option value="FULL_HISTORY">FULL_HISTORY</option>
                      </select>
                    </div>
                    <Button variant="primary" size="sm" icon={<Save className="w-3.5 h-3.5" />} onClick={() => void handleSavePolicy()} disabled={busy}>
                      Save Policy
                    </Button>
                  </div>

                  <div className="space-y-2 pt-2 border-t border-[#EEF2F7]">
                    <div className="text-[12px] font-bold text-[#111B37]">Selector Overrides ({draftRules.length})</div>
                    <div className="flex flex-wrap gap-2">
                      <select value={ruleKind} onChange={(e) => setRuleKind(e.target.value as 'resource' | 'signal' | 'model')} className="px-2.5 py-1.5 border border-[#CBD5E1] rounded-lg text-[12px]">
                        <option value="signal">Signal UUID</option>
                        <option value="resource">Resource UUID</option>
                        <option value="model">Model UUID</option>
                      </select>
                      <input
                        type="text"
                        placeholder="Target UUID"
                        value={ruleId}
                        onChange={(e) => setRuleId(e.target.value)}
                        className="px-2.5 py-1.5 border border-[#CBD5E1] rounded-lg text-[12px] font-mono w-72"
                      />
                      <select value={ruleMode} onChange={(e) => setRuleMode(e.target.value as PolicyMode)} className="px-2.5 py-1.5 border border-[#CBD5E1] rounded-lg text-[12px]">
                        <option value="LOCAL_ONLY">LOCAL_ONLY</option>
                        <option value="LATEST">LATEST</option>
                        <option value="FULL_HISTORY">FULL_HISTORY</option>
                      </select>
                      <Button variant="secondary" size="sm" icon={<Plus className="w-3.5 h-3.5" />} onClick={handleAddRule}>
                        Add Rule
                      </Button>
                    </div>
                    {draftRules.length > 0 && (
                      <div className="divide-y divide-[#EEF2F7] border border-[#E3EAF3] rounded-lg">
                        {draftRules.map((r, idx) => (
                          <div key={`${r.selector_kind}:${r.selector_id}:${idx}`} className="px-3 py-2 flex items-center justify-between text-[12px]">
                            <span className="font-mono">{r.selector_kind}: {r.selector_id} {'->'} <strong>{r.mode}</strong></span>
                            <button type="button" onClick={() => setDraftRules((p) => p.filter((_, i) => i !== idx))} className="text-red-600 hover:underline flex items-center gap-1">
                              <Trash2 className="w-3.5 h-3.5" /> Remove
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              ) : (
                <div className="text-[13px] text-[#94A3B8]">No paired Edge nodes available yet.</div>
              )}
            </Card>

            <Card className="overflow-hidden">
              <div className="px-5 py-3.5 border-b border-[#E3EAF3] flex items-center justify-between">
                <h2 className="text-[15px] font-bold text-[#111B37]">Fleet Synchronization Status</h2>
                <span className="text-[12px] text-[#657794]">{status?.summary?.total ?? 0} Edges</span>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-[13px]">
                  <thead className="bg-[#F8FAFC] border-b border-[#E3EAF3] text-[11px] font-bold uppercase tracking-wider text-[#657794]">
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
                      <tr><td colSpan={5} className="px-4 py-6 text-center text-[#94A3B8]">No paired Edge nodes yet.</td></tr>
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
              <div className="text-[13px] text-[#94A3B8]">No outbox/inbox items recorded yet.</div>
            ) : (
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                {(progress?.stream_counts || []).map((c, idx) => (
                  <div key={`${c.stream_kind}:${c.state}:${idx}`} className="p-3 rounded-lg border border-[#E3EAF3] bg-[#F8FAFC] text-[12px]">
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
                <thead className="bg-[#F8FAFC] border-b border-[#E3EAF3] text-[11px] font-bold uppercase text-[#657794]">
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
                    <tr><td colSpan={5} className="px-4 py-6 text-center text-[#94A3B8]">No active stream checkpoints yet.</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          </Card>
        </div>
      ) : (
        <div className="space-y-4">
          <Card className="p-5 space-y-4">
            <h2 className="text-[15px] font-bold text-[#111B37]">New Backfill Job</h2>
            <form onSubmit={(e) => void handleCreateBackfill(e)} className="space-y-3">
              <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                {isCenter && (
                  <div>
                    <label className="block text-[11px] font-bold uppercase text-[#657794] mb-1">Origin Edge</label>
                    <select value={bfOriginId} onChange={(e) => setBfOriginId(e.target.value)} className="w-full px-3 py-1.5 border border-[#CBD5E1] rounded-lg text-[12px]">
                      {(status?.edges || []).map((ed) => (
                        <option key={ed.origin_installation_id} value={ed.origin_installation_id}>{ed.label}</option>
                      ))}
                    </select>
                  </div>
                )}
                <div>
                  <label className="block text-[11px] font-bold uppercase text-[#657794] mb-1">History Representation</label>
                  <select
                    value={bfHistoryMode}
                    onChange={(e) => setBfHistoryMode(e.target.value as typeof bfHistoryMode)}
                    className="w-full px-3 py-1.5 border border-[#CBD5E1] rounded-lg text-[12px]"
                  >
                    <option value="signal_operational">Signal operational history</option>
                    <option value="signal_recorded">Signal managed history</option>
                    <option value="model_snapshot">Data Model snapshots</option>
                    <option value="model_recorded">Recorded Model Fields</option>
                  </select>
                </div>
                <div>
                  <label className="block text-[11px] font-bold uppercase text-[#657794] mb-1">Data Source IDs (optional)</label>
                  <input
                    value={bfSourceFilter}
                    onChange={(e) => setBfSourceFilter(e.target.value)}
                    placeholder="All sources (or comma-separated UUIDs)"
                    className="w-full px-3 py-1.5 border border-[#CBD5E1] rounded-lg text-[12px]"
                  />
                </div>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-3 gap-3 items-end">
                <div>
                  <label className="block text-[11px] font-bold uppercase text-[#657794] mb-1">From</label>
                  <input
                    type="datetime-local"
                    value={bfFromDate}
                    onChange={(e) => setBfFromDate(e.target.value)}
                    className="w-full px-3 py-1.5 border border-[#CBD5E1] rounded-lg text-[12px]"
                  />
                </div>
                <div>
                  <label className="block text-[11px] font-bold uppercase text-[#657794] mb-1">To</label>
                  <input
                    type="datetime-local"
                    value={bfToDate}
                    onChange={(e) => setBfToDate(e.target.value)}
                    className="w-full px-3 py-1.5 border border-[#CBD5E1] rounded-lg text-[12px]"
                  />
                </div>
                <div className="flex gap-2">
                  <Button type="button" variant="secondary" size="sm" onClick={() => void handlePreviewBackfill()} disabled={busy}>
                    Preview
                  </Button>
                  <Button type="submit" variant="primary" size="sm" disabled={busy}>
                    Start Backfill
                  </Button>
                </div>
              </div>
            </form>

            {bfPreview && (
              <div className="rounded-xl border border-[#CBD5E1] bg-[#F8FAFC] p-3.5 text-[12px] grid grid-cols-2 md:grid-cols-4 gap-3">
                <div>
                  <div className="text-[11px] font-bold uppercase text-[#657794]">Local Retained Range</div>
                  <div className="font-mono text-[#111B37]">
                    {bfPreview.local_retained_range.from ? new Date(bfPreview.local_retained_range.from).toLocaleString() : '—'}
                    {' → '}
                    {bfPreview.local_retained_range.to ? new Date(bfPreview.local_retained_range.to).toLocaleString() : '—'}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] font-bold uppercase text-[#657794]">Already Replicated Range</div>
                  <div className="font-mono text-[#111B37]">
                    {bfPreview.already_replicated_range.from ? new Date(bfPreview.already_replicated_range.from).toLocaleString() : '—'}
                    {' → '}
                    {bfPreview.already_replicated_range.to ? new Date(bfPreview.already_replicated_range.to).toLocaleString() : '—'}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] font-bold uppercase text-[#657794]">Estimated Missing Records</div>
                  <div className="font-mono font-bold text-[#0B2545]">{bfPreview.estimated_missing_records ?? '—'}</div>
                </div>
                <div>
                  <div className="text-[11px] font-bold uppercase text-[#657794]">Policy Exclusions</div>
                  <div className="font-mono font-bold text-[#111B37]">{bfPreview.policy_exclusions}</div>
                </div>
              </div>
            )}
          </Card>

          <Card className="overflow-hidden">
            <div className="px-5 py-3.5 border-b border-[#E3EAF3]">
              <h2 className="text-[15px] font-bold text-[#111B37]">Backfill Jobs</h2>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-[12px]">
                <thead className="bg-[#F8FAFC] border-b border-[#E3EAF3] text-[11px] font-bold uppercase text-[#657794]">
                  <tr>
                    <th className="px-4 py-2.5">Mode</th>
                    <th className="px-4 py-2.5">Window</th>
                    <th className="px-4 py-2.5">Status</th>
                    <th className="px-4 py-2.5">Produced / Known</th>
                    <th className="px-4 py-2.5 text-right">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#EEF2F7]">
                  {backfills.map((j) => (
                    <tr key={j.id}>
                      <td className="px-4 py-2.5 font-mono">{j.history_mode}</td>
                      <td className="px-4 py-2.5">{new Date(j.from_ts).toLocaleString()} {'->'} {new Date(j.to_ts).toLocaleString()}</td>
                      <td className="px-4 py-2.5"><Badge variant={j.status === 'COMPLETE' ? 'good' : j.status === 'FAILED' ? 'error' : 'info'}>{j.status}</Badge></td>
                      <td className="px-4 py-2.5 font-mono">{j.produced_count} / {j.known_count ?? '—'}</td>
                      <td className="px-4 py-2.5 text-right">
                        {j.status === 'QUEUED' || j.status === 'RUNNING' ? (
                          <Button variant="secondary" size="sm" onClick={() => void handleCancelBackfill(j.id)} disabled={busy}>Cancel</Button>
                        ) : '—'}
                      </td>
                    </tr>
                  ))}
                  {backfills.length === 0 && (
                    <tr><td colSpan={5} className="px-4 py-6 text-center text-[#94A3B8]">No backfill jobs created yet.</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          </Card>
        </div>
      )}
    </div>
  );
};