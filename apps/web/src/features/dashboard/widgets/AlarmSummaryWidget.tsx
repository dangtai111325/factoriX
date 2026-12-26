import { Link } from 'react-router-dom';
import type { WidgetRendererProps } from '../types';
import { useAlarmAccess, useAlarmCounts } from '../../alarms/alarmApi';

/** Global counts are requested through the same authenticated endpoint as the alarm bell. */
export function AlarmSummaryWidget({ theme }: WidgetRendererProps) {
  const access = useAlarmAccess();
  const allowed = access.capabilities.includes('alarms.read');
  const { counts, error } = useAlarmCounts(allowed);
  if (access.loading) return <p role="status" style={{ color: theme.text_muted }}>Loading alarm access…</p>;
  if (!allowed) return <p style={{ color: theme.text_muted }}>Alarm access unavailable.</p>;
  if (error) return <p role="status" style={{ color: theme.text_muted }}>{error}</p>;
  if (!counts) return <p role="status" style={{ color: theme.text_muted }}>Loading alarm counts…</p>;
  return <div className="flex h-full min-h-0 flex-col justify-center gap-2 overflow-auto text-[13px]" style={{ color: theme.text }}>
    <Link className="flex items-baseline justify-between gap-2 underline" to="/alarms/active?state=active">
      <span>Active incidents</span><strong className="tabular-nums">{counts.active}</strong>
    </Link>
    <Link className="flex items-baseline justify-between gap-2 underline" to="/alarms/active?state=needs_action">
      <span>Needs action</span><strong className="tabular-nums">{counts.needs_action}</strong>
    </Link>
    <span className="text-[12px]" style={{ color: theme.text_muted }}>Visible incidents, including cleared incidents awaiting ACK.</span>
  </div>;
}
