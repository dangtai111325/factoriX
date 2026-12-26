import type { HistoryMode, ReportBlock, RunState, ScheduleFrequency, SourceBinding, SourceKind } from './reportTypes';

export const blockLabels: Record<ReportBlock['kind'], string> = {
  header: 'Header', text: 'Text', kpi: 'KPI', trend: 'Trend', bar: 'Bar chart',
  table: 'Table', alarm_table: 'Alarm table', footer: 'Footer',
};

export const sourceLabels: Record<SourceKind, string> = {
  signal: 'Signal', model_field: 'Model field', alarm_journal: 'Alarm journal', operational_metric: 'Operational metric',
};

export const methodLabels: Record<SourceBinding['method'], string> = {
  min: 'Minimum', max: 'Maximum', sample_mean: 'Sample mean', time_mean: 'Time-weighted mean',
  integral: 'Integral', counter_delta: 'Counter change', batch_sum: 'Batch total',
  state_duration: 'State duration', alarm_summary: 'Alarm summary', metric_summary: 'Metric summary',
  quality_summary: 'Quality summary',
};

export const modeLabels: Record<HistoryMode, string> = {
  operational: 'Operational', recorded: 'Recorded', snapshot: 'Snapshot',
};

export const qualityPolicyLabels: Record<SourceBinding['quality_policy'], string> = {
  valid_only: 'Valid only', include_uncertain: 'Include uncertain',
};

export const interpolationLabels: Record<SourceBinding['interpolation'], string> = {
  none: 'None', step: 'Step', linear: 'Linear',
};

export const resetPolicyLabels: Record<SourceBinding['reset_policy'], string> = {
  none: 'None', declared_reset: 'Declared reset', declared_rollover: 'Declared rollover',
};

export const stateLabels: Record<RunState, string> = {
  QUEUED: 'Queued', GENERATING: 'Generating', COMPLETED: 'Completed', PARTIAL: 'Partial',
  FAILED: 'Failed', CANCELLED: 'Cancelled',
};

export const frequencyLabels: Record<ScheduleFrequency, string> = {
  manual: 'Manual', daily: 'Daily', weekly: 'Weekly', monthly: 'Monthly', shift: 'Per shift',
};

const metrics: Record<string, string> = {
  ...methodLabels, observation: 'Observation', ratio: 'Ratio', active_duration: 'Active duration',
  opening: 'Open at start', activated: 'Activated during period', critical: 'Critical activations',
  remaining: 'Open at end', unacknowledged: 'Unacknowledged at end', starts: 'Starts', trips: 'Trips',
  run_s: 'Run time', stop_s: 'Stop time', trip_s: 'Trip time', longest_stop_s: 'Longest stop',
  good_s: 'Good quality duration', stale_s: 'Stale duration', unknown_s: 'Unknown duration',
  succeeded: 'Successful', failed: 'Failed', bytes_sent: 'Bytes sent', retries: 'Retries',
  p95_upper_ms: 'P95 upper bound', p99_upper_ms: 'P99 upper bound',
};

const channels: Record<string, string> = { api: 'REST', wss: 'WebSocket', mqtt: 'MQTT', webhook: 'Webhook' };

function words(code: string) {
  const text = code.replace(/_/g, ' ').toLowerCase();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function metricLabel(metric: unknown) {
  if (typeof metric !== 'string' || !metric) return 'Unknown';
  const parts = metric.split('.');
  if (parts.length === 3) {
    const [channel, category, measure] = parts;
    return [channels[channel] || words(channel), words(category), metrics[measure] || words(measure)].join(' · ');
  }
  return metrics[metric] || words(metric);
}

export function issueLabel(code: string) {
  return /^[A-Z0-9_]+$/.test(code) ? words(code) : code;
}
