import React, { useCallback, useEffect, useState } from 'react';
import { CheckCircle2, RefreshCw, ShieldAlert } from 'lucide-react';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { Badge } from '../../components/common/Badge';
import { useInstallation } from '../../features/installation';
import { getSyncStatus, type SyncStatusResponse } from '../../features/edge';
import { translateApiError } from '../../utils/apiErrors';

export const ReplicationHealthPage: React.FC = () => {
  const { profile } = useInstallation();
  const [status, setStatus] = useState<SyncStatusResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setStatus(await getSyncStatus());
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Could not load replication health.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const incidents = (status?.edges || []).filter(
    (e) => e.link_status !== 'ONLINE' || e.enrollment_state === 'REVOKED' || e.mount_status === 'SCOPE_CONFLICT',
  );

  return (
    <div className="space-y-5 pb-10 animate-in fade-in duration-200">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="fx-page-title">Sync Health</h1>
          <p className="fx-page-subtitle">Security posture, link status, and catalog/sync health checks.</p>
        </div>
        <Button variant="secondary" icon={<RefreshCw className="w-4 h-4" />} onClick={() => void load()} disabled={loading}>
          Refresh
        </Button>
      </div>

      {error && <div role="alert" className="rounded-xl border border-red-200 bg-red-50 px-4 py-2.5 text-[13px] text-red-700">{error}</div>}

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <Card className="p-4 space-y-1 text-[13px]">
          <div className="text-[11px] font-bold uppercase text-[#657794]">Node Role</div>
          <div className="font-bold text-[#111B37]">{profile?.role || status?.role || '—'}</div>
        </Card>
        <Card className="p-4 space-y-1 text-[13px]">
          <div className="text-[11px] font-bold uppercase text-[#657794]">TLS Identity</div>
          <div className="font-mono text-[11px] text-[#111B37] break-all">
            {profile?.tls_fingerprint || status?.tls_fingerprint || 'Not provisioned'}
          </div>
        </Card>
        <Card className="p-4 space-y-1 text-[13px]">
          <div className="text-[11px] font-bold uppercase text-[#657794]">Replication Status</div>
          <div className="font-bold text-[#111B37]">
            {status?.role === 'EDGE' ? (status.paired ? status.link_status : 'Standalone (Unpaired)') : `${status?.summary?.online ?? 0} / ${status?.summary?.total ?? 0} Online`}
          </div>
        </Card>
      </div>

      <Card className="p-5 space-y-3">
        <h2 className="text-[15px] font-bold text-[#111B37]">Active Link &amp; Security Findings</h2>
        {incidents.length === 0 ? (
          <div className="flex items-center gap-2 text-[13px] text-emerald-700 py-3">
            <CheckCircle2 className="w-4 h-4 shrink-0" />
            <span>No synchronization or trust issues detected.</span>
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
                <div className="flex gap-2">
                  <Badge variant="error">{e.link_status}</Badge>
                  {e.mount_status === 'SCOPE_CONFLICT' && <Badge variant="warning">SCOPE_CONFLICT</Badge>}
                </div>
              </div>
            ))}
          </div>
        )}
      </Card>
    </div>
  );
};
