import React, { useCallback, useEffect, useState } from 'react';
import { Loader2, Pause, Play, RefreshCw } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { Badge } from '../../components/common/Badge';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { useInstallation } from '../../features/installation';
import {
  getSyncStatus,
  pauseEdgeSync,
  pushCatalogNow,
  resumeEdgeSync,
  type SyncStatusResponse,
} from '../../features/edge';
import { translateApiError } from '../../utils/apiErrors';

export const SynchronizationPage: React.FC = () => {
  const navigate = useNavigate();
  const { profile } = useInstallation();
  const [status, setStatus] = useState<SyncStatusResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setStatus(await getSyncStatus());
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Failed to load synchronization status.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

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

  return (
    <div className="space-y-5 pb-10 animate-in fade-in duration-200">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="fx-page-title">Synchronization</h1>
          <p className="fx-page-subtitle">
            {profile?.role === 'CENTER'
              ? 'Fleet replication overview and catalog checkpoints.'
              : 'Local Edge replication scope, catalog synchronization, and delivery state.'}
          </p>
        </div>
        <Button variant="secondary" icon={<RefreshCw className="w-4 h-4" />} onClick={() => void load()} disabled={loading}>
          Refresh
        </Button>
      </div>

      {notice && <div role="status" className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-[13px] text-emerald-800">{notice}</div>}
      {error && <div role="alert" className="rounded-xl border border-red-200 bg-red-50 px-4 py-2.5 text-[13px] text-red-700">{error}</div>}

      {loading && !status ? (
        <Card className="p-8 flex items-center justify-center gap-2 text-[13px] text-[#657794]">
          <Loader2 className="w-4 h-4 animate-spin" /> Loading synchronization summary…
        </Card>
      ) : status?.role === 'EDGE' ? (
        !status.paired ? (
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
                <div className="flex items-center gap-2">
                  <h2 className="text-[16px] font-bold text-[#111B37]">Target: {status.center?.label}</h2>
                  <Badge variant={status.paused ? 'warning' : 'good'}>{status.paused ? 'Paused' : 'Active'}</Badge>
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
                  <th className="px-4 py-2.5">Last Catalog Sync</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#EEF2F7]">
                {(status?.edges || []).map((e) => (
                  <tr key={e.id} onClick={() => navigate(`/edge/instances/${encodeURIComponent(e.id)}`)} className="hover:bg-[#F8FAFC] cursor-pointer">
                    <td className="px-4 py-2.5 font-semibold text-[#111B37]">{e.label}</td>
                    <td className="px-4 py-2.5"><Badge variant={e.link_status === 'ONLINE' ? 'good' : 'error'}>{e.link_status}</Badge></td>
                    <td className="px-4 py-2.5">{e.sync_state}</td>
                    <td className="px-4 py-2.5 font-mono">R{e.catalog_revision}</td>
                    <td className="px-4 py-2.5 text-[12px] text-[#657794]">
                      {e.last_successful_sync_at ? new Date(e.last_successful_sync_at).toLocaleString() : 'Pending'}
                    </td>
                  </tr>
                ))}
                {(status?.edges?.length ?? 0) === 0 && (
                  <tr><td colSpan={5} className="px-4 py-6 text-center text-[#94A3B8]">No paired Edge nodes yet.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </div>
  );
};
