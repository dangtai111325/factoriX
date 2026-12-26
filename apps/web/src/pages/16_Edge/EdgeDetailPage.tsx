import { useReplicationAccess } from './useReplicationAccess';
import { useStatusRefresh } from './useStatusRefresh';
import React, { useCallback, useState } from 'react';
import {
  ArrowLeft,
  Loader2,
  Pause,
  Play,
  RefreshCw,
  RotateCw,
  ShieldOff,
  Unlink,
} from 'lucide-react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { Badge } from '../../components/common/Badge';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { useApp } from '../../store/AppContext';
import { EdgeMountPreview } from '../../features/edge/EdgeMountPreview';
import {
  detachMount,
  getFleetEdgeDetail,
  getFleetEdgeMirrors,
  pauseFleetEdge,
  resumeFleetEdge,
  revokeFleetEdge,
  rotateFleetEdgeCredential,
  testFleetEdge,
  type EdgeMirrorTabsResponse,
  type FleetEdgeItem,
} from '../../features/edge';
import { notifyCatalogChanged } from '../../lib/catalogSync';
import { translateApiError } from '../../utils/apiErrors';

const detailTabs = ['overview', 'resources', 'data', 'dashboards', 'storage'] as const;
type DetailTab = typeof detailTabs[number];

export const EdgeDetailPage: React.FC = () => {
  const { manageFleet } = useReplicationAccess();
  const { edgeId } = useParams<{ edgeId: string }>();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const { resources: centerResources } = useApp();

  const tab = detailTabs.find(item => item === searchParams.get('tab')) ?? 'overview';
  const [edge, setEdge] = useState<FleetEdgeItem | null>(null);
  const [mirrors, setMirrors] = useState<EdgeMirrorTabsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const [mountOpen, setMountOpen] = useState(false);
  const [revokeOpen, setRevokeOpen] = useState(false);

  const read = useCallback(async () => {
    if (!edgeId) throw new Error('Select an Edge to load its details.');
    const [detail, mir] = await Promise.all([getFleetEdgeDetail(edgeId), getFleetEdgeMirrors(edgeId)]);
    return () => {
      setEdge(detail);
      setMirrors(mir);
    };
  }, [edgeId]);
  const { load, loading, refreshStatus } = useStatusRefresh(read, busy || mountOpen || revokeOpen);

  const setTab = (next: DetailTab) => setSearchParams({ tab: next });

  const handleTest = async () => {
    if (!edgeId) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await testFleetEdge(edgeId);
      if (res.reachable && res.tls_verified) setNotice('Edge reachable and TLS fingerprint matched.');
      else setError('Edge test failed.');
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Connection test failed.');
    } finally {
      setBusy(false);
    }
  };

  const handlePauseResume = async () => {
    if (!edge || !edgeId) return;
    setBusy(true);
    setError(null);
    try {
      const updated = edge.desired_paused ? await resumeFleetEdge(edgeId) : await pauseFleetEdge(edgeId);
      setEdge(updated);
      notifyCatalogChanged('edge');
      setNotice(updated.desired_paused ? 'Sync paused for this Edge.' : 'Sync resumed for this Edge.');
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Could not update sync state.');
    } finally {
      setBusy(false);
    }
  };

  const handleRotate = async () => {
    if (!edgeId) return;
    setBusy(true);
    try {
      const res = await rotateFleetEdgeCredential(edgeId);
      notifyCatalogChanged('edge');
      setNotice(`Rotated credential to key version ${String(res.key_version)}.`);
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Rotation failed.');
    } finally {
      setBusy(false);
    }
  };

  const handleRevoke = async () => {
    if (!edgeId) return;
    setBusy(true);
    try {
      const updated = await revokeFleetEdge(edgeId);
      setEdge(updated);
      notifyCatalogChanged('edge');
      setRevokeOpen(false);
      setNotice('Edge trust revoked. Historical replicas were retained.');
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Revoke failed.');
    } finally {
      setBusy(false);
    }
  };

  const handleDetach = async () => {
    if (!edgeId) return;
    setBusy(true);
    try {
      await detachMount(edgeId);
      notifyCatalogChanged('edge');
      setNotice('Edge detached from Center hierarchy (mapped replicas preserved).');
      await load();
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Detach failed.');
    } finally {
      setBusy(false);
    }
  };

  if (loading && edge?.id !== edgeId) {
    return (
      <div role="status" className="py-16 flex items-center justify-center gap-2 text-[13px] text-[#657794]">
        <Loader2 className="w-4 h-4 animate-spin" /> Loading Edge details…
      </div>
    );
  }

  if (!edge || edge.id !== edgeId) {
    return (
      <Card className="p-6 space-y-3">
        {refreshStatus}
        <div className="flex flex-wrap gap-2">
          <Button variant="secondary" onClick={() => navigate('/edge/instances')}>Edge Instances</Button>
          <Button onClick={() => void load()}>Retry</Button>
        </div>
      </Card>
    );
  }

  const health = (edge?.health_summary ?? {}) as Record<string, unknown>;
  const axes = health.axes as Record<string, Record<string, unknown>> | undefined;
  const axisValue = (axis: string, key: string, fallback?: unknown) => String(axes?.[axis]?.[key] ?? fallback ?? '—');
  const axisHealth = (axis: string, key: string) => {
    const value = axes?.[axis]?.[key];
    return value === true ? 'OK' : value === false ? 'Unavailable' : '—';
  };
  const pauseReasons = [
    health.local_paused && 'Local Paused',
    health.center_paused && 'Center Paused',
    health.security_suspended && 'Security Suspended',
  ].filter(Boolean);
  const syncAxes = (axes?.sync_health ?? {}) as Record<string, unknown>;
  const metricNumber = (value: unknown): number | null =>
    typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
  const pendingCount = metricNumber(syncAxes.pending_outbox);
  const pendingStreams = metricNumber(syncAxes.pending_streams);
  const oldestPending = metricNumber(syncAxes.oldest_pending_s);
  const pendingDisplay =
    pendingCount !== null
      ? String(pendingCount)
      : pendingStreams !== null && pendingStreams > 0
        ? `${String(pendingStreams)} stream${pendingStreams === 1 ? '' : 's'}`
        : '—';
  const syncProgress = edge?.sync_progress;
  const syncProgressText = (() => {
    if (!syncProgress || syncProgress === 'UNKNOWN') return 'Unknown — not measured yet';
    if (syncProgress === 'REVOKED') return 'Revoked — trust is revoked';
    if (syncProgress === 'PAUSED') return 'Paused — synchronization is paused';
    if (syncProgress === 'EMPTY') return 'Empty — no pending queue measured';
    if (syncProgress === 'CATCHING_UP') {
      const reasons: string[] = [];
      if (oldestPending !== null && oldestPending > 12) reasons.push(`oldest pending ${oldestPending.toFixed(1)} s > 12 s`);
      if (pendingCount !== null && pendingCount > 500) reasons.push(`${pendingCount} pending > 500`);
      return `Catching up — ${reasons.length ? reasons.join('; ') : 'delivery is behind'}`;
    }
    const details: string[] = [];
    if (pendingCount !== null) details.push(`${pendingCount} pending`);
    else if (pendingStreams !== null && pendingStreams > 0) details.push(`${pendingStreams} stream${pendingStreams === 1 ? '' : 's'} with pending head`);
    if (oldestPending !== null) details.push(`oldest ${oldestPending.toFixed(1)} s`);
    return `Transmitting normally${details.length ? ` — ${details.join(', ')}` : ''}`;
  })();

  return (
    <div className="space-y-5 pb-10 animate-in fade-in duration-200">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 [overflow-wrap:anywhere]">
          <button
            type="button"
            onClick={() => navigate('/edge/instances')}
            className="inline-flex items-center gap-1 text-[12px] font-semibold text-[#134074] hover:underline mb-1"
          >
            <ArrowLeft className="w-3.5 h-3.5" /> Edge Instances
          </button>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="fx-page-title">{edge?.label || 'Edge Detail'}</h1>
            {edge && <Badge variant={edge.link_status === 'ONLINE' ? 'good' : 'error'}>{edge.link_status}</Badge>}
            {edge && <Badge variant="neutral">{edge.sync_state}</Badge>}
          </div>
          {edge && (
            <p className="text-[12px] text-[#657794] font-mono mt-0.5">
              Origin ID: {edge.origin_installation_id} · {edge.peer_endpoint}
            </p>
          )}
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="secondary" size="sm" icon={<RefreshCw className="w-3.5 h-3.5" />} onClick={() => void load()} disabled={busy}>
            Refresh
          </Button>
          {manageFleet && (<>
            <Button variant="secondary" size="sm" onClick={() => void handleTest()} disabled={busy}>
              Test Connection
            </Button>
            <Button
              variant="secondary"
              size="sm"
              icon={edge?.desired_paused ? <Play className="w-3.5 h-3.5" /> : <Pause className="w-3.5 h-3.5" />}
              onClick={() => void handlePauseResume()}
              disabled={busy || edge?.enrollment_state === 'REVOKED'}
            >
              {edge?.desired_paused ? 'Resume' : 'Pause'}
            </Button>
            <Button variant="secondary" size="sm" icon={<RotateCw className="w-3.5 h-3.5" />} onClick={() => void handleRotate()} disabled={busy || edge?.enrollment_state === 'REVOKED'}>
              Rotate Key
            </Button>
            <Button variant="secondary" size="sm" icon={<ShieldOff className="w-3.5 h-3.5 text-red-600" />} onClick={() => setRevokeOpen(true)} disabled={busy || edge?.enrollment_state === 'REVOKED'}>
              Revoke
            </Button>
          </>)}
        </div>
      </div>

      {notice && <div role="status" className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-[13px] text-emerald-800">{notice}</div>}
      {refreshStatus}
      {error && <div role="alert" className="rounded-xl border border-red-200 bg-red-50 px-4 py-2.5 text-[13px] text-red-700">{error}</div>}

      {/* Tabs */}
      <div className="flex flex-wrap gap-1 border-b border-[#E3EAF3]" role="tablist" aria-label="Edge details">
        {detailTabs.map((t) => (
          <button
            key={t}
            type="button"
            role="tab"
            aria-selected={tab === t}
            onClick={() => setTab(t)}
            className={`px-4 py-2 text-[13px] font-semibold border-b-2 transition-colors capitalize ${
              tab === t ? 'border-[#0B2545] text-[#0B2545]' : 'border-transparent text-[#657794] hover:text-[#111B37]'
            }`}
          >
            {t}
          </button>
        ))}
      </div>

      {tab === 'overview' && edge && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <Card className="min-w-0 p-5 space-y-2 text-[13px] [overflow-wrap:anywhere]">
            <h2 className="text-[15px] font-bold text-[#111B37]">Identity &amp; TLS Trust</h2>
            <div><strong>Label:</strong> {edge.label}</div>
            <div><strong>Endpoint:</strong> <span className="font-mono">{edge.peer_endpoint}</span></div>
            <div><strong>Software Version:</strong> {edge.software_version}</div>
            <div><strong>Protocol:</strong> v{edge.protocol_min}–v{edge.protocol_max}</div>
            <div><strong>TLS SHA-256:</strong> <code className="block text-[12px] font-mono break-all mt-1">{edge.tls_fingerprint}</code></div>
          </Card>
          <Card className="min-w-0 p-5 space-y-2 text-[13px] [overflow-wrap:anywhere]">
            <h2 className="text-[15px] font-bold text-[#111B37]">7-Axis Fleet &amp; Sync Health</h2>
            <div><strong>Link Health:</strong> {edge.link_status}</div>
            <div><strong>Runtime Health:</strong> {edge.runtime_health} · Acquisition {axisHealth('runtime_health', 'acquisition_ok')} · Ingestion {axisHealth('runtime_health', 'ingestion_ok')}</div>
            <div><strong>OT Connections:</strong> {axisValue('ot_connection_health', 'healthy', health.healthy_connections)} / {axisValue('ot_connection_health', 'total', health.local_connections)} healthy</div>
            <div><strong>Storage Health:</strong> PostgreSQL {axisHealth('storage_health', 'postgres_ok')} · TDengine {axisHealth('storage_health', 'tdengine_ok')}</div>
            <div><strong>Sync Progress:</strong> {syncProgressText}</div>
            <div><strong>Sync Health:</strong> {pendingDisplay} pending · {axisValue('sync_health', 'pending_bytes')} bytes · {axisValue('sync_health', 'quarantined')} quarantined</div>
            <div><strong>Metadata Health:</strong> Catalog revision {mirrors?.catalog_revision ?? edge.catalog_revision} · {axisValue('metadata_health', 'pushed_catalog_rev')} pushed</div>
            <div><strong>Data Freshness (Edge report):</strong> {axisValue('data_freshness', 'good_signals')} fresh good · {axisValue('data_freshness', 'delayed_signals')} delayed · {axisValue('data_freshness', 'stale_or_bad_signals')} stale / bad · {axisValue('data_freshness', 'no_data_signals')} no data</div>
            <div><strong>Source Quality:</strong> {axisValue('data_freshness', 'source_good_signals')} Good before transport freshness checks</div>
            <div><strong>Oldest Pending:</strong> {oldestPending !== null ? `${oldestPending.toFixed(1)} s` : '—'}</div>
            <div><strong>Pause State:</strong> {pauseReasons.join(' · ') || (health.effective_paused ? 'Paused' : 'Active')}</div>
            <div><strong>Mount Status:</strong> {edge.mount_status} {edge.mount_alias ? `(${edge.mount_alias})` : ''}</div>
            <div><strong>Last Seen:</strong> {edge.last_seen_at ? new Date(edge.last_seen_at).toLocaleString() : 'Never'}</div>
            <div><strong>Last Catalog Sync:</strong> {mirrors?.last_catalog_sync_at ? new Date(mirrors.last_catalog_sync_at).toLocaleString() : 'Pending'}</div>
          </Card>
        </div>
      )}

      {tab === 'resources' && (
        <Card className="p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-[15px] font-bold text-[#111B37]">Mirrored Resources (Read-Only)</h2>
              <p className="text-[12px] text-[#657794]">Mount status: {edge?.mount_status} {edge?.mount_alias ? `· Alias "${edge.mount_alias}"` : ''}</p>
            </div>
            {manageFleet && (
              <div className="flex flex-wrap gap-2">
                {edge?.mount_status === 'ACTIVE' && (
                  <Button variant="secondary" size="sm" icon={<Unlink className="w-3.5 h-3.5" />} onClick={() => void handleDetach()} disabled={busy}>
                    Detach mount
                  </Button>
                )}
                <Button
                  variant="primary"
                  size="sm"
                  onClick={() => setMountOpen(true)}
                  disabled={!edge || edge.enrollment_state === 'REVOKED'}
                >
                  {edge?.mount_status === 'ACTIVE' ? 'Move / Edit Mount' : 'Attach to Asset Hierarchy'}
                </Button>
              </div>
            )}
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left text-[12px]">
              <thead className="bg-[#F8FAFC] border-b border-[#E3EAF3] text-[#657794] uppercase">
                <tr>
                  <th className="px-3 py-2">Name</th>
                  <th className="px-3 py-2">Code</th>
                  <th className="px-3 py-2">Type</th>
                  <th className="px-3 py-2">Mapped Center ID</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#EEF2F7]">
                {(mirrors?.resources || []).map((r) => (
                  <tr key={r.center_id}>
                    <td className="px-3 py-2 font-medium text-[#111B37]">{r.name}</td>
                    <td className="px-3 py-2 font-mono text-[#334568]">{r.code}</td>
                    <td className="px-3 py-2">{r.type_key}</td>
                    <td className="px-3 py-2 font-mono text-[11px] text-[#657794]">{r.center_id}</td>
                  </tr>
                ))}
                {(mirrors?.resources.length ?? 0) === 0 && (
                  <tr><td colSpan={4} className="px-3 py-6 text-center text-fx-muted">No mirrored resources yet.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      {tab === 'data' && (
        <div className="space-y-4">
          <Card className="p-5 space-y-3">
            <h2 className="text-[15px] font-bold text-[#111B37]">Mirrored Connections Summary ({mirrors?.connections.length ?? 0})</h2>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2 text-[12px]">
              {(mirrors?.connections || []).map((c) => (
                <div key={c.center_id} className="rounded-xl border border-[#E3EAF3] p-3">
                  <div className="font-semibold text-[#111B37]">{c.name}</div>
                  <div className="text-[#657794]">{c.protocol.toUpperCase()} · {c.status} · {c.health}</div>
                </div>
              ))}
            </div>
          </Card>

          <Card className="p-5 space-y-3">
            <h2 className="text-[15px] font-bold text-[#111B37]">Mirrored Signals ({mirrors?.signals.length ?? 0})</h2>
            <div className="overflow-x-auto max-h-96">
              <table className="w-full text-left text-[12px]">
                <thead className="bg-[#F8FAFC] border-b border-[#E3EAF3] text-[#657794] uppercase">
                  <tr>
                    <th className="px-3 py-2">Display name</th>
                    <th className="px-3 py-2">Key</th>
                    <th className="px-3 py-2">Type</th>
                    <th className="px-3 py-2">Unit</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#EEF2F7]">
                  {(mirrors?.signals || []).map((s) => (
                    <tr key={s.center_id}>
                      <td className="px-3 py-2 font-medium text-[#111B37]">{s.display_name}</td>
                      <td className="px-3 py-2 font-mono">{s.key}</td>
                      <td className="px-3 py-2">{s.data_type}</td>
                      <td className="px-3 py-2">{s.unit || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>
        </div>
      )}

      {tab === 'dashboards' && (
        <Card className="p-5 space-y-3">
          <h2 className="text-[15px] font-bold text-[#111B37]">Published Edge Dashboards ({mirrors?.dashboards.length ?? 0})</h2>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {(mirrors?.dashboards || []).map((d) => (
              <div key={d.center_id} className="rounded-xl border border-[#E3EAF3] p-4 space-y-1">
                <div className="font-semibold text-[#111B37] [overflow-wrap:anywhere]">{d.name}</div>
                <div className="text-[12px] text-[#657794]">Published Rev {d.published_revision}</div>
              </div>
            ))}
            {(mirrors?.dashboards.length ?? 0) === 0 && (
              <div className="text-[12px] text-fx-muted">No published dashboards replicated from this Edge.</div>
            )}
          </div>
        </Card>
      )}

      {tab === 'storage' && (
        <Card className="p-5 space-y-3">
          <h2 className="text-[15px] font-bold text-[#111B37]">Edge Storage Inventory (Read-Only)</h2>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-[12px]">
              <thead className="bg-[#F8FAFC] border-b border-[#E3EAF3] text-[#657794] uppercase">
                <tr>
                  <th className="px-3 py-2">Logical Name</th>
                  <th className="px-3 py-2">Kind</th>
                  <th className="px-3 py-2">Retention</th>
                  <th className="px-3 py-2">Recorded Sources</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#EEF2F7]">
                {(mirrors?.storage || []).map((st) => (
                  <tr key={st.center_id}>
                    <td className="px-3 py-2 font-medium text-[#111B37]">{st.logical_name}</td>
                    <td className="px-3 py-2">{st.kind}</td>
                    <td className="px-3 py-2">{st.retention_days ? `${st.retention_days} days` : 'Default'}</td>
                    <td className="px-3 py-2 font-mono">{(st as Record<string, unknown>).recorded_sources_count ? String((st as Record<string, unknown>).recorded_sources_count) : '0'}</td>
                  </tr>
                ))}
                {(mirrors?.storage.length ?? 0) === 0 && (
                  <tr><td colSpan={4} className="px-3 py-6 text-center text-fx-muted">No storage inventory reported.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      {manageFleet && mountOpen && edgeId && (
        <EdgeMountPreview
          edgeId={edgeId}
          centerResources={centerResources}
          onClose={() => setMountOpen(false)}
          onSaved={async () => {
            notifyCatalogChanged('edge');
            setNotice('Edge hierarchy updated.');
            await load();
          }}
        />
      )}

      {manageFleet && revokeOpen && edge && (
        <ConfirmDialog
          isOpen={revokeOpen}
          title={`Revoke "${edge.label}"?`}
          message="Revoking invalidates every credential for this Edge immediately. Historical replicated data and mappings stay intact."
          confirmLabel="Revoke trust"
          variant="danger"
          onConfirm={() => void handleRevoke()}
          onCancel={() => setRevokeOpen(false)}
        />
      )}
    </div>
  );
};
