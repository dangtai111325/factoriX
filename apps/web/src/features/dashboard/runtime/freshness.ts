export type FreshnessState = 'empty' | 'fresh' | 'mixed' | 'stale' | 'bad' | 'no_data' | 'unknown';

export interface FreshnessSummary {
  state: FreshnessState;
  total: number;
  fresh: number;
  stale: number;
  delayed: number;
  noData: number;
  bad: number;
  unresolved: number;
  unknown: number;
  /** True when values are the last known snapshot because the appliance stopped answering. */
  contactLost: boolean;
}

/** Failed bindings never subscribe to the live feed. Include them in coverage even
 * when all the remaining subscriptions have just delivered good samples. */
export function summarizeFreshness({
  fresh, stale, delayed, noData, bad, unresolved, unknown, contactLost,
}: Omit<FreshnessSummary, 'state' | 'total'>): FreshnessSummary {
  const total = fresh + stale + delayed + noData + bad + unknown + unresolved;
  let state: FreshnessState;
  if (total === 0) state = 'empty';
  else if (fresh === total) state = 'fresh';
  else if (fresh > 0) state = 'mixed';
  else if (stale > 0) state = 'stale';
  else if (bad > 0 || unresolved > 0) state = 'bad';
  else if (noData > 0) state = 'no_data';
  else state = 'unknown';
  return { state, total, fresh, stale, delayed, noData, bad, unresolved, unknown, contactLost };
}
