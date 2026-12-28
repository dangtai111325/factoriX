export type LimitState = 'LIMITED' | 'UNLIMITED' | 'UNKNOWN';
export type Capacity = { used: number; limit?: number | null; total?: number; free?: number;
  limit_state?: LimitState; pressure: string };

export function capacityStatus(data: Capacity | null) {
  const limit = data?.limit ?? data?.total ?? null;
  const state = data?.limit_state ?? (limit != null && limit > 0 ? 'LIMITED' : 'UNKNOWN');
  const percent = state === 'LIMITED' && limit != null && limit > 0 && data != null
    ? data.used * 100 / limit : null;
  const label = state === 'UNLIMITED' ? 'No cgroup limit set'
    : state === 'UNKNOWN' ? 'Limit unknown' : data?.pressure || 'Pressure unknown';
  return { limit, state, percent, label };
}

export function capacityPercent(pct: number): string {
  if (pct > 79.99 && pct < 80) return '<80%';
  if (pct > 94.99 && pct < 95) return '<95%';
  return pct.toLocaleString(undefined, { maximumFractionDigits: 2 }) + '%';
}

export function brokerMeasurement(status?: string): string {
  switch (status) {
    case 'NOT_CONFIGURED': return 'Not configured';
    case 'PENDING': return 'Awaiting first probe';
    case 'STALE': return 'Stale measurement';
    case 'FAILED': return 'Probe failed';
    case 'PARTIAL': return 'Partial measurement';
    case 'MEASURED': return 'Measured';
    default: return 'Unknown';
  }
}
