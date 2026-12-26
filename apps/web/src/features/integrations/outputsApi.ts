import { api } from '../../api/client';
import type { Grant, GrantOption, Scope } from './applicationsApi';

const base = '/api/v1/integrations/outputs';
export type OutputTrigger = 'periodic' | 'change' | 'alarm' | 'report';
export type OutputScope = Scope | { rule_ids: string[] } | { report_ids: string[] };
export type OutputPolicy = { qos?: 0 | 1 | null; deadband?: number | null };
export type Output = OutputPolicy & {
  id: string; name: string; kind: 'mqtt' | 'webhook'; endpoint: string; topic: string | null;
  scope: OutputScope; point_ids: string[]; trigger: OutputTrigger; interval_ms: number; revision: number;
  state: 'DRAFT' | 'ACTIVE' | 'PAUSED' | 'REVOKED'; created_at: string; updated_at: string;
  last_success_at: string | null; last_error: string | null; pending: number; failed: number;
};
export type Delivery = {
  id: string; event_id: string; output_id: string; status: 'PENDING' | 'SENDING' | 'SUCCESS' | 'FAILED' | 'CANCELLED';
  created_at: string; updated_at: string; next_attempt_at: string | null; attempts: number;
  last_error: string | null; test: boolean; replay: boolean;
  revision: number; expires_at: string;
  attempt_history: {
    id: string; status: string; reason: string | null; http_status: number | null;
    started_at: string; finished_at: string | null; payload_bytes: number;
  }[];
};
export type OutputDraft = OutputPolicy & {
  name: string; kind: Output['kind']; endpoint: string; topic?: string; username?: string; password?: string;
  scope: OutputScope; point_ids: string[]; trigger: Output['trigger']; interval_ms: number;
};
export type OutputSource = GrantOption & { point_id: string };
export type CreatedOutput = { output: Output; webhook_secret: string | null };
function send<T>(path: string, method: 'POST' | 'PUT', body: object) {
  return api<T>(base + path, { method, cache: 'no-store', body: JSON.stringify(body) });
}
export function listOutputs(signal: AbortSignal) {
  return api<{ items: Output[]; triggers?: OutputTrigger[] }>(base, { signal, cache: 'no-store' });
}
export function outputSources(kind: 'signal' | 'model_field', q: string, signal: AbortSignal, cursor?: string) {
  const params = new URLSearchParams({ kind, q: q.trim(), limit: '50' });
  if (cursor) params.set('cursor', cursor);
  return api<{ items: OutputSource[]; next_cursor?: string | null }>('/api/v1/integrations/grants?' + params,
    { signal, cache: 'no-store' });
}
export const createOutput = (draft: OutputDraft) => send<CreatedOutput>('', 'POST', draft);
export const outputState = (output: Output, state: Output['state']) =>
  send<Output>('/' + encodeURIComponent(output.id) + '/state', 'PUT', { state, revision: output.revision });
export const testOutput = (id: string) => send<Delivery>('/' + encodeURIComponent(id) + '/test', 'POST', {});
export const rotateWebhookSecret = (output: Output) => send<CreatedOutput>(
  '/' + encodeURIComponent(output.id) + '/rotate-secret', 'POST', { revision: output.revision });
export const duplicateOutput = (id: string) => send<CreatedOutput>('/' + encodeURIComponent(id) + '/duplicate', 'POST', {});
export function outputDeliveries(id: string, signal: AbortSignal, cursor?: string) {
  const query = new URLSearchParams({ limit: '50' });
  if (cursor) query.set('cursor', cursor);
  return api<{ items: Delivery[]; next_cursor: string | null }>(base + '/' + encodeURIComponent(id) + '/deliveries?' + query,
    { signal, cache: 'no-store' });
}
export const replayDelivery = (output: string, delivery: string) => send<Delivery>(
  '/' + encodeURIComponent(output) + '/deliveries/' + encodeURIComponent(delivery) + '/replay', 'POST', {});
export function outputEndpointValid(value: string, kind: Output['kind']) {
  try {
    const url = new URL(value);
    return url.protocol === (kind === 'webhook' ? 'https:' : 'mqtts:') && !!url.hostname &&
      !url.username && !url.password && !url.search && !url.hash &&
      (kind === 'webhook' || url.pathname === '' || url.pathname === '/');
  } catch { return false; }
}
export function outputScope(sources: OutputSource[]): { scope: Scope; point_ids: string[] } {
  const grants: Grant[] = sources.map(source => source.grant);
  return { scope: { permissions: ['values.read'], grants }, point_ids: sources.map(source => source.point_id) };
}

export function outputPolicy(kind: Output['kind'], trigger: OutputTrigger, qos: 0 | 1, threshold: string): OutputPolicy {
  const telemetry = trigger === 'change' || trigger === 'periodic';
  const policy: OutputPolicy = kind === 'mqtt' ? { qos: telemetry ? qos : 1 } : {};
  if (trigger === 'change' && threshold.trim()) {
    const value = Number(threshold);
    if (!Number.isFinite(value) || value <= 0) throw new RangeError('Enter a positive deadband or leave it empty.');
    policy.deadband = value;
  }
  return policy;
}

export function deliveryOutcome(output: Pick<Output, 'kind' | 'qos'>) {
  if (output.kind === 'webhook') return 'Receiver accepted';
  return output.qos === 0 ? 'Best effort · no acknowledgement' : 'Broker acknowledged';
}

export interface OutputPoint {
  kind: 'signal' | 'model_field';
  pointId: string;
}

export function matchingOutputSource(point: OutputPoint, items: OutputSource[]): OutputSource | null {
  const [item] = items;
  if (items.length !== 1 || item.point_id !== point.pointId || item.grant.source_kind !== point.kind ||
      !item.permissions.includes('values.read')) return null;
  return item;
}

export async function resolveOutputPoint(point: OutputPoint, signal: AbortSignal): Promise<OutputSource | null> {
  const params = new URLSearchParams({ kind: point.kind, point_id: point.pointId });
  const page = await api<{ items: OutputSource[] }>('/api/v1/integrations/grants?' + params,
    { signal, cache: 'no-store' });
  return matchingOutputSource(point, page.items);
}
