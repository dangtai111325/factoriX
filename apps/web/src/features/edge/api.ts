import { api } from '../../api/client';
import type {
  AttachOrMoveMountRequest,
  BackfillCoveragePreview,
  BackfillJobItem,
  EdgeMirrorTabsResponse,
  EdgeMountItem,
  EdgeSyncPolicyResponse,
  ExportScope,
  FleetEdgeItem,
  FleetEdgeListResponse,
  MountedResourceNode,
  MountPreviewRequest,
  MountPreviewResponse,
  PairingCodeResponse,
  PairingStatusResponse,
  PolicyMode,
  ProbeEdgeResponse,
  QuarantinePage,
  ReplicationGapPage,
  SyncPolicyRule,
  SyncProgressResponse,
  SyncStatusResponse,
} from './types';

// ---- Edge & shared sync routes ----

export function getSyncStatus(signal?: AbortSignal): Promise<SyncStatusResponse> {
  return api<SyncStatusResponse>('/api/v1/sync/status', { signal });
}

export function createSyncPairingCode(export_scope?: Partial<ExportScope>): Promise<PairingCodeResponse> {
  return api<PairingCodeResponse>('/api/v1/sync/pairing-code', {
    method: 'POST',
    body: JSON.stringify(export_scope ? { export_scope } : {}),
  });
}

export function revokeSyncPairingCode(): Promise<{ revoked: number }> {
  return api<{ revoked: number }>('/api/v1/sync/pairing-code/revoke', { method: 'POST', body: JSON.stringify({}) });
}

export function connectToCenter(payload: {
  center_url: string;
  expected_fingerprint: string;
  pairing_code: string;
  edge_endpoint?: string | null;
  export_scope?: Partial<ExportScope>;
}): Promise<SyncStatusResponse> {
  return api<SyncStatusResponse>('/api/v1/sync/connect', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function testCenterConnection(): Promise<{ reachable: boolean; tls_verified: boolean }> {
  return api<{ reachable: boolean; tls_verified: boolean }>('/api/v1/sync/test', { method: 'POST', body: JSON.stringify({}) });
}

export function pauseEdgeSync(): Promise<SyncStatusResponse> {
  return api<SyncStatusResponse>('/api/v1/sync/pause', { method: 'POST', body: JSON.stringify({}) });
}

export function resumeEdgeSync(): Promise<SyncStatusResponse> {
  return api<SyncStatusResponse>('/api/v1/sync/resume', { method: 'POST', body: JSON.stringify({}) });
}

export function disconnectFromCenter(): Promise<{ disconnected: boolean }> {
  return api<{ disconnected: boolean }>('/api/v1/sync/disconnect', { method: 'POST', body: JSON.stringify({}) });
}

export function updateSharingScope(export_scope: ExportScope): Promise<SyncStatusResponse> {
  return api<SyncStatusResponse>('/api/v1/sync/sharing', {
    method: 'PATCH',
    body: JSON.stringify({ export_scope }),
  });
}

export function pushCatalogNow(): Promise<Record<string, unknown>> {
  return api<Record<string, unknown>>('/api/v1/sync/push-catalog', { method: 'POST', body: JSON.stringify({}) });
}

// ---- Center Fleet & Mount routes ----

export function listFleetEdges(params?: {
  q?: string;
  link_status?: string;
  sync_state?: string;
  limit?: number;
  offset?: number;
}, signal?: AbortSignal): Promise<FleetEdgeListResponse> {
  const qs = new URLSearchParams();
  if (params?.q) qs.set('q', params.q);
  if (params?.link_status && params.link_status !== 'ALL') qs.set('link_status', params.link_status);
  if (params?.sync_state && params.sync_state !== 'ALL') qs.set('sync_state', params.sync_state);
  if (params?.limit) qs.set('limit', String(params.limit));
  if (params?.offset) qs.set('offset', String(params.offset));
  const qstr = qs.toString();
  return api<FleetEdgeListResponse>(`/api/v1/fleet/edges${qstr ? `?${qstr}` : ''}`, { signal });
}

export function probeEdge(host: string, port: number): Promise<ProbeEdgeResponse> {
  return api<ProbeEdgeResponse>('/api/v1/fleet/edges/probe', {
    method: 'POST',
    body: JSON.stringify({ host, port }),
  });
}

export function pairEdge(payload: {
  label: string;
  host: string;
  port: number;
  expected_fingerprint: string;
  pairing_code: string;
  center_url?: string | null;
  request_id?: string;
}): Promise<PairingStatusResponse> {
  return api<PairingStatusResponse>('/api/v1/fleet/edges/pair', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function getPairingRequestStatus(requestId: string): Promise<PairingStatusResponse> {
  return api<PairingStatusResponse>(`/api/v1/fleet/pairing/${encodeURIComponent(requestId)}`);
}

export function createCenterPairingCode(): Promise<PairingCodeResponse> {
  return api<PairingCodeResponse>('/api/v1/fleet/pairing-code', { method: 'POST', body: JSON.stringify({}) });
}

export function getFleetEdgeDetail(edgeId: string): Promise<FleetEdgeItem> {
  return api<FleetEdgeItem>(`/api/v1/fleet/edges/${encodeURIComponent(edgeId)}`);
}

export function getFleetEdgeMirrors(edgeId: string, signal?: AbortSignal): Promise<EdgeMirrorTabsResponse> {
  return api<EdgeMirrorTabsResponse>(`/api/v1/fleet/edges/${encodeURIComponent(edgeId)}/mirrors`, { signal });
}

export function patchFleetEdge(
  edgeId: string,
  patch: { expected_version: number; label?: string; host?: string; port?: number },
): Promise<FleetEdgeItem> {
  return api<FleetEdgeItem>(`/api/v1/fleet/edges/${encodeURIComponent(edgeId)}`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  });
}

export function testFleetEdge(edgeId: string): Promise<{ reachable: boolean; tls_verified: boolean }> {
  return api<{ reachable: boolean; tls_verified: boolean }>(`/api/v1/fleet/edges/${encodeURIComponent(edgeId)}/test`, {
    method: 'POST',
    body: JSON.stringify({}),
  });
}

export function pauseFleetEdge(edgeId: string): Promise<FleetEdgeItem> {
  return api<FleetEdgeItem>(`/api/v1/fleet/edges/${encodeURIComponent(edgeId)}/pause`, {
    method: 'POST',
    body: JSON.stringify({}),
  });
}

export function resumeFleetEdge(edgeId: string): Promise<FleetEdgeItem> {
  return api<FleetEdgeItem>(`/api/v1/fleet/edges/${encodeURIComponent(edgeId)}/resume`, {
    method: 'POST',
    body: JSON.stringify({}),
  });
}

export function rotateFleetEdgeCredential(edgeId: string): Promise<Record<string, unknown>> {
  return api<Record<string, unknown>>(`/api/v1/fleet/edges/${encodeURIComponent(edgeId)}/rotate-credential`, {
    method: 'POST',
    body: JSON.stringify({}),
  });
}

export function revokeFleetEdge(edgeId: string): Promise<FleetEdgeItem> {
  return api<FleetEdgeItem>(`/api/v1/fleet/edges/${encodeURIComponent(edgeId)}/revoke`, {
    method: 'POST',
    body: JSON.stringify({}),
  });
}

export function listMounts(): Promise<{ items: EdgeMountItem[] }> {
  return api<{ items: EdgeMountItem[] }>('/api/v1/fleet/mounts');
}

export function getMountedFactoryTree(): Promise<{ mounts: EdgeMountItem[]; resources: MountedResourceNode[] }> {
  return api<{ mounts: EdgeMountItem[]; resources: MountedResourceNode[] }>('/api/v1/fleet/mounted-tree');
}

export function previewFactoryMount(
  edgeId: string,
  payload: MountPreviewRequest,
): Promise<MountPreviewResponse> {
  return api<MountPreviewResponse>(`/api/v1/fleet/edges/${encodeURIComponent(edgeId)}/mount/preview`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function attachOrMoveMount(
  edgeId: string,
  payload: AttachOrMoveMountRequest,
): Promise<EdgeMountItem> {
  return api<EdgeMountItem>(`/api/v1/fleet/edges/${encodeURIComponent(edgeId)}/mount`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function detachMount(edgeId: string, expected_version?: number | null): Promise<EdgeMountItem> {
  return api<EdgeMountItem>(`/api/v1/fleet/edges/${encodeURIComponent(edgeId)}/mount/detach`, {
    method: 'POST',
    body: JSON.stringify(expected_version ? { expected_version } : {}),
  });
}

// ---- Phase 4 & 5 Sync Policies, Progress, Backfill, Gaps, Quarantine & Dashboard Duplicate ----

export function getEdgePolicy(edgeId: string, signal?: AbortSignal): Promise<EdgeSyncPolicyResponse> {
  return api<EdgeSyncPolicyResponse>(`/api/v1/fleet/edges/${encodeURIComponent(edgeId)}/policy`, { signal });
}

export function saveEdgePolicy(
  edgeId: string,
  payload: { expected_revision: number; default_mode: PolicyMode; rules: SyncPolicyRule[] },
): Promise<EdgeSyncPolicyResponse> {
  return api<EdgeSyncPolicyResponse>(`/api/v1/fleet/edges/${encodeURIComponent(edgeId)}/policy`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  });
}

export function getSyncProgress(view?: 'active' | 'ledger', signal?: AbortSignal): Promise<SyncProgressResponse> {
  return api<SyncProgressResponse>('/api/v1/sync/progress' + (view ? '?view=' + view : ''), { signal });
}

export function listBackfillJobs(signal?: AbortSignal): Promise<{ items: BackfillJobItem[] }> {
  return api<{ items: BackfillJobItem[] }>('/api/v1/sync/backfill', { signal });
}

export function previewBackfillCoverage(payload: {
  origin_installation_id?: string | null;
  history_mode?: string;
  from_ts: string;
  to_ts: string;
  selector?: Record<string, unknown>;
}, signal?: AbortSignal): Promise<BackfillCoveragePreview> {
  return api<BackfillCoveragePreview>('/api/v1/sync/backfill/preview', {
    signal,
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function createBackfillJob(payload: {
  client_request_id: string;
  origin_installation_id?: string | null;
  history_mode?: string;
  from_ts: string;
  to_ts: string;
  selector?: Record<string, unknown>;
}): Promise<BackfillJobItem> {
  return api<BackfillJobItem>('/api/v1/sync/backfill', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function cancelBackfillJob(jobId: string): Promise<BackfillJobItem> {
  return api<BackfillJobItem>(`/api/v1/sync/backfill/${encodeURIComponent(jobId)}/cancel`, {
    method: 'POST',
    body: JSON.stringify({}),
  });
}

export function listGaps(cursor?: string): Promise<ReplicationGapPage> {
  const query = cursor ? '?' + new URLSearchParams({ cursor }).toString() : '';
  return api<ReplicationGapPage>('/api/v1/sync/gaps' + query);
}

export function listQuarantine(cursor?: string): Promise<QuarantinePage> {
  const query = new URLSearchParams({ limit: '200' });
  if (cursor) query.set('cursor', cursor);
  return api<QuarantinePage>('/api/v1/sync/quarantine?' + query.toString());
}

export function retryQuarantineItem(itemId: string): Promise<{ id: string; state: string }> {
  return api<{ id: string; state: string }>(`/api/v1/sync/quarantine/${encodeURIComponent(itemId)}/retry`, {
    method: 'POST',
    body: JSON.stringify({}),
  });
}

export function runSyncNow(): Promise<Record<string, unknown>> {
  return api<Record<string, unknown>>('/api/v1/sync/run-once', {
    method: 'POST',
    body: JSON.stringify({}),
  });
}

export function duplicateEdgeDashboard(edgeId: string, dashboardId: string, name?: string): Promise<Record<string, unknown>> {
  return api<Record<string, unknown>>(
    `/api/v1/fleet/edges/${encodeURIComponent(edgeId)}/dashboards/${encodeURIComponent(dashboardId)}/duplicate`,
    {
      method: 'POST',
      body: JSON.stringify(name ? { name } : {}),
    },
  );
}
