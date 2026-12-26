import { api } from '../../api/client';
import type { Application, Credential } from './applicationsApi';

export const explorerBase = '/api/v1/integrations/explorer';
export type Point = {
  id: string; origin_id: string; source_type: string; source_id: string; field_id: string | null;
  code: string; name: string; asset_id: string | null; data_type: string; unit: string | null;
  expected_interval_ms: number | null; schema_revision: number;
  capabilities: { latest: boolean; history: boolean; history_modes: string[] };
};
export type PointPage = { items: Point[]; next_cursor: string | null };
export type ExplorerRequest = { method: 'GET' | 'POST'; path: string; query?: Record<string, string>; body?: object | null };

export function activeApplication(app: Pick<Application, 'enabled'> & { credentials: Credential[] }, now: number) {
  return app.enabled && app.credentials.some(key => {
    const issued = Date.parse(key.issued_at);
    const expires = Date.parse(key.expires_at);
    return !key.revoked_at && Number.isFinite(issued) && Number.isFinite(expires) && issued <= now && now < expires;
  });
}

export function preview<T>(applicationId: string, request: ExplorerRequest, signal: AbortSignal) {
  return api<T>(explorerBase + '/query', {
    method: 'POST', signal, cache: 'no-store',
    body: JSON.stringify({ application_id: applicationId, ...request, query: request.query || {}, body: request.body || null }),
  });
}

export function searchPoints(applicationId: string, q: string, cursor: string | null, signal: AbortSignal, assetId?: string) {
  const query: Record<string, string> = { q, limit: '50' };
  if (cursor) query.cursor = cursor;
  if (assetId) query.asset_id = assetId;
  return preview<PointPage>(applicationId, { method: 'GET', path: '/points', query }, signal);
}
