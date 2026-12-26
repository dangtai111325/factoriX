import type { Incident } from './alarmApi';

export function incidentHistoryUrl(item: Pick<Incident, 'historian_token' | 'source_kind' | 'activated_at'>) {
  if (!item.historian_token || !['signal', 'model_field'].includes(item.source_kind)) return null;
  const at = Date.parse(item.activated_at);
  if (!Number.isFinite(at)) return null;
  const from = at - 15 * 60_000;
  const to = at + 15 * 60_000;
  const query = new URLSearchParams({ source_id: item.historian_token, kind: item.source_kind,
    from: new Date(from).toISOString(), to: new Date(to).toISOString(), live: '0' });
  return '/historian/historian?' + query.toString();
}

export const alarmTabs = [
  { label: 'Active Alarms', path: '/alarms/active' },
  { label: 'Alarm History', path: '/alarms/history' },
  { label: 'Alarm Rules', path: '/alarms/rules' },
] as const;
