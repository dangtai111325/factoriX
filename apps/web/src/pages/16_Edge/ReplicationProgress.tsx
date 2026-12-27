import React, { useState } from 'react';
import { Badge } from '../../components/common/Badge';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { getSyncProgress, type SyncProgressResponse, type SyncStatusResponse } from '../../features/edge';
import { translateApiError } from '../../utils/apiErrors';
import { activeRows, checkpointSummary, oldestAge, peerName } from './progressSummary';

type Props = { status: SyncStatusResponse | null; progress: SyncProgressResponse | null };
type Counts = SyncProgressResponse['stream_counts'];
const count = (value?: number | null) => value == null ? '—' : value.toLocaleString();
const stamp = (value?: string | null) => value ? new Date(value).toLocaleString() : '—';

function CountsTable({ status, rows, sampledAt, active }: Pick<Props, 'status'> & {
  rows: Counts; sampledAt?: string; active?: boolean;
}) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-[12px]">
        <thead className="bg-[#F8FAFC] border-y border-[#E3EAF3] uppercase text-fx-muted">
          <tr>
            <th className="px-4 py-2.5">Peer / Stream</th>
            <th className="px-4 py-2.5">Epoch</th>
            <th className="px-4 py-2.5">State</th>
            <th className="px-4 py-2.5 text-right">Rows</th>
            <th className="px-4 py-2.5">{active ? 'Oldest wait' : 'Oldest record'}</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-[#EEF2F7]">
          {rows.map(row => {
            const peer = row.origin_installation_id ?? row.peer_installation_id;
            const complete = ['ACKED', 'APPLIED'].includes(row.state);
            const problem = ['REPAIR', 'QUARANTINED', 'GAP', 'WAITING_METADATA'].includes(row.state);
            return (
              <tr key={[peer, row.stream_kind, row.stream_generation, row.source_epoch, row.state].join(':')}>
                <td className="px-4 py-2.5" title={peer}>
                  <div className="font-semibold">{peerName(status, peer)}</div>
                  <div className="font-mono">{row.stream_kind}</div>
                </td>
                <td className="px-4 py-2.5">
                  {row.source_epoch ?? '—'}
                  {row.stream_generation && <div className="font-mono text-fx-muted" title={row.stream_generation}>
                    {row.stream_generation.slice(0, 8)}
                  </div>}
                </td>
                <td className="px-4 py-2.5">
                  <Badge variant={complete ? 'good' : problem ? 'warning' : 'neutral'}>{row.state}</Badge>
                </td>
                <td className="px-4 py-2.5 text-right tabular-nums font-semibold">{count(row.cnt)}</td>
                <td className="px-4 py-2.5 whitespace-nowrap" title={stamp(row.oldest_at)}>
                  {active ? oldestAge([row], sampledAt) : stamp(row.oldest_at)}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function Checkpoints({ status, ledger }: Pick<Props, 'status'> & { ledger: SyncProgressResponse }) {
  return (
    <Card className="overflow-hidden">
      <div className="px-5 py-3.5 space-y-1">
        <h2 className="text-[15px] font-bold text-[#111B37]">Sequence coverage</h2>
        <p className="text-[12px] text-fx-muted">
          Contiguous sequences stop at the first break. Totals include later ranges.
          Policy exclusions can leave breaks even after delivery has finished.
          Use the active queue above for the number waiting.
        </p>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-left text-[12px] tabular-nums">
          <thead className="bg-[#F8FAFC] border-y border-[#E3EAF3] uppercase text-fx-muted">
            <tr>
              <th className="px-4 py-2.5">Peer / Stream</th>
              <th className="px-4 py-2.5">Received / Applied totals</th>
              <th className="px-4 py-2.5">Contiguous received / applied</th>
              <th className="px-4 py-2.5">First break in applied</th>
              <th className="px-4 py-2.5">Applied after break</th>
              <th className="px-4 py-2.5">Updated</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[#EEF2F7]">
            {ledger.checkpoints.map(row => {
              const summary = checkpointSummary(row);
              return (
                <tr key={[row.peer_installation_id, row.stream_kind, row.stream_generation].join(':')}>
                  <td className="px-4 py-2.5">
                    <div className="font-semibold">{peerName(status, row.peer_installation_id)}</div>
                    <div className="font-mono">{row.stream_kind}</div>
                    {summary.historicalLive && <div className="text-fx-muted">Historical queue · Live uses WSS</div>}
                    <details className="text-fx-muted">
                      <summary className="cursor-pointer">Sequence details</summary>
                      <div className="break-all">Peer {row.peer_installation_id}</div>
                      <div className="break-all">Generation {row.stream_generation}</div>
                      <div>Next send sequence {count(row.next_send_seq)}</div>
                    </details>
                  </td>
                  <td className="px-4 py-2.5">{count(summary.received)} / {count(summary.applied)}</td>
                  <td className="px-4 py-2.5">{count(row.contiguous_received)} / {count(row.contiguous_applied)}</td>
                  <td className="px-4 py-2.5">
                    {count(summary.breakStart)}
                    {summary.resumes != null && <div className="text-fx-muted">Resumes at {count(summary.resumes)}</div>}
                  </td>
                  <td className="px-4 py-2.5">{count(row.applied_after_break)}</td>
                  <td className="px-4 py-2.5">{stamp(row.updated_at)}</td>
                </tr>
              );
            })}
            {!ledger.checkpoints.length && <tr><td colSpan={6} className="px-4 py-6 text-center text-fx-muted">No checkpoints recorded.</td></tr>}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

export function ReplicationProgress({ status, progress }: Props) {
  const [snapshot, setSnapshot] = useState<SyncProgressResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const fetchSnapshot = async () => {
    setLoading(true);
    setError('');
    try {
      setSnapshot(await getSyncProgress('ledger'));
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Could not load retained records.');
    } finally {
      setLoading(false);
    }
  };
  if (!progress) return <Card className="p-5 text-[13px] text-fx-muted">Queue measurements unavailable.</Card>;
  const active = activeRows(progress);
  const center = progress.role === 'CENTER';
  const ledger = progress.view === 'active' ? snapshot : progress;
  return (
    <div className="space-y-4">
      <Card className="overflow-hidden">
        <div className="px-5 py-4 space-y-2">
          <h2 className="text-[15px] font-bold text-[#111B37]">{center ? 'Awaiting application at Center' : 'Awaiting delivery or confirmation at Edge'}</h2>
          <div className="flex flex-wrap items-center gap-x-6 gap-y-1 text-[13px] tabular-nums">
            <strong>{count(active.reduce((sum, row) => sum + row.cnt, 0))} in queue</strong>
            <span>Oldest wait <strong>{oldestAge(active, progress.sampled_at)}</strong></span>
            <span className="text-fx-muted">Measured {stamp(progress.sampled_at)}</span>
          </div>
          <p className="text-[12px] text-fx-muted">
            {center ? 'Local inbox: received, waiting for metadata and applying.'
              : 'Local outbox: ready, in flight and awaiting final confirmation.'}
            {' '}Open retained records for other states. An empty queue alone does not prove complete history.
          </p>
        </div>
        {active.length > 0 && <CountsTable status={status} rows={active} sampledAt={progress.sampled_at} active />}
      </Card>
      <Card className="overflow-hidden">
        <div className="px-5 py-4 flex flex-wrap gap-3 items-center justify-between">
          <div className="space-y-1 text-[12px] text-fx-muted">
            <h2 className="text-[15px] font-bold text-[#111B37]">Retained records by state</h2>
            <p>Includes completed, excluded and quarantined records. Loaded separately from the active queue. Refreshes within five seconds may show the same totals. Check the snapshot time.</p>
            {ledger && <p role="status">Snapshot {stamp(ledger.sampled_at)} · {count(ledger.stream_counts.reduce((sum, row) => sum + row.cnt, 0))} retained</p>}
            {error && <p role="alert" className="text-red-700">{error}</p>}
          </div>
          {progress.view === 'active' && (
            <Button size="sm" variant="secondary" onClick={() => void fetchSnapshot()} disabled={loading}>
              {loading ? 'Loading…' : ledger ? 'Refresh totals and checkpoints' : 'Load totals and checkpoints'}
            </Button>
          )}
        </div>
        {ledger && ledger.stream_counts.length > 0 && <CountsTable status={status} rows={ledger.stream_counts} sampledAt={ledger.sampled_at} />}
      </Card>
      {ledger && <Checkpoints status={status} ledger={ledger} />}
    </div>
  );
}
