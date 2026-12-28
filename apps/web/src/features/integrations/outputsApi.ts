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
  live_pending?: number; live_failed?: number;
  last_live_success_at?: string | null; last_live_failure_at?: string | null;
  next_read_at?: string | null;
  last_success_at: string | null; last_error: string | null; pending: number; failed: number;
};
export type Delivery = {
  id: string; event_id: string; output_id: string; status: 'PENDING' | 'SENDING' | 'SUCCESS' | 'FAILED' | 'CANCELLED';
  created_at: string; updated_at: string; next_attempt_at: string | null; attempts: number;
  last_error: string | null; test: boolean; replay: boolean; body_retained?: boolean | null;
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
export function liveDeliveryLabel(item: Output) {
  if (item.last_live_success_at === undefined || item.last_live_failure_at === undefined)
    return { state: 'UNKNOWN', label: 'Live status unavailable' };
  if (item.last_live_failure_at && (!item.last_live_success_at ||
      Date.parse(item.last_live_failure_at) >= Date.parse(item.last_live_success_at)))
    return { state: 'FAILED', label: 'Last live send failed' };
  if (item.last_live_success_at) {
    const label = item.kind === 'webhook' ? 'HTTP accepted' : item.qos === 0 ? 'Best effort' : 'Broker acknowledged';
    return { state: 'GOOD', label };
  }
  if (item.live_pending) return { state: 'QUEUED', label: 'Waiting for delivery' };
  return { state: 'UNKNOWN', label: 'No live result in 7 days' };
}

export const deliveryStates = ['FAILED', 'PENDING', 'SENDING', 'SUCCESS', 'CANCELLED'] as const;
export type DeliveryFilters = { status?: Delivery['status']; trace_id?: string };
export function deliveryPath(id: string, filters: DeliveryFilters, cursor?: string) {
  const query = new URLSearchParams({ limit: '50' });
  if (cursor) query.set('cursor', cursor);
  if (filters.status) query.set('status', filters.status);
  if (filters.trace_id) query.set('trace_id', filters.trace_id);
  return base + '/' + encodeURIComponent(id) + '/deliveries?' + query;
}
export function deliveryMonitorLink(item: Pick<Delivery, 'output_id' | 'event_id'>) {
  return '/integrations/deliveries?' + new URLSearchParams({ output: item.output_id, trace_id: item.event_id });
}

export function outputDeliveries(id: string, signal: AbortSignal, cursor?: string, filters: DeliveryFilters = {}) {
  return api<{ items: Delivery[]; next_cursor: string | null }>(deliveryPath(id, filters, cursor),
    { signal, cache: 'no-store' });
}

export function groupDestinations(items: Output[]) {
  return [
    { name: 'Current', items: items.filter(item => item.state !== 'REVOKED') },
    { name: 'Revoked · history only', items: items.filter(item => item.state === 'REVOKED') },
  ].filter(group => group.items.length);
}

// This is a hint using the visible receipt. The server checks authority, current revision and
// body retention again inside the transaction. Older APIs omit body_retained.
export function replayBlockReason(output: Output, delivery: Delivery, now: number): string | null {
  if (output.id !== delivery.output_id) return 'Select the original output to review this delivery.';
  if (delivery.status !== 'FAILED') return 'Only failed deliveries can be replayed.';
  if (delivery.test) return 'Send a new synthetic test from the output details.';
  if (output.kind === 'mqtt' && output.qos === 0) return 'MQTT QoS 0 does not support replay.';
  if (output.state === 'REVOKED') return 'This output was revoked.';
  if (delivery.revision !== output.revision) return 'This delivery belongs to an earlier output revision.';
  if (delivery.attempts >= 20) return 'The 20-attempt limit was reached.';
  if (!(Date.parse(delivery.expires_at) > now)) return 'The replay window has closed.';
  if (delivery.body_retained === false) return 'The message body is no longer available.';
  if (output.state !== 'ACTIVE') return 'Replay requires an active output.';
  return null;
}

export const replayDelivery = (output: string, delivery: string) => send<Delivery>(
  '/' + encodeURIComponent(output) + '/deliveries/' + encodeURIComponent(delivery) + '/replay', 'POST', {});
export function outputSetupHint(code: string): string | null {
  switch (code) {
    case 'HTTPS_REQUIRED': return 'Use HTTPS or an approved local connection to manage outputs.';
    case 'INVALID_OUTPUT_SCOPE':
    case 'OUTPUT_SCOPE_CHANGED': return 'Review the selected sources and their publication or sharing permissions.';
    case 'INVALID_OUTPUT_TOPIC': return 'Use a concrete MQTT topic under this installation’s output prefix.';
    case 'OUTPUT_TOPIC_CONFLICT': return 'Choose a topic outside all active MQTT input subscriptions.';
    case 'OUTPUT_DNS_UNAVAILABLE': return 'The destination name could not be resolved. Check DNS and try again.';
    case 'OUTPUT_ENDPOINT_FORBIDDEN':
      return 'Check the TLS address, allowed host and port, and approved DNS addresses with the administrator.';
    default: return null;
  }
}

export function outputEndpointValid(value: string, kind: Output['kind']) {
  try {
    const url = new URL(value);
    const host = url.hostname.toLowerCase();
    if (host === 'localhost' || host.endsWith('.localhost') || host.endsWith('.internal') || url.port === '0')
      return false;
    // URL normalizes dot segments and empty credentials before exposing its fields.
    const raw = /^(?:https|mqtts):\/\/([^/]+)(\/.*)?$/i.exec(value);
    if (!raw || /[\\%?#\s]/.test(value) || raw[1].includes('@') ||
      raw[2]?.includes('//') || raw[2]?.includes('..')) return false;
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
