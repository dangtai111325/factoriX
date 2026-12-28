import { api, ApiError } from '../../api/client';
import type { AuthUser } from '../auth/services/authClient';

export type AdminUser = { id: string; login: string; email: string; full_name: string; role: string; locale: string; timezone: string; disabled: boolean; disabled_at: string | null; created_at: string | null };
export type Role = { role: string; label: string; permissions: string[] };
export type AuditEvent = { id: string; actor_label?: string | null; object_label?: string | null; event_type: string; actor_id: string | null; entity_type: string | null; entity_id: string | null; occurred_at: string; severity: string; outcome: 'SUCCESS' | 'FAILED' | 'UNKNOWN'; before_json: Record<string, unknown> | null; after_json: Record<string, unknown> | null };
export type AuditPage = { items: AuditEvent[]; next_cursor: string | null };
export const hasPermission = (user: AuthUser | null | undefined, permission: string) => !!user?.permissions?.includes(permission);
export function adminGet<T>(path: string, signal?: AbortSignal) { return api<T>('/api/v1' + path, { signal, cache: 'no-store' }); }
export function adminWrite<T>(path: string, body: object, method: 'POST' | 'PATCH' = 'POST') {
  return api<T>('/api/v1' + path, { method, body: JSON.stringify(body), cache: 'no-store' });
}
export function adminError(err: unknown) {
  if (err instanceof ApiError) return err.code === 'LAST_ADMIN' ? 'The last active Administrator cannot be disabled or demoted.' :
    err.status === 403 ? 'Your account cannot perform this action.' : err.message || 'Request failed.';
  return 'Could not confirm the request. Refresh before retrying.';
}
export function auditPath(filters: Record<string, string>, cursor: string | null) {
  const query = new URLSearchParams({ limit: '50' });
  Object.entries(filters).forEach(([key, value]) => { if (value.trim()) query.set(key, value.trim()); });
  if (cursor) query.set('cursor', cursor);
  return '/audit-events?' + query;
}
