export type LimitState = 'LIMITED' | 'UNLIMITED' | 'UNKNOWN';
export type Capacity = { used: number; limit?: number | null; total?: number; free?: number;
  limit_state?: LimitState; pressure: string };

export function capacityStatus(data: Capacity | null) {
  const limit = data?.limit ?? data?.total ?? null;
  const state = data?.limit_state ?? (limit != null && limit > 0 ? 'LIMITED' : 'UNKNOWN');
  const percent = state === 'LIMITED' && limit != null && limit > 0 && data != null
    ? Math.round(data.used * 100 / limit) : null;
  const label = state === 'UNLIMITED' ? 'No cgroup limit set'
    : state === 'UNKNOWN' ? 'Limit unknown' : data?.pressure || 'Pressure unknown';
  return { limit, state, percent, label };
}
