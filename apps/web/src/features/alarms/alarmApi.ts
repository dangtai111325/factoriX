import { useEffect, useState } from 'react';
import { api } from '../../api/client';
import { useAuth } from '../auth';

export type AlarmKind = 'signal' | 'model_field' | 'connection' | 'edge' | 'system';
export type Condition = 'HIGH' | 'HIGH_HIGH' | 'LOW' | 'LOW_LOW' | 'BOOLEAN' | 'STATE' | 'BAD_QUALITY' | 'STALE' | 'CONNECTION_LOST' | 'EDGE_OFFLINE' | 'MODEL_INVALID';
export type Severity = 'INFO' | 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL';
export type AlarmSource = { id: string; origin_id: string; label: string; path: string; data_type: string; unit: string | null; source_kind: AlarmKind };
export type RuleDraft = {
  name: string; source_kind: AlarmKind; source_id: string; origin_id: string; condition: Condition;
  threshold: number | string | boolean | null; clear_threshold: number | string | boolean | null;
  activation_delay_ms: number; clear_delay_ms: number; severity: Severity; group: string; enabled: boolean; quality_policy: 'HOLD_UNKNOWN'; destination_ids: string[]; group_mode: 'ALL' | 'HIGHEST';
};
export type Rule = RuleDraft & { id: string; revision: number; read_only: boolean };
export type Incident = {
  id: string; rule_id: string; rule_name: string; rule_revision: number; source_kind: AlarmKind; source_id: string;
  source_label: string; origin_id: string; origin_epoch?: number; origin_label: string | null;
  severity: Severity; condition: Condition; value: unknown; quality: string;
  serving_point_id: string | null; asset_id: string | null; asset_label: string | null;
  factory_id: string | null; historian_token: string | null;
  state: string; activated_at: string; cleared_at: string | null; acked_at: string | null; ack_by: string | null;
  ack_by_label?: string | null; ack_note: string | null; revision: number; can_ack: boolean; link_state: string; cause_id: string | null; cause_label: string | null; group_size: number;
};
export type Transition = { id: string; incident_id: string; transition: string; origin_id: string; sequence: number;
  occurred_at: string; received_at: string; actor: string | null; note: string | null;
  actor_label?: string | null; origin_label?: string | null; source_at?: string | null; replica?: boolean;
  source_label?: string; asset_label?: string | null; rule_name?: string; activated_at?: string;
  historian_token?: string | null; source_kind?: AlarmKind; origin_epoch?: number };
export type Page<T> = { items: T[]; next_cursor: string | null };
export type Counts = { active: number; needs_action: number; groups: number };
const base = '/api/v1/alarms';
export function alarmGet<T>(path: string, signal: AbortSignal) { return api<T>(base + path, { signal, cache: 'no-store' }); }
export function alarmWrite<T>(path: string, body: object, method: 'POST' | 'PUT' = 'POST') {
  return api<T>(base + path, { method, cache: 'no-store', body: JSON.stringify(body) });
}
export function alarmUrl(path: string, params: Record<string, string | null | undefined>) {
  const query = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => { if (value) query.set(key, value); });
  return path + (query.size ? '?' + query : '');
}
export function useAlarmAccess() {
  const { state } = useAuth();
  const identity = state.status === 'authenticated' ? state.user.admin_id : '';
  const [result, setResult] = useState<{ identity: string; capabilities: string[]; role: string } | null>(null);
  useEffect(() => {
    if (!identity) { setResult(null); return; }
    const controller = new AbortController();
    alarmGet<{ capabilities: string[]; role: string }>('/info', controller.signal)
      .then(data => { if (!controller.signal.aborted) setResult({ identity, ...data }); })
      .catch(() => { if (!controller.signal.aborted) setResult({ identity, capabilities: [], role: '' }); });
    return () => controller.abort();
  }, [identity]);
  return result?.identity === identity ? { capabilities: result.capabilities, role: result.role, loading: false } :
    { capabilities: [] as string[], role: '', loading: !!identity };
}

/** Counts use the same owner and replica visibility as the incident list. */
export function useAlarmCounts(enabled = true) {
  const { state } = useAuth();
  const identity = state.status === 'authenticated' ? state.user.admin_id : '';
  const [result, setResult] = useState<{ identity: string; counts: Counts | null; error: string } | null>(null);
  useEffect(() => {
    if (!identity || !enabled) return;
    const controller = new AbortController();
    let pending = false;
    const load = async () => {
      if (pending) return;
      pending = true;
      try {
        const counts = await alarmGet<Counts>('/counts', controller.signal);
        if (!controller.signal.aborted) setResult({ identity, counts, error: '' });
      } catch {
        if (!controller.signal.aborted) setResult({ identity, counts: null, error: 'Alarm counts unavailable.' });
      } finally { pending = false; }
    };
    void load();
    const timer = window.setInterval(() => void load(), 15000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [identity, enabled]);
  return enabled && result?.identity === identity ? { counts: result.counts, error: result.error } : { counts: null, error: '' };
}
