import type { Incident } from './alarmApi';

type HistoryTarget = Partial<Pick<Incident, 'historian_token' | 'source_kind' | 'activated_at'>>;

export function incidentHistoryWindow(item: HistoryTarget) {
  if (!item.historian_token || !item.activated_at || !item.source_kind ||
    !['signal', 'model_field'].includes(item.source_kind)) return null;
  const at = Date.parse(item.activated_at);
  if (!Number.isFinite(at)) return null;
  const from = at - 15 * 60_000;
  const to = at + 15 * 60_000;
  if (![from, to].every(t => Number.isFinite(new Date(t).getTime()))) return null;
  return { token: item.historian_token, kind: item.source_kind, from, to, at };
}

export function incidentHistoryUrl(item: HistoryTarget) {
  const range = incidentHistoryWindow(item);
  if (!range) return null;
  const query = new URLSearchParams({ source_id: range.token, kind: range.kind, tab: 'trend',
    from: new Date(range.from).toISOString(), to: new Date(range.to).toISOString(), live: '0' });
  return '/historian/historian?' + query.toString();
}

export const alarmTabs = [
  { label: 'Active Alarms', path: '/alarms/active' },
  { label: 'Alarm Rules', path: '/alarms/rules' },
] as const;
