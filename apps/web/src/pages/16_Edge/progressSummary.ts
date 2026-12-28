import type { FleetEdgeItem, SyncProgressResponse, SyncStatusResponse } from '../../features/edge';
import { queueOrigin } from './syncRequests';

type QueueEntry = SyncProgressResponse['stream_counts'][number];
type Checkpoint = SyncProgressResponse['checkpoints'][number];

export function syncStateLabel(edge: Pick<FleetEdgeItem, 'sync_state' | 'sync_progress' | 'link_status'>) {
  // Older peers can report UP_TO_DATE while a live batch is still in flight.
  if (edge.link_status === 'ONLINE' && edge.sync_progress === 'TRANSMITTING'
      && (edge.sync_state === 'CATCHING_UP' || edge.sync_state === 'UP_TO_DATE')) {
    return 'Transmitting';
  }
  if (edge.sync_state !== 'UP_TO_DATE') return edge.sync_state;
  if (edge.link_status !== 'ONLINE') return 'Unknown';
  return edge.sync_progress === 'EMPTY' ? 'No pending sends' : 'Unknown';
}

export function peerName(status: SyncStatusResponse | null, peer?: string) {
  if (peer && peer === status?.center?.installation_id) return status.center.label;
  return queueOrigin(status, peer);
}

export function activeRows(progress: SyncProgressResponse) {
  const states = progress.role === 'CENTER'
    ? ['RECEIVED', 'WAITING_METADATA', 'APPLYING'] : ['READY', 'IN_FLIGHT', 'RECEIPTED'];
  return progress.stream_counts.filter(row => states.includes(row.state));
}

export function oldestAge(rows: QueueEntry[], sampledAt?: string) {
  if (!rows.length || !sampledAt || rows.some(row => !row.oldest_at)) return '—';
  const oldest = rows.reduce((at, row) => Math.min(at, Date.parse(row.oldest_at!)), Infinity);
  const seconds = Math.floor((Date.parse(sampledAt) - oldest) / 1000);
  if (!Number.isFinite(seconds)) return '—';
  if (seconds < 0) return 'Clock skew';
  if (seconds < 60) return `${seconds}s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
  return `${Math.floor(seconds / 3600)}h ${Math.floor(seconds / 60) % 60}m`;
}

export function checkpointSummary(row: Checkpoint) {
  const first = row.first_applied_after_break;
  return {
    received: row.received_after_break == null ? null : row.contiguous_received + row.received_after_break,
    applied: row.applied_after_break == null ? null : row.contiguous_applied + row.applied_after_break,
    breakStart: first == null ? null : row.contiguous_applied + 1,
    resumes: first ?? null,
    historicalLive: row.live_transport === 'WSS_V1' && ['latest_signal', 'latest_model'].includes(row.stream_kind),
  };
}
