import React, { useCallback, useEffect, useState } from 'react';
import { CheckCircle2, RefreshCw, RotateCcw, ShieldAlert } from 'lucide-react';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { Badge } from '../../components/common/Badge';
import { useInstallation } from '../../features/installation';
import {
  getSyncStatus,
  listGaps,
  listQuarantine,
  retryQuarantineItem,
  type QuarantineItem,
  type ReplicationGapItem,
  type SyncStatusResponse,
} from '../../features/edge';
import { translateApiError } from '../../utils/apiErrors';

export const ReplicationHealthPage: React.FC = () => {
  const { profile } = useInstallation();
  const [status, setStatus] = useState<SyncStatusResponse | null>(null);
  const [gaps, setGaps] = useState<ReplicationGapItem[]>([]);
  const [quarantine, setQuarantine] = useState<QuarantineItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [st, gp, qt] = await Promise.all([getSyncStatus(), listGaps(), listQuarantine()]);
      setStatus(st);
      setGaps(gp.items || []);
      setQuarantine(qt.items || []);
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Could not load replication health.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const handleRetryQuarantine = async (itemId: string) => {
    setBusyId(itemId);
    setError(null);
    try {
      await retryQuarantineItem(itemId);
      setNotice('Re-queued quarantined item for delivery/materialization.');
      await load();
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Could not retry quarantined item.');
    } finally {
      setBusyId(null);
    }
  };

  const incidents = (status?.edges || []).filter(
    (e) => e.link_status !== 'ONLINE' || e.enrollment_state === 'REVOKED' || e.mount_status === 'SCOPE_CONFLICT',
  );

  return (
    <div className="space-y-5 pb-10 animate-in fade-in duration-200">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="fx-page-title">Sync Health</h1>
          <p className="fx-page-subtitle">Security posture, link status, replication gaps, and quarantine recovery.</p>
        </div>
        <Button variant="secondary" icon={<RefreshCw className="w-4 h-4" />} onClick={() => void load()} disabled={loading}>
          Refresh
        </Button>
      </div>

      {notice && <div role="status" className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-[13px] text-emerald-800">{notice}</div>}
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

      <Card className="overflow-hidden">
        <div className="px-5 py-3.5 border-b border-[#E3EAF3] flex items-center justify-between">
          <h2 className="text-[15px] font-bold text-[#111B37]">Replication Gaps</h2>
          <span className="text-[12px] text-[#657794]">{gaps.length} recorded</span>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-[12px]">
            <thead className="bg-[#F8FAFC] border-b border-[#E3EAF3] text-[11px] font-bold uppercase text-[#657794]">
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
                <tr><td colSpan={5} className="px-4 py-6 text-center text-[#94A3B8]">No replication gaps recorded.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </Card>

      <Card className="overflow-hidden">
        <div className="px-5 py-3.5 border-b border-[#E3EAF3] flex items-center justify-between">
          <h2 className="text-[15px] font-bold text-[#111B37]">Quarantined Records</h2>
          <span className="text-[12px] text-[#657794]">{quarantine.length} quarantined</span>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-[12px]">
            <thead className="bg-[#F8FAFC] border-b border-[#E3EAF3] text-[11px] font-bold uppercase text-[#657794]">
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
                    <Button variant="secondary" size="sm" icon={<RotateCcw className="w-3.5 h-3.5" />} onClick={() => void handleRetryQuarantine(q.id)} disabled={busyId === q.id}>
                      Retry
                    </Button>
                  </td>
                </tr>
              ))}
              {quarantine.length === 0 && (
                <tr><td colSpan={5} className="px-4 py-6 text-center text-[#94A3B8]">Quarantine queue is empty.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
};